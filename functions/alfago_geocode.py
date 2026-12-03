"""POST /api/alfago/v1/geocode-cliente: valida la dirección de un cliente con un geocodificador.

Proveedor (configurado en el .env del servidor, nunca en la app):
  - Google Geocoding si existe ALFAGO_GEOCODER_API_KEY (o ALFAGO_GEOCODER=google).
  - Si no, Nominatim (OpenStreetMap), que no usa clave. Su política pide como máximo una
    consulta por segundo e identificarse: se respeta con una espera global y un caché.

Sólo consulta: no guarda nada en la base. La app decide si actualiza el cliente.
Los logs llevan el código de cliente y el resultado, nunca el token, la dirección ni las
coordenadas.
"""
import math
import os
import re
import threading
import time
import unicodedata

import requests

from functions.alfago_customer import _authenticate, _error, _log

TIMEOUT_SECONDS = 10
MAX_DISTANCE_METERS = 500
GOOGLE_URL = 'https://maps.googleapis.com/maps/api/geocode/json'
NOMINATIM_URL = 'https://nominatim.openstreetmap.org/search'
USER_AGENT = 'wsAlfa-AlfaGO/1.0'
# Precisiones que identifican la calle. Con calle informada, un resultado sólo de
# localidad o provincia no se considera la dirección.
STREET_PRECISIONS = ('rooftop', 'interpolated', 'street')
# Argentina continental e islas, para descartar resultados de otro país.
_ARGENTINA = (-56.0, -21.0, -74.5, -53.0)

_CACHE_SECONDS = 24 * 3600
_CACHE_SIZE = 500
_cache = {}
_cache_lock = threading.Lock()
_nominatim_lock = threading.Lock()
_nominatim_last = [0.0]

_TEXT_FIELDS = (('calle', 120), ('numero', 20), ('localidad', 100), ('provincia', 100), ('codigoPostal', 20))


def _address_error(message: str = 'Debe informar calle, localidad o provincia.'):
    return _error(400, 'DIRECCION_INVALIDA', message)


def _unavailable():
    return _error(502, 'GEOCODIFICADOR_NO_DISPONIBLE', 'No se pudo validar la dirección en este momento.')


class GeocoderError(Exception):
    """Falla del proveedor. El motivo (estado o código HTTP) va al log; nunca la URL ni la clave."""


def _not_found():
    return _error(404, 'DIRECCION_NO_ENCONTRADA', 'No se pudo localizar la dirección informada.')


def _is_zero(lat: float, lon: float) -> bool:
    return abs(lat) < 1e-6 and abs(lon) < 1e-6


def _coordinate(value, label: str, limit: float):
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, bool):
        raise _error(400, 'COORDENADAS_INVALIDAS', f'La {label} no es válida.')
    try:
        number = float(str(value).strip().replace(',', '.'))
    except ValueError:
        raise _error(400, 'COORDENADAS_INVALIDAS', f'La {label} no es válida.') from None
    if not math.isfinite(number) or abs(number) > limit:
        raise _error(400, 'COORDENADAS_INVALIDAS', f'La {label} no es válida.')
    return number


def _read(body) -> tuple:
    """(dirección, coordenadas actuales o None, 'coordenadas 0,0') del pedido."""
    if not isinstance(body, dict):
        raise _address_error()
    address = {}
    for key, max_length in _TEXT_FIELDS:
        value = body.get(key)
        if value is None:
            value = ''
        if not isinstance(value, (str, int)) or isinstance(value, bool):
            raise _address_error()
        value = re.sub(r'\s+', ' ', str(value)).strip()
        if len(value) > max_length:
            raise _address_error(f'El campo {key} es demasiado largo.')
        address[key] = value
    if not address['calle'] or not (address['localidad'] or address['provincia']):
        raise _address_error()

    lat = _coordinate(body.get('latitudActual'), 'latitud', 90)
    lon = _coordinate(body.get('longitudActual'), 'longitud', 180)
    if (lat is None) != (lon is None):
        raise _error(400, 'COORDENADAS_INVALIDAS', 'Informá latitud y longitud juntas.')
    current = None if lat is None else (lat, lon)
    zero = current is not None and _is_zero(*current)
    return address, (None if zero else current), zero


def distance_meters(a: tuple, b: tuple) -> float:
    """Distancia (haversine) entre dos (lat, lon), en metros."""
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = (math.sin((lat2 - lat1) / 2) ** 2
         + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2)
    return 2 * 6371008.8 * math.asin(math.sqrt(h))


# Nombres de la Ciudad de Buenos Aires.
_CABA = {'caba', 'capital federal', 'ciudad autonoma de buenos aires', 'ciudad de buenos aires',
         'buenos aires'}


def _plain(text: str) -> str:
    text = unicodedata.normalize('NFKD', str(text or '')).encode('ascii', 'ignore').decode().lower()
    text = re.sub(r'[^a-z0-9 ]+', ' ', text)
    text = re.sub(r'\b(ciudad de|ciudad|localidad de|partido de|departamento|municipio de)\b', ' ', text)
    text = re.sub(r'\s+', ' ', text).strip()
    return 'buenos aires' if text in {_plain_simple(n) for n in _CABA} else text


def _plain_simple(text: str) -> str:
    return re.sub(r'\s+', ' ', re.sub(r'\b(ciudad de|ciudad)\b', ' ', text)).strip()


def _similar(a: str, b: str) -> bool:
    a, b = _plain(a), _plain(b)
    return bool(a and b) and (a == b or a in b or b in a)


def _same_place(address: dict, result: dict) -> bool:
    """El resultado está en la localidad pedida (o en la provincia, si no se informó localidad).
    Evita, por ejemplo, tomar una calle homónima de otro pueblo."""
    if address['localidad']:
        places = list(result.get('lugares') or []) + [result.get('localidad', '')]
        # La Ciudad de Buenos Aires figura como provincia en los geocodificadores.
        if _plain(address['localidad']) == 'buenos aires':
            places.append(result.get('provincia', ''))
        return any(_similar(address['localidad'], place) for place in places)
    return _similar(address['provincia'], result.get('provincia', ''))


# Proveedores. Devuelven un dict con lat, lon, direccion, localidad, provincia,
# codigoPostal y precision, None si no hay resultado, o lanzan GeocoderError.

def provider() -> str:
    name = (os.getenv('ALFAGO_GEOCODER') or '').strip().lower()
    if name in ('google', 'nominatim'):
        return name
    return 'google' if _google_key() else 'nominatim'


def _google_key() -> str:
    return (os.getenv('ALFAGO_GEOCODER_API_KEY') or '').strip()


def _http_get(url: str, params: dict, headers: dict = None):
    try:
        response = requests.get(url, params=params, headers=headers or {}, timeout=TIMEOUT_SECONDS)
    except requests.RequestException:
        # Sin el mensaje: la URL lleva la dirección y, en Google, la clave.
        raise GeocoderError('conexion') from None
    if response.status_code != 200:
        raise GeocoderError(f'http {response.status_code}')
    try:
        return response.json()
    except ValueError:
        raise GeocoderError('respuesta no JSON') from None


_GOOGLE_PRECISION = {'ROOFTOP': 'rooftop', 'RANGE_INTERPOLATED': 'interpolated',
                     'GEOMETRIC_CENTER': 'street', 'APPROXIMATE': 'approximate'}
_GOOGLE_STREET_TYPES = {'street_address', 'premise', 'subpremise', 'route', 'intersection'}


def _google(address: dict):
    key = _google_key()
    if not key:
        raise GeocoderError('sin clave')
    text = ', '.join(part for part in (
        f"{address['calle']} {address['numero']}".strip(), address['localidad'],
        address['provincia'], address['codigoPostal'], 'Argentina') if part)
    body = _http_get(GOOGLE_URL, {'address': text, 'components': 'country:AR', 'region': 'ar',
                                  'language': 'es', 'key': key})
    status = body.get('status')
    if status == 'ZERO_RESULTS':
        return None
    if status != 'OK' or not body.get('results'):
        raise GeocoderError(str(status or 'sin estado')[:30])
    result = body['results'][0]
    location = result.get('geometry', {}).get('location', {})
    precision = _GOOGLE_PRECISION.get(result.get('geometry', {}).get('location_type'), 'approximate')
    if precision == 'street' and not _GOOGLE_STREET_TYPES & set(result.get('types', ())):
        precision = 'approximate'
    parts = {}
    for component in result.get('address_components', ()):
        for kind in component.get('types', ()):
            parts.setdefault(kind, component.get('long_name', ''))
    return {'lat': location.get('lat'), 'lon': location.get('lng'),
            'direccion': result.get('formatted_address', ''),
            'localidad': parts.get('locality') or parts.get('administrative_area_level_2', ''),
            'provincia': parts.get('administrative_area_level_1', ''),
            'codigoPostal': parts.get('postal_code', ''),
            'precision': precision,
            'lugares': [parts[k] for k in ('locality', 'sublocality', 'sublocality_level_1',
                                            'administrative_area_level_2', 'administrative_area_level_3',
                                            'neighborhood') if parts.get(k)]}


def _nominatim_search(params: dict):
    with _nominatim_lock:
        wait = 1.0 - (time.monotonic() - _nominatim_last[0])
        if wait > 0:
            time.sleep(wait)
        try:
            return _http_get(NOMINATIM_URL, params, {
                'User-Agent': (os.getenv('ALFAGO_GEOCODER_USER_AGENT') or USER_AGENT).strip(),
                'Accept-Language': 'es'})
        finally:
            _nominatim_last[0] = time.monotonic()


def _nominatim_parse(result: dict) -> dict:
    parts = result.get('address') or {}
    if parts.get('house_number'):
        precision = 'rooftop'
    elif parts.get('road'):
        precision = 'street'
    else:
        precision = 'approximate'
    locality = next((parts[k] for k in ('city', 'town', 'village', 'municipality', 'suburb', 'county')
                     if parts.get(k)), '')
    province = parts.get('state', '')
    street = ' '.join(p for p in (parts.get('road', ''), parts.get('house_number', '')) if p)
    normalized = []
    for part in (street, locality, province, 'Argentina'):
        if part and part not in normalized:
            normalized.append(part)
    return {'lat': result.get('lat'), 'lon': result.get('lon'),
            'direccion': ', '.join(normalized) or result.get('display_name', ''),
            'localidad': locality, 'provincia': province,
            'codigoPostal': parts.get('postcode', ''), 'precision': precision,
            'lugares': [parts[k] for k in _NOMINATIM_PLACES if parts.get(k)]}


_NOMINATIM_PLACES = ('city', 'town', 'village', 'hamlet', 'municipality', 'suburb', 'city_district',
                     'neighbourhood', 'county')


def _nominatim(address: dict):
    base = {'countrycodes': 'ar', 'format': 'jsonv2', 'addressdetails': 1, 'limit': 5}
    structured = {**base, 'street': f"{address['numero']} {address['calle']}".strip(), 'country': 'Argentina'}
    if address['localidad']:
        structured['city'] = address['localidad']
    if address['provincia']:
        structured['state'] = address['provincia']
    queries = []
    if address['codigoPostal']:
        queries.append({**structured, 'postalcode': address['codigoPostal']})
    # OSM tiene pocos códigos postales argentinos: sin él suele encontrarla. Y si la búsqueda
    # estructurada no da con la localidad, se prueba con el texto libre.
    queries.append(structured)
    queries.append({**base, 'q': ', '.join(part for part in (
        f"{address['calle']} {address['numero']}".strip(), address['localidad'],
        address['provincia'], 'Argentina') if part)})
    for params in queries:
        results = _nominatim_search(params)
        if not isinstance(results, list):
            raise GeocoderError('respuesta inesperada')
        for result in results:
            parsed = _nominatim_parse(result)
            if _same_place(address, parsed):
                return parsed
    return None


def _geocode_with(name: str, address: dict):
    key = (name,) + tuple(address[k].casefold() for k, _ in _TEXT_FIELDS)
    now = time.monotonic()
    with _cache_lock:
        cached = _cache.get(key)
        if cached and cached[0] > now:
            return dict(cached[1])
    result = _google(address) if name == 'google' else _nominatim(address)
    if result is None:
        return None
    try:
        result['lat'], result['lon'] = float(result['lat']), float(result['lon'])
    except (TypeError, ValueError):
        raise GeocoderError('coordenadas no numericas') from None
    with _cache_lock:
        if len(_cache) >= _CACHE_SIZE:
            _cache.clear()
        _cache[key] = (now + _CACHE_SECONDS, dict(result))
    return result


def _geocode(address: dict) -> tuple:
    """(resultado o None, proveedor usado, motivo de la falla de Google o '').

    Si Google falla (clave rechazada, cuota, facturación, caída) se usa Nominatim. Si Google
    responde que la dirección no existe, no se reintenta: es un resultado, no una falla.
    """
    name = provider()
    if name != 'google':
        return _geocode_with('nominatim', address), 'nominatim', ''
    try:
        return _geocode_with('google', address), 'google', ''
    except GeocoderError as exc:
        reason = str(exc)
    try:
        return _geocode_with('nominatim', address), 'nominatim', reason
    except GeocoderError as exc:
        raise GeocoderError(f'google {reason}; nominatim {exc}') from None


def _in_argentina(lat: float, lon: float) -> bool:
    south, north, west, east = _ARGENTINA
    return south <= lat <= north and west <= lon <= east


def geocode_customer(body, authorization: str) -> dict:
    session = _authenticate(authorization)
    code = str(body.get('codigo') or '').strip()[:20] if isinstance(body, dict) else ''
    action = f'geocode codigo={code or "-"}'
    try:
        address, current, zero = _read(body)
    except Exception:
        _log(session, f'{action} DIRECCION_INVALIDA')
        raise

    name = provider()
    try:
        result, name, google_error = _geocode(address)
    except GeocoderError as exc:
        _log(session, f'{action} GEOCODIFICADOR_NO_DISPONIBLE ({name}: {exc})', 'ERROR')
        raise _unavailable() from None
    except Exception as exc:
        _log(session, f'{action} GEOCODIFICADOR_NO_DISPONIBLE ({name}, {type(exc).__name__})', 'ERROR')
        raise _unavailable() from None
    if google_error:
        _log(session, f'{action} Google fallo ({google_error}), se uso Nominatim', 'WARNING')

    # Nunca 0,0, nada fuera de Argentina y, con calle informada, no alcanza con la localidad.
    if (result is None or _is_zero(result['lat'], result['lon'])
            or not _in_argentina(result['lat'], result['lon'])
            or result['precision'] not in STREET_PRECISIONS
            or not _same_place(address, result)):
        _log(session, f'{action} DIRECCION_NO_ENCONTRADA ({name})')
        raise _not_found()

    point = (result['lat'], result['lon'])
    distance = None
    if current is not None:
        distance = round(distance_meters(current, point))
        reliable = distance <= MAX_DISTANCE_METERS
    else:
        # Sin coordenadas guardadas son confiables las geocodificadas; si eran 0,0, no.
        reliable = not zero

    _log(session, f"{action} OK ({name}, {result['precision']}) confiables={reliable} "
                  f"distancia={'-' if distance is None else distance}{' coordenadas 0,0' if zero else ''}")
    return {
        'valido': True,
        'coordenadasConfiables': reliable,
        'latitud': round(point[0], 7),
        'longitud': round(point[1], 7),
        'distanciaMetros': distance,
        'direccionNormalizada': result['direccion'],
        'localidad': result['localidad'] or address['localidad'],
        'provincia': result['provincia'] or address['provincia'],
        'codigoPostal': result['codigoPostal'] or address['codigoPostal'],
        'precision': result['precision'],
        'fuente': 'geocoder',
    }

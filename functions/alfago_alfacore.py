"""Consultas a AlfaCore para Alfa GO, hechas por wsAlfa con X-Api-Key.

    GET /api/alfago/v1/datos-cliente  ->  {url}/api/datos-cliente
    GET /api/alfago/v1/padron         ->  {url}/api/vb6/padron

La clave (ALFACORE_BACKUP_APIKEY, la misma que usan las otras llamadas protegidas a AlfaCore)
queda en el .env del servidor y nunca llega a los celulares. idCliente, licenciaPrincipal y
nombreBase salen de la sesión, nunca del pedido. No usa WS_PRODUCTINFO_API_KEY: esa clave es
sólo del servicio de productos e imágenes. Ni la clave, ni el token, ni la licencia se registran.
"""
import html
import os
import re

import requests

from functions.alfago_customer import _authenticate, _error, _log
from functions.alfago_login import _alfacore

TIMEOUT_SECONDS = 20

_CUIT = re.compile(r'^[0-9]{11}$', re.ASCII)
_DNI = re.compile(r'^[0-9]{6,8}$', re.ASCII)


def api_key() -> str:
    return (os.getenv('ALFACORE_BACKUP_APIKEY') or '').strip()


def _session_alfacore(authorization: str, action: str) -> tuple:
    session = _authenticate(authorization)
    data = _alfacore(session['idcliente'], session.get('licencia_principal'), session['dbname'])
    if not data['licenciaPrincipal'] or not data['nombreBase']:
        _log(session, f'{action} ALFACORE_SIN_CONFIGURAR', 'ERROR')
        raise _error(503, 'ALFACORE_SIN_CONFIGURAR', 'La base no tiene configurados los datos de AlfaCore.')
    return session, data


def _request(session: dict, url: str, path: str, params: dict, action: str):
    """GET a AlfaCore con X-Api-Key. Devuelve la respuesta o lanza AlfaGoError si no conecta
    o si AlfaCore rechaza la clave."""
    headers = {'Accept': 'application/json, text/plain'}
    key = api_key()
    if key:
        headers['X-Api-Key'] = key
    else:
        _log(session, f'{action} sin ALFACORE_BACKUP_APIKEY en el .env', 'WARNING')
    try:
        response = requests.get(f'{url}{path}', params=params, headers=headers, timeout=TIMEOUT_SECONDS)
    except requests.RequestException as exc:
        # Sin el mensaje: incluye la URL con la licencia.
        _log(session, f'{action} ERROR conexion {type(exc).__name__}', 'ERROR')
        raise _error(502, 'ERROR_ALFACORE', 'No se pudo consultar AlfaCore.') from None
    if response.status_code in (401, 403):
        _log(session, f'{action} AlfaCore rechazo la clave ({response.status_code})', 'ERROR')
        raise _error(502, 'ALFACORE_NO_AUTORIZADO', 'AlfaCore rechazó la consulta.')
    return response


def _get(session: dict, url: str, path: str, params: dict, action: str, not_found: tuple):
    """GET a AlfaCore con X-Api-Key. Devuelve el JSON o lanza AlfaGoError."""
    response = _request(session, url, path, params, action)
    status = response.status_code
    if status == 404:
        _log(session, f'{action} no encontrado')
        raise _error(404, *not_found)
    if status == 400:
        _log(session, f'{action} AlfaCore rechazo los datos (400)')
        raise _error(400, 'SOLICITUD_INVALIDA', 'AlfaCore rechazó los datos de la consulta.')
    if status != 200:
        _log(session, f'{action} AlfaCore respondio {status}', 'ERROR')
        raise _error(502, 'ERROR_ALFACORE', 'No se pudo consultar AlfaCore.', alfacoreStatus=status)
    try:
        body = response.json()
    except ValueError:
        _log(session, f'{action} AlfaCore no devolvio JSON', 'ERROR')
        raise _error(502, 'ERROR_ALFACORE', 'AlfaCore devolvió una respuesta inválida.') from None

    _log(session, f'{action} OK')
    return body


def customer_data(authorization: str):
    session, data = _session_alfacore(authorization, 'datos-cliente')
    params = {k: data[k] for k in ('idCliente', 'licenciaPrincipal', 'nombreBase')}
    return _get(session, data['url'], '/api/datos-cliente', params, 'datos-cliente',
                ('CLIENTE_ALFACORE_NO_ENCONTRADO', 'AlfaCore no encontró los datos de este cliente.'))


def _document(args) -> tuple:
    """('cuit' | 'dni', numero) del pedido. Acepta guiones, puntos y espacios."""
    values = {}
    for key in ('cuit', 'dni'):
        raw = args.get(key)
        if raw is not None and str(raw).strip():
            values[key] = re.sub(r'[-. ]', '', str(raw).strip())
    if len(values) != 1:
        raise _error(400, 'SOLICITUD_INVALIDA', 'Informá un CUIT o un DNI.')
    key, number = next(iter(values.items()))
    if key == 'cuit' and not _CUIT.match(number):
        raise _error(400, 'SOLICITUD_INVALIDA', 'El CUIT debe tener 11 dígitos.')
    if key == 'dni' and not _DNI.match(number):
        raise _error(400, 'SOLICITUD_INVALIDA', 'El DNI debe tener entre 6 y 8 dígitos.')
    return key, number


def padron(authorization: str, args) -> tuple:
    """(texto, status) tal cual los devuelve AlfaCore.

    /api/vb6/padron responde texto plano, no JSON: en 200 una línea separada por "|"
    (cuit|razón social|domicilio|...), y en los errores de ARCA (422, 404) el mensaje.
    Se devuelve sin cambios para que la app lo interprete como hasta ahora.
    """
    session, data = _session_alfacore(authorization, 'padron')
    key, number = _document(args)
    params = {key: number, 'licenciaPrincipal': data['licenciaPrincipal']}
    action = f'padron por {key}'
    response = _request(session, data['url'], '/api/vb6/padron', params, action)
    status = response.status_code
    # El numero buscado y el resultado no se registran: son datos personales.
    if status in (200, 404, 422):
        _log(session, f'{action} AlfaCore {status}')
        # AlfaCore manda entidades HTML (C&#211;RDOBA): se decodifican para el celular.
        return html.unescape(response.text), status
    _log(session, f'{action} AlfaCore respondio {status}', 'ERROR')
    raise _error(502, 'ERROR_ALFACORE', 'No se pudo consultar AlfaCore.', alfacoreStatus=status)

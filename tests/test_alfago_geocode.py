"""Pruebas de POST /api/alfago/v1/geocode-cliente. No llama a ningún geocodificador.

    python -m unittest tests.test_alfago_geocode -v
"""
import unittest
from unittest import mock

import requests

from tests import test_alfago_auth as base  # instala los stubs de conexion
from functions import alfago_customer, alfago_geocode
from functions.alfago_session import AlfaGoError

api = base.api
TOKEN = base.TOKEN
GOOGLE_KEY = 'clave-google-de-prueba'
POINT = (-34.6037, -58.4115)
BODY = {'codigo': '112010838', 'calle': 'Av. Corrientes', 'numero': '3360', 'localidad': 'Buenos Aires',
        'provincia': 'Buenos Aires', 'codigoPostal': '1193'}


class Response:
    def __init__(self, body, status=200):
        self.status_code = status
        self.body = body

    def json(self):
        if isinstance(self.body, Exception):
            raise self.body
        return self.body


def google_result(lat=POINT[0], lon=POINT[1], location_type='ROOFTOP', types=('street_address',)):
    return {'status': 'OK', 'results': [{
        'formatted_address': 'Av. Corrientes 3360, C1193 CABA, Argentina',
        'types': list(types),
        'geometry': {'location': {'lat': lat, 'lng': lon}, 'location_type': location_type},
        'address_components': [
            {'long_name': '3360', 'types': ['street_number']},
            {'long_name': 'Buenos Aires', 'types': ['locality', 'political']},
            {'long_name': 'Ciudad Autónoma de Buenos Aires', 'types': ['administrative_area_level_1']},
            {'long_name': 'C1193', 'types': ['postal_code']}]}]}


def nominatim_result(lat=POINT[0], lon=POINT[1], **address):
    address = address or {'house_number': '3360', 'road': 'Avenida Corrientes', 'city': 'Buenos Aires',
                          'state': 'Ciudad Autónoma de Buenos Aires', 'postcode': 'C1193AAP'}
    return [{'lat': str(lat), 'lon': str(lon), 'display_name': 'x', 'address': address}]


class GeocodeTests(unittest.TestCase):
    def setUp(self):
        base.reset()
        alfago_customer._register_failure.__globals__['_failures'].clear()
        alfago_geocode._cache.clear()
        self.session = {'id': 9, 'idcliente': '112010838', 'id_base': 97, 'username': 'GENESIS',
                        'seller_id': '7', 'dbname': 'GENESIS'}

        def authenticate(token):
            if token != TOKEN:
                raise AlfaGoError(401, 'SESION_INVALIDA', 'x')
            return dict(self.session)

        self.get = mock.MagicMock(return_value=Response(google_result()))
        patchers = [mock.patch.object(alfago_customer, 'authenticate_token', authenticate),
                    mock.patch.object(alfago_geocode.requests, 'get', self.get),
                    mock.patch.object(alfago_geocode.time, 'sleep'),
                    mock.patch.dict('os.environ', {'ALFAGO_GEOCODER_API_KEY': GOOGLE_KEY,
                                                   'ALFAGO_GEOCODER': ''})]
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.client = api.app.test_client()

    def call(self, body=None, token=TOKEN, **changes):
        body = dict(BODY if body is None else body, **changes)
        headers = {'Authorization': f'Bearer {token}'} if token else {}
        return self.client.post('/api/alfago/v1/geocode-cliente', json=body, headers=headers)

    def ok(self, response):
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        self.assert_private(response)
        return response.get_json()

    def assert_error(self, response, status, code):
        self.assertEqual(response.status_code, status, response.get_data(as_text=True))
        self.assertEqual(response.get_json()['error'], code)
        self.assert_private(response)

    def assert_private(self, response):
        text = response.get_data(as_text=True) + ''.join(base.state.logs)
        self.assertNotIn(GOOGLE_KEY, text)
        self.assertNotIn(TOKEN, text)
        log = ''.join(base.state.logs)
        self.assertNotIn('Corrientes', log)
        self.assertNotIn('34.6', log)

    def test_direccion_valida_sin_coordenadas_previas(self):
        data = self.ok(self.call())
        self.assertEqual(data, {
            'valido': True, 'coordenadasConfiables': True, 'latitud': POINT[0], 'longitud': POINT[1],
            'distanciaMetros': None, 'direccionNormalizada': 'Av. Corrientes 3360, C1193 CABA, Argentina',
            'localidad': 'Buenos Aires', 'provincia': 'Ciudad Autónoma de Buenos Aires',
            'codigoPostal': 'C1193', 'precision': 'rooftop', 'fuente': 'geocoder'})
        args, kwargs = self.get.call_args
        self.assertEqual(args[0], alfago_geocode.GOOGLE_URL)
        self.assertEqual(kwargs['params']['components'], 'country:AR')
        self.assertIn('Av. Corrientes 3360', kwargs['params']['address'])
        self.assertIn('112010838', ''.join(base.state.logs))

    def test_coordenadas_guardadas_dentro_de_500_metros(self):
        data = self.ok(self.call(latitudActual=POINT[0] + 0.0027, longitudActual=POINT[1]))
        self.assertTrue(data['coordenadasConfiables'])
        self.assertTrue(250 < data['distanciaMetros'] <= 500, data['distanciaMetros'])

    def test_coordenadas_guardadas_a_mas_de_500_metros(self):
        data = self.ok(self.call(latitudActual=str(POINT[0] + 0.0112), longitudActual=str(POINT[1])))
        self.assertFalse(data['coordenadasConfiables'])
        self.assertTrue(1200 < data['distanciaMetros'] < 1300, data['distanciaMetros'])
        self.assertEqual((data['latitud'], data['longitud']), POINT)

    def test_coordenadas_actuales_0_0(self):
        data = self.ok(self.call(latitudActual=0, longitudActual=0))
        self.assertFalse(data['coordenadasConfiables'])
        self.assertIsNone(data['distanciaMetros'])
        self.assertEqual((data['latitud'], data['longitud']), POINT)

    def test_geocodificador_devuelve_0_0_o_fuera_de_argentina(self):
        for lat, lon in ((0, 0), (40.4168, -3.7038)):
            with self.subTest(lat=lat):
                alfago_geocode._cache.clear()
                self.get.return_value = Response(google_result(lat, lon))
                self.assert_error(self.call(), 404, 'DIRECCION_NO_ENCONTRADA')

    def test_direccion_inexistente(self):
        self.get.return_value = Response({'status': 'ZERO_RESULTS', 'results': []})
        self.assert_error(self.call(), 404, 'DIRECCION_NO_ENCONTRADA')
        # Con calle informada no alcanza con ubicar la localidad.
        self.get.return_value = Response(google_result(location_type='APPROXIMATE', types=('locality',)))
        self.assert_error(self.call(calle='Calle Que No Existe'), 404, 'DIRECCION_NO_ENCONTRADA')

    def test_direccion_invalida(self):
        for changes in ({'calle': ''}, {'localidad': '', 'provincia': ''}, {'calle': 'x' * 200},
                        {'calle': ['x']}):
            with self.subTest(changes=changes):
                self.assert_error(self.call(**changes), 400, 'DIRECCION_INVALIDA')
        for changes in ({'latitudActual': -34.6}, {'latitudActual': 'abc', 'longitudActual': 1},
                        {'latitudActual': 95, 'longitudActual': 1}):
            with self.subTest(changes=changes):
                self.assert_error(self.call(**changes), 400, 'COORDENADAS_INVALIDAS')
        response = self.client.post('/api/alfago/v1/geocode-cliente', data='x',
                                    headers={'Authorization': f'Bearer {TOKEN}'})
        self.assert_error(response, 400, 'DIRECCION_INVALIDA')
        self.get.assert_not_called()

    def test_token_invalido(self):
        for token in (None, 'x', 'B' * 64):
            self.assert_error(self.call(token=token), 401, 'NO_AUTORIZADO')
        self.get.assert_not_called()

    def test_error_del_proveedor(self):
        cases = [Response({}, 500), Response(ValueError('html')),
                 Response({'status': 'REQUEST_DENIED', 'error_message': GOOGLE_KEY, 'results': []}),
                 Response({'status': 'OVER_QUERY_LIMIT', 'results': []})]
        for result in cases:
            with self.subTest(result=result.body):
                self.get.return_value = result
                self.assert_error(self.call(), 502, 'GEOCODIFICADOR_NO_DISPONIBLE')
        self.get.side_effect = requests.ConnectionError(f'https://x/?key={GOOGLE_KEY}')
        self.assert_error(self.call(), 502, 'GEOCODIFICADOR_NO_DISPONIBLE')

    def test_si_google_falla_usa_nominatim(self):
        denied = Response({'status': 'REQUEST_DENIED', 'error_message': GOOGLE_KEY, 'results': []})
        for google in (denied, Response({}, 500), requests.ConnectionError(f'https://x/?key={GOOGLE_KEY}')):
            with self.subTest(google=google):
                alfago_geocode._cache.clear()
                self.get.reset_mock()
                self.get.side_effect = [google, Response(nominatim_result())]
                data = self.ok(self.call())
                self.assertEqual(data['direccionNormalizada'],
                                 'Avenida Corrientes 3360, Buenos Aires, Ciudad Autónoma de Buenos Aires, Argentina')
                self.assertEqual(self.get.call_args_list[0].args[0], alfago_geocode.GOOGLE_URL)
                self.assertEqual(self.get.call_args_list[1].args[0], alfago_geocode.NOMINATIM_URL)
        log = ''.join(base.state.logs)
        self.assertIn('Google fallo (REQUEST_DENIED), se uso Nominatim', log)
        self.assertIn('Google fallo (conexion)', log)
        # El resultado de Nominatim no tapa a Google en el caché: la próxima vuelve a probar Google.
        self.get.reset_mock()
        self.get.side_effect = None
        self.get.return_value = Response(google_result())
        self.assertEqual(self.ok(self.call())['direccionNormalizada'], 'Av. Corrientes 3360, C1193 CABA, Argentina')

    def test_si_google_no_encuentra_no_prueba_nominatim(self):
        self.get.return_value = Response({'status': 'ZERO_RESULTS', 'results': []})
        self.assert_error(self.call(), 404, 'DIRECCION_NO_ENCONTRADA')
        self.assertEqual(self.get.call_count, 1)

    def test_fallan_los_dos(self):
        self.get.side_effect = [Response({'status': 'OVER_QUERY_LIMIT', 'results': []}), Response({}, 503),
                                Response({}, 503), Response({}, 503)]
        self.assert_error(self.call(), 502, 'GEOCODIFICADOR_NO_DISPONIBLE')
        self.assertIn('google OVER_QUERY_LIMIT; nominatim http 503', ''.join(base.state.logs))

    def test_cachea_la_misma_direccion(self):
        self.ok(self.call())
        self.ok(self.call(latitudActual=POINT[0], longitudActual=POINT[1]))
        self.assertEqual(self.get.call_count, 1)

    def test_nominatim_sin_clave(self):
        self.get.return_value = Response(nominatim_result())
        with mock.patch.dict('os.environ', {'ALFAGO_GEOCODER_API_KEY': ''}):
            data = self.ok(self.call())
            self.assertEqual(data['precision'], 'rooftop')
            self.assertEqual(data['direccionNormalizada'],
                             'Avenida Corrientes 3360, Buenos Aires, Ciudad Autónoma de Buenos Aires, Argentina')
            args, kwargs = self.get.call_args
            self.assertEqual(args[0], alfago_geocode.NOMINATIM_URL)
            self.assertEqual(kwargs['params']['countrycodes'], 'ar')
            self.assertNotIn('key', kwargs['params'])
            self.assertIn('User-Agent', kwargs['headers'])
            # Sin resultado con el código postal, reintenta sin él.
            alfago_geocode._cache.clear()
            self.get.reset_mock()
            self.get.side_effect = [Response([]), Response(nominatim_result())]
            self.ok(self.call())
            self.assertIn('postalcode', self.get.call_args_list[0].kwargs['params'])
            self.assertNotIn('postalcode', self.get.call_args_list[1].kwargs['params'])
            # Sólo la localidad: no encontrada.
            alfago_geocode._cache.clear()
            self.get.side_effect = None
            self.get.return_value = Response(nominatim_result(city='Buenos Aires'))
            self.assert_error(self.call(), 404, 'DIRECCION_NO_ENCONTRADA')

    def test_no_guarda_en_la_base(self):
        self.ok(self.call(latitudActual=POINT[0] + 0.05, longitudActual=POINT[1]))
        # Ninguna consulta a la base del cliente.
        self.assertFalse(base.state.customer_sql)


if __name__ == '__main__':
    unittest.main()

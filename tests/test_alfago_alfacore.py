"""Pruebas de GET /api/alfago/v1/datos-cliente. No llama a AlfaCore.

    python -m unittest tests.test_alfago_alfacore -v
"""
import unittest
from unittest import mock

import requests

from tests import test_alfago_auth as base  # instala los stubs de conexion
from functions import alfago_alfacore, alfago_customer
from functions.alfago_session import AlfaGoError

api = base.api
TOKEN = base.TOKEN
KEY = 'clave-alfacore-de-prueba'
DATA = {'idCliente': '112010838', 'idWeb': '1', 'idBase': 97, 'nombreBase': 'GENESIS', 'bases': []}


PDF = b'%PDF-1.7\n1 0 obj\n<<>>\nendobj\n%%EOF'


class Response:
    def __init__(self, status=200, body=DATA, text='', content=b''):
        self.status_code = status
        self.body = body
        self.text = text
        self.content = content

    def json(self):
        if isinstance(self.body, Exception):
            raise self.body
        return self.body


class DatosClienteTests(unittest.TestCase):
    def setUp(self):
        base.reset()
        alfago_customer._register_failure.__globals__['_failures'].clear()
        self.session = {'id': 9, 'idcliente': '112010838', 'id_base': 97, 'username': 'GENESIS',
                        'seller_id': '7', 'licencia_principal': 'LIC-SECRETA', 'dbname': 'GENESIS'}

        def authenticate(token):
            if token != TOKEN:
                raise AlfaGoError(401, 'SESION_INVALIDA', 'x')
            return dict(self.session)

        self.get = mock.MagicMock(return_value=Response())
        patchers = [mock.patch.object(alfago_customer, 'authenticate_token', authenticate),
                    mock.patch.object(alfago_alfacore.requests, 'get', self.get),
                    mock.patch.dict('os.environ', {'ALFACORE_BACKUP_APIKEY': KEY,
                                                   'WS_PRODUCTINFO_API_KEY': 'otra-clave'})]
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.client = api.app.test_client()

    def call(self, path='/api/alfago/v1/datos-cliente', token=TOKEN, **kwargs):
        headers = {'Authorization': f'Bearer {token}'} if token else {}
        return self.client.get(path, headers=headers, **kwargs)

    def assert_error(self, response, status, code):
        self.assertEqual(response.status_code, status, response.get_data(as_text=True))
        self.assertEqual(response.get_json()['error'], code)
        text = response.get_data(as_text=True) + ''.join(base.state.logs)
        for secret in (KEY, TOKEN, 'LIC-SECRETA'):
            self.assertNotIn(secret, text)

    def test_consulta_con_la_clave_y_los_datos_de_la_sesion(self):
        response = self.call('/api/alfago/v1/datos-cliente?idCliente=OTRO&nombreBase=X&licenciaPrincipal=Y')
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        self.assertEqual(response.get_json(), DATA)
        args, kwargs = self.get.call_args
        self.assertEqual(args[0], 'https://alfacentral.ddns.net/api/datos-cliente')
        self.assertEqual(kwargs['params'], {'idCliente': '112010838', 'licenciaPrincipal': 'LIC-SECRETA',
                                            'nombreBase': 'GENESIS'})
        self.assertEqual(kwargs['headers']['X-Api-Key'], KEY)
        self.assertNotIn('Authorization', kwargs['headers'])
        self.assertNotIn('otra-clave', str(kwargs))
        # La clave y la licencia no van en la respuesta ni en el log.
        text = response.get_data(as_text=True) + ''.join(base.state.logs)
        self.assertNotIn(KEY, text)
        self.assertNotIn('LIC-SECRETA', text)

    def test_sin_clave_configurada_consulta_igual_y_avisa(self):
        with mock.patch.dict('os.environ', {'ALFACORE_BACKUP_APIKEY': ''}):
            self.assertEqual(self.call().status_code, 200)
        self.assertNotIn('X-Api-Key', self.get.call_args.kwargs['headers'])
        self.assertIn('sin ALFACORE_BACKUP_APIKEY', ''.join(base.state.logs))

    def test_token_invalido(self):
        for token in (None, 'x', 'B' * 64):
            self.assert_error(self.call(token=token), 401, 'NO_AUTORIZADO')
        self.get.assert_not_called()

    def test_base_sin_licencia(self):
        self.session['licencia_principal'] = ''
        self.assert_error(self.call(), 503, 'ALFACORE_SIN_CONFIGURAR')
        self.get.assert_not_called()

    def test_errores_de_alfacore(self):
        cases = [(Response(401), 502, 'ALFACORE_NO_AUTORIZADO'),
                 (Response(403), 502, 'ALFACORE_NO_AUTORIZADO'),
                 (Response(404), 404, 'CLIENTE_ALFACORE_NO_ENCONTRADO'),
                 (Response(500), 502, 'ERROR_ALFACORE'),
                 (Response(200, ValueError('html')), 502, 'ERROR_ALFACORE')]
        for result, status, code in cases:
            with self.subTest(status=result.status_code):
                self.get.return_value = result
                self.assert_error(self.call(), status, code)
        self.get.side_effect = requests.ConnectionError(f'https://x/?licenciaPrincipal=LIC-SECRETA')
        self.assert_error(self.call(), 502, 'ERROR_ALFACORE')

    # padron

    def padron(self, query, token=TOKEN):
        return self.call(f'/api/alfago/v1/padron?{query}', token=token)

    def test_padron_por_cuit_y_por_dni(self):
        line = '20123456789|PÉREZ JUAN|CALLE 1||CIUDAD AUTONOMA BUENOS AIRES|1193|1'
        self.get.return_value = Response(200, text=line)
        for query, params in (('cuit=20-12345678-9', {'cuit': '20123456789'}),
                              ('dni=12.345.678', {'dni': '12345678'})):
            with self.subTest(query=query):
                response = self.padron(query + '&licenciaPrincipal=OTRA&idCliente=OTRO')
                self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
                # Mismo texto que /api/vb6/padron.
                self.assertEqual(response.get_data(as_text=True), line)
                self.assertTrue(response.content_type.startswith('text/plain'))
                args, kwargs = self.get.call_args
                self.assertEqual(args[0], 'https://alfacentral.ddns.net/api/vb6/padron')
                self.assertEqual(kwargs['params'], {**params, 'licenciaPrincipal': 'LIC-SECRETA'})
                self.assertEqual(kwargs['headers']['X-Api-Key'], KEY)
        log = ''.join(base.state.logs)
        self.assertNotIn('12345678', log)
        self.assertNotIn('LIC-SECRETA', log)

    def test_padron_decodifica_entidades_html(self):
        self.get.return_value = Response(200, text='20454610661|ROMERO|C&#211;RDOBA 451|MAR&amp;CO|X&eacute;|1727|3')
        response = self.padron('cuit=20454610661')
        self.assertEqual(response.get_data(as_text=True), '20454610661|ROMERO|CÓRDOBA 451|MAR&CO|Xé|1727|3')

    def test_padron_datos_invalidos(self):
        for query in ('', 'cuit=', 'cuit=123', 'dni=12', 'dni=abc', 'cuit=20123456789&dni=12345678'):
            with self.subTest(query=query):
                self.assert_error(self.padron(query), 400, 'SOLICITUD_INVALIDA')
        self.get.assert_not_called()

    def test_padron_sin_token_o_no_encontrado(self):
        self.assert_error(self.padron('dni=12345678', token=None), 401, 'NO_AUTORIZADO')
        self.get.assert_not_called()
        # Los errores de ARCA llegan como texto, con el código de AlfaCore.
        message = 'ARCA no pudo informar el CUIT: El domicilio fiscal declarado registra estado erróneo'
        for status in (422, 404):
            self.get.return_value = Response(status, text=message)
            response = self.padron('dni=12345678')
            self.assertEqual((response.status_code, response.get_data(as_text=True)), (status, message))
        self.get.return_value = Response(401)
        self.assert_error(self.padron('dni=12345678'), 502, 'ALFACORE_NO_AUTORIZADO')
        self.get.return_value = Response(500)
        self.assert_error(self.padron('dni=12345678'), 502, 'ERROR_ALFACORE')

    # comprobante-pdf

    def pdf(self, query, token=TOKEN):
        return self.call(f'/api/alfago/v1/comprobante-pdf?{query}', token=token)

    def test_pdf_lo_pide_a_alfacore_con_los_datos_de_la_sesion(self):
        self.get.return_value = Response(200, content=PDF)
        for query in ('tc=FC&idComprobante=000800030937A', 'tc=fc&idComprobante=%20000800030937a%20',
                      'comprobante=FC/000800030937A'):
            with self.subTest(query=query):
                response = self.pdf(query + '&licenciaPrincipal=OTRA&nombreBase=OTRA')
                self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
                self.assertEqual(response.data, PDF)
                self.assertEqual(response.content_type, 'application/pdf')
                self.assertEqual(response.headers['Content-Disposition'], 'inline; filename="FC-000800030937A.pdf"')
                self.assertEqual(response.headers['Cache-Control'], 'no-store')
                args, kwargs = self.get.call_args
                self.assertEqual(args[0], 'https://alfacentral.ddns.net/api/comprobantes/pdf')
                self.assertEqual(kwargs['params'], {'tc': 'FC', 'idComprobante': '000800030937A',
                                                    'licenciaPrincipal': 'LIC-SECRETA', 'nombreBase': 'GENESIS'})
                self.assertEqual(kwargs['headers'], {'Accept': 'application/pdf', 'X-Api-Key': KEY})
                self.assertEqual(kwargs['timeout'], alfago_alfacore.PDF_TIMEOUT_SECONDS)
        log = ''.join(base.state.logs)
        self.assertNotIn('LIC-SECRETA', log)
        self.assertNotIn(KEY, log)

    def test_pdf_datos_invalidos(self):
        for query in ('', 'tc=FC', 'idComprobante=0008', 'tc=FC&idComprobante=0008%27--',
                      'tc=FACTURA&idComprobante=0008', 'comprobante=FC', 'comprobante=FC/00/01',
                      'tc=FC&idComprobante=' + '1' * 21):
            with self.subTest(query=query):
                self.assert_error(self.pdf(query), 400, 'SOLICITUD_INVALIDA')
        self.get.assert_not_called()

    def test_pdf_errores(self):
        self.assert_error(self.pdf('tc=FC&idComprobante=1', token=None), 401, 'NO_AUTORIZADO')
        self.get.assert_not_called()
        cases = [(Response(404), 404, 'COMPROBANTE_NO_ENCONTRADO'),
                 (Response(400), 400, 'SOLICITUD_INVALIDA'),
                 (Response(401), 502, 'ALFACORE_NO_AUTORIZADO'),
                 (Response(500), 502, 'ERROR_ALFACORE'),
                 (Response(200, content=b'<html>error</html>'), 502, 'ERROR_ALFACORE'),
                 (Response(200, content=b''), 502, 'ERROR_ALFACORE')]
        for result, status, code in cases:
            with self.subTest(status=result.status_code, content=result.content[:10]):
                self.get.return_value = result
                self.assert_error(self.pdf('tc=FC&idComprobante=1'), status, code)
        self.get.side_effect = requests.Timeout('https://x/?licenciaPrincipal=LIC-SECRETA')
        self.assert_error(self.pdf('tc=FC&idComprobante=1'), 502, 'ERROR_ALFACORE')


if __name__ == '__main__':
    unittest.main()

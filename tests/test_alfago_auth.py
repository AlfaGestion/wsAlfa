"""Pruebas de autenticacion Alfa GO. SQL simulado: no abre conexiones reales.

Ejecutar desde la raiz del proyecto:
    python -m unittest tests.test_alfago_auth -v
"""
import hashlib
import os
import sys
import types
import unittest
from datetime import datetime  # noqa: F401
from types import SimpleNamespace as Row
from unittest import mock

os.environ.setdefault('JWT_SECRET_KEY', 'clave-solo-para-pruebas-' * 2)

TOKEN = 'A1' * 32
# Calculado aparte del codigo probado, igual que CreateSessionAsync.
TOKEN_HASH = hashlib.sha256(TOKEN.encode('utf-8')).hexdigest().upper()

state = Row()


def reset():
    state.central_down = False
    state.base_owner = ('LEG',)
    state.central_error = False
    state.customer_error = False
    state.connections = []
    state.central_queries = 0
    state.customer_sql = []
    state.logs = []
    state.session = Row(
        Id=9, Revocada=False, Vigente=1, Email='ana@test.com', IdCliente='CLI1', IdBase=42,
        UsuarioLocal='ANA', BaseIdCliente='CLI1', dbname='alfagodb', dbuser='u',
        dbpassword='clave-secreta', dbserver='srv', NombreBase='Base', Path='',
        NombreCliente='Cliente', BaseHabilitada=True, UsuarioIdCliente='CLI1')
    state.user = Row(Usuario='ANA', IdVendedor='7', Activo=1, EsGrupo=0)
    state.seller = Row(Id='7', Nombre='Ana Vendedora')


class Cursor:
    def __init__(self, central):
        self.central = central
        self.description = []
        self.row = None
        self.rows = []

    def execute(self, sql, *params):
        assert TOKEN not in sql and TOKEN not in params
        assert sql.count('?') == len(params)
        if self.central:
            if 'ALFAGO_SESIONES' in sql:
                state.central_queries += 1
                if state.central_error:
                    raise RuntimeError('clave-secreta')
                self.row = state.session if params == (TOKEN_HASH,) else None
            elif 'SELECT idcliente FROM bases' in sql:
                self.row = state.base_owner
            else:
                columns = ['id', 'idcliente', 'dbname', 'dbuser', 'dbpassword', 'dbserver',
                           'nombre', 'company_name', 'path']
                self.description = [(c,) for c in columns]
                self.rows = [(1, 'LEG', 'legacydb', 'u', 'p', 'srv', 'n', 'c', '')]
        elif 'dbo.TA_USUARIOS' in sql:
            assert params == ('CN000PR', 'ANA')
            self.row = state.user
        elif 'ALFACORE_PERMISOS_WEB_EXPLICITOS' in sql or 'OBJECT_ID' in sql:
            raise AssertionError('Alfa GO ya no exige el permiso D015-WEB-ALFAGO')
        elif 'dbo.V_TA_VENDEDORES' in sql:
            assert params == ('7',)
            self.row = state.seller
        else:
            state.customer_sql.append(sql)
            # El SQL de pedidos tambien menciona V_TA_VENDEDORES: va primero.
            if 'pIdCpte' in sql:
                self.rows = [(11, '', 5, 0)]
            elif 'V_TA_VENDEDORES' in sql:
                self.description = [('idvendedor',), ('nombre',), ('clave',)]
                self.rows = [('7', 'Ana', 'x1'), ('8', 'Otro', 'x2')]
            else:
                self.description = [('codigo',), ('descripcion',)]
                self.rows = [('1', 'Dato')]
        return self

    def fetchone(self):
        return self.row

    def fetchall(self):
        return self.rows


class Connection:
    def __init__(self, central):
        self.central = central

    def cursor(self):
        return Cursor(self.central)

    def commit(self):
        pass

    def close(self):
        pass


def connect(connection_string, *args, **kwargs):
    state.connections.append(connection_string)
    if state.customer_error:
        raise RuntimeError('clave-secreta')
    return Connection(False)


reset()
stub = types.ModuleType('configs.connection')
stub.conn = Connection(True)
stub.get_connection = lambda force_new=False: '' if state.central_down else Connection(True)
stub.get_master_connection = lambda: None
sys.modules['configs.connection'] = stub
mock.patch('pyodbc.connect', connect).start()

from functions.Log import Log  # noqa: E402

mock.patch.object(Log, '_write', staticmethod(
    lambda prefix, data, *a, **k: state.logs.append(str(data)))).start()
mock.patch.object(Log, 'create_v3_order', staticmethod(
    lambda data, *a, **k: state.logs.append(str(data)))).start()

import app as api  # noqa: E402
from functions import alfago_session  # noqa: E402
from functions.jwt import write_token  # noqa: E402

GROUPS = {
    'seller': '', 'category': '', 'family': '', 'customer': '', 'product': '',
    'service': '', 'cashbox': 'banks', 'order': 'detail/NP/1', 'payment': None,
}


class AlfaGoTests(unittest.TestCase):
    def setUp(self):
        reset()
        alfago_session._failures.clear()
        self.client = api.app.test_client()

    def call(self, path='/api/v2/category/', method='GET', token=TOKEN, headers=None, **kwargs):
        all_headers = {'Authorization': f'Bearer {token}'} if token else {}
        all_headers.update(headers or {})
        return self.client.open(path, method=method, headers=all_headers, **kwargs)

    def post(self, path, body, **kwargs):
        return self.call(path, 'POST', json=body, **kwargs)

    def assert_error(self, response, status, code):
        self.assertEqual(response.status_code, status, response.get_data(as_text=True))
        body = response.get_json()
        self.assertIs(body['error'], True)
        self.assertEqual(body['code'], code)
        self.assertTrue(body['message'])
        text = response.get_data(as_text=True) + ''.join(state.logs)
        self.assertNotIn('clave-secreta', text)
        self.assertNotIn(TOKEN, text)

    # Sesion

    def test_token_valido_en_todos_los_grupos_v2_y_v3(self):
        for version in ('v2', 'v3'):
            for group, path in GROUPS.items():
                with self.subTest(version=version, group=group):
                    reset()
                    if path is None:
                        response = self.post(f'/api/{version}/{group}/search', {})
                    else:
                        response = self.call(f'/api/{version}/{group}/{path}')
                    self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
                    self.assertFalse(response.get_json()['error'])
                    self.assertTrue(state.connections)
                    self.assertTrue(all('Database=alfagodb;' in c for c in state.connections))

    def test_token_invalido_en_todos_los_grupos_v2_y_v3(self):
        for version in ('v2', 'v3'):
            for group, path in GROUPS.items():
                with self.subTest(version=version, group=group):
                    if path is None:
                        response = self.post(f'/api/{version}/{group}/search', {}, token='B' * 64)
                    else:
                        response = self.call(f'/api/{version}/{group}/{path}', token='B' * 64)
                    self.assert_error(response, 401, 'SESION_INVALIDA')
        self.assertEqual(state.connections, [])

    def test_token_vencido(self):
        state.session.Vigente = 0
        self.assert_error(self.call(), 401, 'SESION_INVALIDA')
        self.assertEqual(state.connections, [])

    def test_token_revocado(self):
        state.session.Revocada = True
        self.assert_error(self.call(), 401, 'SESION_INVALIDA')
        self.assertEqual(state.connections, [])

    def test_formato_que_no_es_alfago_no_consulta_sesiones(self):
        for token in (None, 'cualquiera', TOKEN.lower()):
            with self.subTest(token=token):
                self.assert_error(self.call(token=token), 401, 'TOKEN_INVALIDO')
        self.assertEqual(state.central_queries, 0)

    def test_token_por_query_string_no_se_acepta(self):
        response = self.call(f'/api/v2/category/?token={TOKEN}&access_token={TOKEN}', token=None)
        self.assertEqual(response.status_code, 401)

    def test_ruta_fuera_de_la_lista(self):
        for path in ('/api/v2/brand/', '/api/v2/session/getdbases'):
            self.assertEqual(self.call(path).status_code, 401)
        self.assertEqual(state.central_queries, 0)

    def test_limite_de_intentos(self):
        with mock.patch.object(alfago_session, 'MAX_FAILURES', 3):
            remote = {'REMOTE_ADDR': '10.1.1.1'}
            for _ in range(3):
                self.assertEqual(self.call(token='B' * 64, environ_base=remote).status_code, 401)
            self.assert_error(self.call(environ_base=remote), 429, 'DEMASIADOS_INTENTOS')
            # Otra IP no se ve afectada.
            self.assertEqual(self.call(environ_base={'REMOTE_ADDR': '10.1.1.2'}).status_code, 200)

    # Caidas

    def test_caida_de_alfa_central(self):
        state.central_down = True
        self.assert_error(self.call(), 503, 'SERVICIO_NO_DISPONIBLE')

    def test_error_sql_en_alfa_central(self):
        state.central_error = True
        self.assert_error(self.call(), 503, 'SERVICIO_NO_DISPONIBLE')

    def test_caida_de_la_base_del_cliente(self):
        state.customer_error = True
        self.assert_error(self.call(), 503, 'BASE_NO_DISPONIBLE')
        log = ''.join(state.logs)
        # Se registra qué base y servidor fallaron, sin la contraseña ni el mensaje del driver.
        self.assertIn('idBase=42 servidor=srv db=alfagodb', log)
        self.assertNotIn('clave-secreta', log)

    def test_conecta_a_la_base_del_cliente_con_timeout(self):
        with mock.patch('pyodbc.connect', wraps=connect) as spy:
            self.assertEqual(self.call().status_code, 200)
        # La primera es la de la validación de Alfa GO; después el endpoint abre la suya (get_conn).
        self.assertEqual(spy.call_args_list[0].kwargs, {'timeout': alfago_session.CUSTOMER_CONNECT_TIMEOUT})

    # Cliente, base y usuario

    def test_rechazos_de_la_base_central(self):
        cases = [
            ('BaseIdCliente', 'OTRO', 'CLIENTE_NO_AUTORIZADO'),
            ('BaseIdCliente', None, 'CLIENTE_NO_AUTORIZADO'),
            ('UsuarioIdCliente', 'OTRO', 'CLIENTE_NO_AUTORIZADO'),
            ('BaseHabilitada', False, 'BASE_NO_HABILITADA'),
            ('BaseHabilitada', None, 'BASE_NO_HABILITADA'),
        ]
        for field, value, code in cases:
            with self.subTest(field=field, value=value):
                reset()
                setattr(state.session, field, value)
                self.assert_error(self.call(), 403, code)
                self.assertEqual(state.connections, [])

    def test_superadmin_en_base_de_otro_cliente(self):
        state.session.UsuarioIdCliente = 'OTRO'
        state.session.UsuarioSuperAdmin = False
        self.assert_error(self.call(), 403, 'CLIENTE_NO_AUTORIZADO')
        state.session.UsuarioSuperAdmin = True
        self.assertEqual(self.call().status_code, 200)
        # Sigue exigiendo que la base sea del cliente de la sesion.
        state.session.BaseIdCliente = 'TERCERO'
        self.assert_error(self.call(), 403, 'CLIENTE_NO_AUTORIZADO')

    def test_vendedor_de_la_sesion_reemplaza_al_de_ta_usuarios(self):
        state.user.IdVendedor = ''
        state.session.IdVendedorSesion = '7'
        response = self.post('/api/v2/order/search', {})
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        self.assertIn("'NP','7'", state.customer_sql[-1])

    def test_headers_que_contradicen_la_sesion(self):
        cases = [('X-Alfa-IdCliente', 'OTRO', 'CLIENTE_NO_AUTORIZADO'),
                 ('X-Alfa-IdBase', '43', 'BASE_NO_AUTORIZADA'),
                 ('X-Alfa-Usuario', 'OTRO', 'USUARIO_NO_AUTORIZADO')]
        for header, value, code in cases:
            with self.subTest(header=header):
                self.assert_error(self.call(headers={header: value}), 403, code)
                self.assertEqual(state.connections, [])

    def test_headers_que_coinciden(self):
        for user in ('ana', 'ANA@test.com'):
            response = self.call(headers={
                'X-Alfa-IdCliente': 'cli1', 'X-Alfa-IdBase': '42', 'X-Alfa-Usuario': user})
            self.assertEqual(response.status_code, 200)

    def test_base_incorrecta_en_url_y_json(self):
        self.assert_error(self.call('/api/v2/category/?idBase=43'), 403, 'BASE_NO_AUTORIZADA')
        for version in ('v2', 'v3'):
            response = self.post(f'/api/{version}/order/', [{'account': '1'}, {'databaseId': 43}])
            self.assert_error(response, 403, 'BASE_NO_AUTORIZADA')
        self.assertEqual(state.connections, [])
        self.assertEqual(self.call('/api/v2/category/?idBase=42').status_code, 200)

    def test_usuario_inexistente_inactivo_o_grupo(self):
        for user in (None, Row(Usuario='ANA', IdVendedor='7', Activo=0, EsGrupo=0),
                     Row(Usuario='ANA', IdVendedor='7', Activo=1, EsGrupo=1)):
            with self.subTest(user=user):
                state.user = user
                self.assert_error(self.call(), 403, 'USUARIO_NO_AUTORIZADO')
                self.assertEqual(state.customer_sql, [])

    def test_no_exige_habilitacion_por_usuario_ni_por_cliente(self):
        # Solo cuenta ALFAGO_BASE_CONFIG: ni ALFAGO_ACCESO, ni ALFAGO_CLIENTE_CONFIG, ni el permiso.
        self.assertEqual(self.call().status_code, 200)
        sql = alfago_session._SESSION_SQL
        for table in ('ALFAGO_ACCESO', 'ALFAGO_CLIENTE_CONFIG', 'ALFACORE_PERMISOS_WEB_EXPLICITOS'):
            self.assertNotIn(table, sql)
        self.assertIn('ALFAGO_BASE_CONFIG', sql)

    # Vendedor

    def test_vendedor_distinto(self):
        for version in ('v2', 'v3'):
            responses = [
                self.post(f'/api/{version}/order/', [{'account': '1', 'seller': '8'}]),
                self.post(f'/api/{version}/order/search', {'seller': '8'}),
                self.post(f'/api/{version}/payment/', [{'seller': '8'}]),
                self.post(f'/api/{version}/payment/save', [{'seller': '7'}, {'seller': '8'}]),
                self.post(f'/api/{version}/payment/search', {'seller': '8'}),
                self.post(f'/api/{version}/customer/', {'seller': '8'}),
                self.post(f'/api/{version}/seller/visits', [{'seller': '8'}]),
                self.call(f'/api/{version}/seller/config/8'),
                self.call(f'/api/{version}/seller/visitas/8/1'),
                self.call(f'/api/{version}/seller/location/8'),
            ]
            for response in responses:
                self.assert_error(response, 403, 'VENDEDOR_NO_AUTORIZADO')
        self.assertEqual(state.customer_sql, [])

    def test_vendedor_vacio_se_completa_desde_la_sesion(self):
        for version in ('v2', 'v3'):
            for body in ({}, {'seller': ''}, {'seller': ' 7 '}):
                with self.subTest(version=version, body=body):
                    state.customer_sql.clear()
                    response = self.post(f'/api/{version}/order/search', body)
                    self.assertEqual(response.status_code, 200)
                    self.assertIn("'NP','7'", state.customer_sql[-1])

    def test_pedido_v3_usa_vendedor_y_nombre_de_la_base(self):
        response = self.post('/api/v3/order/', [{
            'account': '1', 'externalId': 'x1', 'sellerName': 'FALSO', 'obs': "O'Brien", 'items': [],
            'createdAtLocal': '03/12/2026 10:42'}])
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        sql = '\n'.join(state.customer_sql)
        self.assertIn('Ana Vendedora', sql)
        self.assertNotIn('FALSO', sql)
        self.assertIn("O''Brien", sql)

    def test_usuario_sin_vendedor(self):
        state.user.IdVendedor = ''
        self.assertEqual(self.call().status_code, 200)
        self.assertEqual(self.call('/api/v3/seller/').get_json()['data'], [])
        self.assert_error(self.post('/api/v2/order/search', {}), 403, 'VENDEDOR_NO_ASIGNADO')
        self.assert_error(self.call('/api/v2/seller/location/7'), 403, 'VENDEDOR_NO_AUTORIZADO')

    def test_listado_de_vendedores_solo_propio_y_sin_clave(self):
        for version in ('v2', 'v3'):
            self.assertEqual(self.call(f'/api/{version}/seller/').get_json()['data'],
                             [{'idvendedor': '7', 'nombre': 'Ana Vendedora', 'clave': ''}])

    # Entradas

    def test_entradas_peligrosas(self):
        responses = [
            self.call("/api/v2/order/detail/NP/1'--"),
            self.call('/api/v2/customer/file/1 OR 1=1/delete', 'DELETE'),
            self.post('/api/v2/customer/', {'name': "x'; DROP TABLE t--"}),
            self.post('/api/v2/cashbox/movement', {'amount': '1;DROP TABLE t'}),
            self.post('/api/v2/order/', [{'items': [{'quantity': '1,2'}]}]),
            self.post('/api/v3/payment/save', [{'methods': [{'account': "1'"}]}]),
            self.post('/api/v3/payment/save', [{'methods': ['x']}]),
        ]
        for response in responses:
            self.assert_error(response, 400, 'SOLICITUD_INVALIDA')
        self.assertEqual(state.connections, [])

    def test_estructuras_inesperadas_no_llegan_al_sql(self):
        self.post('/api/v3/product/product', {'code': ['; DROP TABLE t--']})
        self.assertNotIn('DROP TABLE', '\n'.join(state.customer_sql))

    # Respuestas

    def normalize(self, path, body, status=200):
        with api.app.test_request_context(path, headers={'Authorization': f'Bearer {TOKEN}'}):
            response = api.app.make_response((body, status))
            return alfago_session.normalize_response(response)

    def test_errores_legacy_con_codigo_http_real(self):
        for legacy, expected in ((404, 500), (500, 500), (400, 400), (None, 500)):
            response = self.normalize('/api/v2/order/', {
                'error': True, 'status_code': legacy, 'message': 'x', 'data': 'interno', 'detail': 'SQL'})
            self.assertEqual(response.status_code, expected)
            body = response.get_json()
            self.assertIsNone(body['data'])
            self.assertNotIn('detail', body)
            self.assertIn('code', body)

    def test_cobranza_parcial_conserva_los_fallidos(self):
        response = self.normalize('/api/v3/payment/save', {
            'error': True, 'status_code': 404, 'message': 'x', 'data': ['P1']})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()['code'], 'OPERACION_PARCIAL')
        self.assertEqual(response.get_json()['data'], ['P1'])

    def test_recurso_inexistente(self):
        self.assert_error(self.call('/api/v3/category/no/existe'), 404, 'NO_ENCONTRADO')

    # Compatibilidad

    def legacy_token(self):
        return write_token({'account': 'LEG', 'username': 'x'}).decode()

    def test_jwt_legacy_valido(self):
        token = self.legacy_token()
        for path in ('/api/v2/category/', '/api/v3/category/', '/api/v2/brand/'):
            self.assertEqual(self.call(path, token=token).status_code, 200)
        self.assertTrue(all('Database=legacydb;' in c for c in state.connections))
        self.assertEqual(state.central_queries, 0)

    def test_jwt_legacy_no_aplica_reglas_alfago(self):
        token = self.legacy_token()
        self.assertEqual(len(self.call('/api/v2/seller/', token=token).get_json()['data']), 2)
        response = self.post('/api/v2/order/search', {'seller': '8'}, token=token,
                             headers={'X-Alfa-IdBase': '99'})
        self.assertEqual(response.status_code, 200)
        self.assertIn("'NP','8'", state.customer_sql[-1])

    def test_jwt_invalido_mantiene_mensaje_y_no_depende_de_alfago(self):
        state.central_down = True
        body = self.call(token=self.legacy_token() + 'x').get_json()
        self.assertEqual((body['message'], body['status_code']), ('Invalid Token', 401))
        self.assertEqual(state.central_queries, 0)


if __name__ == '__main__':
    unittest.main()

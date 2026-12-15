"""Pruebas del login Alfa GO v1. SQL simulado: no abre conexiones reales.

    python -m unittest tests.test_alfago_login -v
"""
import unittest
from datetime import datetime
from types import SimpleNamespace as Row
from unittest import mock

from tests import test_alfago_auth as base  # instala los stubs de conexion
from functions import alfago_login, alfago_session
from functions.general_customer import decrypt_password

api = base.api
EXPIRES = datetime(2026, 12, 30, 15, 0, 0)


def encrypt(text: str) -> str:
    """Inversa de decrypt_password: 3 digitos por caracter, en orden inverso."""
    return ''.join(str(ord(ch) + len(text)).zfill(3) for ch in reversed(text))


class Fake:
    def __init__(self):
        self.user = Row(UserName='112010838', Password='0838', IdCliente='CLI1', SuperAdmin=False)
        self.bases = [Row(IdBase=106, IdCliente='CLI1', Nombre='Base principal',
                          VersionApi='v2', Ddns='https://alfacentral.ddns.net/api/v2/')]
        self.base = Row(IdBase=106, IdCliente='CLI1', Nombre='Base principal', dbserver='srv',
                        dbname='db106', dbuser='u', dbpassword='clave-secreta', NombreCliente='Cliente',
                        LicenciaPrincipal='LIC123',
                        ConfigIdBase=106, Habilitado=True, VersionApi='v2',
                        Ddns='https://alfacentral.ddns.net/api/v2/')
        self.local_by_email = Row(Usuario='GENESIS', IdVendedor='')
        self.local_by_name = Row(Usuario='GENESIS', IdVendedor='7', Password=encrypt('1'))
        self.seller = Row(Id='7', Nombre='Ana Vendedora')
        self.seller_password = Row(Id='001', Nombre='Vendedor Uno', Clave='clave')
        self.column = True
        self.update_rows = 1
        self.inserted = []
        self.updated = []
        self.params = []


class Cursor:
    def __init__(self, fake):
        self.fake = fake
        self.result = None
        self.rowcount = 0

    def execute(self, sql, *params):
        assert sql.count('?') == len(params)
        f = self.fake
        f.params.append(params)
        if 'FROM dbo.users u' in sql:
            self.result = f.user
        elif 'WHERE ? = 1' in sql:
            self.result = f.bases
        elif 'WHERE b.id = ?' in sql:
            self.result = f.base if params[0] == f.base.IdBase else None
        elif 'INSERT INTO dbo.ALFAGO_SESIONES' in sql:
            f.inserted.append(params)
            self.result = (EXPIRES,)
        elif 'COL_LENGTH' in sql:
            self.result = (100,) if f.column else (None,)
        elif 'UPDATE dbo.ALFAGO_SESIONES' in sql:
            f.updated.append(params)
            self.rowcount = f.update_rows
        elif 'email_de' in sql:
            self.result = f.local_by_email
        elif 'TA_USUARIOS' in sql:
            self.result = f.local_by_name
        elif 'ALFACORE_PERMISOS_WEB_EXPLICITOS' in sql or 'OBJECT_ID' in sql:
            raise AssertionError('Alfa GO ya no exige el permiso D015-WEB-ALFAGO')
        elif 'clave' in sql:
            self.result = f.seller_password
        elif 'V_TA_VENDEDORES' in sql:
            self.result = f.seller
        else:
            raise AssertionError(sql)
        return self

    def fetchone(self):
        return self.result

    def fetchall(self):
        return self.result


class Connection:
    def __init__(self, fake):
        self.fake = fake
        self.commits = 0

    def cursor(self):
        return Cursor(self.fake)

    def commit(self):
        self.commits += 1

    def close(self):
        pass


class LoginTests(unittest.TestCase):
    def setUp(self):
        base.reset()
        alfago_login._login_failures.clear()
        alfago_session._seller_column.update(exists=False, checked=0.0)
        self.fake = Fake()
        connection = Connection(self.fake)
        for name, value in (('central_connection', lambda: connection),
                            ('connect_customer', lambda session, **kw: connection)):
            patcher = mock.patch.object(alfago_login, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.client = api.app.test_client()

    def post(self, path, body, **kwargs):
        return self.client.post(f'/api/alfago/v1/{path}', json=body, **kwargs)

    def assert_error(self, response, status, code):
        self.assertEqual(response.status_code, status, response.get_data(as_text=True))
        body = response.get_json()
        self.assertEqual(body['error'], code)
        self.assertEqual(body['code'], code)
        self.assertTrue(body['message'])
        self.assertNotIn('clave-secreta', response.get_data(as_text=True))
        return body

    def login(self, **extra):
        body = {'login': '112010838', 'email': 'otro', 'password': '0838', 'idBase': None}
        body.update(extra)
        return self.post('login', body)

    # Utilidad de las pruebas

    def test_encrypt_es_inversa_de_decrypt(self):
        for text in ('1', 'abc', 'clave larga'):
            self.assertEqual(decrypt_password(encrypt(text)), text)

    # login

    def test_login_exitoso_con_una_base(self):
        response = self.login()
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        body = response.get_json()
        self.assertRegex(body['accessToken'], r'^[0-9A-F]{64}$')
        self.assertEqual(body['tokenType'], 'Bearer')
        self.assertEqual(body['expiresAtUtc'], '2026-12-30T15:00:00Z')
        self.assertEqual((body['email'], body['usuario'], body['idCliente'], body['cliente']),
                         ('112010838', 'GENESIS', 'CLI1', 'Cliente'))
        self.assertIsNone(body['vendedor'])
        self.assertEqual(body['base'], {'idBase': 106, 'nombre': 'Base principal', 'versionApi': 'v2',
                                        'ddns': 'https://alfacentral.ddns.net/api/v2/'})
        self.assertEqual(body['alfacore'], {'url': 'https://alfacentral.ddns.net', 'idCliente': 'CLI1',
                                            'licenciaPrincipal': 'LIC123', 'nombreBase': 'db106'})
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        # Solo se guarda el hash.
        inserted = self.fake.inserted[0]
        self.assertEqual(inserted[0], alfago_login.hash_token(body['accessToken']))
        self.assertNotIn(body['accessToken'], str(self.fake.params))
        self.assertEqual(inserted[1:5], ('112010838', 'CLI1', 106, 'GENESIS'))

    def test_login_usa_login_y_si_no_email(self):
        self.login()
        self.assertEqual(self.fake.params[0], ('112010838',))
        self.fake.params.clear()
        self.post('login', {'email': 'x@y.com', 'password': '0838'})
        self.assertEqual(self.fake.params[0], ('x@y.com',))

    def test_login_con_vendedor_asignado(self):
        self.fake.local_by_email.IdVendedor = '7'
        body = self.login().get_json()
        self.assertEqual(body['vendedor'], {'idVendedor': '7', 'nombre': 'Ana Vendedora'})

    def test_credenciales_invalidas(self):
        self.assert_error(self.login(password='mal'), 401, 'CREDENCIALES_INVALIDAS')
        self.fake.user = None
        self.assert_error(self.login(), 401, 'CREDENCIALES_INVALIDAS')
        self.assertEqual(self.fake.inserted, [])

    def test_datos_faltantes(self):
        for body in ({'password': 'x'}, {'login': 'a'}, {'login': 'a', 'password': 'x', 'idBase': 'abc'},
                     {'login': ['a'], 'password': 'x'}):
            with self.subTest(body=body):
                self.assert_error(self.post('login', body), 400, 'SOLICITUD_INVALIDA')
        response = self.client.post('/api/alfago/v1/login', data='no json', content_type='application/json')
        self.assert_error(response, 400, 'SOLICITUD_INVALIDA')

    def test_varias_bases_requiere_seleccion(self):
        self.fake.bases.append(Row(IdBase=107, IdCliente='CLI1', Nombre='Otra', VersionApi=None, Ddns=None))
        body = self.assert_error(self.login(), 409, 'BASE_REQUIERE_SELECCION')
        self.assertEqual(body['email'], '112010838')
        self.assertIs(body['superAdmin'], False)
        self.assertEqual(body['bases'][0], {'idBase': 106, 'idCliente': 'CLI1', 'nombre': 'Base principal',
                                            'versionApi': 'v2', 'ddns': 'https://alfacentral.ddns.net/api/v2/'})
        self.assertIsNone(body['bases'][1]['ddns'])
        self.assertNotIn('accessToken', body)
        self.assertEqual(self.fake.inserted, [])

    def test_superadmin_ve_todas_y_entra_a_otro_cliente(self):
        self.fake.user.SuperAdmin = True
        self.fake.bases.append(Row(IdBase=107, IdCliente='OTRO', Nombre='Otra', VersionApi=None, Ddns=None))
        body = self.assert_error(self.login(), 409, 'BASE_REQUIERE_SELECCION')
        self.assertIs(body['superAdmin'], True)
        self.assertIn((1, 'CLI1'), self.fake.params)

        self.fake.base.IdCliente = 'OTRO'
        response = self.login(idBase=106)
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        # La sesion queda con el cliente dueño de la base, y AlfaCore usa ese cliente.
        self.assertEqual(response.get_json()['idCliente'], 'OTRO')
        self.assertEqual(response.get_json()['alfacore']['idCliente'], 'OTRO')
        self.assertEqual(self.fake.inserted[0][2], 'OTRO')

    def test_base_de_otro_cliente_o_inexistente(self):
        self.fake.base.IdCliente = 'OTRO'
        self.assert_error(self.login(idBase=106), 403, 'BASE_NO_AUTORIZADA')
        self.assert_error(self.login(idBase=999), 403, 'BASE_NO_AUTORIZADA')
        self.fake.bases = []
        self.assert_error(self.login(), 403, 'BASE_NO_AUTORIZADA')

    def test_controles_de_la_base(self):
        cases = [('ConfigIdBase', None, 503, 'BASE_SIN_CONFIGURAR'),
                 ('Habilitado', False, 403, 'BASE_NO_HABILITADA'),
                 ('dbname', None, 503, 'BASE_SIN_CONFIGURAR')]
        for field, value, status, code in cases:
            with self.subTest(field=field):
                self.setUp()
                setattr(self.fake.base, field, value)
                self.assert_error(self.login(idBase=106), status, code)
                self.assertEqual(self.fake.inserted, [])

    def test_usuario_sin_asociacion_local(self):
        self.fake.local_by_email = None
        body = self.assert_error(self.login(), 401, 'USUARIO_REQUIERE_LOGIN_SISTEMA')
        self.assertEqual((body['email'], body['idBase']), ('112010838', 106))

    def test_no_exige_habilitacion_por_usuario_ni_por_cliente(self):
        # Cualquier usuario de una base habilitada entra: solo cuenta ALFAGO_BASE_CONFIG.
        for sql in (alfago_login._BASE_SQL, alfago_login._BASES_SQL):
            for table in ('ALFAGO_ACCESO', 'ALFAGO_CLIENTE_CONFIG', 'ALFACORE_PERMISOS_WEB_EXPLICITOS'):
                self.assertNotIn(table, sql)
        response = self.login(idBase=106)
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        self.assertEqual(response.get_json()['base']['versionApi'], 'v2')
        self.assertEqual(len(self.fake.inserted), 1)

    def test_caida_de_la_base_central(self):
        with mock.patch.object(alfago_login, 'central_connection', side_effect=RuntimeError('clave-secreta')):
            self.assert_error(self.login(), 503, 'SERVICIO_NO_DISPONIBLE')
        self.assertNotIn('clave-secreta', ''.join(base.state.logs))

    def test_servidor_de_la_base_caido(self):
        # Caso real: la base 190 apunta a un SQL Server apagado (08001).
        error = RuntimeError('08001', '[08001] ... pwd=clave-secreta')
        with mock.patch.object(alfago_login, 'connect_customer', side_effect=error):
            body = self.assert_error(self.login(idBase=106), 503, 'BASE_NO_DISPONIBLE')
            self.assertIn('servidor de esta base', body['message'])
            self.assert_error(self.system(), 503, 'BASE_NO_DISPONIBLE')
        self.assertEqual(self.fake.inserted, [])
        log = ''.join(base.state.logs)
        self.assertIn('idBase=106 servidor=srv db=db106 RuntimeError 08001', log)
        self.assertNotIn('clave-secreta', log)

    def test_limite_de_intentos(self):
        with mock.patch.object(alfago_login, 'MAX_LOGIN_FAILURES', 3):
            remote = {'REMOTE_ADDR': '10.1.1.1'}
            for _ in range(3):
                self.assertEqual(self.post('login', {'login': 'a', 'password': 'mal'},
                                           environ_base=remote).status_code, 401)
            self.assert_error(self.post('login', {'login': '112010838', 'password': '0838'},
                                        environ_base=remote), 429, 'DEMASIADOS_INTENTOS')
            response = self.post('login', {'login': '112010838', 'password': '0838'},
                                 environ_base={'REMOTE_ADDR': '10.1.1.2'})
            self.assertEqual(response.status_code, 200)

    # login-sistema

    def system(self, **extra):
        body = {'login': '112010838', 'idBase': 106, 'usuario': 'GENESIS', 'password': '1'}
        body.update(extra)
        return self.post('login-sistema', body)

    def test_login_sistema_exitoso(self):
        response = self.system()
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        body = response.get_json()
        self.assertEqual(body['usuario'], 'GENESIS')
        self.assertEqual(body['vendedor'], {'idVendedor': '7', 'nombre': 'Ana Vendedora'})
        self.assertEqual(self.fake.inserted[0][4], 'GENESIS')
        self.assertEqual(body['alfacore']['nombreBase'], 'db106')

    def test_alfacore_no_toma_datos_del_pedido(self):
        body = self.login(alfacore={'idCliente': 'X', 'licenciaPrincipal': 'Y', 'nombreBase': 'Z'},
                          licenciaPrincipal='Y', nombreBase='Z').get_json()
        self.assertEqual(body['alfacore']['licenciaPrincipal'], 'LIC123')
        self.assertEqual(body['alfacore']['nombreBase'], 'db106')
        with mock.patch.dict('os.environ', {'ALFACORE_URL': 'https://otro.ejemplo/'}):
            self.assertEqual(self.login().get_json()['alfacore']['url'], 'https://otro.ejemplo')

    def test_login_sistema_rechazos(self):
        self.assert_error(self.system(password='2'), 401, 'CREDENCIALES_SISTEMA_INVALIDAS')
        self.fake.local_by_name.Password = 'no-numerico'
        self.assert_error(self.system(), 401, 'CREDENCIALES_SISTEMA_INVALIDAS')
        self.fake.local_by_name = None
        self.assert_error(self.system(), 401, 'CREDENCIALES_SISTEMA_INVALIDAS')
        self.fake.user = None
        self.assert_error(self.system(), 401, 'CREDENCIALES_INVALIDAS')
        self.assert_error(self.system(idBase=None), 400, 'SOLICITUD_INVALIDA')
        self.assertEqual(self.fake.inserted, [])

    def test_login_sistema_base_ajena(self):
        self.fake.base.IdCliente = 'OTRO'
        self.assert_error(self.system(), 403, 'BASE_NO_AUTORIZADA')

    # login-vendedor

    def session(self, **extra):
        data = {'id': 9, 'id_base': 106, 'username': 'GENESIS', 'email': '112010838',
                'idcliente': 'CLI1', 'nombre': 'Cliente', 'company_name': 'Base principal',
                'version_api': 'v2', 'ddns': 'https://x/api/v2/', 'expires_utc': EXPIRES,
                'licencia_principal': 'LIC123',
                'dbserver': 's', 'dbname': 'd', 'dbuser': 'u', 'dbpassword': 'p'}
        data.update(extra)
        return data

    def seller(self, session=None, **extra):
        body = {'accessToken': base.TOKEN, 'idBase': 106, 'usuario': 'GENESIS',
                'vendedor': '001', 'password': 'clave'}
        body.update(extra)
        auth = mock.patch.object(alfago_login, 'authenticate_token',
                                 return_value=session or self.session())
        with auth as patched:
            response = self.post('login-vendedor', body)
            self.authenticated_with = patched.call_args
        return response

    def test_login_vendedor_exitoso(self):
        response = self.seller()
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        body = response.get_json()
        self.assertEqual(body['accessToken'], base.TOKEN)
        self.assertEqual(body['vendedor'], {'idVendedor': '001', 'nombre': 'Vendedor Uno'})
        self.assertEqual(body['base']['idBase'], 106)
        self.assertEqual(body['alfacore'], {'url': 'https://alfacentral.ddns.net', 'idCliente': 'CLI1',
                                            'licenciaPrincipal': 'LIC123', 'nombreBase': 'd'})
        self.assertEqual(self.fake.updated, [('001', 9)])
        self.assertEqual(self.authenticated_with.args, (base.TOKEN,))

    def test_login_vendedor_rechazos(self):
        self.assert_error(self.seller(password='otra'), 401, 'CREDENCIALES_VENDEDOR_INVALIDAS')
        self.fake.seller_password.Clave = ''
        self.assert_error(self.seller(password='x'), 401, 'CREDENCIALES_VENDEDOR_INVALIDAS')
        self.fake.seller_password = None
        self.assert_error(self.seller(), 401, 'CREDENCIALES_VENDEDOR_INVALIDAS')
        self.assertEqual(self.fake.updated, [])

    def test_login_vendedor_sesion_que_no_corresponde(self):
        self.assert_error(self.seller(idBase=107), 401, 'SESION_INVALIDA')
        self.assert_error(self.seller(usuario='OTRO'), 401, 'SESION_INVALIDA')
        self.assert_error(self.seller(accessToken='corto'), 401, 'SESION_INVALIDA')
        self.fake.update_rows = 0
        self.assert_error(self.seller(), 401, 'SESION_INVALIDA')

    def test_login_vendedor_sin_columna(self):
        self.fake.column = False
        self.assert_error(self.seller(), 503, 'SERVICIO_NO_DISPONIBLE')
        self.assertEqual(self.fake.updated, [])


if __name__ == '__main__':
    unittest.main()

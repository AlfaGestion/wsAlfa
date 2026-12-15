"""Pruebas de next-cliente y create-cliente. SQL simulado: no abre conexiones reales.

    python -m unittest tests.test_alfago_customer -v
"""
import threading
import unittest
from unittest import mock

from tests import test_alfago_auth as base  # instala los stubs de conexion
from functions import alfago_customer
from functions.alfago_session import AlfaGoError

api = base.api
TOKEN = base.TOKEN
BODY = {
    'codigo': '112012818', 'name': "Cliente O'Brien", 'address': 'Av. Siempre Viva',
    'location': 'Buenos Aires', 'cuit': '20123456789', 'iva': '1', 'price_class': '1',
    'phone': '1122334455', 'mail': 'cliente@email.com', 'tc_default': 'NEW',
}


class DuplicateKey(Exception):
    """Como pyodbc.IntegrityError al violar la clave primaria."""

    def __init__(self):
        super().__init__('23000', '[23000] Infracción de la restricción PRIMARY KEY (2627)')


class Database:
    """Base del cliente compartida entre conexiones: claves confirmadas y bloqueos."""

    def __init__(self):
        self.codes = {'112012817'}
        self.max_code = 112012817
        self.gap = None
        self.key_locks = {}
        self.guard = threading.Lock()
        self.fail_insert = None
        self.skip_check = False
        self.inserts = []
        self.connections = []

    def lock_for(self, code):
        with self.guard:
            return self.key_locks.setdefault(code, threading.Lock())


class Cursor:
    def __init__(self, connection):
        self.connection = connection
        self.db = connection.db
        self.result = None

    def execute(self, sql, *params):
        assert sql.count('?') == len(params)
        assert TOKEN not in str(params)
        db = self.db
        if 'SET NOCOUNT' in sql:
            pass
        elif 'MAX(TRY_CAST' in sql:
            self.result = (db.max_code,)
        elif 'NOT EXISTS' in sql:
            self.result = (db.gap,)
        elif 'UPDLOCK' in sql:
            code = params[0]
            # Como UPDLOCK + HOLDLOCK: espera a que la otra transacción termine.
            lock = db.lock_for(code)
            lock.acquire()
            self.connection.held.append(lock)
            used = 0 if db.skip_check else int(code in db.codes)
            self.result = (used,)
        elif 'INSERT INTO dbo.MA_CUENTAS ' in sql:
            if db.fail_insert:
                raise db.fail_insert
            if params[0] in db.codes:
                raise DuplicateKey()
            self.connection.pending.append(params[0])
            db.inserts.append(('MA_CUENTAS', params))
        elif 'INSERT INTO dbo.MA_CUENTASADIC' in sql:
            db.inserts.append(('MA_CUENTASADIC', params))
        else:
            raise AssertionError(sql)
        return self

    def fetchone(self):
        return self.result


class Connection:
    def __init__(self, db):
        self.db = db
        self.pending = []
        self.held = []
        self.commits = 0
        self.rollbacks = 0
        self.closed = False
        db.connections.append(self)

    def cursor(self):
        return Cursor(self)

    def _release(self):
        while self.held:
            self.held.pop().release()

    def commit(self):
        self.db.codes.update(self.pending)
        self.pending = []
        self.commits += 1
        self._release()

    def rollback(self):
        self.pending = []
        self.rollbacks += 1
        self._release()

    def close(self):
        if self.pending or self.held:
            self.rollback()
        self.closed = True


def session(**extra):
    data = {'id': 9, 'idcliente': '112010838', 'id_base': 97, 'username': 'GENESIS',
            'seller_id': '7', 'seller_name': 'Ana', 'dbserver': 's', 'dbname': 'd',
            'dbuser': 'u', 'dbpassword': 'p'}
    data.update(extra)
    return data


class CustomerTests(unittest.TestCase):
    def setUp(self):
        base.reset()
        alfago_customer._register_failure.__globals__['_failures'].clear()
        self.db = Database()
        self.session = session()
        self.tokens = []

        def authenticate(token):
            self.tokens.append(token)
            if token != TOKEN:
                raise AlfaGoError(401, 'SESION_INVALIDA', 'x')
            return dict(self.session)

        for name, value in (('authenticate_token', authenticate),
                            ('connect_customer', lambda s, **kw: Connection(self.db))):
            patcher = mock.patch.object(alfago_customer, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.client = api.app.test_client()

    def headers(self, token=TOKEN):
        return {'Authorization': f'Bearer {token}'} if token else {}

    def next_code(self, token=TOKEN, **kwargs):
        return self.client.get('/api/alfago/v1/next-cliente', headers=self.headers(token), **kwargs)

    def create(self, body=None, token=TOKEN, **kwargs):
        return self.client.post('/api/alfago/v1/create-cliente', json=BODY if body is None else body,
                                headers=self.headers(token), **kwargs)

    def assert_error(self, response, status, code):
        self.assertEqual(response.status_code, status, response.get_data(as_text=True))
        body = response.get_json()
        self.assertEqual(body['error'], code)
        self.assertTrue(body['message'])
        text = response.get_data(as_text=True) + ''.join(base.state.logs)
        self.assertNotIn(TOKEN, text)
        return body

    # 1. Codigo disponible

    def test_obtener_codigo_disponible(self):
        response = self.next_code()
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        self.assertEqual(response.get_json(), {'codigo': '112012818'})
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        # Solo sugiere: no reserva ni graba.
        self.assertEqual(self.db.inserts, [])
        self.assertTrue(any('next-cliente codigo=112012818' in log for log in base.state.logs))

    def test_codigo_inicial_y_rango_completo(self):
        self.db.max_code = None
        self.assertEqual(self.next_code().get_json(), {'codigo': '112010001'})
        self.db.max_code = 112019999
        self.db.gap = 112010050
        self.assertEqual(self.next_code().get_json(), {'codigo': '112010050'})
        self.db.gap = None
        self.assert_error(self.next_code(), 409, 'SIN_CODIGOS_DISPONIBLES')

    def test_codigo_usa_la_base_del_token(self):
        self.next_code()
        self.assertEqual(self.tokens, [TOKEN])
        # Los datos que manda la app no cambian la base.
        response = self.client.get('/api/alfago/v1/next-cliente?idBase=1&idCliente=OTRO',
                                   headers={**self.headers(), 'X-Alfa-IdBase': '1'})
        self.assertEqual(response.status_code, 200)

    # 2. Alta correcta

    def test_crear_cliente(self):
        response = self.create()
        self.assertEqual(response.status_code, 201, response.get_data(as_text=True))
        self.assertEqual(response.get_json(), {
            'codigo': '112012818', 'cliente': {'codigo': '112012818', 'razon_social': "Cliente O'Brien"}})
        self.assertIn('112012818', self.db.codes)
        (table1, account), (table2, detail) = self.db.inserts
        self.assertEqual((table1, table2), ('MA_CUENTAS', 'MA_CUENTASADIC'))
        self.assertEqual(account, ('112012818', "Cliente O'Brien"))
        self.assertEqual(detail, ('112012818', 'Av. Siempre Viva', 'Buenos Aires', '1122334455',
                                  'cliente@email.com', '20123456789', '1', 1, '7'))
        self.assertEqual(self.db.connections[-1].commits, 1)
        self.assertTrue(self.db.connections[-1].closed)
        log = ''.join(base.state.logs)
        self.assertIn('create-cliente codigo=112012818 CREADO', log)
        self.assertIn('usuario=GENESIS idBase=97 vendedor=7', log)

    def test_vendedor_sale_del_token(self):
        self.create({**BODY, 'id_seller': '99', 'seller': '99', 'idBase': 1})
        self.assertEqual(self.db.inserts[1][1][-1], '7')
        self.session['seller_id'] = ''
        self.db.inserts.clear()
        self.create({**BODY, 'codigo': '112012819', 'id_seller': '99'})
        self.assertEqual(self.db.inserts[1][1][-1], '')

    # 3. Codigo duplicado

    def test_codigo_duplicado(self):
        body = self.assert_error(self.create({**BODY, 'codigo': '112012817'}), 409, 'CLIENTE_CODIGO_OCUPADO')
        self.assertEqual(body['codigo'], '112012817')
        self.assertEqual(self.db.inserts, [])
        self.assertEqual(self.db.connections[-1].rollbacks, 1)

    def test_clave_duplicada_al_insertar(self):
        self.db.skip_check = True
        self.assert_error(self.create({**BODY, 'codigo': '112012817'}), 409, 'CLIENTE_CODIGO_OCUPADO')
        self.assertEqual(self.db.connections[-1].commits, 0)

    # 4. Datos incompletos o invalidos

    def test_datos_incompletos(self):
        for missing in ('codigo', 'name', 'cuit'):
            with self.subTest(missing=missing):
                body = {k: v for k, v in BODY.items() if k != missing}
                response = self.assert_error(self.create(body), 400, 'DATOS_CLIENTE_INVALIDOS')
                self.assertEqual(response['message'], 'Debe informar código, nombre y CUIT.')
        for body in ({**BODY, 'name': '   '}, [], 'x'):
            self.assert_error(self.create(body), 400, 'DATOS_CLIENTE_INVALIDOS')
        self.assertEqual(self.db.inserts, [])

    def test_datos_invalidos(self):
        cases = [{'codigo': '12345'}, {'codigo': '112012818; DROP'}, {'cuit': '20-1234'},
                 {'iva': 'X1'}, {'price_class': '11'}, {'name': 'x' * 51}, {'mail': ['a']}]
        for change in cases:
            with self.subTest(change=change):
                self.assert_error(self.create({**BODY, **change}), 400, 'DATOS_CLIENTE_INVALIDOS')
        self.assertEqual(self.db.inserts, [])

    # 5. Token invalido

    def test_token_invalido(self):
        for token in (None, 'cualquiera', 'B' * 64):
            with self.subTest(token=token):
                self.assert_error(self.next_code(token=token), 401, 'NO_AUTORIZADO')
                self.assert_error(self.create(token=token), 401, 'NO_AUTORIZADO')
        self.assertEqual(self.db.connections, [])

    def test_otros_rechazos_de_la_sesion_se_mantienen(self):
        with mock.patch.object(alfago_customer, 'authenticate_token',
                               side_effect=AlfaGoError(403, 'PERMISO_ALFAGO_DENEGADO', 'x')):
            self.assert_error(self.create(), 403, 'PERMISO_ALFAGO_DENEGADO')

    # 6. Altas simultaneas

    def test_dos_altas_simultaneas_con_el_mismo_codigo(self):
        first_checked = threading.Event()
        release_first = threading.Event()
        original_execute = Cursor.execute

        def slow_insert(cursor, sql, *params):
            result = original_execute(cursor, sql, *params)
            if 'UPDLOCK' in sql and not first_checked.is_set():
                # La primera alta verificó y tiene el bloqueo; la segunda llega ahora.
                first_checked.set()
                release_first.wait(5)
            return result

        responses = {}

        def run(name):
            with api.app.test_client() as client:
                responses[name] = client.post('/api/alfago/v1/create-cliente', json=BODY,
                                              headers=self.headers())

        with mock.patch.object(Cursor, 'execute', slow_insert):
            first = threading.Thread(target=run, args=('primera',))
            first.start()
            self.assertTrue(first_checked.wait(5))
            second = threading.Thread(target=run, args=('segunda',))
            second.start()
            # La segunda queda esperando el bloqueo hasta que la primera confirma.
            second.join(0.3)
            self.assertTrue(second.is_alive())
            release_first.set()
            first.join(5)
            second.join(5)

        self.assertEqual(responses['primera'].status_code, 201)
        self.assert_error(responses['segunda'], 409, 'CLIENTE_CODIGO_OCUPADO')
        self.assertEqual([t for t, _ in self.db.inserts], ['MA_CUENTAS', 'MA_CUENTASADIC'])

    # Errores internos

    def test_error_interno(self):
        self.db.fail_insert = RuntimeError('clave-secreta (547)')
        self.assert_error(self.create(), 500, 'ERROR_CREAR_CLIENTE')
        self.assertEqual(self.db.connections[-1].commits, 0)
        self.assertNotIn('clave-secreta', ''.join(base.state.logs))
        # Si no conecta a la base del cliente, el error dice eso y no "error interno".
        with mock.patch.object(alfago_customer, 'connect_customer', side_effect=RuntimeError('clave-secreta')):
            self.assert_error(self.create(), 503, 'BASE_NO_DISPONIBLE')
            self.assert_error(self.next_code(), 503, 'BASE_NO_DISPONIBLE')
        self.assertNotIn('clave-secreta', ''.join(base.state.logs))


if __name__ == '__main__':
    unittest.main()

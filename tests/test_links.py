"""setdb sin credenciales SQL, y enlaces de contratos y presupuestos. SQL simulado."""
import inspect
import unittest
from pathlib import Path
from unittest import mock

from tests import test_alfago_auth as base

from functions import general_customer as gc
from functions import jwt as api_jwt
from functions import session

ROOT = Path(__file__).resolve().parent.parent
EVIL = "x'); DROP TABLE t--"
ROW = {'id': 5, 'nombre': 'n', 'dbserver': 's', 'dbname': 'd', 'dbuser': 'usuario-sql',
       'dbpassword': 'clave-sql', 'path': ''}


def encode(account):
    """Inversa de decode_id_account: usa las posiciones 0, 4 y 8 de cada 9."""
    account = account + ' ' * (-len(account) % 3)
    return ''.join(f'{a}000{b}000{c}' for a, b, c in zip(*[iter(account)] * 3))


class SetDbTests(unittest.TestCase):
    def test_setdb_no_devuelve_credenciales(self):
        base.reset()
        headers = {'Authorization': 'Bearer ' + api_jwt.write_token({'account': 'LEG'}).decode()}
        for version, source in (('v2', 'get_db_info'), ('v3', 'get_info_session')):
            with self.subTest(version=version), \
                    mock.patch(f'routes.{version}.session.set_db', return_value=True), \
                    mock.patch(f'routes.{version}.session.{source}', return_value=[dict(ROW)]):
                response = base.api.app.test_client().get(f'/api/{version}/session/setdb/5', headers=headers)
                text = response.get_data(as_text=True)
                self.assertEqual(response.get_json()['data'][0]['dbname'], 'd')
                for secret in ('usuario-sql', 'clave-sql', 'dbuser', 'dbpassword'):
                    self.assertNotIn(secret, text)

    def test_la_api_conserva_las_credenciales_para_conectarse(self):
        rows = [dict(ROW)]
        session.hide_credentials(rows)
        self.assertEqual(rows, [ROW])


class LinkTests(unittest.TestCase):
    def setUp(self):
        base.reset()
        self.client = base.api.app.test_client()
        self.connection = mock.MagicMock()
        self.cursor = self.connection.cursor.return_value
        # Con triggers, rowcount puede no ser 1: no debe influir.
        self.cursor.rowcount = 0
        self.cursor.fetchone.return_value = (1,)
        self.cursor.execute.return_value = self.cursor
        self.cursor.fetchall.return_value = []
        self.mocks = {}
        for name, value in (('register_session', True), ('set_db', True), ('get_conn', self.connection)):
            patcher = mock.patch.object(gc, name, return_value=value)
            self.mocks[name] = patcher.start()
            self.addCleanup(patcher.stop)

    def body(self, **values):
        return {'account': encode('112010001'), 'databaseId': '5', 'idContact': 3, 'id': 7, 'name': EVIL,
                'phone': EVIL, 'email': EVIL, 'comments': EVIL, 'selection': '1', 'budgetId': EVIL, **values}

    def test_decodifica_la_cuenta(self):
        self.assertEqual(gc.decode_id_account(encode('112010001')), '112010001')

    def test_datos_invalidos_no_llegan_a_ninguna_base(self):
        for kind in ('contract', 'budget'):
            for values in ({'account': encode("1' OR 1=1")}, {'account': None}, {'account': ''},
                           {'databaseId': '5 OR 1=1'}, {'databaseId': None}, {'id': '7 OR 1=1'},
                           {'id': None}, {'id': [7]}):
                with self.subTest(kind=kind, values=values):
                    response = self.client.post(f'/api/v2/{kind}/', json=self.body(**values))
                    self.assertEqual(response.status_code, 400)
            response = self.client.get(f'/api/v2/{kind}/get/' + encode("1' OR 1=1").replace(' ', '%20') + '/5/3')
            self.assertEqual(response.status_code, 400)
        for name in self.mocks:
            self.mocks[name].assert_not_called()

    def test_lectura_con_parametros(self):
        for kind in ('contract', 'budget'):
            with self.subTest(kind=kind):
                self.cursor.execute.reset_mock()
                self.client.get(f'/api/v2/{kind}/get/{encode("112010001")}/5/3')
                sql, *params = self.cursor.execute.call_args.args
                self.assertEqual(params, ['112010001', 3])
                self.assertEqual(sql.count('?'), 2)
                self.assertNotIn('112010001', sql)

    def test_firma_de_contrato(self):
        response = self.client.post('/api/v2/contract/', json=self.body())
        self.assertFalse(response.get_json()['error'])
        sql, *params = self.cursor.execute.call_args.args
        self.assertEqual(params, [EVIL, EVIL, EVIL, '1', EVIL, 7, '112010001'])
        self.assertEqual(sql.count('?'), len(params))
        self.assertIn('WHERE ID = ? AND CUENTA = ? AND EsContrato = 1', sql)
        self.assertNotIn('DROP', sql)
        self.connection.commit.assert_called_once()

    def test_firma_de_presupuesto(self):
        for selection, text, approved in (('1', 'Aprobado', 1), ('0', 'Desaprobado', 0)):
            with self.subTest(selection=selection):
                self.cursor.execute.reset_mock()
                response = self.client.post('/api/v2/budget/', json=self.body(selection=selection))
                self.assertFalse(response.get_json()['error'])
                calls = [c.args for c in self.cursor.execute.call_args_list]
                self.assertEqual([c[0].split()[0] for c in calls], ['SELECT', 'SELECT', 'UPDATE', 'UPDATE'])
                self.assertEqual(calls[0][1:], (7, '112010001'))
                self.assertEqual(calls[1][1:], (EVIL, '112010001'))
                file_call, budget_call = calls[2:]
                self.assertIn('EsPresupuesto = 1', file_call[0])
                self.assertEqual(file_call[4], text)
                self.assertEqual(list(budget_call[1:]), [approved, EVIL, '112010001'])
                self.assertEqual(budget_call[0].count('?'), 3)
                self.assertNotIn('DROP', budget_call[0])

    def test_archivo_de_otra_cuenta_no_se_firma(self):
        self.cursor.fetchone.return_value = None
        for kind in ('contract', 'budget'):
            with self.subTest(kind=kind):
                self.cursor.execute.reset_mock()
                response = self.client.post(f'/api/v2/{kind}/', json=self.body())
                self.assertTrue(response.get_json()['error'])
                self.assert_nothing_written()

    def test_presupuesto_de_otra_cuenta_no_firma_el_archivo(self):
        self.cursor.fetchone.side_effect = [(1,), None]
        response = self.client.post('/api/v2/budget/', json=self.body())
        self.assertTrue(response.get_json()['error'])
        self.assert_nothing_written()

    def assert_nothing_written(self):
        statements = [c.args[0].split()[0] for c in self.cursor.execute.call_args_list]
        self.assertTrue(statements)
        self.assertEqual(set(statements), {'SELECT'})
        self.connection.commit.assert_not_called()

    def test_error_o_sin_conexion(self):
        for connection in ('', self.connection):
            self.cursor.execute.side_effect = RuntimeError('detalle')
            self.mocks['get_conn'].return_value = connection
            response = self.client.post('/api/v2/contract/', json=self.body())
            self.assertTrue(response.get_json()['error'])
            self.assertNotIn('detalle', response.get_data(as_text=True))
        self.connection.commit.assert_not_called()

    def test_no_se_concatenan_datos(self):
        for name in ('update_contract', 'update_budget', '_sign_file'):
            self.assertNotIn('sql = f"', inspect.getsource(getattr(gc, name)))
        for name in ('contract', 'budget'):
            source = (ROOT / f'routes/v2/{name}.py').read_text(encoding='utf-8-sig')
            self.assertNotIn('decode_id_account', source)


if __name__ == '__main__':
    unittest.main()

"""Accesos deshabilitados, cambio de base y contenido de los JWT.
SQL simulado: no abre conexiones reales.

Ejecutar desde la raiz del proyecto:
    python -m unittest discover -s tests -t . -v
"""
import inspect
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from tests import test_alfago_auth as base

import jwt as pyjwt
from werkzeug.exceptions import HTTPException

from functions import general_customer, session
from functions import jwt as api_jwt

ROOT = Path(__file__).resolve().parent.parent
DB_INFO = {'id': 5, 'nombre': 'n', 'dbserver': 's', 'dbname': 'd', 'dbuser': 'u',
           'dbpassword': 'p', 'path': '', 'last_update': base.datetime.now()}


class EmergencyTests(unittest.TestCase):
    def setUp(self):
        base.reset()
        self.client = base.api.app.test_client()

    def assert_error(self, response, code):
        self.assertEqual(response.status_code, 403, response.get_data(as_text=True))
        body = response.get_json()
        self.assertIs(body['error'], True)
        self.assertEqual(body['code'], code)
        self.assertIsNone(body['data'])
        self.assertNotIn('token', body)

    # Accesos sin contraseña

    def test_accesos_deshabilitados(self):
        data = {'username': 'x', 'password': 'x', 'alfaCustomerId': 'LEG', 'databaseId': 5, 'email': 'a@b.com'}
        cases = [('/api/v2/login', {**data, 'odoo': True}),
                 ('/api/v2/login', {**data, 'odoo': True, 'type': 's'}),
                 ('/api/v2/autologinOdoo/1/5', data)]
        for v in ('v2', 'v3'):
            cases += [(f'/api/{v}/login', {**data, 'type': t}) for t in ('p', 'y', 'P', ' Y ')]
            cases += [(f'/api/{v}/forgot_password', {**data, 'type': t}) for t in ('s', 'c', 'a')]
        with mock.patch.object(session, 'get_connection') as central, \
                mock.patch('functions.auth.get_connection') as login:
            for path, body in cases:
                with self.subTest(path=path, body=body.get('type')):
                    self.assert_error(self.client.post(path, json=body), 'ACCESO_DESHABILITADO')
            central.assert_not_called()
            login.assert_not_called()
        self.assertEqual(base.state.connections, [])

    def test_las_rutas_no_importan_los_accesos_inseguros(self):
        for v in ('v2', 'v3'):
            source = (ROOT / f'routes/{v}/auth.py').read_text(encoding='utf-8-sig')
            for name in ('autologin_customer_for_odoo', 'is_valid_autologin_contact_customer',
                         'is_valid_account_public', 'forgot_password_seller', 'forgot_password_customer'):
                self.assertNotIn(name, source)

    def test_los_demas_logins_siguen_disponibles(self):
        for v in ('v2', 'v3'):
            module = f'routes.{v}.auth'
            for kind, name, result in (('s', 'is_valid_account_seller', (False, '')),
                                       ('c', 'is_valid_account_customer', False),
                                       ('t', 'is_valid_account_driver', False),
                                       ('a', 'is_valid_account', False)):
                with self.subTest(version=v, kind=kind), \
                        mock.patch(f'{module}.{name}', return_value=result) as login, \
                        mock.patch(f'{module}.register_session', return_value=True):
                    response = self.client.post(f'/api/{v}/login', json={
                        'type': kind, 'username': 'x', 'password': 'x', 'account': 'LEG', 'odoo': False})
                    login.assert_called_once()
                    self.assertEqual(response.status_code, 200)

    # Cambio de base

    def set_db(self, *args, **kwargs):
        with mock.patch.object(session, 'get_db_info', return_value=[dict(DB_INFO)]) as info:
            return session.set_db(*args, **kwargs), info

    def test_base_propia(self):
        for account in ('LEG', ' leg '):
            base.state.base_owner = ('LEG ',)
            self.assertTrue(self.set_db(account, 5, 'a.b.c')[0])
        self.assertTrue(self.set_db('LEG', '5', 'a.b.c')[0])

    def test_base_ajena_inexistente_o_invalida(self):
        for owner, id_base in ((('OTRO',), 5), (None, 5), ((None,), 5), (('',), 5),
                               (('LEG',), '5 OR 1=1'), (('LEG',), -1), (('LEG',), None), (('LEG',), '٥')):
            with self.subTest(owner=owner, id_base=id_base):
                base.state.base_owner = owner
                with mock.patch.object(session, 'get_db_info') as info:
                    with self.assertRaises(HTTPException) as error:
                        session.set_db('LEG', id_base, 'a.b.c')
                    info.assert_not_called()
                self.assertEqual(error.exception.get_response().status_code, 403)

    def test_cliente_vacio_no_coincide_con_base_sin_cliente(self):
        for account in ('', None):
            base.state.base_owner = ('',)
            with self.assertRaises(HTTPException):
                session.set_db(account, 5, 'a.b.c')

    def test_si_no_se_puede_validar_no_cambia_la_base(self):
        base.state.central_down = True
        result, info = self.set_db('LEG', 5, 'a.b.c')
        self.assertFalse(result)
        info.assert_not_called()

    def test_setdb_responde_403_en_v2_y_v3(self):
        headers = {'Authorization': 'Bearer ' + api_jwt.write_token({'account': 'LEG'}).decode()}
        base.state.base_owner = ('OTRO',)
        for v in ('v2', 'v3'):
            self.assert_error(self.client.get(f'/api/{v}/session/setdb/5', headers=headers), 'BASE_NO_AUTORIZADA')

    def test_login_con_base_ajena_responde_403(self):
        base.state.base_owner = ('OTRO',)
        for v in ('v2', 'v3'):
            for kind in ('s', 'c', 't'):
                with self.subTest(version=v, kind=kind):
                    response = self.client.post(f'/api/{v}/login', json={
                        'type': kind, 'username': 'x', 'password': 'x', 'alfaCustomerId': 'LEG', 'databaseId': 5})
                    self.assert_error(response, 'BASE_NO_AUTORIZADA')
        self.assertEqual(base.state.connections, [])

    def test_solo_contratos_y_presupuestos_omiten_el_control(self):
        allowed = {'get_last_contract_account', 'update_contract', 'get_last_budget_account', 'update_budget'}
        found = {name for name, function in inspect.getmembers(general_customer, inspect.isfunction)
                 if function.__module__ == general_customer.__name__
                 and 'check_owner=False' in inspect.getsource(function)}
        self.assertEqual(found, allowed)
        for name in allowed:
            self.assertNotIn('return data', inspect.getsource(getattr(general_customer, name)))
        for path in list((ROOT / 'routes').rglob('*.py')):
            self.assertNotIn('check_owner', path.read_text(encoding='utf-8-sig'))

    # JWT

    def test_el_token_no_incluye_secretos(self):
        data = {'account': 'LEG', 'username': 'x', 'password': 'secreta', 'Password': 'secreta',
                'claveweb': 'secreta', 'token': 'secreta', 'otro': [{'clave': 'secreta', 'ok': 1}]}
        token = api_jwt.write_token(data).decode()
        payload = pyjwt.decode(token, options={'verify_signature': False})
        self.assertNotIn('secreta', str(payload))
        self.assertEqual(payload['account'], 'LEG')
        self.assertEqual(payload['otro'], [{'ok': 1}])
        # No modifica los datos que usa el login despues de crear el token.
        self.assertEqual(data['password'], 'secreta')

    def test_verify_token_no_devuelve_contrasenas(self):
        token = pyjwt.encode({'account': 'LEG', 'password': 'secreta'}, api_jwt.SECRET_KEY, algorithm='HS256')
        for v in ('v2', 'v3'):
            response = self.client.get(f'/api/{v}/verify/token', headers={'Authorization': f'Bearer {token}'})
            self.assertEqual(response.get_json(), {'account': 'LEG'})

    def test_un_token_con_otra_clave_no_sirve(self):
        token = pyjwt.encode({'account': 'LEG'}, 'otra-clave-' * 4, algorithm='HS256')
        for path in ('/api/v2/category/', '/api/v3/category/', '/api/v2/brand/'):
            response = self.client.get(path, headers={'Authorization': f'Bearer {token}'})
            self.assertEqual(response.status_code, 401)

    def test_la_clave_no_esta_en_el_codigo(self):
        source = (ROOT / 'functions/jwt.py').read_text(encoding='utf-8')
        self.assertIn('SECRET_KEY = JWT_SECRET_KEY\n', source.replace('\r\n', '\n'))
        self.assertNotIn(api_jwt.SECRET_KEY, source)

    def test_sin_clave_o_con_una_corta_la_api_no_inicia(self):
        for value in ('', 'corta'):
            with self.subTest(value=value):
                result = subprocess.run(
                    [sys.executable, '-c',
                     "import sys, types; c = types.ModuleType('config'); c.JWT_SECRET_KEY = sys.argv[1]; "
                     "sys.modules['config'] = c; import functions.jwt", value],
                    cwd=ROOT, capture_output=True, text=True, env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'})
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('JWT_SECRET_KEY', result.stderr)


if __name__ == '__main__':
    unittest.main()

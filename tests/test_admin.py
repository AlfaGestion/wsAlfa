"""Las rutas de administracion no estan publicadas. SQL simulado."""
import re
import unittest
from pathlib import Path
from unittest import mock

from tests import test_alfago_auth as base

ROOT = Path(__file__).resolve().parent.parent
METHODS = ('GET', 'POST', 'PUT', 'PATCH', 'DELETE')


class AdminTests(unittest.TestCase):
    def setUp(self):
        base.reset()
        self.client = base.api.app.test_client()

    def test_ninguna_ruta_de_admin_esta_registrada(self):
        for rule in base.api.app.url_map.iter_rules():
            if 'admin' in rule.rule.lower():
                self.assertEqual(rule.endpoint, 'admin_disabled', rule.rule)
            view = base.api.app.view_functions[rule.endpoint]
            self.assertNotEqual(getattr(view, '__module__', ''), 'routes.v2.admin', rule.rule)

    def test_todas_las_rutas_responden_403_sin_consultar_la_base(self):
        source = (ROOT / 'routes/v2/admin.py').read_text(encoding='utf-8-sig')
        routes = set(re.findall(r"@admin\.route\('([^']+)'", source))
        self.assertGreaterEqual(len(routes), 7)
        paths = {'/api/v2' + re.sub(r'<[^>]+>', '1', route) for route in routes}
        paths |= {'/api/v2/admin', '/api/v2/admin/', '/api/v2/admin/otra/ruta'}
        with mock.patch('functions.general.get_connection') as connection:
            for path in paths:
                for method in METHODS:
                    with self.subTest(path=path, method=method):
                        response = self.client.open(path, method=method, json={} if method != 'GET' else None)
                        self.assertEqual(response.status_code, 403)
                        self.assertEqual(response.get_json()['code'], 'ACCESO_DESHABILITADO')
            connection.assert_not_called()

    def test_variantes_de_la_ruta_no_llegan_a_admin(self):
        for path in ('/api/v2//admin/customers', '/api/v2/ADMIN/customers', '/api/v2/%61dmin/customers',
                     '/API/v2/admin/customers', '/admin/customers', '/api/v3/admin/customers'):
            with self.subTest(path=path):
                response = self.client.get(path, follow_redirects=True)
                self.assertIn(response.status_code, (403, 404))


if __name__ == '__main__':
    unittest.main()

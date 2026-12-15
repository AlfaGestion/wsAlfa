"""Fecha de las notas de pedido sincronizadas (POST /api/v3/order/).

    python -m unittest tests.test_order_date -v
"""
import re
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from tests import test_alfago_auth as base  # instala los stubs de conexion
from functions import alfago_session, order_date
from routes.v3 import order as order_route

TOKEN = base.TOKEN
# La sincronizacion ocurre dos dias despues de la carga.
SYNC_UTC = datetime(2026, 12, 5, 18, 30, tzinfo=timezone.utc)  # 15:30 en Argentina


class FakeDatabase:
    """Graba pedidos por marca (TRANSPORTE_NOMBRE) como el SQL real: la misma marca no se repite."""

    def __init__(self):
        self.orders = {}
        self.sql = []

    def __call__(self, sql, *args, **kwargs):
        self.sql.append(sql)
        marker = re.search(r"TRANSPORTE_NOMBRE = '([^']+)'", sql).group(1)
        if marker in self.orders:
            return [(11, 'Pedido ya procesado.', self.orders[marker], 1)], False
        self.orders[marker] = 100 + len(self.orders)
        return [(11, '', self.orders[marker], 0)], False


class OrderDateTests(unittest.TestCase):
    def setUp(self):
        base.reset()
        alfago_session._failures.clear()
        self.db = FakeDatabase()
        now = mock.MagicMock(wraps=datetime)
        now.now.side_effect = lambda tz=None: SYNC_UTC.astimezone(tz) if tz else SYNC_UTC.replace(tzinfo=None)
        for patcher in (mock.patch.object(order_route, 'exec_customer_sql', self.db),
                        mock.patch.object(order_route, 'datetime', now)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.client = base.api.app.test_client()

    def post(self, *orders):
        return self.client.post('/api/v3/order/', json=list(orders), headers={'Authorization': f'Bearer {TOKEN}'})

    def order(self, external_id='np-1', **fields):
        return {'account': '1', 'externalId': external_id, 'items': [], **fields}

    def ok(self, response):
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        return response.get_json()['data']

    def assert_dates(self, sql, date, date_time):
        # FECHA de la NP (SP) y de la accion: sólo el día. FECHAHORA_GRABACION: la hora de carga.
        self.assertIn(f"EXEC sp_web_V_MV_CPTE\n                '1',\n                '7',\n                '{date}',", sql)
        self.assertIn(f"SET FECHAHORA_GRABACION = CONVERT(DATETIME, '{date_time}', 126)", sql)
        self.assertIn(f"CONVERT(DATETIME, '{date}', 112)", sql)

    def test_crea_la_np_con_created_at_local(self):
        data = self.ok(self.post(self.order(date='01/01/2026 08:00', createdAtLocal='03/12/2026 10:42',
                                            timezone='America/Argentina/Buenos_Aires')))
        self.assert_dates(self.db.sql[-1], '20261203', '2026-12-03T10:42:00')
        self.assertEqual(data, [{'externalId': 'np-1', 'idCpte': 100, 'duplicado': False,
                                 'fecha': '03/12/2026 10:42', 'syncedAt': '05/12/2026 15:30'}])

    def test_compatibilidad_solo_con_date(self):
        for date, expected in (('03/12/2026 10:42', '2026-12-03T10:42:00'),
                               ('03/12/2026', '2026-12-03T00:00:00'),
                               ('2026-12-03 10:42:15', '2026-12-03T10:42:15')):
            with self.subTest(date=date):
                self.ok(self.post(self.order(external_id=date, date=date)))
                self.assert_dates(self.db.sql[-1], '20261203', expected)

    def test_fecha_de_carga_y_no_de_sincronizacion(self):
        self.ok(self.post(self.order(createdAtLocal='03/12/2026 10:42')))
        sql = self.db.sql[-1]
        self.assertNotIn('20261205', sql)
        self.assertNotIn('2026-12-05', sql)
        self.assertNotIn('ISDATE', sql)
        self.assertNotIn('ELSE GETDATE()', sql)

    def test_zona_horaria_argentina(self):
        value, field = order_date.order_created_at(
            {'createdAtLocal': '03/12/2026 10:42', 'timezone': 'America/Argentina/Buenos_Aires'}, SYNC_UTC)
        self.assertEqual(field, 'createdAtLocal')
        self.assertEqual((value.day, value.month, value.year, value.hour, value.minute), (3, 12, 2026, 10, 42))
        self.assertEqual(value.utcoffset(), timedelta(hours=-3))
        self.assertEqual(value.isoformat(), '2026-12-03T10:42:00-03:00')
        # Con desfase explícito se lleva a hora de Argentina; la hora visible es la local.
        self.ok(self.post(self.order(createdAtLocal='2026-12-03T13:42:00Z')))
        self.assert_dates(self.db.sql[-1], '20261203', '2026-12-03T10:42:00')
        # Cerca de medianoche no cambia el día por pasar a UTC.
        self.ok(self.post(self.order(external_id='np-2', createdAtLocal='03/12/2026 23:30')))
        self.assert_dates(self.db.sql[-1], '20261203', '2026-12-03T23:30:00')
        self.assertTrue(order_date.is_argentina('America/Argentina/Cordoba'))
        self.assertTrue(order_date.is_argentina(None))
        self.assertFalse(order_date.is_argentina('Europe/Madrid'))

    def test_rechaza_fecha_invalida(self):
        for fields in ({}, {'date': ''}, {'createdAtLocal': '31/02/2026 10:00'},
                       {'createdAtLocal': '03/12/2026 25:00'}, {'createdAtLocal': 'ayer'},
                       {'date': 20261203}, {'createdAtLocal': '03/12/1999 10:00'},
                       {'createdAtLocal': '10/12/2026 10:00'}):
            with self.subTest(fields=fields):
                response = self.post(self.order(**fields))
                self.assertEqual(response.status_code, 400, response.get_data(as_text=True))
                body = response.get_json()
                self.assertEqual(body['error'], 'FECHA_PEDIDO_INVALIDA')
                self.assertEqual(body['message'], 'La fecha de creación del pedido no es válida.')
        self.assertEqual(self.db.sql, [])

    def test_fecha_invalida_no_graba_ningun_pedido_del_lote(self):
        response = self.post(self.order('a', createdAtLocal='03/12/2026 10:42'),
                             self.order('b', createdAtLocal='99/99/2026'))
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()['externalId'], 'b')
        self.assertEqual(self.db.sql, [])

    def test_mismo_external_id_no_duplica(self):
        first = self.ok(self.post(self.order(createdAtLocal='03/12/2026 10:42')))
        again = self.ok(self.post(self.order(createdAtLocal='03/12/2026 10:42')))
        self.assertEqual(len(self.db.orders), 1)
        self.assertFalse(first[0]['duplicado'])
        self.assertTrue(again[0]['duplicado'])
        self.assertEqual(again[0]['idCpte'], first[0]['idCpte'])
        response = self.post(self.order(createdAtLocal='03/12/2026 10:42'))
        self.assertIn('Duplicados omitidos: 1', response.get_json()['message'])

    def test_pedido_offline_conserva_su_fecha(self):
        # Cargados sin señal el 1 y el 3; se sincronizan juntos el 5 a las 15:30.
        data = self.ok(self.post(self.order('off-1', createdAtLocal='01/12/2026 09:05'),
                                 self.order('off-2', date='03/12/2026 18:20')))
        self.assert_dates(self.db.sql[0], '20261201', '2026-12-01T09:05:00')
        self.assert_dates(self.db.sql[1], '20261203', '2026-12-03T18:20:00')
        self.assertEqual([d['fecha'] for d in data], ['01/12/2026 09:05', '03/12/2026 18:20'])
        self.assertEqual({d['syncedAt'] for d in data}, {'05/12/2026 15:30'})


if __name__ == '__main__':
    unittest.main()

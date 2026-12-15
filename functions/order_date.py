"""Fecha comercial de una nota de pedido: cuándo se cargó en el celular, no cuándo se sincronizó.

La app manda createdAtLocal (o sólo date, en versiones anteriores) como "03/12/2026 10:42",
en hora de Argentina. Se conserva esa hora: no se pasa a UTC ni se reemplaza por la hora del
servidor. Si la fecha falta o no es válida, el pedido se rechaza (FECHA_PEDIDO_INVALIDA).

Argentina no tiene horario de verano desde 2009: UTC-3 fijo. El servidor no tiene tzdata,
así que se usa el desfase fijo en lugar de zoneinfo.
"""
from datetime import datetime, timedelta, timezone

ARGENTINA = timezone(timedelta(hours=-3), 'America/Argentina/Buenos_Aires')
DEFAULT_TIMEZONE = 'America/Argentina/Buenos_Aires'
# Tolerancia para relojes de celular algo adelantados.
MAX_FUTURE = timedelta(days=1)
MIN_YEAR = 2000

_ARGENTINA_ZONES = {'america/buenos_aires', 'america/cordoba', 'america/catamarca', 'america/jujuy',
                    'america/mendoza', 'america/rosario', 'art', 'utc-3', 'utc-03:00', 'gmt-3', '-03:00'}

_FORMATS = (
    '%d/%m/%Y %H:%M:%S.%f', '%d/%m/%Y %H:%M:%S', '%d/%m/%Y %H:%M', '%d/%m/%Y',
    '%Y-%m-%d %H:%M:%S.%f', '%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M', '%Y-%m-%d',
    '%Y-%m-%dT%H:%M:%S.%f', '%Y-%m-%dT%H:%M:%S', '%Y-%m-%dT%H:%M',
    '%Y%m%d%H%M%S', '%Y%m%d',
)


class InvalidOrderDate(ValueError):
    pass


def is_argentina(zone) -> bool:
    text = str(zone or '').strip().lower()
    return not text or text.startswith('america/argentina/') or text in _ARGENTINA_ZONES


def _parse(text: str) -> datetime:
    for fmt in _FORMATS:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            pass
    # ISO con desfase: 2026-12-03T13:42:00Z o 2026-12-03T10:42:00-03:00.
    try:
        value = datetime.fromisoformat(text[:-1] + '+00:00' if text.endswith(('Z', 'z')) else text)
    except ValueError:
        raise InvalidOrderDate(text) from None
    if value.tzinfo is None:
        raise InvalidOrderDate(text)
    return value


def order_created_at(order: dict, now: datetime = None) -> tuple:
    """(fecha y hora de carga en Argentina, campo usado). Lanza InvalidOrderDate.

    Usa createdAtLocal y, si no viene, date. Nunca la hora actual.
    """
    field = 'createdAtLocal'
    raw = order.get('createdAtLocal')
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        field, raw = 'date', order.get('date')
    if not isinstance(raw, str) or not raw.strip():
        raise InvalidOrderDate('sin fecha')

    value = _parse(raw.strip())
    if value.tzinfo is None:
        # Hora local de carga: se conserva tal cual, en hora de Argentina.
        value = value.replace(tzinfo=ARGENTINA)
    else:
        value = value.astimezone(ARGENTINA)

    now = (now or datetime.now(timezone.utc)).astimezone(ARGENTINA)
    if value.year < MIN_YEAR or value > now + MAX_FUTURE:
        raise InvalidOrderDate(raw)
    return value, field


def sql_date(value: datetime) -> str:
    """Sólo la fecha, en formato ISO de SQL Server (112): no depende del idioma del login."""
    return value.strftime('%Y%m%d')


def sql_datetime(value: datetime) -> str:
    """Fecha y hora local sin desfase, en formato ISO 8601 de SQL Server (126)."""
    return value.strftime('%Y-%m-%dT%H:%M:%S')


def display(value: datetime) -> str:
    return value.strftime('%d/%m/%Y %H:%M')

"""Alta de clientes de Alfa GO: GET /api/alfago/v1/next-cliente y POST /api/alfago/v1/create-cliente.

La base, el cliente, el usuario y el vendedor salen siempre de la sesión del token,
nunca del pedido. Nunca se registran contraseñas ni tokens. Ver Docs/ALFAGO_AUTH.md.
"""
import re

from configs.customer_connection import connect_customer
from functions.alfago_login import LoginError
from functions.alfago_session import (
    AlfaGoError, _check_rate_limit, _client_ip, _register_failure, authenticate_token)
from functions.Log import Log

# Codigos de cliente: igual que sp_web_altaCliente (11201 + 4 digitos, desde 112010001).
CODE_PREFIX = '11201'
FIRST_CODE = 112010001
LAST_CODE = 112019999
_CODE = re.compile(r'^11201[0-9]{4}$', re.ASCII)
_CODE_LIKE = '11201[0-9][0-9][0-9][0-9]'

_BEARER = re.compile(r'^Bearer +([0-9A-Fa-f]{64})$')
_CUIT = re.compile(r'^[0-9]{2}-?[0-9]{8}-?[0-9]$', re.ASCII)
_SHORT_CODE = re.compile(r'^[0-9]{1,4}$', re.ASCII)
_DUPLICATE_KEY = ('2627', '2601')

# Maximo de MA_CUENTAS, no solo de VT_CLIENTES: la clave primaria es de MA_CUENTAS.
_MAX_CODE_SQL = """
SELECT MAX(TRY_CAST(CODIGO AS bigint)) FROM dbo.MA_CUENTAS WITH (NOLOCK)
WHERE CODIGO LIKE ?
"""

# Primer hueco libre, para cuando el rango ya llego a 112019999.
_FIRST_GAP_SQL = """
SELECT TOP (1) TRY_CAST(a.CODIGO AS bigint) + 1
FROM dbo.MA_CUENTAS a WITH (NOLOCK)
WHERE a.CODIGO LIKE ?
  AND TRY_CAST(a.CODIGO AS bigint) < ?
  AND NOT EXISTS (SELECT 1 FROM dbo.MA_CUENTAS b WITH (NOLOCK)
                  WHERE b.CODIGO = CAST(TRY_CAST(a.CODIGO AS bigint) + 1 AS nvarchar(15)))
  AND NOT EXISTS (SELECT 1 FROM dbo.MA_CUENTASADIC c WITH (NOLOCK)
                  WHERE c.CODIGO = CAST(TRY_CAST(a.CODIGO AS bigint) + 1 AS nvarchar(15)))
ORDER BY TRY_CAST(a.CODIGO AS bigint)
"""

_USED_SQL = """
SELECT
    (SELECT COUNT(*) FROM dbo.MA_CUENTAS WITH (UPDLOCK, HOLDLOCK) WHERE CODIGO = ?) +
    (SELECT COUNT(*) FROM dbo.MA_CUENTASADIC WITH (UPDLOCK, HOLDLOCK) WHERE CODIGO = ?)
"""

# Mismos valores que el INSERT de sp_web_altaCliente.
_INSERT_ACCOUNT_SQL = """
INSERT INTO dbo.MA_CUENTAS ([CODIGO],[DV],[DESCRIPCION],[TITULO],[AJUSTE],[INDICE],[BLOQUEO],[MANUAL],
    [MANUAL_HABER],[FechaHora_Grabacion],[FechaHora_Modificacion],[Libro_Iva_Compras],[Libro_Iva_Ventas],
    [Bienes],[Codigo_Deprec_Acumulada],[Codigo_Deprec_Ejercicio],[Dada_De_Baja],[TipoVista],[PideVencimiento],
    [CuentaPrincipal],[CajaYBanco],[CodigoOpcional],[MedioDePago],[Moneda],[NoPideDatosTarjeta],[Terceros],
    [CodTarjeta_ConcAuto],[usaCCostos],[CC_DIST])
VALUES (?,NULL,?,0,0,'0',0,'',NULL,NULL,NULL,0,1,0,NULL,NULL,0,'CL',1,'',0,'',NULL,NULL,0,0,NULL,0,NULL)
"""

_INSERT_DETAIL_SQL = """
INSERT INTO dbo.MA_CUENTASADIC ([CODIGO],[CONTACTO],[CALLE],[NUMERO],[PISO],[DEPARTAMENTO],[CPOSTAL],
    [LOCALIDAD],[PROVINCIA],[PAIS],[TELEFONO],[FAX],[MAIL],[DOCUMENTO_TIPO],[NUMERO_DOCUMENTO],[IVA],
    [OBSERVACIONES],[Limite_Credito],[idCond_Cpra_Vta],[IDCategoria],[FechaHora_Grabacion],[FechaHora_Modificacion],
    [IdLista],[Clase],[IdVendedor],[IdMotivoVta],[IdMotivoCpra],[ExentoIvaServicios],[ExentoIvaArticulos],
    [ExentoIVAOtros],[Descuento],[RETIVA_IdRetencion],[RETIBR_IdRetencion],[RETGAN_IdRetencion],[LugarEntrega],
    [CALLE_FIS],[NUMERO_FIS],[PISO_FIS],[DEPARTAMENTO_FIS],[CPOSTAL_FIS],[LOCALIDAD_FIS],[PROVINCIA_FIS],
    [PAIS_FIS],[TELEFONO_FIS],[FAX_FIS],[CodigoImputacion],[Consignacion],[ZONA],[RETIVA_NROINS],[RETIBR_NROINS],
    [RETGAN_NROINS],[Clave],[IdVendedor1],[IdVendedor2],[IdVendedor3],[IdVendedor4],[IdVendedor5],[Limite_Credito1],
    [Limite_Credito2],[Limite_Credito3],[Limite_Credito4],[Limite_Credito5],[DatosPago],[WEB],[FCC_Sin_OC],[Dto1],
    [Dto2],[Dto3],[OCCambiaCosto],[idCond_Cpra_Vta_Vdor1],[idCond_Cpra_Vta_Vdor2],[idCond_Cpra_Vta_Vdor3],
    [idCond_Cpra_Vta_Vdor4],[idCond_Cpra_Vta_Vdor5],[EmiteSobresPorOP],[ProveedorLocal],[ProveedorCompartido],
    [idDepositoEntregaOC],[FhVtoExento],[RETIBR_IdRetencionOnLine],[SIAP_IVA_REG_RET_PERC],[IdListaRMTRF],
    [Clasificacion],[RETSUSS_IdRetencion])
VALUES
    (?,NULL,?,NULL,NULL,NULL,NULL,?,'   1','   1',?,NULL,?,'   1',?,
    dbo.FN_FMT_LEERCODIGO(?,4),NULL,0,'   1',NULL,GETDATE(),NULL,NULL,?,
    dbo.FN_FMT_LEERCODIGO(?,4),'   1',NULL,0,0,0,0,NULL,NULL,NULL,NULL,
    NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,'',0,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,
    NULL,0,0,0,0,0,NULL,NULL,0,0,0,0,0,NULL,NULL,NULL,NULL,NULL,0,0,0,NULL,NULL,NULL,NULL,NULL,NULL,NULL)
"""


def _error(status: int, code: str, message: str, **extra) -> LoginError:
    return LoginError(status, code, message, **extra)


def _invalid_data(message: str = 'Debe informar código, nombre y CUIT.') -> LoginError:
    return _error(400, 'DATOS_CLIENTE_INVALIDOS', message)


def _sql_state(exc: Exception) -> str:
    """SQLSTATE y numero de error de SQL Server, sin el mensaje (puede tener datos)."""
    text = ' '.join(str(arg) for arg in getattr(exc, 'args', ()))
    numbers = re.findall(r'\((\d{3,5})\)', text)
    return numbers[0] if numbers else ''


def _is_duplicate(exc: Exception) -> bool:
    return _sql_state(exc) in _DUPLICATE_KEY


def _authenticate(authorization: str) -> dict:
    """Sesión Alfa GO del header Authorization. Lanza AlfaGoError."""
    client_ip = _client_ip()
    _check_rate_limit(client_ip)
    match = _BEARER.match(authorization or '')
    if not match:
        raise _error(401, 'NO_AUTORIZADO', 'La sesión Alfa GO no es válida.')
    try:
        # Sesión vigente, cliente, acceso, base, usuario activo, permiso y vendedor.
        return authenticate_token(match.group(1).upper())
    except AlfaGoError as exc:
        if exc.status == 401:
            _register_failure(client_ip)
            raise _error(401, 'NO_AUTORIZADO', 'La sesión Alfa GO no es válida.') from None
        raise


def _log(session: dict, message: str, level: str = 'INFO'):
    Log.create(f"Alfa GO cliente: {message} | usuario={session['username']} "
               f"idBase={session['id_base']} vendedor={session['seller_id'] or '-'}",
               session['idcliente'], level)


# Codigo sugerido

def next_code(authorization: str) -> dict:
    session = _authenticate(authorization)
    try:
        connection = connect_customer(session)
        try:
            code = _next_code(connection.cursor())
        finally:
            connection.close()
    except AlfaGoError:
        raise
    except Exception as exc:
        _log(session, f'next-cliente ERROR {type(exc).__name__} {_sql_state(exc)}', 'ERROR')
        raise _error(500, 'ERROR_OBTENER_CODIGO', 'No se pudo obtener el código de cliente.') from None

    if code is None:
        _log(session, 'next-cliente SIN_CODIGOS_DISPONIBLES', 'ERROR')
        raise _error(409, 'SIN_CODIGOS_DISPONIBLES', 'No quedan códigos de cliente disponibles en esta base.')
    _log(session, f'next-cliente codigo={code}')
    return {'codigo': code}


def _next_code(cursor):
    """Máximo + 1, como sp_web_altaCliente. Sólo sugiere: no reserva."""
    row = cursor.execute(_MAX_CODE_SQL, _CODE_LIKE).fetchone()
    current = row[0] if row and row[0] is not None else None
    if current is None:
        return str(FIRST_CODE)
    if current < LAST_CODE:
        return str(int(current) + 1)
    # Rango completo: se ofrece el primer código libre.
    gap = cursor.execute(_FIRST_GAP_SQL, _CODE_LIKE, LAST_CODE).fetchone()
    if gap and gap[0] is not None and FIRST_CODE <= gap[0] <= LAST_CODE:
        return str(int(gap[0]))
    return None


# Alta

def _field(body: dict, key: str, max_length: int, label: str) -> str:
    value = body.get(key)
    if value is None:
        return ''
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise _invalid_data(f'El campo {label} no es válido.')
    value = str(value).strip()
    if len(value) > max_length:
        raise _invalid_data(f'El campo {label} admite hasta {max_length} caracteres.')
    return value


def _read_customer(body) -> dict:
    if not isinstance(body, dict):
        raise _invalid_data()
    data = {
        'codigo': _field(body, 'codigo', 15, 'código'),
        'name': _field(body, 'name', 50, 'nombre'),
        'address': _field(body, 'address', 50, 'domicilio'),
        'location': _field(body, 'location', 50, 'localidad'),
        'cuit': _field(body, 'cuit', 13, 'CUIT'),
        'iva': _field(body, 'iva', 4, 'IVA') or '1',
        'price_class': _field(body, 'price_class', 2, 'clase de precio') or '1',
        'phone': _field(body, 'phone', 50, 'teléfono'),
        'mail': _field(body, 'mail', 250, 'email'),
    }
    if not data['codigo'] or not data['name'] or not data['cuit']:
        raise _invalid_data()
    if not _CODE.match(data['codigo']):
        raise _invalid_data('El código de cliente debe tener 9 dígitos y empezar con 11201.')
    if not _CUIT.match(data['cuit']):
        raise _invalid_data('El CUIT debe tener 11 dígitos.')
    if not _SHORT_CODE.match(data['iva']):
        raise _invalid_data('La condición de IVA no es válida.')
    if not re.match(r'^([1-9]|10)$', data['price_class'], re.ASCII):
        raise _invalid_data('La clase de precio debe ser un número del 1 al 10.')
    return data


def create(body, authorization: str) -> dict:
    session = _authenticate(authorization)
    data = _read_customer(body)
    code = data['codigo']
    seller = session['seller_id'] or ''

    try:
        connection = connect_customer(session)
    except Exception as exc:
        _log(session, f'create-cliente codigo={code} ERROR conexion {type(exc).__name__}', 'ERROR')
        raise _error(500, 'ERROR_CREAR_CLIENTE', 'No se pudo crear el cliente.') from None

    try:
        cursor = connection.cursor()
        cursor.execute('SET NOCOUNT ON; SET LOCK_TIMEOUT 15000;')
        # El bloqueo de la clave hace esperar a otra alta con el mismo código hasta el commit.
        used = cursor.execute(_USED_SQL, code, code).fetchone()[0]
        if used:
            connection.rollback()
            _log(session, f'create-cliente codigo={code} CLIENTE_CODIGO_OCUPADO')
            raise _occupied(code)

        cursor.execute(_INSERT_ACCOUNT_SQL, code, data['name'])
        cursor.execute(_INSERT_DETAIL_SQL, code, data['address'], data['location'], data['phone'],
                       data['mail'], data['cuit'], data['iva'], int(data['price_class']), seller)
        connection.commit()
    except AlfaGoError:
        raise
    except Exception as exc:
        _rollback(connection)
        if _is_duplicate(exc):
            # Otro dispositivo lo creó entre la verificación y el alta.
            _log(session, f'create-cliente codigo={code} CLIENTE_CODIGO_OCUPADO (clave duplicada)')
            raise _occupied(code) from None
        _log(session, f'create-cliente codigo={code} ERROR {type(exc).__name__} {_sql_state(exc)}', 'ERROR')
        raise _error(500, 'ERROR_CREAR_CLIENTE', 'No se pudo crear el cliente.') from None
    finally:
        connection.close()

    _log(session, f'create-cliente codigo={code} CREADO')
    return {'codigo': code, 'cliente': {'codigo': code, 'razon_social': data['name']}}


def _occupied(code: str) -> LoginError:
    return _error(409, 'CLIENTE_CODIGO_OCUPADO', 'El código de cliente ya está utilizado.', codigo=code)


def _rollback(connection):
    try:
        connection.rollback()
    except Exception:
        pass

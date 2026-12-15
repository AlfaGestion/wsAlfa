"""Autenticacion Alfa GO para los endpoints legacy v2/v3.

Algoritmo confirmado en AlfaCore, AlfaGoAuthService.CreateSessionAsync:
    token     = HEX_MAYUSCULAS(32 bytes aleatorios)        -> 64 caracteres
    TokenHash = HEX_MAYUSCULAS(SHA256(UTF8(texto del token)))
El hash se calcula sobre el TEXTO del token, no sobre los 32 bytes originales.

El token nunca se guarda ni se registra. Ver Docs/ALFAGO_AUTH.md.
"""
import hashlib
import json
import re
import time

from flask import g, request

from configs.connection import get_connection
from configs.customer_connection import connect_customer
from functions.Log import Log

SYSTEM_CODE = 'CN000PR'

_ALLOWED_PATH = re.compile(
    r'^/api/v[23]/(seller|category|family|customer|product|cashbox|service|order|payment)(/|$)')
_BEARER = re.compile(r'^Bearer +([0-9A-F]{64})$', re.IGNORECASE)
_TOKEN = re.compile(r'^[0-9A-F]{64}$')

_BASE_KEYS = {'idbase', 'id_base', 'databaseid', 'database_id', 'iddb'}
_CLIENT_KEYS = {'alfacustomerid'}
_SELLER_KEYS = {'seller', 'idseller', 'id_seller', 'sellerid', 'seller_id',
                'vendedor', 'idvendedor', 'id_vendedor'}

# POST que graban o consultan datos de un vendedor: requieren vendedor asignado.
_SELLER_REQUIRED = re.compile(
    r'^/api/v[23]/(order/?|order/search/?|payment/?|payment/save/?|payment/search/?|seller/visits/?)$')
_CUSTOMER_CREATE = re.compile(r'^/api/v[23]/customer/?$')
_SELLER_BY_ID = re.compile(r'^/api/v[23]/seller/(visitas|location)/')
_FILE_DELETE = re.compile(r'^/api/v[23]/customer/file/')
_PAYMENT_SAVE = re.compile(r'^/api/v[23]/payment/save/?$')

# Estos POST ya escapan todos los textos y numeros antes de armar el SQL.
_ESCAPED_ENDPOINT = re.compile(r'^/api/v3/(order/?|seller/visits/?)$')
_CONTAINER_KEYS = {'items', 'invoices', 'methods', 'check'}
_NUMERIC_KEYS = {'amount', 'quantity', 'dto', 'bultos'}
_NUMBER = re.compile(r'^[+-]?[0-9]+(\.[0-9]+)?([eE][+-]?[0-9]+)?$')

# Limite de tokens invalidos por IP (por proceso de wfastcgi).
MAX_FAILURES = 60
FAILURE_WINDOW_SECONDS = 60
_failures = {}

_SESSION_SQL = """
SELECT s.Id, s.Revocada, s.ExpiraUtc,
       CASE WHEN s.ExpiraUtc > SYSUTCDATETIME() THEN 1 ELSE 0 END AS Vigente,
       {seller} AS IdVendedorSesion,
       LTRIM(RTRIM(s.Email)) AS Email,
       LTRIM(RTRIM(s.IdCliente)) AS IdCliente,
       s.IdBase,
       LTRIM(RTRIM(s.UsuarioLocal)) AS UsuarioLocal,
       LTRIM(RTRIM(b.idcliente)) AS BaseIdCliente,
       b.dbname, b.dbuser, b.dbpassword, b.dbserver,
       ISNULL(b.nombre, '') AS NombreBase, ISNULL(b.path, '') AS Path,
       ISNULL((SELECT TOP (1) c.nombre FROM dbo.clientes c
               WHERE c.idcliente = b.idcliente), '') AS NombreCliente,
       ISNULL((SELECT TOP (1) LTRIM(RTRIM(c.LicenciaPrincipal)) FROM dbo.clientes c
               WHERE c.idcliente = b.idcliente), '') AS LicenciaPrincipal,
       (SELECT TOP (1) bc.Habilitado FROM dbo.ALFAGO_BASE_CONFIG bc
        WHERE bc.IdBase = s.IdBase) AS BaseHabilitada,
       (SELECT TOP (1) bc.VersionApi FROM dbo.ALFAGO_BASE_CONFIG bc
        WHERE bc.IdBase = s.IdBase) AS VersionApi,
       (SELECT TOP (1) bc.Ddns FROM dbo.ALFAGO_BASE_CONFIG bc
        WHERE bc.IdBase = s.IdBase) AS Ddns,
       (SELECT TOP (1) LTRIM(RTRIM(u.idcliente)) FROM dbo.users u
        WHERE UPPER(LTRIM(RTRIM(u.[user]))) = UPPER(LTRIM(RTRIM(s.Email)))) AS UsuarioIdCliente,
       (SELECT TOP (1) CAST(ISNULL(uc.superadmin, 0) AS bit) FROM dbo.users u
        LEFT JOIN dbo.clientes uc ON uc.idcliente = u.idcliente
        WHERE UPPER(LTRIM(RTRIM(u.[user]))) = UPPER(LTRIM(RTRIM(s.Email)))) AS UsuarioSuperAdmin
FROM dbo.ALFAGO_SESIONES s
LEFT JOIN dbo.bases b ON b.id = s.IdBase
WHERE s.TokenHash = CAST(? AS char(64))
"""

_USER_SQL = """
SELECT TOP (1)
       LTRIM(RTRIM(u.NOMBRE)) AS Usuario,
       LTRIM(RTRIM(ISNULL(u.IDVENDEDOR, ''))) AS IdVendedor,
       ISNULL(u.Activo, 1) AS Activo,
       ISNULL(u.EsGrupo, 0) AS EsGrupo
FROM dbo.TA_USUARIOS u
WHERE UPPER(LTRIM(RTRIM(ISNULL(u.SISTEMA, '')))) = ?
  AND UPPER(LTRIM(RTRIM(ISNULL(u.NOMBRE, '')))) = UPPER(?)
ORDER BY ISNULL(u.Activo, 1) DESC, ISNULL(u.EsGrupo, 0)
"""

_SELLER_SQL = """
SELECT TOP (1) LTRIM(RTRIM(v.IdVendedor)) AS Id, LTRIM(RTRIM(ISNULL(v.Nombre, ''))) AS Nombre
FROM dbo.V_TA_VENDEDORES v
WHERE LTRIM(RTRIM(v.IdVendedor)) = LTRIM(RTRIM(?))
"""


class AlfaGoError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(code)
        self.status = status
        self.code = code
        self.message = message

    def to_dict(self) -> dict:
        return {'error': True, 'code': self.code, 'message': self.message,
                'status_code': self.status}


def _forbidden(code: str, message: str) -> AlfaGoError:
    return AlfaGoError(403, code, message)


def _unavailable() -> AlfaGoError:
    return AlfaGoError(503, 'SERVICIO_NO_DISPONIBLE',
                       'No se pudo validar la sesión en este momento. Intente nuevamente.')


def is_allowed_path(path: str) -> bool:
    return bool(_ALLOWED_PATH.match(path or ''))


def get_alfago_token() -> str:
    """Token Alfa GO del header Authorization, o '' si el pedido no corresponde."""
    if not is_allowed_path(request.path):
        return ''
    match = _BEARER.match(request.headers.get('Authorization', ''))
    token = match.group(1) if match else ''
    return token if _TOKEN.match(token) else ''


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode('utf-8')).hexdigest().upper()


def authenticate(token: str) -> dict:
    """Valida todo el pedido. Devuelve la sesion o lanza AlfaGoError."""
    client_ip = _client_ip()
    _check_rate_limit(client_ip)

    try:
        session = _load_session(token)
    except AlfaGoError as exc:
        if exc.status == 401:
            _register_failure(client_ip)
        raise

    # Nada de esto consulta la base del cliente.
    _check_claims(session)
    _check_input()

    _load_user(session)
    _apply_seller(session)
    return session


def authenticate_token(token: str) -> dict:
    """Valida solo la sesion y el usuario, sin mirar el pedido (lo usa login-vendedor)."""
    session = _load_session(token)
    _load_user(session)
    return session


def _run(stage: str, action):
    """Ejecuta un acceso a datos. Toda falla tecnica termina en 503."""
    try:
        return action()
    except AlfaGoError:
        raise
    except Exception as exc:
        # Solo tipo y SQLSTATE: el mensaje podria incluir datos de conexion.
        state = exc.args[0] if exc.args else ''
        state = state if isinstance(state, str) and re.match(r'^[0-9A-Z]{5}$', state) else ''
        Log.create(f'Alfa GO: fallo al validar ({stage}) {type(exc).__name__} {state}', 'ALFAGO', 'ERROR')
        raise _unavailable() from None


# Segundos de espera del login de SQL Server (el driver usa 15 por defecto). No acorta
# el caso de un servidor apagado: ahí Windows reintenta TCP y tarda ~21 s igual.
CUSTOMER_CONNECT_TIMEOUT = 10


def open_customer(session: dict, connect=connect_customer, id_base=None):
    """Conexion a la base del cliente. Si no conecta, 503 BASE_NO_DISPONIBLE.

    connect se recibe para usar el connect_customer de cada modulo. Se registra la base,
    el servidor y el SQLSTATE; nunca el usuario ni la contraseña de la conexion.
    """
    try:
        return connect(session, timeout=CUSTOMER_CONNECT_TIMEOUT)
    except Exception as exc:
        state = exc.args[0] if exc.args else ''
        state = state if isinstance(state, str) and re.match(r'^[0-9A-Z]{5}$', state) else ''
        base = id_base if id_base is not None else session.get('id_base', '')
        Log.create(f"Alfa GO: no se pudo conectar a la base idBase={base} "
                   f"servidor={session.get('dbserver', '')} db={session.get('dbname', '')} "
                   f"{type(exc).__name__} {state}", 'ALFAGO', 'ERROR')
        raise AlfaGoError(503, 'BASE_NO_DISPONIBLE',
                          'No se puede conectar con el servidor de esta base. Puede estar apagado '
                          'o sin conexión. Intentá de nuevo en unos minutos o avisá al administrador.') from None


def _same(left, right) -> bool:
    return str(left or '').strip().upper() == str(right or '').strip().upper()


_seller_column = {'exists': False, 'checked': 0.0}


def has_session_seller_column(cursor) -> bool:
    """ALFAGO_SESIONES.IdVendedor (sql/alfago/ALFAGO_SESIONES_IdVendedor.sql).

    Mientras no se cree la columna, se sigue usando el vendedor de TA_USUARIOS.
    """
    now = time.monotonic()
    if not _seller_column['exists'] and now - _seller_column['checked'] >= 60:
        # El nombre va como parametro: no hace falta armar SQL.
        row = cursor.execute('SELECT COL_LENGTH(?, ?)', 'dbo.ALFAGO_SESIONES', 'IdVendedor').fetchone()
        _seller_column['exists'] = bool(row and row[0])
        _seller_column['checked'] = now
    return _seller_column['exists']


def central_connection():
    central = get_connection(force_new=True)
    if central in ('', None):
        raise ConnectionError()
    return central


def _load_session(token: str) -> dict:
    def query():
        cursor = central_connection().cursor()
        seller = 's.IdVendedor' if has_session_seller_column(cursor) else 'CAST(NULL AS nvarchar(50))'
        return cursor.execute(_SESSION_SQL.replace('{seller}', seller), hash_token(token)).fetchone()

    row = _run('central', query)
    if row is None or row.Revocada or not row.Vigente:
        # Un unico codigo: no se informa si el token existio.
        raise AlfaGoError(401, 'SESION_INVALIDA', 'La sesión no es válida o venció. Iniciá sesión nuevamente.')

    # IdCliente es el dueño de la base. Un superadmin puede entrar a bases de otros clientes.
    same_client = _same(row.IdCliente, row.UsuarioIdCliente) or \
        (bool(row.UsuarioIdCliente) and bool(getattr(row, 'UsuarioSuperAdmin', False)))
    if not row.IdCliente or not _same(row.IdCliente, row.BaseIdCliente) or not same_client:
        raise _forbidden('CLIENTE_NO_AUTORIZADO', 'El cliente no está autorizado para esta sesión.')
    # Solo se configura la base (ALFAGO_BASE_CONFIG). Deshabilitarla corta las sesiones abiertas.
    if not row.BaseHabilitada:
        raise _forbidden('BASE_NO_HABILITADA', 'Alfa GO no está habilitado para esta base.')
    if not row.UsuarioLocal:
        raise _forbidden('USUARIO_NO_AUTORIZADO', 'El usuario no está autorizado.')
    if not row.dbserver or not row.dbname:
        raise _unavailable()

    return {
        # Mismas claves que devuelve get_info_session para un JWT.
        'id': row.Id,
        'idcliente': row.IdCliente,
        'dbname': row.dbname,
        'dbuser': row.dbuser,
        'dbpassword': row.dbpassword,
        'dbserver': row.dbserver,
        'nombre': row.NombreCliente,
        'company_name': row.NombreBase,
        'path': row.Path,
        # Datos propios de Alfa GO.
        'id_base': row.IdBase,
        'email': row.Email,
        'username': row.UsuarioLocal,
        'seller_id': '',
        'seller_name': '',
        # Vendedor elegido con login-vendedor; si esta vacio se usa el de TA_USUARIOS.
        'session_seller_id': str(getattr(row, 'IdVendedorSesion', None) or '').strip(),
        'expires_utc': getattr(row, 'ExpiraUtc', None),
        'licencia_principal': (getattr(row, 'LicenciaPrincipal', None) or '').strip(),
        'version_api': (getattr(row, 'VersionApi', None) or '').strip() or None,
        'ddns': (getattr(row, 'Ddns', None) or '').strip() or None,
    }


def find_seller(cursor, seller_id: str):
    """(Id, Nombre) del vendedor en V_TA_VENDEDORES, o None."""
    if not str(seller_id or '').strip():
        return None
    return cursor.execute(_SELLER_SQL, seller_id).fetchone()


def _load_user(session: dict):
    def query():
        connection = open_customer(session)
        try:
            cursor = connection.cursor()
            user = cursor.execute(_USER_SQL, SYSTEM_CODE, session['username']).fetchone()
            # Cualquier usuario activo de la base puede usar Alfa GO.
            if user is None or not user.Activo or user.EsGrupo:
                raise _forbidden('USUARIO_NO_AUTORIZADO', 'El usuario no está autorizado.')

            session['username'] = user.Usuario
            seller = find_seller(cursor, session['session_seller_id'] or user.IdVendedor)
            if seller is not None:
                session['seller_id'] = seller.Id
                session['seller_name'] = seller.Nombre
        finally:
            connection.close()

    _run('base del cliente', query)


def _json_items() -> list:
    """Objetos del body. Son los mismos que despues recibe el endpoint."""
    body = request.get_json(silent=True)
    return [item for item in (body if isinstance(body, list) else [body]) if isinstance(item, dict)]


def _request_values(keys: set) -> list:
    pairs = list((request.view_args or {}).items())
    pairs += list(request.args.items(multi=True))
    pairs += list(request.form.items(multi=True))
    for item in _json_items():
        pairs += list(item.items())
    return [value for key, value in pairs if str(key).lower() in keys]


def _header_text(value: str) -> str:
    # WSGI entrega los headers en latin-1; la app puede enviarlos en UTF-8.
    try:
        return value.encode('latin-1').decode('utf-8')
    except (UnicodeEncodeError, UnicodeDecodeError):
        return value


def _check_claims(session: dict):
    """Lo que envia la app nunca define la sesion: solo puede coincidir con ella."""
    clients = request.headers.getlist('X-Alfa-IdCliente') + _request_values(_CLIENT_KEYS)
    if any(not _same(value, session['idcliente']) for value in clients):
        raise _forbidden('CLIENTE_NO_AUTORIZADO', 'El cliente solicitado no corresponde a la sesión.')

    bases = request.headers.getlist('X-Alfa-IdBase') + _request_values(_BASE_KEYS)
    if any(not _same(value, session['id_base']) for value in bases):
        raise _forbidden('BASE_NO_AUTORIZADA', 'La base solicitada no corresponde a la sesión.')

    # La app puede identificar al usuario por su nombre o por el email del login.
    for value in request.headers.getlist('X-Alfa-Usuario'):
        value = _header_text(value)
        if not _same(value, session['username']) and not _same(value, session['email']):
            raise _forbidden('USUARIO_NO_AUTORIZADO', 'El usuario indicado no corresponde a la sesión.')


def _check_input():
    """Filtro para los endpoints legacy que concatenan valores en el SQL.

    No reemplaza a los parametros SQL: es la barrera mientras se migran.
    """
    if _ESCAPED_ENDPOINT.match(request.path) and request.method == 'POST':
        return

    for values in (request.view_args or {}).values(), request.args.values(), request.form.values():
        for value in values:
            _check_text(value)

    file_id = (request.view_args or {}).get('id')
    if _FILE_DELETE.match(request.path) and not re.match(r'^[0-9]+$', str(file_id), re.ASCII):
        raise AlfaGoError(400, 'SOLICITUD_INVALIDA', 'El identificador del archivo no es válido.')

    for item in _json_items():
        _check_object(item)


def _check_text(value):
    if isinstance(value, str) and "'" in value:
        raise AlfaGoError(400, 'SOLICITUD_INVALIDA', 'Los datos no pueden contener comillas simples.')


def _check_object(item: dict):
    for key in list(item):
        value = item[key]
        if isinstance(value, (dict, list)):
            if key not in _CONTAINER_KEYS:
                # Ningun endpoint espera una estructura aca: concatenada en el
                # SQL, su representacion incluiria comillas.
                del item[key]
                continue
            for child in (value if isinstance(value, list) else [value]):
                if not isinstance(child, dict):
                    raise AlfaGoError(400, 'SOLICITUD_INVALIDA', f'El campo {key} no es válido.')
                _check_object(child)
            continue

        _check_text(value)
        if key in _NUMERIC_KEYS and isinstance(value, str) \
                and value not in ('', 'None') and not _NUMBER.match(value):
            raise AlfaGoError(400, 'SOLICITUD_INVALIDA', f'El campo {key} debe ser numérico.')


def _apply_seller(session: dict):
    """El vendedor sale siempre de TA_USUARIOS, nunca del pedido."""
    seller_id = session['seller_id']

    sent = _request_values(_SELLER_KEYS)
    if _SELLER_BY_ID.match(request.path):
        sent.append((request.view_args or {}).get('id'))
    if any(str(value or '').strip() and not _same(value, seller_id) for value in sent):
        raise _forbidden('VENDEDOR_NO_AUTORIZADO', 'El vendedor indicado no corresponde al usuario.')

    if request.method != 'POST':
        return
    requires_seller = bool(_SELLER_REQUIRED.match(request.path))
    if requires_seller and not seller_id:
        raise _forbidden('VENDEDOR_NO_ASIGNADO', 'El usuario no tiene un vendedor asignado.')

    if requires_seller or _CUSTOMER_CREATE.match(request.path):
        for item in _json_items():
            item['seller'] = seller_id
            item['sellerName'] = session['seller_name']


def restrict_sellers(rows: list) -> list:
    """Con Alfa GO solo se informa el vendedor propio, y nunca su clave."""
    session = g.get('alfago_session')
    if not session:
        return rows
    if not session['seller_id']:
        return []
    return [{'idvendedor': session['seller_id'], 'nombre': session['seller_name'], 'clave': ''}]


def normalize_response(response):
    """Codigo HTTP y formato de error reales para Alfa GO. No modifica los pedidos JWT."""
    if not get_alfago_token() or not response.is_json:
        return response

    body = response.get_json(silent=True)
    if not isinstance(body, dict) or not body.get('error'):
        return response

    if response.status_code == 200 and _PAYMENT_SAVE.match(request.path) and body.get('data'):
        # Guardado parcial: data trae los IDs fallidos. Un error HTTP haria que
        # la app reenvie tambien las cobranzas que ya se grabaron.
        body['code'] = 'OPERACION_PARCIAL'
    else:
        status = response.status_code
        if status == 200:
            status = body.get('status_code')
            # Los endpoints legacy usan 404 para cualquier falla al operar.
            if not isinstance(status, int) or not 400 <= status <= 599 or status == 404:
                status = 500
            response.status_code = status
            body['data'] = None
        body['status_code'] = status
        body.setdefault('code', {
            400: 'SOLICITUD_INVALIDA', 404: 'NO_ENCONTRADO', 405: 'METODO_NO_PERMITIDO',
            415: 'SOLICITUD_INVALIDA',
        }.get(status, 'ERROR_OPERACION'))

    # Si el endpoint ya informa el código en "error" (FECHA_PEDIDO_INVALIDA), se conserva.
    if not isinstance(body['error'], str):
        body['error'] = True
    body['message'] = str(body.get('message') or 'No se pudo completar la operación.')
    body.pop('detail', None)
    response.set_data(json.dumps(body, ensure_ascii=False))
    return response


def _client_ip() -> str:
    """IP real. X-Forwarded-For solo vale si lo agrego el IIS de este servidor."""
    if request.remote_addr not in ('127.0.0.1', '::1'):
        return request.remote_addr or ''
    last = request.headers.get('X-Forwarded-For', '').split(',')[-1].strip()
    match = re.match(r'^\[([^\]]+)\]|^([0-9.]+)(?::[0-9]+)?$', last)
    # Sin IP real no se limita: todos compartirian el mismo contador.
    return (match.group(1) or match.group(2)) if match else last


def _check_rate_limit(client_ip: str):
    started, count = _failures.get(client_ip, (0, 0))
    if client_ip and count >= MAX_FAILURES and time.monotonic() - started < FAILURE_WINDOW_SECONDS:
        raise AlfaGoError(429, 'DEMASIADOS_INTENTOS', 'Demasiados intentos. Esperá un minuto.')


def _register_failure(client_ip: str):
    if not client_ip:
        return
    now = time.monotonic()
    if len(_failures) > 1000:
        for key in [k for k, v in _failures.items() if now - v[0] >= FAILURE_WINDOW_SECONDS]:
            _failures.pop(key, None)
    started, count = _failures.get(client_ip, (now, 0))
    if now - started >= FAILURE_WINDOW_SECONDS:
        started, count = now, 0
    _failures[client_ip] = (started, count + 1)

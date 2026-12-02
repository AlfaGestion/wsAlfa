"""Login de Alfa GO: POST /api/alfago/v1/login, /login-sistema y /login-vendedor.

Crea las sesiones que despues valida functions/alfago_session.py en v2/v3.
Nunca se registran contraseñas ni tokens: en ALFAGO_SESIONES solo se guarda el hash.
Ver Docs/ALFAGO_AUTH.md.
"""
import hmac
import os
import re
import secrets
import time

from configs.customer_connection import connect_customer
from functions.alfago_session import (
    SYSTEM_CODE, AlfaGoError, _client_ip, _run, _same, authenticate_token,
    central_connection, find_seller, has_permission, has_session_seller_column, hash_token)
from functions.general_customer import decrypt_password

SESSION_DAYS = 30

# Se puede cambiar con la variable de entorno ALFACORE_URL.
DEFAULT_ALFACORE_URL = 'https://alfacentral.ddns.net'

# Credenciales invalidas por IP (por proceso de wfastcgi).
MAX_LOGIN_FAILURES = 20
LOGIN_FAILURE_WINDOW_SECONDS = 60
_login_failures = {}

_TOKEN = re.compile(r'^[0-9A-F]{64}$')
_BEARER = re.compile(r'^Bearer +([0-9A-Fa-f]{64})$')

_CENTRAL_USER_SQL = """
SELECT TOP (1)
    LTRIM(RTRIM(u.[user])) AS UserName,
    u.[password] AS Password,
    LTRIM(RTRIM(u.idcliente)) AS IdCliente,
    CAST(ISNULL(c.superadmin, 0) AS bit) AS SuperAdmin
FROM dbo.users u
LEFT JOIN dbo.clientes c ON c.idcliente = u.idcliente
WHERE LOWER(LTRIM(RTRIM(u.[user]))) = LOWER(LTRIM(RTRIM(?)))
ORDER BY u.id
"""

_BASES_SQL = """
SELECT b.id AS IdBase,
       LTRIM(RTRIM(b.idcliente)) AS IdCliente,
       ISNULL(b.nombre, '') AS Nombre,
       bc.VersionApi, bc.Ddns
FROM dbo.bases b
LEFT JOIN dbo.ALFAGO_BASE_CONFIG bc ON bc.IdBase = b.id
WHERE ? = 1
   OR UPPER(LTRIM(RTRIM(b.idcliente))) = UPPER(LTRIM(RTRIM(?)))
ORDER BY b.nombre, b.id
"""

_BASE_SQL = """
SELECT TOP (1)
       b.id AS IdBase,
       LTRIM(RTRIM(b.idcliente)) AS IdCliente,
       ISNULL(b.nombre, '') AS Nombre,
       b.dbserver, b.dbname, b.dbuser, b.dbpassword,
       ISNULL(c.nombre, '') AS NombreCliente,
       LTRIM(RTRIM(ISNULL(c.LicenciaPrincipal, ''))) AS LicenciaPrincipal,
       bc.IdBase AS ConfigIdBase, bc.Habilitado, bc.VersionApi, bc.Ddns,
       (SELECT TOP (1) cc.Habilitado FROM dbo.ALFAGO_CLIENTE_CONFIG cc
        WHERE UPPER(LTRIM(RTRIM(cc.IdCliente))) = UPPER(LTRIM(RTRIM(b.idcliente)))) AS ClienteHabilitado,
       (SELECT TOP (1) a.Activo FROM dbo.ALFAGO_ACCESO a
        WHERE UPPER(LTRIM(RTRIM(a.Email))) = UPPER(LTRIM(RTRIM(?)))
          AND a.IdBase = b.id) AS AccesoActivo
FROM dbo.bases b
LEFT JOIN dbo.clientes c ON c.idcliente = b.idcliente
LEFT JOIN dbo.ALFAGO_BASE_CONFIG bc ON bc.IdBase = b.id
WHERE b.id = ?
"""

_LOCAL_USER_BY_EMAIL_SQL = """
SELECT TOP (1)
    LTRIM(RTRIM(NOMBRE)) AS Usuario,
    LTRIM(RTRIM(ISNULL(IDVENDEDOR, ''))) AS IdVendedor
FROM dbo.TA_USUARIOS
WHERE UPPER(LTRIM(RTRIM(ISNULL(SISTEMA, '')))) = ?
  AND LOWER(LTRIM(RTRIM(ISNULL(email_de, '')))) = LOWER(LTRIM(RTRIM(?)))
  AND ISNULL(Activo, 1) = 1
  AND ISNULL(EsGrupo, 0) = 0
ORDER BY NOMBRE
"""

_LOCAL_USER_BY_NAME_SQL = """
SELECT TOP (1)
    LTRIM(RTRIM(NOMBRE)) AS Usuario,
    LTRIM(RTRIM(ISNULL(IDVENDEDOR, ''))) AS IdVendedor,
    LTRIM(RTRIM(ISNULL(PASSWORD, ''))) AS Password
FROM dbo.TA_USUARIOS
WHERE UPPER(LTRIM(RTRIM(ISNULL(SISTEMA, '')))) = ?
  AND UPPER(LTRIM(RTRIM(ISNULL(NOMBRE, '')))) = UPPER(LTRIM(RTRIM(?)))
  AND ISNULL(Activo, 1) = 1
  AND ISNULL(EsGrupo, 0) = 0
"""

_SELLER_PASSWORD_SQL = """
SELECT TOP (1)
    LTRIM(RTRIM(IdVendedor)) AS Id,
    LTRIM(RTRIM(ISNULL(Nombre, ''))) AS Nombre,
    LTRIM(RTRIM(ISNULL(clave, ''))) AS Clave
FROM dbo.V_TA_VENDEDORES
WHERE LTRIM(RTRIM(IdVendedor)) = LTRIM(RTRIM(?))
"""

_INSERT_SESSION_SQL = """
INSERT INTO dbo.ALFAGO_SESIONES (TokenHash, Email, IdCliente, IdBase, UsuarioLocal, ExpiraUtc)
OUTPUT INSERTED.ExpiraUtc
VALUES (?, ?, ?, ?, ?, DATEADD(DAY, ?, SYSUTCDATETIME()))
"""

_SET_SELLER_SQL = """
UPDATE dbo.ALFAGO_SESIONES SET IdVendedor = ?
WHERE Id = ? AND Revocada = 0 AND ExpiraUtc > SYSUTCDATETIME()
"""


class LoginError(AlfaGoError):
    def __init__(self, status: int, code: str, message: str, **extra):
        super().__init__(status, code, message)
        self.extra = extra

    def to_dict(self) -> dict:
        body = {'error': self.code, 'code': self.code, 'message': self.message,
                'status_code': self.status}
        body.update(self.extra)
        return body


def error_body(error: AlfaGoError) -> dict:
    """Formato de error del login: {"error": "CODIGO", "message": ...}."""
    if isinstance(error, LoginError):
        return error.to_dict()
    return {'error': error.code, 'code': error.code, 'message': error.message,
            'status_code': error.status}


def _invalid_request(message: str = 'La solicitud no tiene el formato esperado.') -> LoginError:
    return LoginError(400, 'SOLICITUD_INVALIDA', message)


def _invalid_credentials() -> LoginError:
    return LoginError(401, 'CREDENCIALES_INVALIDAS', 'El usuario o la contraseña no son correctos.')


def _invalid_system_credentials() -> LoginError:
    return LoginError(401, 'CREDENCIALES_SISTEMA_INVALIDAS',
                      'El usuario o la contraseña del sistema no son correctos.')


def _not_configured() -> LoginError:
    return LoginError(503, 'BASE_SIN_CONFIGURAR', 'La base no está configurada para Alfa GO.')


# Entrada

def _text(body: dict, key: str, max_length: int, required: bool = False) -> str:
    value = body.get(key)
    if value is None:
        value = ''
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        raise _invalid_request(f'El campo {key} no es válido.')
    value = str(value).strip()
    if len(value) > max_length:
        raise _invalid_request(f'El campo {key} no es válido.')
    if required and not value:
        raise _invalid_request(f'Falta el campo {key}.')
    return value


def _password(body: dict, key: str = 'password') -> str:
    value = body.get(key)
    # Sin strip: la contraseña se compara tal cual.
    if not isinstance(value, str) or not value or len(value) > 150:
        raise _invalid_request(f'Falta el campo {key}.')
    return value


def _id_base(body: dict, required: bool = False):
    value = body.get('idBase')
    if value is None or value == '':
        if required:
            raise _invalid_request('Falta el campo idBase.')
        return None
    if isinstance(value, bool) or not re.match(r'^[0-9]{1,9}$', str(value).strip(), re.ASCII):
        raise _invalid_request('El campo idBase no es válido.')
    return int(str(value).strip())


def _login_name(body: dict) -> str:
    """Se usa login si viene informado; si no, email."""
    login = _text(body, 'login', 200) or _text(body, 'email', 200)
    if not login:
        raise _invalid_request('Falta el campo login.')
    return login


def _equal(left: str, right: str) -> bool:
    return hmac.compare_digest(str(left or '').encode('utf-8'), str(right or '').encode('utf-8'))


# Limite de intentos

def _check_rate_limit(client_ip: str):
    started, count = _login_failures.get(client_ip, (0, 0))
    if client_ip and count >= MAX_LOGIN_FAILURES \
            and time.monotonic() - started < LOGIN_FAILURE_WINDOW_SECONDS:
        raise LoginError(429, 'DEMASIADOS_INTENTOS', 'Demasiados intentos. Esperá un minuto.')


def _register_failure(client_ip: str):
    if not client_ip:
        return
    now = time.monotonic()
    if len(_login_failures) > 1000:
        for key in [k for k, v in _login_failures.items() if now - v[0] >= LOGIN_FAILURE_WINDOW_SECONDS]:
            _login_failures.pop(key, None)
    started, count = _login_failures.get(client_ip, (now, 0))
    if now - started >= LOGIN_FAILURE_WINDOW_SECONDS:
        started, count = now, 0
    _login_failures[client_ip] = (started, count + 1)


def _guarded(action):
    """Aplica el limite por IP. Solo las credenciales invalidas suman intentos."""
    client_ip = _client_ip()
    _check_rate_limit(client_ip)
    try:
        return action()
    except LoginError as exc:
        if exc.code.startswith('CREDENCIALES_') or exc.code == 'SESION_INVALIDA':
            _register_failure(client_ip)
        raise
    except AlfaGoError as exc:
        if exc.code == 'SESION_INVALIDA':
            _register_failure(client_ip)
        raise


# Base central

def _central_user(cursor, login: str):
    return cursor.execute(_CENTRAL_USER_SQL, login).fetchone()


def _base_summary(row, with_client: bool = False) -> dict:
    data = {'idBase': row.IdBase}
    if with_client:
        data['idCliente'] = row.IdCliente or ''
    data.update({
        'nombre': row.Nombre or '',
        'versionApi': (row.VersionApi or '').strip() or None,
        'ddns': (row.Ddns or '').strip() or None,
    })
    return data


def _select_base(cursor, user, id_base):
    """Devuelve la base elegida, validada, o lanza LoginError."""
    if id_base is None:
        bases = cursor.execute(_BASES_SQL, 1 if user.SuperAdmin else 0, user.IdCliente or '').fetchall()
        if not bases:
            raise LoginError(403, 'BASE_NO_AUTORIZADA', 'El usuario no tiene bases asignadas.')
        if len(bases) > 1:
            raise LoginError(409, 'BASE_REQUIERE_SELECCION', 'Elegí la base en la que querés ingresar.',
                             email=user.UserName, superAdmin=bool(user.SuperAdmin),
                             bases=[_base_summary(b, with_client=True) for b in bases])
        id_base = bases[0].IdBase

    base = cursor.execute(_BASE_SQL, user.UserName, id_base).fetchone()
    # Una base inexistente responde igual que una ajena.
    if base is None or (not user.SuperAdmin and not _same(base.IdCliente, user.IdCliente)) \
            or not base.IdCliente:
        raise LoginError(403, 'BASE_NO_AUTORIZADA', 'La base no está autorizada para este usuario.')
    if base.ConfigIdBase is None:
        raise _not_configured()
    if not base.Habilitado:
        raise LoginError(403, 'BASE_NO_HABILITADA', 'Alfa GO no está habilitado para esta base.')
    # wsAlfa vuelve a exigir estas dos en cada pedido: sin ellas la sesion no serviria.
    if not base.ClienteHabilitado:
        raise LoginError(403, 'CLIENTE_NO_HABILITADO', 'Alfa GO no está habilitado para este cliente.')
    if not base.AccesoActivo:
        raise LoginError(403, 'ALFAGO_NO_HABILITADO', 'El usuario no tiene acceso activo a esta base.')
    if not base.dbserver or not base.dbname:
        raise _not_configured()
    return base


def _open_base(base):
    return connect_customer({'dbserver': base.dbserver, 'dbname': base.dbname,
                             'dbuser': base.dbuser or '', 'dbpassword': base.dbpassword or ''})


def _seller_json(seller):
    return {'idVendedor': seller.Id, 'nombre': seller.Nombre} if seller is not None else None


def _create_session(central, email: str, base, username: str) -> tuple:
    token = secrets.token_hex(32).upper()
    cursor = central.cursor()
    expires = cursor.execute(_INSERT_SESSION_SQL, hash_token(token), email, base.IdCliente,
                             base.IdBase, username, SESSION_DAYS).fetchone()[0]
    central.commit()
    return token, expires


def _alfacore(id_client: str, license_key: str, db_name: str) -> dict:
    """Datos para GET {url}/api/datos-cliente. Salen de ALFA_CENTRAL, nunca del pedido.

    Esa consulta no lleva ApiKey ni Authorization.
    """
    return {
        'url': (os.getenv('ALFACORE_URL') or DEFAULT_ALFACORE_URL).strip().rstrip('/'),
        'idCliente': (id_client or '').strip(),
        'licenciaPrincipal': (license_key or '').strip(),
        'nombreBase': (db_name or '').strip(),
    }


def _success(token: str, expires, email: str, username: str, id_client: str, client_name: str,
             seller, base_data: dict, alfacore: dict) -> dict:
    return {
        'accessToken': token,
        'tokenType': 'Bearer',
        'expiresAtUtc': expires.strftime('%Y-%m-%dT%H:%M:%SZ') if expires else None,
        'email': email,
        'usuario': username,
        'idCliente': id_client,
        'cliente': client_name or '',
        'vendedor': _seller_json(seller),
        'base': base_data,
        'alfacore': alfacore,
    }


def _finish_login(central, user, base, find_local_user) -> dict:
    """Valida el usuario local y el permiso, y crea la sesion."""
    connection = _open_base(base)
    try:
        cursor = connection.cursor()
        local = find_local_user(cursor)
        if not has_permission(cursor, local.Usuario):
            raise LoginError(403, 'PERMISO_ALFAGO_DENEGADO',
                             'El usuario no tiene habilitado Alfa GO en esta base.')
        seller = find_seller(cursor, local.IdVendedor)
    finally:
        connection.close()

    token, expires = _create_session(central, user.UserName, base, local.Usuario)
    return _success(token, expires, user.UserName, local.Usuario, base.IdCliente,
                    base.NombreCliente, seller, _base_summary(base),
                    _alfacore(base.IdCliente, base.LicenciaPrincipal, base.dbname))


# Endpoints

def login(body: dict) -> dict:
    login_name = _login_name(body)
    password = _password(body)
    id_base = _id_base(body)

    def action():
        central = central_connection()
        cursor = central.cursor()
        user = _central_user(cursor, login_name)
        # Se compara aunque no exista, para no revelarlo por el tiempo de respuesta.
        if not _equal(user.Password if user else '\0', password) or user is None:
            raise _invalid_credentials()

        base = _select_base(cursor, user, id_base)

        def local_user(customer):
            local = customer.execute(_LOCAL_USER_BY_EMAIL_SQL, SYSTEM_CODE, user.UserName).fetchone()
            if local is None:
                raise LoginError(401, 'USUARIO_REQUIERE_LOGIN_SISTEMA',
                                 'Este email no tiene un usuario asociado en esta base.',
                                 email=user.UserName, idBase=base.IdBase)
            return local

        return _finish_login(central, user, base, local_user)

    return _guarded(lambda: _run('login', action))


def login_system(body: dict) -> dict:
    login_name = _login_name(body)
    id_base = _id_base(body, required=True)
    username = _text(body, 'usuario', 100, required=True)
    password = _password(body)

    def action():
        central = central_connection()
        cursor = central.cursor()
        user = _central_user(cursor, login_name)
        if user is None:
            raise _invalid_credentials()

        base = _select_base(cursor, user, id_base)

        def local_user(customer):
            local = customer.execute(_LOCAL_USER_BY_NAME_SQL, SYSTEM_CODE, username).fetchone()
            try:
                stored = decrypt_password(local.Password) if local is not None else ''
            except (ValueError, TypeError):
                stored = ''
            if local is None or not stored or not _equal(stored, password):
                raise _invalid_system_credentials()
            return local

        return _finish_login(central, user, base, local_user)

    return _guarded(lambda: _run('login-sistema', action))


def login_seller(body: dict, authorization: str = '') -> dict:
    token = _text(body, 'accessToken', 100)
    if not token:
        match = _BEARER.match(authorization or '')
        token = match.group(1) if match else ''
    token = token.upper()
    id_base = _id_base(body, required=True)
    username = _text(body, 'usuario', 100, required=True)
    seller_id = _text(body, 'vendedor', 50, required=True)
    password = _password(body)

    def action():
        if not _TOKEN.match(token):
            raise LoginError(401, 'SESION_INVALIDA', 'La sesión no es válida o venció. Iniciá sesión nuevamente.')

        # Mismos controles que cada pedido de v2/v3: sesion, cliente, acceso, base,
        # usuario activo y permiso.
        session = authenticate_token(token)
        if not _same(session['id_base'], id_base) or not _same(session['username'], username):
            raise LoginError(401, 'SESION_INVALIDA', 'La sesión no corresponde a la base o al usuario indicado.')

        def check_seller():
            connection = connect_customer(session)
            try:
                return connection.cursor().execute(_SELLER_PASSWORD_SQL, seller_id).fetchone()
            finally:
                connection.close()

        seller = _run('base del cliente', check_seller)
        # Una clave vacia no habilita el ingreso.
        if seller is None or not seller.Clave or not _equal(seller.Clave, password):
            raise LoginError(401, 'CREDENCIALES_VENDEDOR_INVALIDAS',
                             'El vendedor o la contraseña no son correctos.')

        def save():
            central = central_connection()
            cursor = central.cursor()
            if not has_session_seller_column(cursor):
                raise LoginError(503, 'SERVICIO_NO_DISPONIBLE',
                                 'El ingreso de vendedor todavía no está disponible.')
            updated = cursor.execute(_SET_SELLER_SQL, seller.Id, session['id']).rowcount
            central.commit()
            return updated

        if _run('central', save) != 1:
            raise LoginError(401, 'SESION_INVALIDA', 'La sesión no es válida o venció. Iniciá sesión nuevamente.')

        base_data = {'idBase': session['id_base'], 'nombre': session['company_name'],
                     'versionApi': session.get('version_api'), 'ddns': session.get('ddns')}
        return _success(token, session['expires_utc'], session['email'], session['username'],
                        session['idcliente'], session['nombre'], seller, base_data,
                        _alfacore(session['idcliente'], session.get('licencia_principal'), session['dbname']))

    return _guarded(action)

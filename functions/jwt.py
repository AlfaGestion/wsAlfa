from jwt import encode, decode
from jwt import exceptions
# from os import getenv
from datetime import datetime, timedelta
# from flask import jsonify
from config import JWT_SECRET_KEY
from functions.responses import set_response

# HS256 necesita una clave de 32 bytes o mas. Sin ella la API no inicia.
if len(JWT_SECRET_KEY.encode('utf-8')) < 32:
    raise RuntimeError('Falta JWT_SECRET_KEY en .env o tiene menos de 32 caracteres.')

SECRET_KEY = JWT_SECRET_KEY

# El contenido de un JWT se puede leer sin la clave: no debe incluir secretos.
_SECRET_FIELDS = {'password', 'pass', 'pwd', 'clave', 'claveweb', 'contrasena', 'contraseña',
                  'dbpassword', 'token'}


def remove_secrets(data):
    if isinstance(data, dict):
        return {k: remove_secrets(v) for k, v in data.items()
                if str(k).lower() not in _SECRET_FIELDS}
    if isinstance(data, list):
        return [remove_secrets(v) for v in data]
    return data


def expire_date(days: int):
    now = datetime.now()
    new_date = now + timedelta(days)
    return new_date


def write_token(data: dict):
    token = encode(payload={**remove_secrets(data), "exp": expire_date(2)},
                   key=SECRET_KEY, algorithm="HS256")
    return token.encode("UTF-8")


def validate_token(token, output=False):
    try:
        if output:
            return True, decode(token, key=SECRET_KEY, algorithms=["HS256"])
        decode(token, key=SECRET_KEY, algorithms=["HS256"])
    except exceptions.DecodeError:

        # response = jsonify({"message": "Invalid Token"})
        # response.status_code = 401
        return False, set_response("Invalid Token", 401)
    except exceptions.ExpiredSignatureError:
        # response = jsonify({"message": "Token Expired"})
        # response.status_code = 401
        return False, set_response("Token Expired", 401)
    return True, ''

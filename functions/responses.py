import json

from flask import Response, jsonify


def set_response_old(message: str, status_code: int = 200):

    error = False

    if status_code == 200:
        error = False
    else:
        error = True

    response = jsonify(
        {"error": error, "message": message})

    response.status_code = status_code
    return response


def set_response(data: None, status_code: int = 200, message: str = ''):
    response = {
        'error': status_code != 200,
        'status_code': status_code,
        'message': message,
        'data': data
    }

    return response


def error_response(status_code: int, code: str, message: str) -> Response:
    """
    Error con su codigo HTTP real. Tambien sirve para abort(), que evita que
    MasterView lo convierta en 200.
    """
    body = {
        'error': True,
        'code': code,
        'message': message,
        'status_code': status_code,
        'data': None,
    }
    return Response(json.dumps(body, ensure_ascii=False), status=status_code,
                    mimetype='application/json')


def access_disabled() -> Response:
    return error_response(403, 'ACCESO_DESHABILITADO', 'Este acceso no está disponible.')

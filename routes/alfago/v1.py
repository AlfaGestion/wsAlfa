"""Alfa GO v1: /api/alfago/v1/login, /login-sistema y /login-vendedor.

La version va en la ruta porque /api/alfago/login ya la usa otro programa.
"""
from flask import Blueprint, jsonify, request

from functions import alfago_login
from functions.alfago_session import AlfaGoError

alfago_v1_bp = Blueprint('alfago_v1', __name__)


def _respond(action):
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        error = alfago_login.LoginError(400, 'SOLICITUD_INVALIDA', 'La solicitud no tiene el formato esperado.')
        return jsonify(alfago_login.error_body(error)), 400
    try:
        result = action(body)
    except AlfaGoError as error:
        return jsonify(alfago_login.error_body(error)), error.status
    response = jsonify(result)
    # La respuesta lleva el token.
    response.headers['Cache-Control'] = 'no-store'
    return response


@alfago_v1_bp.route('/login', methods=['POST'])
def login():
    return _respond(alfago_login.login)


@alfago_v1_bp.route('/login-sistema', methods=['POST'])
def login_system():
    return _respond(alfago_login.login_system)


@alfago_v1_bp.route('/login-vendedor', methods=['POST'])
def login_seller():
    return _respond(lambda body: alfago_login.login_seller(body, request.headers.get('Authorization', '')))

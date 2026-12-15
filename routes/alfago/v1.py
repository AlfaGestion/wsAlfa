"""Alfa GO v1: /api/alfago/v1/login, /login-sistema y /login-vendedor.

La version va en la ruta porque /api/alfago/login ya la usa otro programa.
"""
from flask import Blueprint, Response, jsonify, request

from functions import alfago_alfacore, alfago_customer, alfago_geocode, alfago_login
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


def _customer_response(action, status: int = 200):
    try:
        result = action(request.headers.get('Authorization', ''))
    except AlfaGoError as error:
        return jsonify(alfago_login.error_body(error)), error.status
    response = jsonify(result)
    response.status_code = status
    # El código sugerido cambia con cada alta.
    response.headers['Cache-Control'] = 'no-store'
    return response


@alfago_v1_bp.route('/next-cliente', methods=['GET'])
def next_customer_code():
    return _customer_response(alfago_customer.next_code)


@alfago_v1_bp.route('/datos-cliente', methods=['GET'])
def alfacore_customer_data():
    return _customer_response(alfago_alfacore.customer_data)


@alfago_v1_bp.route('/padron', methods=['GET'])
def alfacore_padron():
    # Mismo texto y código que /api/vb6/padron de AlfaCore. Los errores propios son JSON.
    try:
        text, status = alfago_alfacore.padron(request.headers.get('Authorization', ''), request.args)
    except AlfaGoError as error:
        return jsonify(alfago_login.error_body(error)), error.status
    response = Response(text, status=status, mimetype='text/plain')
    response.headers['Cache-Control'] = 'no-store'
    return response


@alfago_v1_bp.route('/comprobante-pdf', methods=['GET'])
def alfacore_voucher_pdf():
    # El PDF lo genera AlfaCore con la plantilla de la base. Los errores son JSON.
    try:
        content, filename = alfago_alfacore.voucher_pdf(request.headers.get('Authorization', ''), request.args)
    except AlfaGoError as error:
        return jsonify(alfago_login.error_body(error)), error.status
    response = Response(content, status=200, mimetype='application/pdf')
    response.headers['Content-Disposition'] = f'inline; filename="{filename}"'
    response.headers['Cache-Control'] = 'no-store'
    return response


@alfago_v1_bp.route('/geocode-cliente', methods=['POST'])
def geocode_customer():
    body = request.get_json(silent=True)
    return _customer_response(lambda authorization: alfago_geocode.geocode_customer(body, authorization))


@alfago_v1_bp.route('/create-cliente', methods=['POST'])
def create_customer():
    body = request.get_json(silent=True)
    return _customer_response(lambda authorization: alfago_customer.create(body, authorization), 201)

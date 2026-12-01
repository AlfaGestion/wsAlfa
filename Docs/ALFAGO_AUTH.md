# Autenticación Alfa GO en wsAlfa (v2 y v3)

Código: `functions/alfago_session.py`, llamado desde `MasterView.before_request`
(`routes/v2/master.py`). Pruebas: `tests/test_alfago_auth.py`.

## Token y hash

Fuente: AlfaCore, rama `main`, `src/AlfaCore/Services/AlfaGoAuthService.cs`,
método `CreateSessionAsync` (revisado el 01/12/2026, último cambio en el commit `5c6d6e97`).

```csharp
var token = Convert.ToHexString(RandomNumberGenerator.GetBytes(32));
var tokenHash = Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(token)));
```

- El token tiene 64 caracteres hexadecimales en mayúscula.
- `TokenHash` es el SHA-256 del **texto** del token en UTF-8, no de los 32 bytes
  originales. Se guarda en hexadecimal y mayúscula.
- La sesión dura 30 días (`ExpiraUtc`, en UTC). `Revocada = 1` la anula.
- Si AlfaCore cambia este algoritmo o el formato, hay que cambiarlo también en wsAlfa.

## Orden de validación

1. Se valida el JWT legacy. Si es válido, sigue como siempre y no se aplica ninguna
   regla de Alfa GO.
2. Si no es válido, la ruta pertenece a los 9 grupos y el token tiene el formato de
   Alfa GO, se valida la sesión en la base central.
3. En cualquier otro caso responde 401.

Grupos: `seller`, `category`, `family`, `customer`, `product`, `cashbox`, `service`,
`order` y `payment`. El token solo se lee del header `Authorization`.

Para Alfa GO, en este orden:

| Control | Origen |
|---|---|
| Sesión existente, vigente y no revocada | `ALFAGO_SESIONES` |
| El cliente coincide en la sesión, la base y el usuario central | `bases`, `users` |
| Cliente habilitado (si no tiene fila, no lo está) | `ALFAGO_CLIENTE_CONFIG` |
| Acceso activo para ese email y esa base | `ALFAGO_ACCESO` |
| Base habilitada | `ALFAGO_BASE_CONFIG` |
| Los headers `X-Alfa-*`, la URL y el JSON no contradicen la sesión | pedido |
| Los datos de entrada son válidos | pedido |
| Usuario activo y que no sea grupo, con `SISTEMA = 'CN000PR'` | `TA_USUARIOS` |
| Permiso `D015-WEB-ALFAGO` (ser administrador no lo reemplaza) | `ALFACORE_PERMISOS_WEB_EXPLICITOS` |
| Vendedor y nombre | `TA_USUARIOS.IDVENDEDOR`, `V_TA_VENDEDORES` |

La base del cliente se abre recién en el control de usuario. La sesión validada vale
solo para ese pedido. El token no se guarda ni se registra.

**Usuario:** se usa `ALFAGO_SESIONES.UsuarioLocal`. En `/login`, AlfaCore lo obtiene por
`email_de`; en `/login-sistema`, es el usuario cuya contraseña validó. La sesión no
guarda qué login se usó, así que no se vuelve a buscar por email: en `login-sistema`
podría corresponder a otra persona. Por eso, cambiar `email_de` no cierra las sesiones
abiertas. Para cortar el acceso hay que revocar la sesión, desactivar el acceso o el
usuario, o quitar el permiso.

## Vendedor

- Si se envía otro vendedor, responde 403. Si se omite o está vacío, se usa el de la sesión.
- `sellerName` se reemplaza siempre por el nombre de `V_TA_VENDEDORES`.
- Sin vendedor asignado se pueden leer los catálogos, pero no grabar ni buscar pedidos
  o cobranzas, ni enviar visitas.
- `GET seller/` devuelve solo el vendedor propio, con `clave` vacía.

Esto no filtra por vendedor los clientes, las cuentas corrientes, el detalle de
comprobantes ni la caja: se comparten dentro de la base, como con JWT.

## Errores

```json
{ "error": true, "code": "CODIGO_ERROR", "message": "Mensaje claro", "status_code": 403 }
```

| HTTP | `code` |
|---|---|
| 400 | `SOLICITUD_INVALIDA` |
| 401 | `SESION_INVALIDA`, `TOKEN_INVALIDO` |
| 403 | `CLIENTE_NO_AUTORIZADO`, `CLIENTE_NO_HABILITADO`, `ALFAGO_NO_HABILITADO`, `BASE_NO_AUTORIZADA`, `BASE_NO_HABILITADA`, `USUARIO_NO_AUTORIZADO`, `PERMISO_ALFAGO_DENEGADO`, `VENDEDOR_NO_AUTORIZADO`, `VENDEDOR_NO_ASIGNADO` |
| 404 | `NO_ENCONTRADO` (la ruta no existe) |
| 405 | `METODO_NO_PERMITIDO` |
| 429 | `DEMASIADOS_INTENTOS` |
| 500 | `ERROR_OPERACION` |
| 503 | `SERVICIO_NO_DISPONIBLE` (conviene reintentar sin cerrar la sesión) |

- `MasterView` responde siempre HTTP 200 y pone el error en el JSON. Eso se mantiene con
  JWT; con Alfa GO se envía el código HTTP real.
- Los endpoints usan 404 para cualquier falla de una operación. Con Alfa GO, esos casos
  responden 500.
- Excepción: si `payment/save` graba solo una parte, responde **HTTP 200** con
  `error: true`, `code: OPERACION_PARCIAL` y los IDs fallidos en `data`. La app debe
  reenviar **solo esos IDs** para no duplicar cobranzas.
- En los 9 grupos, los 401 con JWT mantienen `message` y `status_code`, y suman `error`
  y `code`.

## SQL

La validación de Alfa GO usa siempre parámetros. **Los endpoints legacy todavía
concatenan valores en el SQL.** Hasta migrarlos, los pedidos de Alfa GO tienen este filtro:

- Se rechazan las comillas simples. `POST v3/order` y `POST v3/seller/visits` las
  aceptan porque ya las escapan.
- Se validan los números que van sin comillas en el SQL: `amount`, `quantity`, `dto`,
  `bultos` y el `id` del archivo a borrar.
- Se descartan las listas y los objetos en campos que no los esperan.

El filtro no reemplaza a los parámetros ni protege los pedidos con JWT. Al agregar o
cambiar un endpoint de estos grupos, hay que usar parámetros o revisar el filtro.

## Límite de intentos

Cada proceso de FastCGI permite 60 tokens de Alfa GO inválidos por IP por minuto. El
contador se reinicia junto con la API. No cubre `/api/alfago/login` ni
`/api/alfago/login-sistema`, que están en AlfaCore.

## Pruebas

Las automáticas usan SQL simulado y no abren conexiones:

```powershell
C:\Python310\python.exe -m unittest tests.test_alfago_auth -v
```

Prueba real en Git Bash. El token no se muestra ni queda en el historial, y `curl` lo
lee por la entrada estándar para que no aparezca en la lista de procesos:

```bash
read -rsp "Token: " T; echo
probar() { printf 'header = "Authorization: Bearer %s"\n' "$T" | curl -sS -K - -o /dev/null -w '%{http_code}\n' "$@"; }
probar https://alfacentral.ddns.net/api/v2/category/
probar https://alfacentral.ddns.net/api/v3/category/
# Este POST solo consulta: no graba datos. El usuario debe tener vendedor.
probar -H 'Content-Type: application/json' -d '{}' https://alfacentral.ddns.net/api/v3/order/search
unset T
```

Los tres deben responder 200. Para ver el `code` de un error, quitar `-o /dev/null`;
la respuesta puede incluir datos del cliente, pero no el token.

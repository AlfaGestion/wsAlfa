# Autenticación Alfa GO en wsAlfa (v2 y v3)

Código: `functions/alfago_session.py`, llamado desde `MasterView.before_request`
(`routes/v2/master.py`). Pruebas: `tests/test_alfago_auth.py`.

## Login (`/api/alfago/v1`)

Código: `functions/alfago_login.py` y `routes/alfago/v1.py`. Pruebas: `tests/test_alfago_login.py`.
La versión va en la ruta porque `/api/alfago/login` ya la usa otro programa.

| Endpoint | Valida | Crea |
|---|---|---|
| `POST /api/alfago/v1/login` | `users` (login o email + contraseña), base, usuario local por `email_de` | sesión nueva |
| `POST /api/alfago/v1/login-sistema` | `users` (solo que exista), base, `TA_USUARIOS.NOMBRE` + contraseña legacy | sesión nueva |
| `POST /api/alfago/v1/login-vendedor` | sesión vigente de esa base y usuario, código y `clave` en `V_TA_VENDEDORES` | guarda `IdVendedor` en la sesión actual |

- **Bases:** un superadmin ve todas las de `dbo.bases`; el resto, solo las de su cliente. Sin
  `idBase` y con más de una, responde 409 `BASE_REQUIERE_SELECCION` con la lista y no crea token.
- **Controles de la base**, en orden: existe y es del cliente (salvo superadmin), tiene fila en
  `ALFAGO_BASE_CONFIG` (503 `BASE_SIN_CONFIGURAR`) y `Habilitado = 1`.
- **Lo único que se configura es la base**, en `ALFAGO_BASE_CONFIG`: si está habilitada y con qué
  `VersionApi` (se devuelve en `base.versionApi`). Cualquier usuario activo de una base habilitada
  puede entrar: no se usan `ALFAGO_ACCESO`, `ALFAGO_CLIENTE_CONFIG` ni el permiso `D015-WEB-ALFAGO`
  (desde el 14/12/2026).
- La sesión guarda como `IdCliente` al dueño de la base. Por eso un superadmin puede usar
  bases de otros clientes.
- `login-sistema` no pide la contraseña central: el email solo se usa para buscar las bases y el
  acceso. Los datos se leen con el usuario local, cuya contraseña sí se valida.
- `login-vendedor` necesita la columna `ALFAGO_SESIONES.IdVendedor`
  (`sql/alfago/ALFAGO_SESIONES_IdVendedor.sql`). Sin ella responde 503. Si la sesión tiene
  vendedor, wsAlfa usa ese; si no, el de `TA_USUARIOS.IDVENDEDOR`. Una `clave` vacía no habilita.
- Los errores del login tienen `error` con el código (`{"error": "CODIGO", "code": "CODIGO", "message": ...}`),
  como pide el contrato de la app.
- Cada proceso de FastCGI permite 20 credenciales inválidas por IP por minuto.

## Datos de AlfaCore (`/api/alfago/v1/datos-cliente`)

Código: `functions/alfago_alfacore.py`. Pruebas: `tests/test_alfago_alfacore.py`.

- El login devuelve `alfacore` (`url`, `idCliente`, `licenciaPrincipal`, `nombreBase`), leído de
  `bases` y `clientes` de ALFA_CENTRAL.
- La app no llama a AlfaCore directamente: `GET /api/alfago/v1/datos-cliente` con el token de Alfa GO.
  wsAlfa consulta `{url}/api/datos-cliente` con `X-Api-Key` = `ALFACORE_BACKUP_APIKEY` del `.env`.
  Así la clave, que también protege los backups, no llega a los celulares.
- `GET /api/alfago/v1/padron?cuit=…` o `?dni=…` (uno solo; acepta guiones y puntos) consulta
  `{url}/api/vb6/padron` con el mismo documento y la `licenciaPrincipal` de la sesión.
  Devuelve **texto plano, igual que AlfaCore**: en 200 una línea separada por `|`
  (`cuit|razón social|domicilio|…`); en 404 y 422 el mensaje de ARCA. Los errores propios
  (400, 401, 502) son JSON. El número buscado y el resultado no se registran.
- Si la clave no está en el `.env`, consulta sin ella y lo registra en el log. `datos-cliente`
  funciona sin clave; `vb6/padron` no (responde 502 `ALFACORE_NO_AUTORIZADO`).
- No usa `WS_PRODUCTINFO_API_KEY` (es sólo de productos e imágenes). La clave, el token y la licencia
  no se registran.
- Errores: 401 `NO_AUTORIZADO`, 404 `CLIENTE_ALFACORE_NO_ENCONTRADO`, 502 `ALFACORE_NO_AUTORIZADO`
  (AlfaCore rechazó la clave) o `ERROR_ALFACORE`, 503 `ALFACORE_SIN_CONFIGURAR` (base sin licencia).

### PDF de un comprobante (`/api/alfago/v1/comprobante-pdf`)

- `GET /api/alfago/v1/comprobante-pdf?tc=FC&idComprobante=000800030937A`
  (o `?comprobante=FC/000800030937A`). Responde `application/pdf`, `Content-Disposition: inline`.
- wsAlfa no arma el PDF: consulta `{url}/api/comprobantes/pdf?tc=…&idComprobante=…&licenciaPrincipal=…&nombreBase=…`
  con `X-Api-Key`. AlfaCore lo genera con `FacturaDocumentService.GeneratePdfAsync`, es decir
  con la plantilla de `CORE_DocumentTemplate` (por tipo de documento y unidad de negocio) y el mismo
  renderizador que la vista previa del diseñador. Así no hay plantillas duplicadas.
- **Contrato que tiene que cumplir AlfaCore:** 200 con el PDF (empieza con `%PDF`), 404 si el
  comprobante no existe en `V_MV_Cpte`, 400 si los datos son inválidos, 401/403 si la clave no es válida.
- Errores propios (JSON): 400 `SOLICITUD_INVALIDA`, 401 `NO_AUTORIZADO`, 404 `COMPROBANTE_NO_ENCONTRADO`,
  502 `ALFACORE_NO_AUTORIZADO` o `ERROR_ALFACORE` (también si la respuesta no es un PDF),
  503 `ALFACORE_SIN_CONFIGURAR`. Espera hasta 60 segundos.
- Como el resto de los comprobantes, no se filtra por vendedor: se comparte dentro de la base.

## Alta de clientes (`/api/alfago/v1`)

Código: `functions/alfago_customer.py`. Pruebas: `tests/test_alfago_customer.py`.

- Ambos exigen `Authorization: Bearer <token>` y hacen los mismos controles que un pedido de v2/v3.
  Base, cliente, usuario y vendedor salen de la sesión; lo que mande la app se ignora.
- `GET next-cliente` devuelve `MAX(CODIGO) + 1` de `MA_CUENTAS` entre los códigos `11201####`,
  como `sp_web_altaCliente`. Sólo sugiere: no reserva. Si el rango llegó a `112019999`, ofrece el
  primer hueco libre; si no hay, responde 409 `SIN_CODIGOS_DISPONIBLES`.
- `POST create-cliente` exige `codigo` (9 dígitos, empieza con `11201`), `name` y `cuit`. Inserta en
  `MA_CUENTAS` y `MA_CUENTASADIC` con los mismos valores que `sp_web_altaCliente`, en una transacción.
  No usa el procedimiento: con código informado, el procedimiento actualiza en lugar de crear.
- La restricción única es la clave primaria `CODIGO` de las dos tablas: cada base tiene su propia
  base de datos, así que equivale a `idBase + codigo`. La verificación toma `UPDLOCK, HOLDLOCK`
  sobre el código: una segunda alta simultánea espera y recibe 409 `CLIENTE_CODIGO_OCUPADO`.
- `tc_default` se acepta pero no se guarda: `MA_CUENTASADIC` no tiene una columna para eso.
- Errores: 400 `DATOS_CLIENTE_INVALIDOS`, 401 `NO_AUTORIZADO`, 409 `CLIENTE_CODIGO_OCUPADO`,
  500 `ERROR_CREAR_CLIENTE` / `ERROR_OBTENER_CODIGO`. Los 403 y 503 de la sesión se mantienen.
- Se registra cada pedido (usuario, idBase, vendedor, código y resultado) en el log del cliente.

## Geocodificación (`POST /api/alfago/v1/geocode-cliente`)

Código: `functions/alfago_geocode.py`. Pruebas: `tests/test_alfago_geocode.py`.

- Exige `Authorization: Bearer <token>`. Sólo consulta: no guarda nada; la app decide si actualiza.
- Proveedor, en el `.env` del servidor: con `ALFAGO_GEOCODER_API_KEY` usa Google Geocoding
  (`components=country:AR`); sin clave usa Nominatim (OpenStreetMap), con una consulta por segundo
  como máximo. `ALFAGO_GEOCODER=google|nominatim` fuerza uno. Las respuestas se cachean 24 h.
- Exige `calle` y `localidad` o `provincia`. Rechaza (404) resultados 0,0, fuera de Argentina, que
  sólo ubiquen la localidad o que estén en otra localidad (calles homónimas de otro pueblo).
- Con `latitudActual`/`longitudActual` calcula la distancia: hasta 500 m `coordenadasConfiables`
  es `true`. Sin coordenadas es `true` y `distanciaMetros` es `null`; si llegan 0,0 es `false`.
- Errores: 400 `DIRECCION_INVALIDA` / `COORDENADAS_INVALIDAS`, 401 `NO_AUTORIZADO`,
  404 `DIRECCION_NO_ENCONTRADA`, 502 `GEOCODIFICADOR_NO_DISPONIBLE`.
- El log lleva el código de cliente y el resultado; nunca la dirección, las coordenadas ni el token.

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
| El cliente coincide en la sesión, la base y el usuario central (salvo superadmin) | `bases`, `users`, `clientes` |
| Base habilitada | `ALFAGO_BASE_CONFIG` |
| Los headers `X-Alfa-*`, la URL y el JSON no contradicen la sesión | pedido |
| Los datos de entrada son válidos | pedido |
| Usuario activo y que no sea grupo, con `SISTEMA = 'CN000PR'` | `TA_USUARIOS` |
| Vendedor y nombre | `TA_USUARIOS.IDVENDEDOR`, `V_TA_VENDEDORES` |

La base del cliente se abre recién en el control de usuario. La sesión validada vale
solo para ese pedido. El token no se guarda ni se registra.

**Usuario:** se usa `ALFAGO_SESIONES.UsuarioLocal`. En `/login` se obtiene por
`email_de`; en `/login-sistema`, es el usuario cuya contraseña validó. La sesión no
guarda qué login se usó, así que no se vuelve a buscar por email: en `login-sistema`
podría corresponder a otra persona. Por eso, cambiar `email_de` no cierra las sesiones
abiertas. Para cortar el acceso hay que revocar la sesión, desactivar el usuario o
deshabilitar la base (esto último corta todas las sesiones de esa base).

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
| 403 | `CLIENTE_NO_AUTORIZADO`, `BASE_NO_AUTORIZADA`, `BASE_NO_HABILITADA`, `USUARIO_NO_AUTORIZADO`, `VENDEDOR_NO_AUTORIZADO`, `VENDEDOR_NO_ASIGNADO` |
| 404 | `NO_ENCONTRADO` (la ruta no existe) |
| 405 | `METODO_NO_PERMITIDO` |
| 429 | `DEMASIADOS_INTENTOS` |
| 500 | `ERROR_OPERACION` |
| 503 | `SERVICIO_NO_DISPONIBLE` (conviene reintentar sin cerrar la sesión), `BASE_NO_DISPONIBLE` (no conecta con el SQL Server de la base: apagado, sin VPN o sin servicio) |

`BASE_NO_DISPONIBLE` sale del login, `login-vendedor`, cada pedido v2/v3 y el alta de clientes.
El log `LOG_ALFAGO_<fecha>.log` registra idBase, servidor, base y SQLSTATE (`08001` = el servidor no responde).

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
contador se reinicia junto con la API. El login tiene su propio límite (ver arriba).

## Pruebas

Las automáticas usan SQL simulado y no abren conexiones:

```powershell
C:\Python310\python.exe -m unittest tests.test_alfago_auth tests.test_alfago_login -v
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

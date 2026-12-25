# PrestaMeDios — Backend

API REST del sistema de préstamos de equipamiento y reservas de espacios del **Laboratorio de Medios Audiovisuales (LMA)** del ICSE — Universidad Nacional de Tierra del Fuego (UNTDF), para las sedes **Ushuaia** y **Río Grande**.

| | |
| --- | --- |
| **Requisitos (ERS IEEE 830)** | [`docs/ERS.md` en el repositorio de documentación](https://github.com/PrestaMeDios-org/Docs-PrestaMeDios/blob/main/docs/ERS.md) |
| **Documentación interactiva** | `http://localhost:8000/docs` (Swagger) · `/redoc` |
| **Frontend** | [`Frontend-PrestaMeDios`](https://github.com/PrestaMeDios-org/Frontend-PrestaMeDios) |
| **Stack** | Python 3.11+ · FastAPI · Pydantic v2 · SQLAlchemy 2.0 async · PostgreSQL 15+ · Alembic |

---

## Contenido

1. [Arquitectura](#arquitectura)
2. [Requisitos previos](#requisitos-previos)
3. [Instalación y puesta en marcha](#instalación-y-puesta-en-marcha)
   - [Con Docker](#con-docker)
4. [Variables de entorno](#variables-de-entorno)
5. [Autenticación](#autenticación)
6. [Endpoints](#endpoints)
7. [Tests](#tests)
8. [Migraciones](#migraciones)
9. [Estructura del proyecto](#estructura-del-proyecto)
10. [Flujo de trabajo](#flujo-de-trabajo)
11. [Equipo](#equipo)

---

## Arquitectura

**Monolito modular por dominio, API-First.** Cada dominio de negocio vive en `app/modules/<dominio>/` con sus modelos, esquemas, servicios y router; los elementos transversales (configuración, seguridad, errores, enums) viven en `app/core/`. El contrato OpenAPI generado por FastAPI lo consumen el frontend React y, a futuro, el asistente IA (que nunca accede directamente a la base de datos).

Las invariantes críticas se garantizan en PostgreSQL: unicidad, `CHECK`, claves foráneas y restricciones de exclusión `GIST` que impiden solapar reservas aprobadas.

| Módulo | Prefijo | Requisitos | Estado |
| --- | --- | --- | --- |
| `users` | `/api/v1/auth`, `/api/v1/users` | USR-01, USR-02, USR-03, USR-04, USR-05, USR-09, GLO-01 (con la delegación temporal) | Implementado |
| `notes` | `/api/v1/notes` | GLO-05 | Implementado (SPEC-14 Fase A) |
| `audit` | `/api/v1/audit` | USR-08 | Implementado (SPEC-14 Fase C) para cuentas, sanciones, delegaciones y parámetros; faltan las fuentes de `loans` y `spaces` |
| `config` | `/api/v1/config` | GLO-03 | Implementado |
| `files` | `/api/v1/files` | PRE-05 (aval), USR-03 (foto) | Implementado (SPEC-03 Fase B2) |
| `inventory` | `/api/v1/inventory` | PRE-01, PRE-02, PRE-12, PRE-14, PRE-19 | Implementado |
| `spaces` | `/api/v1/spaces` | RES-01…RES-05, GLO-02, GLO-04 | Implementado |
| `loans` | `/api/v1/loans` | PRE-03…PRE-11, PRE-13, PRE-15…PRE-18, PRE-20 | SPEC-05 Fases 1 a 3: reglas con el horario de la sede, solicitud con aval, "mis órdenes", bandeja (con `situacion` para el mostrador), aprobar con unidades, rechazar, cancelar, y en el mostrador entregar, recibir la devolución (con pase a mantenimiento si vuelve dañada) y cancelación forzada por línea (`PATCH /ordenes/{id}/detalles/{detalle_id}/estado`). La renovación responde `501`; faltan el no retiro, el calendario maestro y el panel docente |
| `notifications` | `/api/v1/notifications` | NOV-01…NOV-04 | Comunicados con portada elegible (SPEC-06 Fase A y §15), notificaciones personales con la campanita (Fase B) y correo de los avisos con alertas de vencimiento (Fase C; usa `users.emails_por_ids` y `loans.lineas_entregadas_hasta`, pedidas en C-N08 y C-N09) |
| `assistant` | — | IA-01…IA-03 | Pendiente |

**Roles:** `SUPERADMIN` (ambas sedes) · `ADMIN_LOCAL` (una sede) · `DOCENTE` · `ESTUDIANTE`. Los usuarios sólo operan sobre los recursos de su sede, excepto el Superadministrador.

**Seguridad transversal.** Todos los endpoints, salvo registro, login, recuperación de contraseña, `/health` y `/health/db`, requieren sesión. El solicitante de una reserva es siempre el usuario autenticado; los recursos creados por un administrador local reciben su sede automáticamente; un recurso de otra sede se responde como inexistente (`404`). Las cuentas creadas o restablecidas por un administrador deben cambiar la contraseña antes de operar (`403 CAMBIO_PASSWORD_REQUERIDO`). Ninguna respuesta de `/api/` se guarda en caché: llevan `Cache-Control: no-store`, para que el navegador no le muestre a una pestaña los datos de otro usuario (SPEC-12).

**API pública de `users` para otros módulos.** `app.modules.users.service.datos_publicos_por_ids(db, ids)` devuelve `{id: DatosPublicosUsuario(id, nombre, apellido)}` en una sola consulta, para mostrar al solicitante en `spaces` y `loans` sin importar el modelo `Usuario` (SPEC-03 Fase A). No filtra por sede ni por estado: quien la llama sólo pasa ids que ya puede mostrar, y nunca la usa para exponer identidades en la disponibilidad.

**Sanciones (USR-09, SPEC-13 Fase A).** Los administradores registran llamados de atención con motivo. Al acumular `sanciones.llamados_por_falta` llamados pendientes (3) se crea una falta, y romper o perder un equipo es una falta directa, sin llamados previos. Al llegar a `sanciones.faltas_para_suspension` faltas vigentes (2) la cuenta se suspende sola por `sanciones.dias_suspension` días (30); con una falta, el administrador también puede suspender. Las faltas cuentan durante el año calendario en que se crearon (hora del laboratorio): el 1 de enero el contador arranca de cero, pero los llamados pendientes y las suspensiones siguen. Una falta directa vigente se puede anular con motivo. Las cantidades son parámetros de `config` (GLO-03). Cada llamado, falta y suspensión se avisa al estudiante por la campanita y por correo. La suspensión usa el estado `SUSPENDIDO` de siempre y queda en `usuarios_historial_estado` con `origen = 'USR-09'`. Para otros módulos, `app.modules.users.service.registrar_llamado_de_atencion(db, usuario_id, motivo=…, orden_id=…, registrado_por_id=…)` registra un llamado en la transacción de quien llama, sin `commit` (C20 de SPEC-05); `registrar_falta_directa(…)`, con los mismos argumentos y el mismo contrato, registra una rotura o pérdida, y `semaforos_por_ids(db, ids)` devuelve el color (`verde`, `amarillo`, `rojo`) de cada estudiante, sin motivos ni cantidades (PRE-20).

**Anotaciones (GLO-05, SPEC-14 Fase A).** Los administradores escriben notas con título, contenido y hasta 10 etiquetas. Una nota es personal (sólo la ve su autor, ni siquiera el Superadministrador) o del equipo (la ven los administradores con jurisdicción sobre su sede; las del Superadministrador pueden ser de ambas sedes). Sólo el autor la edita, con bloqueo optimista por `version` (`409 CONFLICTO_VERSION`); no se borran, se archivan, y el Superadministrador también puede archivar una nota del equipo ajena. Una nota que no se puede ver responde `404 NOTA_NO_ENCONTRADA`.

**Delegación del Superadministrador (GLO-01, SPEC-13 Fase B).** Un Superadministrador titular puede delegar su rol en un Administrador Local hasta una fecha, de a lo sumo `delegacion.max_dias` días (90). Mientras dura, el delegado **es** `SUPERADMIN` sin sede en la base, así que todos los módulos lo tratan igual; al vencer o al revocarse vuelve a `ADMIN_LOCAL` con su sede original. Empezar y terminar cierran sus sesiones. El vencimiento se aplica en el primer pedido del delegado (`401 TOKEN_REVOCADO`), en el login y en `procesar-sanciones`. El delegado no puede delegar ni revocar, cambiar roles hacia o desde `SUPERADMIN`, cambiar el estado de un `SUPERADMIN`, editar los datos de otra cuenta `SUPERADMIN` (correo y contraseña incluidos), dar de alta cuentas `SUPERADMIN` ni editar `delegacion.*`; `ULTIMO_SUPERADMIN` cuenta sólo titulares. `/auth/me` y las respuestas con token suman `delegacion: {vence_en, delegante}` para el aviso del frontend.

**API pública de `notifications` para otros módulos (SPEC-06 §6).** `loans` y `spaces` avisan a un usuario con `await crear_notificacion(db, usuario_id, TipoNotificacion.<TIPO>, datos, referencia=ReferenciaNotificacion(modulo="loans", id=orden.id))`, o a varios con `crear_notificaciones(db, ids, …)`. Las dos agregan la notificación a la transacción de quien llama y **no hacen `commit`**: si el llamador deshace su cambio, el aviso también se deshace. `datos` lleva exactamente las claves de la plantilla del tipo (`app/modules/notifications/plantillas.py`), como texto y con las fechas ya formateadas; si falta o sobra una clave, lanza `ValueError` antes de guardar nada.

```python
from app.modules.notifications.enums import TipoNotificacion
from app.modules.notifications.schemas import ReferenciaNotificacion
from app.modules.notifications.service import crear_notificacion

await crear_notificacion(
    db,
    orden.solicitante_id,
    TipoNotificacion.ORDEN_HORARIO_AJUSTADO,
    {"numero_orden": str(orden.id), "retiro": "12/11 10:00", "devolucion": "14/11 15:00"},
    referencia=ReferenciaNotificacion(modulo="loans", id=orden.id),
)
```

**Correo de los avisos (SPEC-06 Fase C).** Con `por_correo=True` la notificación queda con el correo pendiente; lo envía después `enviar-correos`, nunca dentro de la transacción. Con `unica=True` (exige `referencia`) no se repite un aviso del mismo usuario, tipo y referencia. Tipos de la Fase C: `PRESTAMO_POR_VENCER`, `LLAMADO_ATENCION`, `SANCION_FALTA`, `SANCION_SUSPENSION`, `DELEGACION_INICIADA` y `DELEGACION_FINALIZADA` (claves en `app/modules/notifications/plantillas.py`).

**API pública de `inventory` para otros módulos** (`app/modules/inventory/service.py`, SPEC-04 §6). Ninguna función hace `commit`: la transacción es de quien llama. `unidades_asignables` y `unidad_es_asignable` (unidades `disponible` de la sede, de un ítem activo); `marcar_unidad_prestada`, `liberar_unidad` y `marcar_unidad_mantenimiento` (entrega, devolución y devolución con daño; se pueden encadenar en una transacción); `bloquear_unidad` (`SELECT … FOR UPDATE`; quien llama sólo lee la unidad, y bloquea varias en orden ascendente de id), y `datos_equipamiento_por_ids` (plazo, alta gama y nombre por lote). `inventory/service.py` no importa `loans`: sólo `inventory/disponibilidad.py` usa `loans.ocupacion_de_unidades`.

**Archivos (SPEC-03 Fase B2).** La foto de perfil y el PDF de aval de los pedidos de alta gama (la resolución del Consejo) se guardan en PostgreSQL: metadatos en `archivos` y bytes en `archivos_contenido`. El tipo se decide por los primeros bytes, no por la extensión; la foto se vuelve a codificar como JPEG de hasta 512 px sin metadatos (se pierde la ubicación del EXIF). La descarga responde `404` a quien no tiene permiso: el propietario, los administradores con jurisdicción y el Superadministrador. API pública para `loans` en `app.modules.files.service`: `vincular_archivo` (en la transacción de la orden, sin `commit`), `abrir_archivo` (sin control de acceso: lo hace quien llama) y `respuesta_descarga` (encabezados de seguridad comunes).

---

## Requisitos previos

- **Python 3.11 o superior** (validado con 3.12).
- **PostgreSQL 15 o superior** con la extensión `btree_gist` disponible (incluida en `postgresql-contrib`).
- Un usuario de PostgreSQL con permiso para crear bases (para los tests).

---

## Instalación y puesta en marcha

```bash
# 1. Entorno virtual y dependencias
python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
                                     # Si tira el error about_Execution_Policies en Windows usa el comando: Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope Process
pip install -r requirements-dev.txt  # incluye requirements.txt + herramientas de test

# 2. Configuración
cp .env.example .env                 # completar DATABASE_URL y JWT_SECRET_KEY
python -c "import secrets; print(secrets.token_urlsafe(48))"   # genera un JWT_SECRET_KEY

# 3. Base de datos
createdb prestamedios                # o desde psql: CREATE DATABASE prestamedios;
alembic upgrade head                 # crea tablas, tipos, restricciones y parámetros semilla

# 4. Superadministrador inicial (comando de una línea; pide la contraseña por consola)
#    El teléfono es obligatorio en toda cuenta nueva (USR-05, SPEC-09)
python -m app.modules.users.cli crear-superadmin --email natalia.ader@untdf.edu.ar --nombre Natalia --apellido Ader --dni 30111222 --telefono "+54 2901 555123"

# 5. Servidor de desarrollo
uvicorn app.main:app --reload        # http://localhost:8000
```

> La aplicación **no arranca** si falta `JWT_SECRET_KEY` o tiene menos de 32 caracteres.

### Con Docker

Alternativa al camino manual (SPEC-11, Fase A): sólo hace falta Docker con Compose v2. Levanta PostgreSQL 16, corre las migraciones, deja la API con recarga en caliente y un buzón de correo de prueba (Mailpit).

```bash
cp .env.example .env           # completar JWT_SECRET_KEY y POSTGRES_PASSWORD
docker compose up              # API en http://localhost:8000 · correos en http://localhost:8025
```

- `DATABASE_URL`, `TEST_DATABASE_URL` y el SMTP se fijan en `compose.yaml` para apuntar a los contenedores: los valores de `.env` para el camino manual no molestan.
- El código de `app/`, `alembic/` y `tests/` está montado: los cambios recargan la API sin reconstruir. Si cambia `requirements*.txt`, `docker compose up --build`.
- Tests: `docker compose exec api pytest -q` (usa la base `prestamedios_test`, creada al iniciar el volumen).
- Migración nueva: `docker compose run --rm migrate`. Superadministrador: `docker compose exec api python -m app.modules.users.cli crear-superadmin …`.
- Puertos ocupados en el host: `POSTGRES_PUERTO_HOST`, `API_PUERTO_HOST` y `MAILPIT_PUERTO_HOST` en `.env` (por defecto 5432, 8000 y 8025).
- Borrar todo, base incluida: `docker compose down -v`.

La imagen de producción es `docker build --target final .` (corre como usuario sin privilegios y no contiene secretos ni tests).

### Producción

La pila de producción (SPEC-11, Fase C) está en `compose.prod.yaml`: PostgreSQL, API, frontend con nginx (desde el clon hermano `../Frontend-PrestaMeDios`), tareas programadas y el túnel de Cloudflare, sin puertos publicados. Las variables van en `.env` a partir de [`deploy/.env.prod.example`](deploy/.env.prod.example). En `deploy/`:

| Archivo | Para qué |
| --- | --- |
| `instalar.sh` | Prepara una Ubuntu Server 24.04 limpia (Docker, usuario, clones en un tag) |
| `actualizar.sh <tag>` | Copia previa, código del tag, build, migraciones y reinicio; si la migración falla, no reinicia |
| `backup.sh` | Copia diaria cifrada con `age`, local y externa con `rclone` (la corre el contenedor `tareas`) |
| `restaurar.sh <copia> <clave>` | Restaura una copia en una base nueva sin tocar la que está en uso |
| `crontab`, `latido.sh` | Tareas programadas y aviso al monitoreo |
| `compose.prueba-local.yaml` | Probar la pila de producción en una máquina propia (publica `web` en `127.0.0.1:8080`, sin túnel) |

La guía completa de instalación y operación está en el repo de documentación (`docs/instalacion.md` y `docs/operacion.md`).

---

## Variables de entorno

Definidas en `.env` (ver [`.env.example`](.env.example)). **Nunca versionar `.env`.**

| Variable | Obligatoria | Default | Descripción |
| --- | --- | --- | --- |
| `DATABASE_URL` | Sí | — | `postgresql+asyncpg://usuario:clave@localhost:5432/prestamedios` |
| `JWT_SECRET_KEY` | Sí | — | Secreto de firma de tokens (≥ 32 caracteres) |
| `JWT_ACCESS_TOKEN_EXPIRE_MINUTES` | No | `30` | Vida del token de acceso; el frontend lo renueva mientras haya actividad |
| `JWT_SESION_MAX_HORAS` | No | `8` | Tope de una sesión desde el login: pasado ese tiempo no se renueva y hay que volver a iniciar sesión |
| `CORS_ORIGINS` | No | `http://localhost:8443` | Orígenes permitidos, separados por coma |
| `TEST_DATABASE_URL` | Sólo tests | — | Base dedicada; su nombre debe contener `test` |
| `ENTORNO` | No | `desarrollo` | `produccion` apaga `/docs`, `/redoc` y `/openapi.json`, y no deja arrancar con `localhost` en `FRONTEND_URL` o `CORS_ORIGINS` ni con `EMAIL_BACKEND=memoria` (SPEC-11) |
| `FORWARDED_ALLOW_IPS` | No | `127.0.0.1` | Proxies de confianza (IPs o redes CIDR) cuya `X-Forwarded-For` se usa como IP del cliente, p. ej. para el límite por IP de la recuperación. En producción, la IP de nginx |
| `EMAIL_LIMITE_DIARIO` | No | sin límite | Tope de correos por día (plan gratuito del proveedor). Al llegar, `enviar_correo` lanza `ErrorEnvioCorreo` con `motivo="limite_diario"` sin enviar |
| `BOOTSTRAP_SUPERADMIN_PASSWORD` | No | — | Contraseña para el CLI sin prompt interactivo |
| `ARCHIVO_FOTO_MAX_MB` · `ARCHIVO_PDF_MAX_MB` | No | `2` · `10` | Tamaño máximo de la foto de perfil y del PDF de aval |
| `ARCHIVO_HUERFANO_HORAS` | No | `24` | Antigüedad desde la que `limpiar-huerfanos` borra los archivos sin vincular |
| `ARCHIVO_MAX_PENDIENTES` | No | `5` | Archivos sin vincular por usuario (el siguiente responde `409`) |
| `EMAIL_BACKEND` | No | `smtp` | `smtp` o `memoria` (los tests usan siempre `memoria`) |
| `SMTP_HOST` · `SMTP_PORT` | No | `localhost` · `1025` | Servidor de correo (Mailpit en desarrollo) |
| `SMTP_USER` · `SMTP_PASSWORD` | No | — | Credenciales SMTP (sólo en `.env`) |
| `SMTP_TLS` | No | `starttls` | `starttls`, `ssl` o `ninguno` (Mailpit: `ninguno`) |
| `EMAIL_FROM` | No | `PrestaMeDios <no-responder@localhost>` | Remitente |
| `FRONTEND_URL` | No | `http://localhost:8443` | Base de los enlaces de los correos |
| `RECUPERACION_VIGENCIA_MINUTOS` | No | `30` | Vida del enlace de recuperación de contraseña |
| `RECUPERACION_MAX_POR_EMAIL_HORA` · `RECUPERACION_MAX_POR_IP_HORA` | No | `3` · `20` | Pedidos de recuperación por hora (el siguiente responde `429`) |

Fechas y horas de reservas se interpretan en la zona del laboratorio, `America/Argentina/Ushuaia` (dependencia `tzdata`).

Las **reglas operativas** del laboratorio (plazos de préstamo, horario, anticipación mínima, tolerancias) no son variables de entorno: se administran desde el Panel de Parámetros Globales (`/api/v1/config/parametros`) y se siembran con las migraciones `0005` y `0017`.

**Horario y correo de contacto por sede (SPEC-09 Fase A).** Cada sede tiene su horario y su correo de contacto: `horario.<sede>.apertura`, `horario.<sede>.cierre` y `contacto.<sede>.email`, con `<sede>` igual a `ushuaia` o `rio_grande`. Los otros módulos los leen con `app.modules.config.service.datos_de_sede(db, sede)` o `datos_de_sedes(db)`, que devuelven `DatosSede(sede, horario_apertura, horario_cierre, correo_contacto)` en una sola consulta y sin `commit` (`correo_contacto` es `None` mientras no se configure). El frontend usa `GET /api/v1/config/sedes`. Las claves globales `horario.apertura` y `horario.cierre` quedan obsoletas y no editables, y se borran cuando `spaces`, `loans` y el portal lean el horario de cada sede (DT-33).

**Días hábiles (SPEC-15, GLO-03, PRE-06).** `config` guarda feriados, asuetos y cierres por sede. Los otros módulos los leen desde `app.modules.config.calendario`: `dia_no_habil(db, sede, dia)` devuelve el motivo o `None`; `dias_no_habiles(db, sede, desde, hasta)`, un diccionario `fecha → motivo`; `siguiente_dia_habil(db, sede, dia)`, la primera fecha hábil posterior. No hacen `commit` y emiten a lo sumo dos consultas. Los sábados y domingos no son hábiles salvo que `atencion.fines_de_semana` sea verdadero (migración `0030`). **`loans` todavía no aplica la regla** (CD-01 de SPEC-15).

**Auditoría (SPEC-14 Fase C, USR-08).** `audit` no tiene tablas: une lo que cada módulo devuelve con su función `movimientos(db, *, sedes, desde, hasta, persona_id=None, antes_de=None, limite=50)`, según el contrato de `app/core/auditoria.py`. Para sumar `loans` o `spaces` alcanza con definir esa función en su `service.py`: `audit` la encuentra sola y deja de informar el módulo en `fuentes_pendientes`. El `resumen` de un movimiento nunca lleva DNI, email, teléfono ni contraseñas. El rango máximo de una consulta es el parámetro `auditoria.max_dias_consulta` (90 días, migración `0028`).

---

## Autenticación

JWT (`HS256`) en el header `Authorization: Bearer <token>`. Las contraseñas se almacenan con Argon2id.

```bash
# Registro (la cuenta queda "Pendiente en aprobación" hasta que un administrador la valida)
curl -X POST localhost:8000/api/v1/auth/register -H 'Content-Type: application/json' -d '{
  "email": "lucia@untdf.edu.ar", "password": "Camara2026!", "nombre": "Lucía",
  "apellido": "Pérez", "dni": "40123456", "rol": "ESTUDIANTE", "sede": "Ushuaia"}'

# Inicio de sesión
curl -X POST localhost:8000/api/v1/auth/login -H 'Content-Type: application/json' \
  -d '{"email": "lucia@untdf.edu.ar", "password": "Camara2026!"}'

# Uso del token
curl localhost:8000/api/v1/auth/me -H "Authorization: Bearer <access_token>"
```

En Swagger (`/docs`) usar el botón **Authorize** y pegar el `access_token`.

**Renovación de la sesión.** El token dura `JWT_ACCESS_TOKEN_EXPIRE_MINUTES` (30) y lleva el claim `auth_time` con el momento del login. Mientras el usuario trabaja, el frontend lo cambia por uno nuevo con `POST /api/v1/auth/renovar`, que conserva `auth_time`; pasadas `JWT_SESION_MAX_HORAS` (8) desde el login responde `401 TOKEN_SESION_MAXIMA`. Sin actividad, el token vence y se vuelve al login. No hay refresh token ni cookies: el token sigue en `sessionStorage` y cerrar la pestaña cierra la sesión (ADR-015). `POST /api/v1/auth/me/sesiones/cerrar` cierra las sesiones abiertas en otras computadoras. Cada token lleva además el claim `sid`, que identifica la sesión y se conserva al renovar: `POST /api/v1/auth/logout` cierra en el servidor esa sesión y todas las copias de la pestaña (tabla `sesiones_cerradas`), sin tocar las sesiones de otros dispositivos; después, sus tokens responden `401 TOKEN_SESION_CERRADA` (SPEC-12 Fase B).

**Recuperar la contraseña (USR-02).** `POST /api/v1/auth/recuperacion` con `{"email"}` responde siempre el mismo `202`, exista o no la cuenta, y sólo manda el correo a cuentas activas. El enlace es `{FRONTEND_URL}/#/restablecer?token=…` (el token va en el fragmento, que el navegador no manda al servidor) y vence a los `RECUPERACION_VIGENCIA_MINUTOS`. El frontend manda el token y la contraseña nueva a `POST /api/v1/auth/recuperacion/confirmar`; eso cierra todas las sesiones y no inicia una nueva.

**Correo en desarrollo (Mailpit).** Mailpit recibe los correos sin mandarlos a nadie:

```bash
docker run -d --name mailpit -p 1025:1025 -p 8025:8025 axllent/mailpit
```

Con `SMTP_HOST=localhost`, `SMTP_PORT=1025` y `SMTP_TLS=ninguno` en el `.env`, los correos se ven en http://localhost:8025. Otros módulos mandan correos con `app.core.email.enviar_correo(TipoCorreo.<TIPO>, destinatario, contexto)`; cada tipo tiene su plantilla en `app/core/plantillas_correo/` (`notifications` usa `TipoCorreo.NOTIFICACION` con `titulo` y `mensaje`).

**Errores.** Los errores de negocio responden `{"detail": "<mensaje>", "code": "<CODIGO>"}` (p. ej. `CUENTA_PENDIENTE_APROBACION`, `SEDE_FUERA_DE_ALCANCE`, `TOKEN_REVOCADO`, `TOKEN_SESION_CERRADA`); los de validación usan el formato estándar de FastAPI (`422`).

---

## Endpoints

Resumen; el detalle de cada contrato, ejemplo y código de error está en `/docs`.

| Módulo | Método y ruta | Descripción |
| --- | --- | --- |
| Autenticación | `POST /api/v1/auth/register` | Autorregistro de Estudiante o Docente |
| | `POST /api/v1/auth/login` | Inicio de sesión (JWT) |
| | `GET /api/v1/auth/me` · `PATCH /api/v1/auth/me` | Perfil propio; editar teléfono y email |
| | `POST /api/v1/auth/me/password` | Cambiar la contraseña (emite un token nuevo) |
| | `POST /api/v1/auth/renovar` | Cambiar el token vigente por uno nuevo, sin pasar el tope de `JWT_SESION_MAX_HORAS` desde el login |
| | `POST /api/v1/auth/logout` | Cerrar esta sesión en el servidor y en todas las copias de la pestaña (`204`; SPEC-12) |
| | `POST /api/v1/auth/me/sesiones/cerrar` | Cerrar todas mis sesiones (devuelve un token nuevo para la pestaña actual) |
| | `POST /api/v1/auth/recuperacion` · `POST /api/v1/auth/recuperacion/confirmar` | Pedir el enlace para restablecer la contraseña y confirmarlo (públicos) |
| | `PUT /api/v1/auth/me/foto` · `DELETE /api/v1/auth/me/foto` | Subir, reemplazar o quitar la foto de perfil (multipart, campo `archivo`; JPEG, PNG o WebP) |
| Usuarios | `GET /api/v1/users` | Directorio con filtros y aislamiento de sede |
| | `GET /api/v1/users/{id}` | Detalle administrativo |
| | `POST /api/v1/users` | Alta directa (Superadministrador) |
| | `PATCH /api/v1/users/{id}` | Editar datos, rol, sede o restablecer la contraseña |
| | `PATCH /api/v1/users/{id}/estado` | Aprobar, rechazar, suspender, dar de baja, reactivar |
| | `POST /api/v1/users/{id}/llamados` | Registrar un llamado de atención; puede crear una falta o suspender (USR-09) |
| | `PATCH /api/v1/users/{id}/llamados/{llamado_id}/anulacion` | Anular un llamado pendiente |
| | `POST /api/v1/users/{id}/faltas` | Registrar una falta directa por rotura o pérdida; puede suspender (USR-09) |
| | `PATCH /api/v1/users/{id}/faltas/{falta_id}/anulacion` | Anular una falta directa vigente |
| | `POST /api/v1/users/{id}/sanciones/suspender` | Suspender por sanción, con una falta vigente |
| | `GET /api/v1/users/{id}/disciplina` | Historial disciplinario y semáforo (administradores) |
| | `GET /api/v1/users/me/disciplina` | Mi historial disciplinario |
| | `GET /api/v1/users/disciplina/semaforos?ids=…` | Semáforo de hasta 100 estudiantes de la sede (docentes y administradores) |
| | `POST /api/v1/users/delegaciones` | Delegar el rol de Superadministrador en un Administrador Local hasta una fecha (titular) |
| | `POST /api/v1/users/delegaciones/{id}/revocacion` | Revocar una delegación (titular) |
| | `GET /api/v1/users/delegaciones` | Delegaciones activas y pasadas (Superadministrador) |
| | `DELETE /api/v1/users/{id}/foto` | Quitar la foto de una cuenta (el `ADMIN_LOCAL`, sólo de estudiantes y docentes de su sede) |
| Anotaciones | `GET /api/v1/notes/notas` | Mis notas y las del equipo de mi sede, con búsqueda, etiqueta, visibilidad, "mías" y archivadas |
| | `POST /api/v1/notes/notas` | Crear una nota personal o del equipo |
| | `GET`, `PATCH /api/v1/notes/notas/{id}` | Ver o editar (sólo el autor, con `version`) |
| | `POST`, `DELETE /api/v1/notes/notas/{id}/archivo` | Archivar o desarchivar |
| | `GET /api/v1/notes/etiquetas` | Etiquetas usadas en las notas visibles, para el autocompletado |
| Auditoría | `GET /api/v1/audit/movimientos?desde=…&hasta=…` | Quién hizo qué y cuándo, del más nuevo al más viejo (administradores; el `ADMIN_LOCAL`, su sede). Filtros `sede`, `tipo` (repetible) y `persona_id`; páginas con `limit` y `antes_de` (el `siguiente` anterior). Fechas con zona horaria |
| | `GET /api/v1/audit/movimientos.csv` | Lo mismo en CSV, hasta 10 000 filas (UTF-8 con BOM, separado por `;`) |
| Archivos | `POST /api/v1/files/archivos` | Subir el PDF de aval (estudiantes y docentes; multipart: `archivo` y `proposito=AVAL_PRESTAMO`). Queda sin vincular hasta que `loans` lo asocia a la orden |
| | `GET /api/v1/files/archivos/{id}/contenido` | Descargar un archivo; `404` si no corresponde verlo |
| Configuración | `GET /api/v1/config/parametros[/{clave}]` | Parámetros operativos |
| | `PUT /api/v1/config/parametros/{clave}` | Modificar (Superadministrador, con control de versión) |
| | `GET /api/v1/config/parametros/{clave}/historial` | Historial de cambios |
| | `GET /api/v1/config/sedes` | Horario y correo de contacto de cada sede (cualquier usuario autenticado) |
| | `GET /api/v1/config/dias-no-habiles?sede=…&desde=…&hasta=…` | Feriados, asuetos, cierres y fines de semana, un ítem por día; hasta 366 días (cualquier usuario autenticado) |
| | `GET /api/v1/config/dias-no-habiles/registros?anio=…` | Registros del año, de las dos sedes y con los anulados (administradores) |
| | `POST /api/v1/config/dias-no-habiles/registros` | Cargar uno; `sede: null` es "las dos". El `ADMIN_LOCAL`, sólo para su sede |
| | `POST /api/v1/config/dias-no-habiles/registros/lote` | Feriados y asuetos de un año, todo o nada; repetirla no duplica (Superadministrador) |
| | `PATCH /api/v1/config/dias-no-habiles/registros/{id}/anulacion` | Anular: deja de contar y se conserva |
| Inventario | `GET/POST /api/v1/inventory/categorias` | Categorías del catálogo |
| | `GET /api/v1/inventory/equipamiento[/{id}]` | Catálogo con filtros `sede`, `categoria`, `q`. Estudiantes y docentes reciben una vista reducida (sin unidades ni series); `incluir_inactivos` sólo para administradores |
| | `GET /api/v1/inventory/equipamiento/{id}/disponibilidad?desde=…&hasta=…` | Unidades libres por día (PRE-01, SPEC-04 §5.4): rango de hasta 62 días desde hoy, sólo cantidades; el `SUPERADMIN` indica `sede`. Usa el mismo criterio que `POST /loans/ordenes` |
| | `POST /api/v1/inventory/equipamiento` | Alta de equipamiento (plazo por defecto desde `prestamo.general.max_dias`, o `prestamo.notebook.max_dias` si `es_notebook`) |
| | `PATCH /api/v1/inventory/equipamiento/{id}` · `PATCH …/{id}/estado` | Edición y baja o reactivación lógica |
| | `POST /api/v1/inventory/equipamiento/{id}/unidades` | Alta de unidades físicas (sede automática para `ADMIN_LOCAL`) |
| | `GET /api/v1/inventory/unidades` · `PATCH …/{id}` | Stock de la jurisdicción; edición de serie, código y locker (1–7) |
| | `GET /api/v1/inventory/unidades/{id}/historial?limit=&offset=` | Historial de usuarios de la unidad (PRE-12, SPEC-04 §5.5), del más reciente al más antiguo; del solicitante sólo nombre y apellido. Sólo administradores con jurisdicción |
| | `PATCH /api/v1/inventory/unidades/{id}/estado` | `disponible` ⇄ `mantenimiento`, y `baja` (definitiva). `prestado` lo gestiona sólo `loans` mediante `app/modules/inventory/service.py`. Al pasar a `mantenimiento` o `baja` devuelve `reservas_afectadas` y `ordenes_afectadas` (reservas aprobadas desde ahora, PRE-17) |
| Espacios | `GET/POST /api/v1/spaces/espacios` | Espacios reservables |
| | `GET/POST /api/v1/spaces/reservas` · `PATCH …/{id}/estado` | Solicitudes y su ciclo de vida; nombre y apellido del solicitante sólo para administradores (SPEC-08 D-S06) |
| | `GET/POST /api/v1/spaces/bloqueos` · `POST …/bloqueos/general` · `PATCH …/bloqueos/{id}/estado` | Bloqueos administrativos; el general (sólo SUPERADMIN) abarca ambas sedes y se revierte entero; revertir no borra el registro (SPEC-08 v1.1.0) |
| | `GET /api/v1/spaces/disponibilidad` | Franjas libres y ocupadas por fecha |
| Comunicados | `GET /api/v1/notifications/comunicados[/{id}]` | Comunicados de la sede del usuario más los globales. Estudiantes y docentes ven sólo los vigentes; `sede` sólo para el Superadministrador e `incluir_archivados` sólo para administradores |
| | `POST /api/v1/notifications/comunicados` | Publicar. `ADMIN_LOCAL`: en su sede. `SUPERADMIN`: `sede` o `es_global` (uno de los dos) |
| | `PATCH /api/v1/notifications/comunicados/{id}` · `PATCH …/{id}/estado` | Editar título, contenido y vencimiento; archivar o reactivar |
| | `GET /api/v1/notifications/comunicados/portadas` · `PUT/DELETE …/{id}/portada` · `PUT/GET …/{id}/portada/imagen` | Portada del comunicado: tema de color o foto (SPEC-06 §15) |
| Notificaciones | `GET /api/v1/notifications/notificaciones` | Las del usuario de la sesión, con las críticas sin leer primero; `solo_no_leidas`, `limit`, `offset` |
| | `GET /api/v1/notifications/notificaciones/resumen` | `{no_leidas, criticas_no_leidas}`, para la campanita |
| | `PATCH /api/v1/notifications/notificaciones/{id}/leida` · `POST …/leer-todas` | Marcar una (idempotente) o todas las normales; las críticas se marcan de a una |
| Salud | `GET /health` · `GET /health/db` | Vida del proceso · la base responde (`200` u `503 {"status": "sin_base"}`); públicos, para el monitoreo |

---

## Tests

Los tests de integración corren contra **PostgreSQL real** (nunca SQLite), porque el sistema depende de tipos `ENUM`, `JSONB`, restricciones `CHECK`/`EXCLUDE` y bloqueos de fila.

```bash
export TEST_DATABASE_URL=postgresql+asyncpg://usuario:clave@localhost:5432/prestamedios_test
pytest -q                                                    # suite completa
pytest --cov=app --cov-report=term-missing                   # con cobertura
pytest tests/users/test_login.py -k suspension               # un subconjunto
```

- La base de `TEST_DATABASE_URL` se **recrea desde cero** en cada corrida (por seguridad, su nombre debe contener `test`).
- Sin `TEST_DATABASE_URL`, los tests marcados `integracion` se omiten y sólo corren los unitarios.
- Cada test indica el criterio de aceptación que cubre (`# AC-NN`) del spec correspondiente.

---

## Migraciones

```bash
alembic upgrade head          # aplicar todas
alembic downgrade -1          # revertir la última
alembic current               # revisión actual
```

- Archivos en `alembic/versions/` con el formato `000N_<descripcion>.py`, escritos a mano y **siempre reversibles** (`upgrade` + `downgrade`).
- Cada módulo nuevo registra sus modelos en `alembic/env.py`.
- **Mantenimiento de archivos:** `python -m app.modules.files.cli limpiar-huerfanos [--horas N]` borra los archivos sin vincular más viejos que `ARCHIVO_HUERFANO_HORAS`. Es idempotente; conviene programarlo una vez por día en el despliegue.
- **Correo de las notificaciones:** `python -m app.modules.notifications.cli enviar-correos [--lote 50]` envía los pendientes, críticos primero; al llegar a `EMAIL_LIMITE_DIARIO` deja el resto para la corrida siguiente y reintenta hasta 3 veces los que fallan. `python -m app.modules.notifications.cli avisar-vencimientos` avisa los préstamos por vencer (según `notificacion.aviso_vencimiento_horas`) y los demorados, una vez por orden. Los dos corren desde `deploy/crontab` y terminan con código 2 si falta una función pública de `users` o `loans` (SPEC-06 §6.4.5).
- **Sanciones y delegaciones:** `python -m app.modules.users.cli procesar-sanciones` pasa a `ACTIVO` las cuentas cuya suspensión venció (USR-09) y termina las delegaciones vencidas (GLO-01). Corre desde `deploy/crontab` cada 5 minutos, con el latido `MONITOREO_PING_SANCIONES`; el login también levanta una suspensión vencida.
- Requiere la extensión `btree_gist` (la crea la migración `0001`; el usuario necesita permiso para crear extensiones o un administrador debe crearla antes).

---

## Estructura del proyecto

```text
Backend-PrestaMeDios/
├── app/
│   ├── main.py                 # creación de la app y registro explícito de routers
│   ├── database.py             # engine async, Base declarativa, NAMING_CONVENTION, get_db
│   ├── core/                   # transversal: settings, enums, errors, security, deps
│   └── modules/
│       └── <dominio>/          # models · schemas · service · router · enums
├── alembic/versions/           # migraciones 000N_<desc>.py
├── tests/                      # conftest.py + tests por módulo
├── .env.example
├── requirements.txt            # dependencias de ejecución
└── requirements-dev.txt        # + herramientas de test
```

---

## Equipo

Proyecto académico de la asignatura **Laboratorio de Software** (UNTDF, curso 2026).

- Matías Araujo · Joaquín Eberle · Daniel Sardinas · Fabrizio Verdú · Facundo Zamora
- **Referente:** Natalia Ader — Laboratorio de Medios Audiovisuales, ICSE.

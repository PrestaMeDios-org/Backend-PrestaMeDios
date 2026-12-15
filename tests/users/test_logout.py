"""SPEC-12 Fase B · Cierre de sesión en el servidor (ADR-015, ADR-028 D-03).

AC-126…AC-132; RN-93…RN-96; EC-62, EC-63; §5.2 (v1.0.3). AC-133 (migración ``0023``) lo
cubre ``tests/test_migraciones.py``, que recorre todas las revisiones.
"""

import uuid
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from sqlalchemy import func, select

from app.core.deps import SesionActual
from app.core.enums import RolUsuario, SedeEnum
from app.core.security import crear_access_token
from app.core.settings import JWT_ALGORITHM, JWT_ISSUER, get_settings
from app.modules.users import service
from app.modules.users.models import SesionCerrada, Usuario
from tests.conftest import PASSWORD

pytestmark = pytest.mark.integracion

LOGIN = "/api/v1/auth/login"
LOGOUT = "/api/v1/auth/logout"
RENOVAR = "/api/v1/auth/renovar"
CERRAR = "/api/v1/auth/me/sesiones/cerrar"
PASSWORD_PROPIA = "/api/v1/auth/me/password"
ME = "/api/v1/auth/me"
DIRECTORIO = "/api/v1/users"


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _claims(token: str) -> dict:
    return jwt.decode(token, options={"verify_signature": False})


async def _login(client, usuario: Usuario) -> str:
    r = await client.post(LOGIN, json={"email": usuario.email, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return r.json()["access_token"]


def _token_sin_sid(usuario: Usuario) -> str:
    """Token emitido antes de la Fase B: mismos claims, sin ``sid`` (EC-63)."""
    datos = usuario._cache_auth  # type: ignore[attr-defined]
    ahora = int(datetime.now(UTC).timestamp())
    claims = {
        "sub": str(datos["id"]),
        "rol": datos["rol"].value,
        "sede": datos["sede"].value if datos["sede"] is not None else None,
        "tv": datos["token_version"],
        "iss": JWT_ISSUER,
        "iat": ahora,
        "auth_time": ahora,
        "exp": ahora + 600,
        "jti": "test",
    }
    return jwt.encode(claims, get_settings().jwt_secret_key, algorithm=JWT_ALGORITHM)


def _assert_cerrada(r) -> None:
    assert r.status_code == 401, r.text
    assert r.json()["code"] == "TOKEN_SESION_CERRADA"
    assert r.headers["www-authenticate"] == "Bearer"


async def _filas(db) -> int:
    return await db.scalar(select(func.count()).select_from(SesionCerrada))


class TestSid:  # RN-93
    async def test_se_conserva_al_renovar_y_al_cerrar_las_demas(  # AC-126
        self, client, crear_usuario
    ):
        u = await crear_usuario()
        login = await _login(client, u)
        sid = _claims(login)["sid"]
        assert uuid.UUID(sid).version == 4

        r = await client.post(RENOVAR, headers=_bearer(login))
        assert r.status_code == 200, r.text
        renovado = r.json()["access_token"]
        assert _claims(renovado)["sid"] == sid

        r = await client.post(CERRAR, headers=_bearer(renovado))
        assert r.status_code == 200, r.text
        tras_cerrar = r.json()["access_token"]
        assert _claims(tras_cerrar)["sid"] == sid

        r = await client.post(
            PASSWORD_PROPIA,
            json={"password_actual": PASSWORD, "password_nueva": "Monitor2027!"},
            headers=_bearer(tras_cerrar),
        )
        assert r.status_code == 200, r.text
        assert _claims(r.json()["access_token"])["sid"] not in (sid, None)

    async def test_cada_login_es_una_sesion_nueva(self, client, crear_usuario):  # AC-126
        u = await crear_usuario()
        assert _claims(await _login(client, u))["sid"] != _claims(await _login(client, u))["sid"]

    async def test_token_sin_sid_recibe_uno_al_renovar(self, client, crear_usuario):  # AC-127
        u = await crear_usuario()
        r = await client.post(RENOVAR, headers=_bearer(_token_sin_sid(u)))
        assert r.status_code == 200, r.text
        assert uuid.UUID(_claims(r.json()["access_token"])["sid"])


class TestLogout:  # RN-94, RN-96
    async def test_cierra_todas_las_copias_de_la_sesion(  # AC-128, EC-61
        self, client, db, crear_usuario
    ):
        admin = await crear_usuario(RolUsuario.ADMIN_LOCAL, SedeEnum.USHUAIA)
        copia_a = await _login(client, admin)
        r = await client.post(RENOVAR, headers=_bearer(copia_a))
        copia_b = r.json()["access_token"]  # otra copia de la pestaña, ya renovada
        assert (await client.get(DIRECTORIO, headers=_bearer(copia_b))).status_code == 200

        r = await client.post(LOGOUT, headers=_bearer(copia_a))

        assert r.status_code == 204, r.text
        assert r.content == b""
        for token in (copia_a, copia_b):
            _assert_cerrada(await client.get(ME, headers=_bearer(token)))
            _assert_cerrada(await client.post(RENOVAR, headers=_bearer(token)))
            _assert_cerrada(await client.get(DIRECTORIO, headers=_bearer(token)))

        fila = await db.get(SesionCerrada, uuid.UUID(_claims(copia_a)["sid"]))
        assert fila is not None and fila.usuario_id == admin.id
        ajustes = get_settings()
        tope = (
            _claims(copia_a)["auth_time"]
            + ajustes.jwt_sesion_max_horas * 3600
            + ajustes.jwt_access_token_expire_minutes * 60
        )
        assert int(fila.vence_en.timestamp()) == tope  # spec v1.0.3, §5.2

    async def test_otra_sesion_del_mismo_usuario_sigue(self, client, crear_usuario):  # AC-129
        u = await crear_usuario()
        laboratorio = await _login(client, u)
        celular = await _login(client, u)

        assert (await client.post(LOGOUT, headers=_bearer(laboratorio))).status_code == 204

        assert (await client.get(ME, headers=_bearer(celular))).status_code == 200
        assert (await client.post(RENOVAR, headers=_bearer(celular))).status_code == 200

    async def test_repetir_no_falla(self, client, crear_usuario):  # AC-130, EC-62
        u = await crear_usuario()
        token = await _login(client, u)
        assert (await client.post(LOGOUT, headers=_bearer(token))).status_code == 204
        _assert_cerrada(await client.post(LOGOUT, headers=_bearer(token)))

    async def test_carrera_entre_dos_copias(self, db, crear_usuario):  # AC-130, EC-62
        # Las dos copias pasaron la validación antes de que la otra insertara la fila.
        u = await crear_usuario()
        sesion = SesionActual(
            usuario=u, auth_time=int(datetime.now(UTC).timestamp()), sid=uuid.uuid4()
        )
        await service.cerrar_sesion(db, sesion)
        await service.cerrar_sesion(db, sesion)  # ON CONFLICT DO NOTHING
        assert await _filas(db) == 1

    async def test_con_cambio_de_password_pendiente(  # AC-131, D-07
        self, client, db, crear_usuario
    ):
        u = await crear_usuario()
        token = await _login(client, u)
        u.debe_cambiar_password = True
        await db.commit()

        assert (await client.post(LOGOUT, headers=_bearer(token))).status_code == 204
        _assert_cerrada(await client.get(ME, headers=_bearer(token)))

    async def test_token_sin_sid_es_solo_local(self, client, db, crear_usuario):  # EC-63
        u = await crear_usuario()
        token = _token_sin_sid(u)
        assert (await client.post(LOGOUT, headers=_bearer(token))).status_code == 204
        assert await _filas(db) == 0
        assert (await client.get(ME, headers=_bearer(token))).status_code == 200

    async def test_sin_token(self, client):
        r = await client.post(LOGOUT)
        assert r.status_code == 401 and r.json()["code"] == "NO_AUTENTICADO"


class TestLimpieza:  # RN-95
    async def test_borra_las_vencidas_de_cualquier_usuario(  # AC-132
        self, client, db, crear_usuario
    ):
        otro = await crear_usuario()
        vencida, vigente = uuid.uuid4(), uuid.uuid4()
        ahora = datetime.now(UTC)
        db.add_all(
            [
                SesionCerrada(
                    sid=vencida, usuario_id=otro.id, vence_en=ahora - timedelta(minutes=1)
                ),
                SesionCerrada(sid=vigente, usuario_id=otro.id, vence_en=ahora + timedelta(hours=1)),
            ]
        )
        await db.commit()

        u = await crear_usuario()
        token = await _login(client, u)
        assert (await client.post(LOGOUT, headers=_bearer(token))).status_code == 204

        db.expire_all()
        assert await db.get(SesionCerrada, vencida) is None
        assert await db.get(SesionCerrada, vigente) is not None
        assert await db.get(SesionCerrada, uuid.UUID(_claims(token)["sid"])) is not None

    async def test_la_fila_dura_lo_que_el_token_renovado_cerca_del_tope(  # spec v1.0.3, §5.2
        self, client, db, crear_usuario
    ):
        # El tope de RN-66 se controla sólo al renovar: un token renovado un minuto antes
        # vale 30 minutos más. Si la fila venciera antes, RN-95 la borraría y la sesión
        # cerrada volvería a valer hasta el `exp` del token.
        u = await crear_usuario()
        datos = u._cache_auth  # type: ignore[attr-defined]
        ahora = int(datetime.now(UTC).timestamp())
        casi_tope = ahora - get_settings().jwt_sesion_max_horas * 3600 + 60
        token, _ = crear_access_token(
            usuario_id=datos["id"],
            rol=datos["rol"],
            sede=datos["sede"],
            token_version=datos["token_version"],
            sid=str(uuid.uuid4()),
            auth_time=casi_tope,
        )

        assert (await client.post(LOGOUT, headers=_bearer(token))).status_code == 204

        fila = await db.get(SesionCerrada, uuid.UUID(_claims(token)["sid"]))
        assert fila is not None
        assert fila.vence_en.timestamp() >= _claims(token)["exp"]
        _assert_cerrada(await client.get(ME, headers=_bearer(token)))

    async def test_se_borran_con_el_usuario(self, db, crear_usuario):  # EC-65
        u = await crear_usuario()
        db.add(
            SesionCerrada(
                sid=uuid.uuid4(), usuario_id=u.id, vence_en=datetime.now(UTC) + timedelta(hours=1)
            )
        )
        await db.commit()
        await db.delete(u)
        await db.commit()
        assert await _filas(db) == 0

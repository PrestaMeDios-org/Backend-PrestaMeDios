"""SPEC-13 Fase B · Delegación temporal del rol de Superadministrador (GLO-01).

AC-155…AC-165; RN-112…RN-119; EC-71…EC-73. La migración ``0026`` la cubre
``tests/test_migraciones.py``.
"""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.core.enums import EstadoCuenta, RolUsuario, SedeEnum
from app.core.errors import AppError
from app.modules.config.models import ParametroGlobal
from app.modules.notifications.models import Notificacion
from app.modules.users import delegacion, service
from app.modules.users.models import DelegacionSuperadmin, Usuario
from app.modules.users.schemas import CambioEstadoRequest
from tests.conftest import PASSWORD, auth

pytestmark = pytest.mark.integracion

R = RolUsuario
U, RG = SedeEnum.USHUAIA, SedeEnum.RIO_GRANDE
DELEGACIONES = "/api/v1/users/delegaciones"
ME = "/api/v1/auth/me"


def _en(dias: float = 7) -> str:
    return (datetime.now(UTC) + timedelta(days=dias)).isoformat()


async def _delegar(client, actor, delegado_id: int, dias: float = 7, **extra):
    return await client.post(
        DELEGACIONES,
        json={"delegado_id": delegado_id, "vence_en": _en(dias), **extra},
        headers=auth(actor),
    )


async def _login(client, usuario: Usuario) -> dict[str, str]:
    r = await client.post("/api/v1/auth/login", json={"email": usuario.email, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


async def _recargar(db, usuario_id: int) -> Usuario:
    return await db.scalar(
        select(Usuario).where(Usuario.id == usuario_id).execution_options(populate_existing=True)
    )


async def _delegacion(db, delegacion_id: int) -> DelegacionSuperadmin:
    return await db.scalar(
        select(DelegacionSuperadmin)
        .where(DelegacionSuperadmin.id == delegacion_id)
        .execution_options(populate_existing=True)
    )


async def _vencer(db, delegacion_id: int) -> None:
    """Adelanta el vencimiento, como si hubiera pasado el plazo (plan §5.5)."""
    d = await _delegacion(db, delegacion_id)
    pasado = datetime.now(UTC) - timedelta(minutes=1)
    d.inicio_en = pasado - timedelta(days=1)
    d.vence_en = pasado
    (await _recargar(db, d.delegado_id)).delegacion_vence_en = pasado
    await db.commit()


@pytest.fixture
async def partes(crear_usuario):
    """Superadministrador titular y Administrador Local de Ushuaia."""
    titular = await crear_usuario(R.SUPERADMIN)
    local = await crear_usuario(R.ADMIN_LOCAL, U)
    return titular, local


class TestDelegar:  # RN-112, RN-113, RN-115
    async def test_el_delegado_es_superadmin_hasta_la_fecha(  # AC-155
        self, client, db, partes
    ):
        titular, local = partes
        token_anterior = auth(local)

        r = await _delegar(client, titular, local.id, motivo="Vacaciones de enero")

        assert r.status_code == 201, r.text
        body = r.json()
        assert body["delegante"]["id"] == titular.id and body["delegado"]["id"] == local.id
        assert body["sede_original"] == "Ushuaia" and body["motivo"] == "Vacaciones de enero"
        assert body["activa"] is True and body["finalizada_en"] is None
        delegado = await _recargar(db, local.id)
        assert delegado.rol == R.SUPERADMIN and delegado.sede is None
        assert delegado.delegacion_vence_en is not None
        r = await client.get(ME, headers=token_anterior)
        assert r.status_code == 401 and r.json()["code"] == "TOKEN_REVOCADO"  # D-13

        nuevo = await _login(client, delegado)
        r = await client.get(
            "/api/v1/inventory/equipamiento", params={"sede": "Río Grande"}, headers=nuevo
        )
        assert r.status_code == 200, r.text  # antes: 403 SEDE_FUERA_DE_ALCANCE
        r = await client.get("/api/v1/users", headers=nuevo)
        assert r.status_code == 200
        avisos = await db.scalars(select(Notificacion.tipo).where(Notificacion.usuario_id == local.id).order_by(Notificacion.id))
        assert list(avisos) == ["DELEGACION_INICIADA"]

    @pytest.mark.parametrize(
        ("rol", "sede", "estado"),
        [
            (R.ESTUDIANTE, U, EstadoCuenta.ACTIVO),
            (R.DOCENTE, U, EstadoCuenta.ACTIVO),
            (R.SUPERADMIN, None, EstadoCuenta.ACTIVO),
            (R.ADMIN_LOCAL, RG, EstadoCuenta.SUSPENDIDO),
            (R.ADMIN_LOCAL, RG, EstadoCuenta.INACTIVO),
        ],
    )
    async def test_delegado_invalido(  # AC-156
        self, client, crear_usuario, partes, rol, sede, estado
    ):
        titular, _ = partes
        otro = await crear_usuario(rol, sede, estado)
        r = await _delegar(client, titular, otro.id)
        assert r.status_code == 422 and r.json()["code"] == "DELEGADO_INVALIDO"

    async def test_delegado_inexistente(self, client, partes):
        titular, _ = partes
        r = await _delegar(client, titular, 99999)
        assert r.status_code == 422 and r.json()["code"] == "DELEGADO_INVALIDO"

    @pytest.mark.parametrize("dias", [-1, 91])
    async def test_duracion_invalida(self, client, partes, dias):  # AC-157
        titular, local = partes
        r = await _delegar(client, titular, local.id, dias=dias)
        assert r.status_code == 422 and r.json()["code"] == "DURACION_INVALIDA"

    async def test_tope_configurable(self, client, db, partes):  # RN-115, GLO-03
        titular, local = partes
        (await db.get(ParametroGlobal, "delegacion.max_dias")).valor = 120
        await db.commit()
        assert (await _delegar(client, titular, local.id, dias=110)).status_code == 201

    async def test_solo_superadmin(self, client, crear_usuario, partes):
        _, local = partes
        otro = await crear_usuario(R.ADMIN_LOCAL, U)
        assert (await _delegar(client, local, otro.id)).status_code == 403

    async def test_el_titular_delega_una_sola_vez(self, client, crear_usuario, partes):  # RN-112
        titular, local = partes
        otro = await crear_usuario(R.ADMIN_LOCAL, RG)
        assert (await _delegar(client, titular, local.id)).status_code == 201
        r = await _delegar(client, titular, otro.id)
        assert r.status_code == 409 and r.json()["code"] == "DELEGACION_ACTIVA"

    async def test_delegaciones_simultaneas_del_mismo_titular(  # AC-164
        self, client, db, crear_usuario, partes
    ):
        titular, local = partes
        otro = await crear_usuario(R.ADMIN_LOCAL, RG)
        respuestas = await asyncio.gather(
            _delegar(client, titular, local.id), _delegar(client, titular, otro.id)
        )
        codigos = sorted(r.status_code for r in respuestas)
        assert codigos == [201, 409], [r.text for r in respuestas]
        activas = await db.scalars(
            select(DelegacionSuperadmin).where(DelegacionSuperadmin.finalizada_en.is_(None))
        )
        assert len(activas.all()) == 1

    async def test_delegaciones_simultaneas_al_mismo_delegado(  # AC-164
        self, client, db, crear_usuario, partes
    ):
        titular, local = partes
        otro_titular = await crear_usuario(R.SUPERADMIN)
        respuestas = await asyncio.gather(
            _delegar(client, titular, local.id), _delegar(client, otro_titular, local.id)
        )
        codigos = sorted(r.status_code for r in respuestas)
        assert codigos[0] == 201 and codigos[1] in (409, 422), [r.text for r in respuestas]
        activas = await db.scalars(
            select(DelegacionSuperadmin).where(DelegacionSuperadmin.finalizada_en.is_(None))
        )
        assert len(activas.all()) == 1


class TestFin:  # RN-114, RN-117
    async def test_al_vencer_el_primer_pedido_lo_devuelve(  # AC-158, EC-71
        self, client, db, partes
    ):
        titular, local = partes
        d = (await _delegar(client, titular, local.id)).json()
        token = await _login(client, await _recargar(db, local.id))
        await _vencer(db, d["id"])

        r = await client.get(ME, headers=token)

        assert r.status_code == 401 and r.json()["code"] == "TOKEN_REVOCADO"
        delegado = await _recargar(db, local.id)
        assert delegado.rol == R.ADMIN_LOCAL and delegado.sede == U
        assert delegado.delegacion_vence_en is None
        fila = await _delegacion(db, d["id"])
        assert fila.motivo_fin == "VENCIDA" and fila.finalizada_por_id is None
        avisos = await db.scalars(select(Notificacion.tipo).where(Notificacion.usuario_id == local.id).order_by(Notificacion.id))
        assert list(avisos) == ["DELEGACION_INICIADA", "DELEGACION_FINALIZADA"]
        nuevo = await _login(client, delegado)
        assert (await client.get(ME, headers=nuevo)).json()["rol"] == "ADMIN_LOCAL"

    async def test_el_login_la_vence(self, client, db, partes):  # AC-159
        titular, local = partes
        d = (await _delegar(client, titular, local.id)).json()
        await _vencer(db, d["id"])
        r = await client.post("/api/v1/auth/login", json={"email": local.email, "password": PASSWORD})
        assert r.status_code == 200, r.text
        assert r.json()["usuario"]["rol"] == "ADMIN_LOCAL"
        assert r.json()["usuario"]["delegacion"] is None
        assert (await _delegacion(db, d["id"])).motivo_fin == "VENCIDA"

    async def test_la_tarea_programada_la_vence_una_vez(self, client, db, partes):  # AC-159
        titular, local = partes
        d = (await _delegar(client, titular, local.id)).json()
        await _vencer(db, d["id"])
        assert await delegacion.procesar_vencimientos_de_delegacion(db) == 1
        await db.commit()
        assert await delegacion.procesar_vencimientos_de_delegacion(db) == 0
        delegado = await _recargar(db, local.id)
        assert delegado.rol == R.ADMIN_LOCAL and delegado.sede == U
        avisos = await db.scalars(select(Notificacion.tipo).where(Notificacion.usuario_id == local.id).order_by(Notificacion.id))
        assert list(avisos).count("DELEGACION_FINALIZADA") == 1

    async def test_el_titular_revoca(self, client, db, partes):  # AC-160
        titular, local = partes
        d = (await _delegar(client, titular, local.id)).json()
        r = await client.post(f"{DELEGACIONES}/{d['id']}/revocacion", headers=auth(titular))
        assert r.status_code == 200, r.text
        assert r.json()["motivo_fin"] == "REVOCADA" and r.json()["activa"] is False
        assert r.json()["finalizada_por_id"] == titular.id
        delegado = await _recargar(db, local.id)
        assert delegado.rol == R.ADMIN_LOCAL and delegado.sede == U

    async def test_otro_titular_revoca(self, client, crear_usuario, partes):  # RN-117, RN-119
        titular, local = partes
        otro = await crear_usuario(R.SUPERADMIN)
        d = (await _delegar(client, titular, local.id)).json()
        r = await client.post(f"{DELEGACIONES}/{d['id']}/revocacion", headers=auth(otro))
        assert r.status_code == 200 and r.json()["finalizada_por_id"] == otro.id

    async def test_revocar_una_terminada(self, client, partes):
        titular, local = partes
        d = (await _delegar(client, titular, local.id)).json()
        url = f"{DELEGACIONES}/{d['id']}/revocacion"
        assert (await client.post(url, headers=auth(titular))).status_code == 200
        r = await client.post(url, headers=auth(titular))
        assert r.status_code == 404 and r.json()["code"] == "DELEGACION_NO_ENCONTRADA"

    async def test_suspender_al_delegado_la_termina(self, client, db, partes):  # AC-163
        titular, local = partes
        d = (await _delegar(client, titular, local.id)).json()
        r = await client.patch(
            f"/api/v1/users/{local.id}/estado",
            json={"nuevo_estado": "SUSPENDIDO", "motivo": "Uso indebido del rol."},
            headers=auth(titular),
        )
        assert r.status_code == 200, r.text
        delegado = await _recargar(db, local.id)
        assert delegado.estado == EstadoCuenta.SUSPENDIDO
        assert delegado.rol == R.ADMIN_LOCAL and delegado.sede == U
        assert (await _delegacion(db, d["id"])).motivo_fin == "CUENTA_INACTIVA"

    async def test_el_titular_desactivado_no_la_termina(  # EC-72, RN-119
        self, client, db, crear_usuario, partes
    ):
        titular, local = partes
        otro = await crear_usuario(R.SUPERADMIN)
        d = (await _delegar(client, titular, local.id)).json()
        r = await client.patch(
            f"/api/v1/users/{titular.id}/estado",
            json={"nuevo_estado": "INACTIVO", "motivo": "Licencia."},
            headers=auth(otro),
        )
        assert r.status_code == 200, r.text
        assert (await _delegacion(db, d["id"])).finalizada_en is None


class TestLimites:  # RN-116, RN-118
    @pytest.fixture
    async def delegado(self, client, db, partes):
        titular, local = partes
        assert (await _delegar(client, titular, local.id)).status_code == 201
        return titular, await _recargar(db, local.id)

    async def test_no_delega_ni_revoca(self, client, db, crear_usuario, delegado):  # AC-161
        titular, d = delegado
        otro = await crear_usuario(R.ADMIN_LOCAL, RG)
        cabecera = await _login(client, d)
        r = await client.post(
            DELEGACIONES, json={"delegado_id": otro.id, "vence_en": _en()}, headers=cabecera
        )
        assert r.status_code == 403 and r.json()["code"] == "PERMISO_INSUFICIENTE"
        (fila,) = (await db.scalars(select(DelegacionSuperadmin))).all()
        r = await client.post(f"{DELEGACIONES}/{fila.id}/revocacion", headers=cabecera)
        assert r.status_code == 403  # D-11: tampoco se revoca a sí mismo

    async def test_no_nombra_superadmin(self, client, crear_usuario, delegado):  # AC-161
        _, d = delegado
        otro = await crear_usuario(R.ADMIN_LOCAL, RG)
        cabecera = await _login(client, d)
        r = await client.patch(
            f"/api/v1/users/{otro.id}", json={"rol": "SUPERADMIN", "sede": None}, headers=cabecera
        )
        assert r.status_code == 403 and r.json()["code"] == "PERMISO_INSUFICIENTE"

    async def test_no_cambia_el_rol_de_un_titular(self, client, delegado):  # RN-116
        titular, d = delegado
        cabecera = await _login(client, d)
        r = await client.patch(
            f"/api/v1/users/{titular.id}", json={"rol": "ADMIN_LOCAL", "sede": "Ushuaia"},
            headers=cabecera,
        )
        assert r.status_code == 403

    @pytest.mark.parametrize(
        "cambio",
        [
            {"email": "otro.correo@untdf.edu.ar"},
            {"password_nueva": "Tomada2026"},
            {"telefono": "+54 2901 400999"},
        ],
        ids=["correo", "contrasena", "telefono"],
    )
    async def test_no_edita_los_datos_de_un_titular(  # AC-161, spec v1.0.2
        self, client, db, delegado, cambio
    ):
        # Con el correo o la contraseña de un titular entraría con esa cuenta y conservaría
        # el rol al terminar la delegación.
        titular, d = delegado
        antes = (titular.email, titular.password_hash, titular.telefono)
        cabecera = await _login(client, d)
        r = await client.patch(f"/api/v1/users/{titular.id}", json=cambio, headers=cabecera)
        assert r.status_code == 403 and r.json()["code"] == "PERMISO_INSUFICIENTE"
        t = await _recargar(db, titular.id)
        assert (t.email, t.password_hash, t.telefono) == antes

    async def test_no_da_de_alta_un_superadmin(self, client, db, delegado):  # AC-161, v1.0.2
        _, d = delegado
        cabecera = await _login(client, d)
        datos = {
            "email": "segunda.cuenta@untdf.edu.ar",
            "password": "Laboratorio1",
            "nombre": "Nicolás",
            "apellido": "Admin",
            "dni": "29111222",
            "telefono": "+54 2964 400100",
        }
        r = await client.post(
            "/api/v1/users", json={**datos, "rol": "SUPERADMIN", "sede": None}, headers=cabecera
        )
        assert r.status_code == 403 and r.json()["code"] == "PERMISO_INSUFICIENTE"
        assert await db.scalar(select(Usuario).where(Usuario.email == datos["email"])) is None
        # Las demás altas las sigue haciendo como cualquier Superadministrador.
        r = await client.post(
            "/api/v1/users", json={**datos, "rol": "ADMIN_LOCAL", "sede": "Río Grande"},
            headers=cabecera,
        )
        assert r.status_code == 201, r.text

    async def test_si_edita_sus_propios_datos(self, client, delegado):  # RN-116, v1.0.2
        _, d = delegado
        cabecera = await _login(client, d)
        r = await client.patch(
            f"/api/v1/users/{d.id}", json={"telefono": "+54 2901 400777"}, headers=cabecera
        )
        assert r.status_code == 200, r.text

    async def test_el_titular_si_edita_a_otro_titular(self, client, crear_usuario, delegado):
        titular, _ = delegado  # el límite es sólo del delegado (RN-116)
        otro = await crear_usuario(R.SUPERADMIN)
        r = await client.patch(
            f"/api/v1/users/{otro.id}", json={"telefono": "+54 2901 400888"},
            headers=auth(titular),
        )
        assert r.status_code == 200, r.text

    async def test_si_edita_otros_roles(self, client, crear_usuario, delegado):  # RN-116
        _, d = delegado
        alumno = await crear_usuario(R.ESTUDIANTE, RG)
        cabecera = await _login(client, d)
        r = await client.patch(f"/api/v1/users/{alumno.id}", json={"rol": "DOCENTE"}, headers=cabecera)
        assert r.status_code == 200, r.text

    async def test_no_suspende_a_un_titular(self, client, delegado):  # AC-161
        titular, d = delegado
        cabecera = await _login(client, d)
        r = await client.patch(
            f"/api/v1/users/{titular.id}/estado",
            json={"nuevo_estado": "SUSPENDIDO", "motivo": "x" * 5},
            headers=cabecera,
        )
        assert r.status_code == 403 and r.json()["code"] == "PERMISO_INSUFICIENTE"

    async def test_no_edita_los_parametros_de_delegacion(self, client, db, delegado):  # EC-73
        _, d = delegado
        cabecera = await _login(client, d)
        r = await client.put(
            "/api/v1/config/parametros/delegacion.max_dias",
            json={"valor": 180, "version": 1},
            headers=cabecera,
        )
        assert r.status_code == 403 and r.json()["code"] == "PERMISO_INSUFICIENTE"
        r = await client.put(
            "/api/v1/config/parametros/sanciones.dias_suspension",
            json={"valor": 10, "version": 1},
            headers=cabecera,
        )
        assert r.status_code == 200, r.text

    async def test_no_se_edita_el_rol_de_un_delegado(self, client, delegado):  # RN-118
        titular, d = delegado
        r = await client.patch(
            f"/api/v1/users/{d.id}", json={"rol": "ADMIN_LOCAL", "sede": "Río Grande"},
            headers=auth(titular),
        )
        assert r.status_code == 409 and r.json()["code"] == "DELEGACION_ACTIVA"

    async def test_ultimo_titular_aunque_haya_delegado(  # AC-162
        self, db, crear_usuario, delegado
    ):
        titular, _ = delegado
        # Un actor SUPERADMIN inactivo: así el titular es el único titular activo.
        actor = await crear_usuario(R.SUPERADMIN, None, EstadoCuenta.INACTIVO)
        with pytest.raises(AppError) as error:
            await service.cambiar_estado(
                db, actor, titular.id,
                CambioEstadoRequest(nuevo_estado="INACTIVO", motivo="Licencia larga."),
            )
        assert error.value.status_code == 409 and error.value.code == "ULTIMO_SUPERADMIN"


class TestLecturas:  # §6.3
    async def test_auth_me_del_delegado(self, client, db, partes):  # AC-165
        titular, local = partes
        d = (await _delegar(client, titular, local.id)).json()
        cabecera = await _login(client, await _recargar(db, local.id))
        r = await client.get(ME, headers=cabecera)
        assert r.status_code == 200
        body = r.json()["delegacion"]
        assert body["vence_en"] == d["vence_en"]
        assert body["delegante"] == {
            "id": titular.id, "nombre": titular.nombre, "apellido": titular.apellido,
        }
        renovado = await client.post("/api/v1/auth/renovar", headers=cabecera)
        assert renovado.json()["usuario"]["delegacion"]["vence_en"] == d["vence_en"]

    async def test_auth_me_sin_delegacion(self, client, partes):
        titular, _ = partes
        assert (await client.get(ME, headers=auth(titular))).json()["delegacion"] is None

    async def test_listado(self, client, db, crear_usuario, partes):
        titular, local = partes
        d = (await _delegar(client, titular, local.id)).json()
        await client.post(f"{DELEGACIONES}/{d['id']}/revocacion", headers=auth(titular))
        otro = await crear_usuario(R.ADMIN_LOCAL, RG)
        await _delegar(client, titular, otro.id)
        r = await client.get(DELEGACIONES, headers=auth(titular))
        assert r.status_code == 200
        filas = r.json()
        assert [f["delegado"]["id"] for f in filas] == [otro.id, local.id]
        assert [f["activa"] for f in filas] == [True, False]
        assert "dni" not in filas[0]["delegado"]
        delegado = await _login(client, await _recargar(db, otro.id))
        assert (await client.get(DELEGACIONES, headers=delegado)).status_code == 200
        ex_delegado = await _login(client, await _recargar(db, local.id))
        assert (await client.get(DELEGACIONES, headers=ex_delegado)).status_code == 403

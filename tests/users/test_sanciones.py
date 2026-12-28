"""SPEC-13 Fase A · Llamados de atención, faltas y suspensión automática (USR-09).

AC-138…AC-153 y AC-191…AC-196; RN-100…RN-111, RN-137 y RN-138; EC-67…EC-70 y EC-81…EC-83.
El cambio de año se prueba fijando ``sanciones._ahora``. AC-154 (migración ``0024``) lo cubre
``tests/test_migraciones.py``. Las notificaciones se verifican leyendo la tabla
``notificaciones``, sin importar nada privado de ``notifications``.
"""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.core.enums import EstadoCuenta, RolUsuario, SedeEnum
from app.core.settings import ZONA_HORARIA_LAB
from app.modules.config.models import ParametroGlobal
from app.modules.notifications.models import Notificacion
from app.modules.users import sanciones
from app.modules.users.models import Falta, LlamadoAtencion, UsuarioHistorialEstado
from app.modules.users.service import (
    registrar_falta_directa,
    registrar_llamado_de_atencion,
    semaforos_por_ids,
)
from tests.conftest import auth

pytestmark = pytest.mark.integracion

R = RolUsuario
U, RG = SedeEnum.USHUAIA, SedeEnum.RIO_GRANDE
BASE = "/api/v1/users"


def _llamados(uid: int) -> str:
    return f"{BASE}/{uid}/llamados"


async def _llamar(client, actor, uid, motivo="Devolvió la cámara dos días tarde.", **extra):
    return await client.post(_llamados(uid), json={"motivo": motivo, **extra}, headers=auth(actor))


async def _llamar_n(client, actor, uid, n: int):
    for i in range(n):
        r = await _llamar(client, actor, uid, motivo=f"Llamado {i + 1}")
        assert r.status_code == 201, r.text
    return r


async def _romper(client, actor, uid, motivo="Devolvió el lente roto.", **extra):
    """Falta directa por rotura o pérdida (RN-137)."""
    return await client.post(
        f"{BASE}/{uid}/faltas", json={"motivo": motivo, **extra}, headers=auth(actor)
    )


async def _anular_falta(client, actor, uid, falta_id, motivo="Era de otro estudiante."):
    return await client.patch(
        f"{BASE}/{uid}/faltas/{falta_id}/anulacion", json={"motivo": motivo}, headers=auth(actor)
    )


async def _suspender(client, actor, uid):
    return await client.post(
        f"{BASE}/{uid}/sanciones/suspender", json={"motivo": "Reincidencia"}, headers=auth(actor)
    )


async def _disciplina(client, actor, uid) -> dict:
    r = await client.get(f"{BASE}/{uid}/disciplina", headers=auth(actor))
    assert r.status_code == 200, r.text
    return r.json()


def _lab(anio: int, mes: int, dia: int, hora: int = 0, minuto: int = 0) -> datetime:
    return datetime(anio, mes, dia, hora, minuto, tzinfo=ZONA_HORARIA_LAB)


async def _fijar(db, clave: str, valor: int) -> None:
    (await db.get(ParametroGlobal, clave)).valor = valor
    await db.commit()


async def _avisos(db, uid: int) -> list[str]:
    filas = await db.scalars(
        select(Notificacion.tipo).where(Notificacion.usuario_id == uid).order_by(Notificacion.id)
    )
    return list(filas)


async def _contar(db, modelo, **filtro) -> int:
    return await db.scalar(select(func.count()).select_from(modelo).filter_by(**filtro))


@pytest.fixture
def reloj(monkeypatch):
    """Fija la hora con la que ``sanciones`` crea y cuenta las faltas (RN-102)."""

    def _fijar_hora(momento: datetime) -> None:
        monkeypatch.setattr(sanciones, "_ahora", lambda: momento.astimezone(UTC))

    return _fijar_hora


@pytest.fixture
async def escenario(crear_usuario):
    """Administrador local y estudiante de Ushuaia."""
    admin = await crear_usuario(R.ADMIN_LOCAL, U)
    alumno = await crear_usuario(R.ESTUDIANTE, U)
    return admin, alumno


class TestRegistrar:  # RN-100, RN-110
    async def test_admin_local_registra_un_llamado(self, client, db, escenario):  # AC-138
        admin, alumno = escenario
        r = await _llamar(client, admin, alumno.id, orden_id=17)

        assert r.status_code == 201, r.text
        body = r.json()
        assert body["llamado"]["motivo"] == "Devolvió la cámara dos días tarde."
        assert body["llamado"]["orden_id"] == 17
        assert body["llamado"]["estado"] == "pendiente"
        assert body["llamado"]["registrado_por_id"] == admin.id
        assert body["falta_creada"] is False and body["suspendido_hasta"] is None
        assert body["estado_disciplinario"] == {
            "semaforo": "amarillo", "llamados_pendientes": 1, "faltas_vigentes": 0,
            "llamados_por_falta": 3, "faltas_para_suspension": 2,
        }
        assert await _avisos(db, alumno.id) == ["LLAMADO_ATENCION"]
        aviso = await db.scalar(select(Notificacion).where(Notificacion.usuario_id == alumno.id))
        assert "Devolvió la cámara" in aviso.mensaje and aviso.correo_pendiente is True

    async def test_superadmin_registra_en_cualquier_sede(self, client, crear_usuario):
        sa = await crear_usuario(R.SUPERADMIN)
        alumno = await crear_usuario(R.ESTUDIANTE, RG)
        assert (await _llamar(client, sa, alumno.id)).status_code == 201

    @pytest.mark.parametrize("motivo", ["", "   "])
    async def test_motivo_obligatorio(self, client, escenario, motivo):  # AC-139
        admin, alumno = escenario
        r = await _llamar(client, admin, alumno.id, motivo=motivo)
        assert r.status_code == 422

    async def test_motivo_demasiado_largo(self, client, escenario):  # AC-139
        admin, alumno = escenario
        assert (await _llamar(client, admin, alumno.id, motivo="x" * 501)).status_code == 422

    @pytest.mark.parametrize(
        ("rol", "sede"),
        [(R.ESTUDIANTE, RG), (R.DOCENTE, RG), (R.ADMIN_LOCAL, U), (R.SUPERADMIN, None)],
    )
    async def test_fuera_de_alcance_responde_404(  # AC-140, P6
        self, client, db, crear_usuario, rol, sede
    ):
        admin = await crear_usuario(R.ADMIN_LOCAL, U)
        objetivo = await crear_usuario(rol, sede)
        r = await _llamar(client, admin, objetivo.id)
        assert r.status_code == 404 and r.json()["code"] == "USUARIO_NO_ENCONTRADO"
        assert await _contar(db, LlamadoAtencion) == 0

    async def test_inexistente_responde_404(self, client, escenario):
        admin, _ = escenario
        assert (await _llamar(client, admin, 99999)).status_code == 404

    @pytest.mark.parametrize("rol", [R.DOCENTE, R.ESTUDIANTE])
    async def test_solo_administradores(self, client, crear_usuario, rol):
        actor = await crear_usuario(rol, U)
        alumno = await crear_usuario(R.ESTUDIANTE, U)
        assert (await _llamar(client, actor, alumno.id)).status_code == 403


class TestFalta:  # RN-101, RN-108
    async def test_el_tercer_llamado_crea_una_falta(self, client, db, escenario):  # AC-141
        admin, alumno = escenario
        await _llamar_n(client, admin, alumno.id, 2)
        r = await _llamar(client, admin, alumno.id)

        body = r.json()
        assert body["falta_creada"] is True and body["suspendido_hasta"] is None
        assert body["llamado"]["estado"] == "en_falta"
        assert body["estado_disciplinario"]["llamados_pendientes"] == 0
        assert body["estado_disciplinario"]["faltas_vigentes"] == 1
        assert body["estado_disciplinario"]["semaforo"] == "amarillo"
        (falta,) = (await db.scalars(select(Falta).where(Falta.usuario_id == alumno.id))).all()
        assert await _contar(db, LlamadoAtencion, falta_id=falta.id) == 3
        assert await _avisos(db, alumno.id) == ["LLAMADO_ATENCION"] * 3 + ["SANCION_FALTA"]

    async def test_umbral_configurable(self, client, db, escenario):  # AC-141, RN-108
        admin, alumno = escenario
        await _fijar(db, "sanciones.llamados_por_falta", 2)
        await _llamar(client, admin, alumno.id)
        assert (await _llamar(client, admin, alumno.id)).json()["falta_creada"] is True

    async def test_bajar_el_umbral_no_recalcula(self, client, db, escenario):  # EC-68
        admin, alumno = escenario
        await _llamar_n(client, admin, alumno.id, 2)
        await _fijar(db, "sanciones.llamados_por_falta", 2)
        assert await _contar(db, Falta) == 0
        assert (await _llamar(client, admin, alumno.id)).json()["falta_creada"] is True

    async def test_llamados_simultaneos_crean_una_sola_falta(  # AC-145, RN-109
        self, client, db, escenario
    ):
        admin, alumno = escenario
        await _llamar_n(client, admin, alumno.id, 2)
        respuestas = await asyncio.gather(
            _llamar(client, admin, alumno.id, motivo="A"),
            _llamar(client, admin, alumno.id, motivo="B"),
        )
        assert [r.status_code for r in respuestas] == [201, 201]
        assert sorted(r.json()["falta_creada"] for r in respuestas) == [False, True]
        assert await _contar(db, Falta) == 1
        assert await _contar(db, LlamadoAtencion, falta_id=None) == 1


class TestSuspensionAutomatica:  # RN-104
    async def test_la_segunda_falta_suspende(self, client, db, escenario):  # AC-144
        admin, alumno = escenario
        token_alumno = auth(alumno)
        await _llamar_n(client, admin, alumno.id, 5)
        antes = datetime.now(UTC)
        r = await _llamar(client, admin, alumno.id)

        body = r.json()
        assert body["falta_creada"] is True
        hasta = datetime.fromisoformat(body["suspendido_hasta"])
        assert timedelta(days=30) - timedelta(minutes=1) < hasta - antes < timedelta(days=30, minutes=1)
        assert body["estado_disciplinario"]["semaforo"] == "rojo"
        assert body["estado_disciplinario"]["faltas_vigentes"] == 0  # usadas (Q-04)

        await db.refresh(alumno)
        assert alumno.estado == EstadoCuenta.SUSPENDIDO
        faltas = (await db.scalars(select(Falta).where(Falta.usuario_id == alumno.id))).all()
        assert len(faltas) == 2 and all(f.usada_en_suspension_en is not None for f in faltas)
        historial = await db.scalar(
            select(UsuarioHistorialEstado).where(
                UsuarioHistorialEstado.usuario_id == alumno.id,
                UsuarioHistorialEstado.estado_nuevo == EstadoCuenta.SUSPENDIDO,
            )
        )
        assert historial.origen == "USR-09" and historial.actor_id == admin.id
        assert historial.motivo == "Suspensión automática por acumulación de faltas (USR-09)."
        assert (await _avisos(db, alumno.id))[-2:] == ["SANCION_FALTA", "SANCION_SUSPENSION"]
        r = await client.get("/api/v1/auth/me", headers=token_alumno)
        assert r.status_code == 401 and r.json()["code"] == "TOKEN_REVOCADO"

    async def test_ya_suspendido_no_se_extiende(self, client, db, escenario):  # EC-67, D-05
        admin, alumno = escenario
        await _llamar_n(client, admin, alumno.id, 6)
        await db.refresh(alumno)
        hasta = alumno.suspendido_hasta
        r = await _llamar_n(client, admin, alumno.id, 6)
        assert r.json()["falta_creada"] is True and r.json()["suspendido_hasta"] is None
        await db.refresh(alumno)
        assert alumno.suspendido_hasta == hasta
        assert await _contar(db, Falta) == 4


class TestAnioCalendario:  # RN-102, D-14
    async def test_la_falta_del_31_12_no_cuenta_el_01_01(  # AC-153
        self, client, db, escenario, reloj
    ):
        admin, alumno = escenario
        db.add(Falta(usuario_id=alumno.id, creada_en=_lab(2026, 12, 31, 23, 59)))
        await db.commit()

        reloj(_lab(2026, 12, 31, 23, 59))
        assert (await _disciplina(client, admin, alumno.id))["faltas_vigentes"] == 1
        assert await semaforos_por_ids(db, [alumno.id]) == {alumno.id: "amarillo"}

        reloj(_lab(2027, 1, 1))
        assert await semaforos_por_ids(db, [alumno.id]) == {alumno.id: "verde"}
        body = await _disciplina(client, admin, alumno.id)
        assert body["semaforo"] == "verde" and body["faltas_vigentes"] == 0
        r = await _suspender(client, admin, alumno.id)
        assert r.status_code == 409 and r.json()["code"] == "SIN_FALTA_VIGENTE"
        r = await _llamar_n(client, admin, alumno.id, 3)
        assert r.json()["falta_creada"] is True and r.json()["suspendido_hasta"] is None
        assert r.json()["estado_disciplinario"]["faltas_vigentes"] == 1

    async def test_la_falta_del_01_01_cuenta_en_diciembre(  # AC-153
        self, client, db, escenario, reloj
    ):
        admin, alumno = escenario
        db.add(Falta(usuario_id=alumno.id, creada_en=_lab(2026, 1, 1)))
        await db.commit()
        reloj(_lab(2026, 12, 31, 23, 59))
        assert await semaforos_por_ids(db, [alumno.id]) == {alumno.id: "amarillo"}
        r = await _llamar_n(client, admin, alumno.id, 3)
        assert r.json()["suspendido_hasta"] is not None

    async def test_la_suspension_sigue_en_el_anio_nuevo(  # EC-81
        self, client, db, escenario, reloj
    ):
        admin, alumno = escenario
        reloj(_lab(2026, 12, 20, 10))
        await _romper(client, admin, alumno.id)
        hasta = (await _romper(client, admin, alumno.id)).json()["suspendido_hasta"]
        assert datetime.fromisoformat(hasta) == _lab(2027, 1, 19, 10)

        reloj(_lab(2027, 1, 1))
        assert await sanciones.procesar_vencimientos_de_suspension(db, _lab(2027, 1, 1)) == 0
        body = await _disciplina(client, admin, alumno.id)
        assert body["semaforo"] == "rojo" and body["suspendido_hasta"] == hasta

    async def test_los_llamados_pendientes_no_se_reinician(  # EC-82, Q-09
        self, client, db, escenario, reloj
    ):
        admin, alumno = escenario
        for dia in (10, 20):
            db.add(
                LlamadoAtencion(
                    usuario_id=alumno.id, motivo="Demora", creado_en=_lab(2026, 12, dia)
                )
            )
        await db.commit()
        reloj(_lab(2027, 1, 5))
        r = await _llamar(client, admin, alumno.id)
        assert r.json()["falta_creada"] is True
        assert r.json()["estado_disciplinario"]["faltas_vigentes"] == 1
        falta = await db.scalar(select(Falta))
        assert falta.creada_en == _lab(2027, 1, 5)

    async def test_el_historial_muestra_las_de_anios_anteriores(  # AC-196
        self, client, escenario, reloj
    ):
        admin, alumno = escenario
        reloj(_lab(2026, 6, 1))
        await _romper(client, admin, alumno.id, motivo="Perdió el trípode.", orden_id=17)
        reloj(_lab(2027, 3, 1))

        (falta,) = (await _disciplina(client, admin, alumno.id))["faltas"]
        assert falta["vigente"] is False
        assert falta["motivo"] == "Perdió el trípode." and falta["orden_id"] == 17
        assert falta["registrado_por_id"] == admin.id

        r = await client.get(f"{BASE}/me/disciplina", headers=auth(alumno))
        (propia,) = r.json()["faltas"]
        assert propia["vigente"] is False and propia["motivo"] == "Perdió el trípode."
        assert "registrado_por_id" not in propia and "anulada_por_id" not in propia  # P6


class TestFaltaDirecta:  # RN-137
    async def test_registrar(self, client, db, escenario):  # AC-191
        admin, alumno = escenario
        await _llamar_n(client, admin, alumno.id, 2)
        r = await _romper(client, admin, alumno.id, orden_id=17)

        assert r.status_code == 201, r.text
        body = r.json()
        assert body["falta"]["motivo"] == "Devolvió el lente roto."
        assert body["falta"]["orden_id"] == 17
        assert body["falta"]["registrado_por_id"] == admin.id
        assert body["falta"]["vigente"] is True
        assert body["suspendido_hasta"] is None
        assert body["estado_disciplinario"] == {
            "semaforo": "amarillo", "llamados_pendientes": 2, "faltas_vigentes": 1,
            "llamados_por_falta": 3, "faltas_para_suspension": 2,
        }
        assert await _contar(db, LlamadoAtencion, falta_id=None) == 2
        assert await _avisos(db, alumno.id) == ["LLAMADO_ATENCION"] * 2 + ["SANCION_FALTA"]
        # Habilita la suspensión decidida (RN-103).
        assert (await _suspender(client, admin, alumno.id)).status_code == 200

    @pytest.mark.parametrize("json", [{}, {"motivo": ""}, {"motivo": "  "}, {"motivo": "x" * 501}])
    async def test_motivo_invalido(self, client, db, escenario, json):  # AC-191
        admin, alumno = escenario
        r = await client.post(f"{BASE}/{alumno.id}/faltas", json=json, headers=auth(admin))
        assert r.status_code == 422
        assert await _contar(db, Falta) == 0

    @pytest.mark.parametrize(
        ("rol", "sede", "estado"),
        [
            (R.ESTUDIANTE, RG, EstadoCuenta.ACTIVO),
            (R.DOCENTE, RG, EstadoCuenta.ACTIVO),
            (R.ADMIN_LOCAL, U, EstadoCuenta.ACTIVO),
            (R.ESTUDIANTE, U, EstadoCuenta.INACTIVO),
            (R.DOCENTE, U, EstadoCuenta.INACTIVO),
        ],
    )
    async def test_fuera_de_alcance_responde_404(  # AC-191, P6
        self, client, db, crear_usuario, rol, sede, estado
    ):
        admin = await crear_usuario(R.ADMIN_LOCAL, U)
        objetivo = await crear_usuario(rol, sede, estado)
        r = await _romper(client, admin, objetivo.id)
        assert r.status_code == 404 and r.json()["code"] == "USUARIO_NO_ENCONTRADO"
        assert await _contar(db, Falta) == 0

    @pytest.mark.parametrize("rol", [R.DOCENTE, R.ESTUDIANTE])
    async def test_solo_administradores(self, client, crear_usuario, rol):  # Q-10
        actor = await crear_usuario(rol, U)
        alumno = await crear_usuario(R.ESTUDIANTE, U)
        assert (await _romper(client, actor, alumno.id)).status_code == 403
        assert (await _anular_falta(client, actor, alumno.id, 1)).status_code == 403

    @pytest.mark.parametrize("previa", ["directa", "por_llamados"])
    async def test_con_una_vigente_suspende(self, client, db, escenario, previa):  # AC-192
        admin, alumno = escenario
        token_alumno = auth(alumno)
        if previa == "directa":
            await _romper(client, admin, alumno.id)
        else:
            await _llamar_n(client, admin, alumno.id, 3)
        antes = datetime.now(UTC)
        r = await _romper(client, admin, alumno.id)

        body = r.json()
        hasta = datetime.fromisoformat(body["suspendido_hasta"])
        assert abs(hasta - antes - timedelta(days=30)) < timedelta(minutes=1)
        assert body["estado_disciplinario"]["semaforo"] == "rojo"
        assert body["falta"]["vigente"] is False  # usada en esta suspensión (Q-04)
        assert body["falta"]["usada_en_suspension_en"] is not None
        faltas = (await db.scalars(select(Falta))).all()
        assert len(faltas) == 2 and all(f.usada_en_suspension_en is not None for f in faltas)
        historial = await db.scalar(
            select(UsuarioHistorialEstado).where(
                UsuarioHistorialEstado.usuario_id == alumno.id,
                UsuarioHistorialEstado.estado_nuevo == EstadoCuenta.SUSPENDIDO,
            )
        )
        assert historial.origen == "USR-09" and historial.actor_id == admin.id
        assert (await _avisos(db, alumno.id))[-2:] == ["SANCION_FALTA", "SANCION_SUSPENSION"]
        r = await client.get("/api/v1/auth/me", headers=token_alumno)
        assert r.status_code == 401 and r.json()["code"] == "TOKEN_REVOCADO"

    async def test_simultanea_con_el_llamado_que_completa_otra(  # AC-193, RN-109
        self, client, db, escenario
    ):
        admin, alumno = escenario
        await _llamar_n(client, admin, alumno.id, 2)
        respuestas = await asyncio.gather(
            _llamar(client, admin, alumno.id), _romper(client, admin, alumno.id)
        )
        assert [r.status_code for r in respuestas] == [201, 201]
        assert sum(r.json()["suspendido_hasta"] is not None for r in respuestas) == 1
        assert await _contar(db, Falta) == 2
        assert await _contar(db, UsuarioHistorialEstado, origen="USR-09") == 1

    async def test_a_una_cuenta_suspendida_no_extiende(self, client, db, escenario):  # EC-83
        admin, alumno = escenario
        await _romper(client, admin, alumno.id)
        hasta = (await _romper(client, admin, alumno.id)).json()["suspendido_hasta"]
        for vigentes in (1, 2):  # ni siquiera al volver a llegar al umbral (D-05)
            r = await _romper(client, admin, alumno.id)
            assert r.status_code == 201 and r.json()["suspendido_hasta"] is None
            assert r.json()["falta"]["vigente"] is True
            assert r.json()["estado_disciplinario"]["faltas_vigentes"] == vigentes
        await db.refresh(alumno)
        assert alumno.suspendido_hasta == datetime.fromisoformat(hasta)


class TestAnularFalta:  # RN-138, D-16
    async def test_anular_una_directa_vigente(self, client, escenario):  # AC-194
        admin, alumno = escenario
        falta = (await _romper(client, admin, alumno.id)).json()["falta"]
        r = await _anular_falta(client, admin, alumno.id, falta["id"])

        assert r.status_code == 200, r.text
        body = r.json()
        assert body["anulada_en"] is not None and body["anulada_por_id"] == admin.id
        assert body["motivo_anulacion"] == "Era de otro estudiante."
        assert body["vigente"] is False
        disciplina = await _disciplina(client, admin, alumno.id)
        assert disciplina["semaforo"] == "verde" and disciplina["faltas_vigentes"] == 0
        assert disciplina["faltas"][0]["motivo_anulacion"] == "Era de otro estudiante."
        assert (await _suspender(client, admin, alumno.id)).status_code == 409
        # Ya no cuenta para la suspensión automática.
        assert (await _romper(client, admin, alumno.id)).json()["suspendido_hasta"] is None

    async def test_dos_veces(self, client, escenario):  # AC-194
        admin, alumno = escenario
        falta = (await _romper(client, admin, alumno.id)).json()["falta"]
        await _anular_falta(client, admin, alumno.id, falta["id"])
        r = await _anular_falta(client, admin, alumno.id, falta["id"])
        assert r.status_code == 409 and r.json()["code"] == "FALTA_NO_ANULABLE"

    async def test_usada_en_una_suspension(self, client, escenario):  # AC-194
        admin, alumno = escenario
        falta = (await _romper(client, admin, alumno.id)).json()["falta"]
        await _romper(client, admin, alumno.id)
        r = await _anular_falta(client, admin, alumno.id, falta["id"])
        assert r.status_code == 409 and r.json()["code"] == "FALTA_NO_ANULABLE"

    async def test_formada_por_llamados(self, client, db, escenario):  # AC-194, D-06
        admin, alumno = escenario
        await _llamar_n(client, admin, alumno.id, 3)
        falta_id = await db.scalar(select(Falta.id))
        r = await _anular_falta(client, admin, alumno.id, falta_id)
        assert r.status_code == 409 and r.json()["code"] == "FALTA_NO_ANULABLE"

    async def test_de_un_anio_anterior(self, client, escenario, reloj):  # RN-138: sólo vigentes
        admin, alumno = escenario
        reloj(_lab(2026, 6, 1))
        falta = (await _romper(client, admin, alumno.id)).json()["falta"]
        reloj(_lab(2027, 1, 1))
        r = await _anular_falta(client, admin, alumno.id, falta["id"])
        assert r.status_code == 409 and r.json()["code"] == "FALTA_NO_ANULABLE"

    async def test_motivo_obligatorio(self, client, escenario):
        admin, alumno = escenario
        falta = (await _romper(client, admin, alumno.id)).json()["falta"]
        r = await _anular_falta(client, admin, alumno.id, falta["id"], motivo=" ")
        assert r.status_code == 422

    async def test_inexistente_o_de_otro_usuario(self, client, crear_usuario, escenario):
        admin, alumno = escenario
        otro = await crear_usuario(R.ESTUDIANTE, U)
        falta = (await _romper(client, admin, alumno.id)).json()["falta"]
        for uid, falta_id in ((otro.id, falta["id"]), (alumno.id, 99999)):
            r = await _anular_falta(client, admin, uid, falta_id)
            assert r.status_code == 404 and r.json()["code"] == "FALTA_NO_ENCONTRADA"

    async def test_fuera_de_jurisdiccion(self, client, crear_usuario, escenario):  # P6
        admin, alumno = escenario
        ajeno = await crear_usuario(R.ADMIN_LOCAL, RG)
        falta = (await _romper(client, admin, alumno.id)).json()["falta"]
        r = await _anular_falta(client, ajeno, alumno.id, falta["id"])
        assert r.status_code == 404 and r.json()["code"] == "USUARIO_NO_ENCONTRADO"

    @pytest.mark.parametrize(
        "datos",
        [
            {"motivo": "  "},
            {"motivo": "x", "anulada_en": datetime(2026, 12, 1, tzinfo=UTC)},  # sin quién
            {"anulada_en": datetime(2026, 12, 1, tzinfo=UTC), "motivo_anulacion": "x"},  # sin motivo
            {
                "motivo": "x", "motivo_anulacion": "x",
                "anulada_en": datetime(2026, 12, 1, tzinfo=UTC),
                "usada_en_suspension_en": datetime(2026, 12, 1, tzinfo=UTC),
            },
        ],
    )
    async def test_invariantes_en_la_base(self, db, escenario, datos):  # §5.2, P5
        admin, alumno = escenario
        if "motivo_anulacion" in datos:
            datos = {**datos, "anulada_por_id": admin.id}
        db.add(Falta(usuario_id=alumno.id, **datos))
        with pytest.raises(IntegrityError):
            await db.commit()
        await db.rollback()


class TestSuspensionDecidida:  # RN-103
    async def test_con_falta_vigente(self, client, db, escenario):  # AC-142
        admin, alumno = escenario
        token_alumno = auth(alumno)
        await _llamar_n(client, admin, alumno.id, 3)
        antes = datetime.now(UTC)

        r = await client.post(
            f"{BASE}/{alumno.id}/sanciones/suspender",
            json={"motivo": "Reincidencia con equipos de alta gama."},
            headers=auth(admin),
        )

        assert r.status_code == 200, r.text
        assert r.json()["estado"] == "SUSPENDIDO"
        hasta = datetime.fromisoformat(r.json()["suspendido_hasta"])
        assert timedelta(days=30) - timedelta(minutes=1) < hasta - antes < timedelta(days=30, minutes=1)
        r = await client.get("/api/v1/auth/me", headers=token_alumno)
        assert r.status_code == 401 and r.json()["code"] == "TOKEN_REVOCADO"
        assert (await _avisos(db, alumno.id))[-1] == "SANCION_SUSPENSION"
        historial = await db.scalar(
            select(UsuarioHistorialEstado).where(
                UsuarioHistorialEstado.usuario_id == alumno.id,
                UsuarioHistorialEstado.estado_nuevo == EstadoCuenta.SUSPENDIDO,
            )
        )
        assert historial.origen == "USR-09" and historial.actor_id == admin.id

    async def test_duracion_configurable(self, client, db, escenario):  # RN-108
        admin, alumno = escenario
        await _fijar(db, "sanciones.dias_suspension", 14)
        await _llamar_n(client, admin, alumno.id, 3)
        r = await client.post(
            f"{BASE}/{alumno.id}/sanciones/suspender", json={"motivo": "x"}, headers=auth(admin)
        )
        hasta = datetime.fromisoformat(r.json()["suspendido_hasta"])
        assert hasta - datetime.now(UTC) > timedelta(days=13)

    async def test_sin_falta_vigente(self, client, escenario):  # AC-143
        admin, alumno = escenario
        await _llamar_n(client, admin, alumno.id, 2)
        r = await client.post(
            f"{BASE}/{alumno.id}/sanciones/suspender", json={"motivo": "x"}, headers=auth(admin)
        )
        assert r.status_code == 409 and r.json()["code"] == "SIN_FALTA_VIGENTE"

    async def test_ya_suspendido(self, client, escenario):
        admin, alumno = escenario
        await _llamar_n(client, admin, alumno.id, 6)
        r = await client.post(
            f"{BASE}/{alumno.id}/sanciones/suspender", json={"motivo": "x"}, headers=auth(admin)
        )
        assert r.status_code == 409 and r.json()["code"] == "TRANSICION_INVALIDA"

    async def test_fuera_de_alcance(self, client, crear_usuario):  # P6
        admin = await crear_usuario(R.ADMIN_LOCAL, U)
        alumno = await crear_usuario(R.ESTUDIANTE, RG)
        r = await client.post(
            f"{BASE}/{alumno.id}/sanciones/suspender", json={"motivo": "x"}, headers=auth(admin)
        )
        assert r.status_code == 404


class TestAnularYLevantar:  # RN-105, RN-106, RN-111
    async def test_anular_un_llamado_pendiente(self, client, db, escenario):  # AC-146
        admin, alumno = escenario
        llamado = (await _llamar(client, admin, alumno.id)).json()["llamado"]
        r = await client.patch(
            f"{BASE}/{alumno.id}/llamados/{llamado['id']}/anulacion",
            json={"motivo": "Se registró al alumno equivocado."},
            headers=auth(admin),
        )
        assert r.status_code == 200, r.text
        assert r.json()["estado"] == "anulado"
        assert r.json()["anulado_por_id"] == admin.id
        assert r.json()["motivo_anulacion"] == "Se registró al alumno equivocado."
        # Ya no cuenta: hacen falta tres llamados más para la falta.
        assert (await _llamar_n(client, admin, alumno.id, 2)).json()["falta_creada"] is False
        assert (await _llamar(client, admin, alumno.id)).json()["falta_creada"] is True

    async def test_no_se_anula_uno_que_forma_parte_de_una_falta(  # AC-146, D-06
        self, client, escenario
    ):
        admin, alumno = escenario
        llamado = (await _llamar_n(client, admin, alumno.id, 3)).json()["llamado"]
        url = f"{BASE}/{alumno.id}/llamados/{llamado['id']}/anulacion"
        r = await client.patch(url, json={"motivo": "x"}, headers=auth(admin))
        assert r.status_code == 409 and r.json()["code"] == "LLAMADO_NO_ANULABLE"

    async def test_no_se_anula_dos_veces(self, client, escenario):
        admin, alumno = escenario
        llamado = (await _llamar(client, admin, alumno.id)).json()["llamado"]
        url = f"{BASE}/{alumno.id}/llamados/{llamado['id']}/anulacion"
        assert (await client.patch(url, json={"motivo": "x"}, headers=auth(admin))).status_code == 200
        r = await client.patch(url, json={"motivo": "x"}, headers=auth(admin))
        assert r.status_code == 409 and r.json()["code"] == "LLAMADO_NO_ANULABLE"

    async def test_llamado_de_otro_usuario_responde_404(self, client, crear_usuario, escenario):
        admin, alumno = escenario
        otro = await crear_usuario(R.ESTUDIANTE, U)
        llamado = (await _llamar(client, admin, alumno.id)).json()["llamado"]
        r = await client.patch(
            f"{BASE}/{otro.id}/llamados/{llamado['id']}/anulacion",
            json={"motivo": "x"},
            headers=auth(admin),
        )
        assert r.status_code == 404

    async def test_levantar_conserva_el_historial(self, client, db, escenario):  # AC-147
        admin, alumno = escenario
        await _llamar_n(client, admin, alumno.id, 6)
        r = await client.patch(
            f"{BASE}/{alumno.id}/estado",
            json={"nuevo_estado": "ACTIVO", "motivo": "Se presentó a hablar."},
            headers=auth(admin),
        )
        assert r.status_code == 200, r.text
        assert await _contar(db, LlamadoAtencion) == 6
        assert await _contar(db, Falta) == 2
        r = await client.get(f"{BASE}/{alumno.id}/disciplina", headers=auth(admin))
        body = r.json()
        assert body["semaforo"] == "verde"  # EC-69: las faltas usadas ya no cuentan
        assert len(body["llamados"]) == 6 and len(body["faltas"]) == 2
        assert len(body["suspensiones"]) == 1


class TestVencimientos:  # RN-105
    async def test_procesar_sanciones_es_idempotente(self, db, crear_usuario):  # AC-148
        vencida = await crear_usuario(
            R.ESTUDIANTE, U, EstadoCuenta.SUSPENDIDO,
            suspendido_hasta=datetime.now(UTC) - timedelta(minutes=1),
        )
        vigente = await crear_usuario(
            R.ESTUDIANTE, U, EstadoCuenta.SUSPENDIDO,
            suspendido_hasta=datetime.now(UTC) + timedelta(days=1),
        )
        indefinida = await crear_usuario(R.ESTUDIANTE, U, EstadoCuenta.SUSPENDIDO)

        assert await sanciones.procesar_vencimientos_de_suspension(db) == 1
        await db.commit()
        assert await sanciones.procesar_vencimientos_de_suspension(db) == 0

        for usuario, estado in (
            (vencida, EstadoCuenta.ACTIVO),
            (vigente, EstadoCuenta.SUSPENDIDO),
            (indefinida, EstadoCuenta.SUSPENDIDO),
        ):
            await db.refresh(usuario)
            assert usuario.estado == estado
        await db.refresh(vencida)
        assert vencida.suspendido_hasta is None
        historial = await db.scalar(
            select(UsuarioHistorialEstado).where(
                UsuarioHistorialEstado.usuario_id == vencida.id,
                UsuarioHistorialEstado.estado_nuevo == EstadoCuenta.ACTIVO,
            )
        )
        assert historial.actor_id is None


    async def test_comando_de_la_cli(  # AC-148, CS-05
        self, db, crear_usuario, sessionmaker_, monkeypatch, capsys
    ):
        from argparse import Namespace

        from app.modules.users import cli

        vencida = await crear_usuario(
            R.ESTUDIANTE, U, EstadoCuenta.SUSPENDIDO,
            suspendido_hasta=datetime.now(UTC) - timedelta(minutes=1),
        )
        monkeypatch.setattr(cli, "AsyncSessionLocal", sessionmaker_)
        assert await cli._main(Namespace(comando="procesar-sanciones")) == 0
        assert "1 suspensiones vencidas" in capsys.readouterr().out
        assert await cli._main(Namespace(comando="procesar-sanciones")) == 0
        assert "0 suspensiones vencidas" in capsys.readouterr().out
        await db.refresh(vencida)
        assert vencida.estado == EstadoCuenta.ACTIVO


class TestLecturas:  # RN-107, P6
    async def test_semaforo(self, client, db, escenario, crear_usuario):  # AC-149
        admin, alumno = escenario
        url = f"{BASE}/{alumno.id}/disciplina"
        assert (await client.get(url, headers=auth(admin))).json()["semaforo"] == "verde"
        await _llamar(client, admin, alumno.id)
        assert (await client.get(url, headers=auth(admin))).json()["semaforo"] == "amarillo"
        await _llamar_n(client, admin, alumno.id, 2)  # falta vigente, sin pendientes
        body = (await client.get(url, headers=auth(admin))).json()
        assert body["semaforo"] == "amarillo" and body["llamados_pendientes"] == 0
        await _llamar_n(client, admin, alumno.id, 3)
        body = (await client.get(url, headers=auth(admin))).json()
        assert body["semaforo"] == "rojo" and body["suspendido_hasta"] is not None
        assert body["llamados"][0]["registrado_por_id"] == admin.id

    async def test_detalle_y_directorio_muestran_el_semaforo(self, client, escenario):  # RN-107
        admin, alumno = escenario
        await _llamar(client, admin, alumno.id)
        detalle = (await client.get(f"{BASE}/{alumno.id}", headers=auth(admin))).json()
        assert detalle["estado_disciplinario"] == "amarillo"
        pagina = (await client.get(BASE, headers=auth(admin))).json()
        colores = {u["id"]: u["estado_disciplinario"] for u in pagina["items"]}
        assert colores == {alumno.id: "amarillo", admin.id: None}

    async def test_docente_ve_solo_el_color_de_su_sede(  # AC-150
        self, client, crear_usuario, escenario
    ):
        admin, alumno = escenario
        docente = await crear_usuario(R.DOCENTE, U)
        de_otra_sede = await crear_usuario(R.ESTUDIANTE, RG)
        await _llamar(client, admin, alumno.id)

        ids = f"{alumno.id},{de_otra_sede.id},{docente.id},99999"
        r = await client.get(
            f"{BASE}/disciplina/semaforos", params={"ids": ids}, headers=auth(docente)
        )

        assert r.status_code == 200, r.text
        assert r.json() == {str(alumno.id): "amarillo"}

    async def test_semaforos_ids_invalidos(self, client, escenario):
        admin, _ = escenario
        r = await client.get(
            f"{BASE}/disciplina/semaforos", params={"ids": "1,a"}, headers=auth(admin)
        )
        assert r.status_code == 422
        demasiados = ",".join(str(i) for i in range(1, 102))
        r = await client.get(
            f"{BASE}/disciplina/semaforos", params={"ids": demasiados}, headers=auth(admin)
        )
        assert r.status_code == 422

    async def test_estudiante_no_pide_semaforos(self, client, escenario):
        _, alumno = escenario
        r = await client.get(
            f"{BASE}/disciplina/semaforos", params={"ids": str(alumno.id)}, headers=auth(alumno)
        )
        assert r.status_code == 403

    async def test_historial_propio_sin_datos_del_administrador(  # AC-151
        self, client, escenario
    ):
        admin, alumno = escenario
        await _llamar_n(client, admin, alumno.id, 3)
        r = await client.get(f"{BASE}/me/disciplina", headers=auth(alumno))
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["semaforo"] == "amarillo" and len(body["llamados"]) == 3
        assert len(body["faltas"]) == 1
        for llamado in body["llamados"]:
            assert "registrado_por_id" not in llamado and "anulado_por_id" not in llamado

    async def test_ficha_ajena_responde_404(self, client, crear_usuario):
        admin = await crear_usuario(R.ADMIN_LOCAL, U)
        alumno = await crear_usuario(R.ESTUDIANTE, RG)
        r = await client.get(f"{BASE}/{alumno.id}/disciplina", headers=auth(admin))
        assert r.status_code == 404


class TestDocentes:  # RN-100, Q-06
    """Las sanciones valen igual para un docente."""

    @pytest.fixture
    async def docente(self, crear_usuario):
        return await crear_usuario(R.DOCENTE, U)

    async def test_tres_llamados_y_una_rotura_suspenden(  # AC-209
        self, client, db, escenario, docente
    ):
        admin, _ = escenario
        await _llamar_n(client, admin, docente.id, 3)
        r = await _romper(client, admin, docente.id)

        assert r.status_code == 201, r.text
        assert r.json()["suspendido_hasta"] is not None
        await db.refresh(docente)
        assert docente.estado == EstadoCuenta.SUSPENDIDO
        assert await _avisos(db, docente.id) == [
            *["LLAMADO_ATENCION"] * 3, *["SANCION_FALTA"] * 2, "SANCION_SUSPENSION",
        ]

    async def test_suspension_decidida(self, client, escenario, docente):  # AC-209
        admin, _ = escenario
        assert (await _suspender(client, admin, docente.id)).status_code == 409
        await _romper(client, admin, docente.id)
        r = await _suspender(client, admin, docente.id)
        assert r.status_code == 200, r.text
        assert r.json()["estado"] == "SUSPENDIDO"
        assert r.json()["estado_disciplinario"] == "rojo"

    async def test_anular_una_falta(self, client, escenario, docente):  # AC-209
        admin, _ = escenario
        falta = (await _romper(client, admin, docente.id)).json()["falta"]
        r = await _anular_falta(client, admin, docente.id, falta["id"])
        assert r.status_code == 200 and r.json()["vigente"] is False

    async def test_ficha_directorio_e_historial_propio(self, client, escenario, docente):  # AC-209
        admin, _ = escenario
        await _llamar(client, admin, docente.id)

        ficha = await client.get(f"{BASE}/{docente.id}/disciplina", headers=auth(admin))
        assert ficha.status_code == 200 and ficha.json()["semaforo"] == "amarillo"
        pagina = (await client.get(BASE, headers=auth(admin))).json()
        colores = {u["id"]: u["estado_disciplinario"] for u in pagina["items"]}
        assert colores[docente.id] == "amarillo"
        propio = await client.get(f"{BASE}/me/disciplina", headers=auth(docente))
        assert propio.status_code == 200 and len(propio.json()["llamados"]) == 1
        assert "registrado_por_id" not in propio.json()["llamados"][0]  # P6

    async def test_un_docente_no_ve_el_semaforo_de_otro(  # AC-210, Q-11
        self, client, crear_usuario, escenario, docente
    ):
        admin, alumno = escenario
        colega = await crear_usuario(R.DOCENTE, U)
        await _llamar(client, admin, colega.id)
        ids = {"ids": f"{alumno.id},{colega.id},{docente.id}"}
        url = f"{BASE}/disciplina/semaforos"

        visto = await client.get(url, params=ids, headers=auth(docente))
        assert visto.json() == {str(alumno.id): "verde"}
        del_admin = await client.get(url, params=ids, headers=auth(admin))
        assert del_admin.json() == {
            str(alumno.id): "verde", str(colega.id): "amarillo", str(docente.id): "verde",
        }

    async def test_registro_desde_otro_modulo(self, db, docente):  # AC-209, §5.4
        resultado = await registrar_llamado_de_atencion(db, docente.id, motivo="Demora")
        assert resultado.estado.llamados_pendientes == 1


class TestInterfazPublica:  # §5.4, C20
    async def test_sin_commit_el_rollback_deshace_todo(self, db, escenario):  # AC-152
        admin, alumno = escenario
        for _ in range(5):
            await registrar_llamado_de_atencion(
                db, alumno.id, motivo="Demora", orden_id=3, registrado_por_id=admin.id
            )
        await db.rollback()
        assert await _contar(db, LlamadoAtencion) == 0
        assert await _contar(db, Falta) == 0
        assert await _contar(db, Notificacion) == 0

    async def test_falta_directa_sin_commit(self, db, escenario):  # AC-195
        admin, alumno = escenario
        await registrar_falta_directa(db, alumno.id, motivo="Rotura", registrado_por_id=admin.id)
        resultado = await registrar_falta_directa(db, alumno.id, motivo="Pérdida", orden_id=3)
        assert resultado.suspendido_hasta is not None and resultado.falta.orden_id == 3
        await db.rollback()
        assert await _contar(db, Falta) == 0
        assert await _contar(db, Notificacion) == 0
        await db.refresh(alumno)
        assert alumno.estado == EstadoCuenta.ACTIVO and alumno.suspendido_hasta is None

    @pytest.mark.parametrize(("rol", "motivo"), [(R.ADMIN_LOCAL, "x"), (R.ESTUDIANTE, "  ")])
    async def test_falta_directa_invalida(self, db, crear_usuario, rol, motivo):  # §5.4, EC-70
        usuario = await crear_usuario(rol, U)
        with pytest.raises(ValueError):
            await registrar_falta_directa(db, usuario.id, motivo=motivo)
        assert await _contar(db, Falta) == 0

    async def test_registra_y_suspende_en_la_transaccion_del_llamador(self, db, escenario):
        _, alumno = escenario
        for _ in range(5):
            await registrar_llamado_de_atencion(db, alumno.id, motivo="Demora")
        resultado = await registrar_llamado_de_atencion(db, alumno.id, motivo="Demora")
        await db.commit()
        assert resultado.falta_creada and resultado.suspendido_hasta is not None
        assert resultado.llamado.registrado_por_id is None
        historial = await db.scalar(
            select(UsuarioHistorialEstado).where(UsuarioHistorialEstado.origen == "USR-09")
        )
        assert historial.actor_id is None

    async def test_administrador_es_error_del_llamador(self, db, crear_usuario):  # EC-70
        admin = await crear_usuario(R.ADMIN_LOCAL, U)
        with pytest.raises(ValueError):
            await registrar_llamado_de_atencion(db, admin.id, motivo="x")
        assert await _contar(db, LlamadoAtencion) == 0

    async def test_semaforos_por_ids(self, db, crear_usuario, escenario):  # RN-107
        admin, alumno = escenario
        suspendido = await crear_usuario(R.ESTUDIANTE, RG, EstadoCuenta.SUSPENDIDO)
        limpio = await crear_usuario(R.ESTUDIANTE, RG)
        docente = await crear_usuario(R.DOCENTE, U)
        await registrar_llamado_de_atencion(db, alumno.id, motivo="Demora")
        await db.commit()
        colores = await semaforos_por_ids(
            db, [alumno.id, suspendido.id, limpio.id, docente.id, admin.id]
        )
        assert colores == {
            alumno.id: "amarillo", suspendido.id: "rojo", limpio.id: "verde", docente.id: "verde",
        }
        assert await semaforos_por_ids(db, []) == {}

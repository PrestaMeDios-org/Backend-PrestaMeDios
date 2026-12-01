"""Avisos al solicitante (SPEC-05 §10.3, plan §8.5.8; T2.13 y T3.10; C-N01 de SPEC-06).

Cada transición llama a `notifications.crear_notificacion` dentro de su transacción,
antes del `commit`: si la transición falla, el aviso tampoco queda (RN-N10).

| Transición | Tipo | Severidad |
| :-- | :-- | :-- |
| Aprobar | `ORDEN_APROBADA` (retiro) | normal |
| Aprobar con ajuste horario (PRE-18) | `ORDEN_HORARIO_AJUSTADO` (retiro y devolución) | crítica |
| Rechazar | `ORDEN_RECHAZADA` (motivo) | normal |
| Cancelar una aprobada (administrador) | `ORDEN_CANCELADA` (motivo) | normal |
| Cancelación forzada de una línea (PRE-17) | `ORDEN_CANCELACION_FORZADA` (motivo) | crítica |

El solicitante que cancela su propia orden no recibe aviso, y entregar o devolver no
avisan: §10.3 no los lista. El no retiro y la demora llegan con la Fase 4 (PRE-08).
"""

from datetime import datetime, timedelta

import pytest
from sqlalchemy import select

from app.core.enums import RolUsuario, SedeEnum
from app.core.settings import ZONA_HORARIA_LAB, ahora_lab
from app.modules.inventory.enums import EstadoUnidadEnum as U
from app.modules.loans.enums import EstadoDetalleEnum as L
from app.modules.loans.enums import EstadoOrdenEnum
from app.modules.loans.models import DetallePrestamo, OrdenPedido
from app.modules.notifications.enums import Severidad
from app.modules.notifications.models import Notificacion
from tests.conftest import auth

pytestmark = pytest.mark.integracion

BASE = "/api/v1/loans"
E, A = RolUsuario.ESTUDIANTE, RolUsuario.ADMIN_LOCAL
USH = SedeEnum.USHUAIA

RETIRO = (ahora_lab() + timedelta(days=7)).replace(hour=10, minute=0, second=0, microsecond=0)
DEVOLUCION = RETIRO + timedelta(days=2, hours=5)
MOTIVO = "La unidad se dañó en otro préstamo"


@pytest.fixture
def orden(db, crear_usuario, crear_equipamiento):
    """Fábrica: una orden de Ushuaia con una línea por estado indicado.

    Las líneas ``reservado`` y ``entregado`` llevan su unidad (en el estado físico que
    corresponde); las ``pendiente``, ninguna. Devuelve ``(orden, solicitante, equipo)``.
    """

    async def _crear(estado: EstadoOrdenEnum, *lineas: L, retiro: datetime = RETIRO):
        solicitante = await crear_usuario(E, USH)
        fisico = tuple(U.PRESTADO if e is L.ENTREGADO else U.DISPONIBLE for e in lineas)
        eq = await crear_equipamiento(sede=USH, estados=fisico)
        devolucion = retiro + (DEVOLUCION - RETIRO)
        detalles = [
            DetallePrestamo(
                equipamiento_id=eq.id,
                unidad_fisica_id=None if e is L.PENDIENTE else unidad.id,
                estado=e,
                retiro_pactado=retiro,
                devolucion_pactada=devolucion,
                fin_ocupacion=devolucion,
                entregado_en=retiro if e is L.ENTREGADO else None,
            )
            for e, unidad in zip(lineas, eq.unidades, strict=True)
        ]
        nueva = OrdenPedido(
            solicitante_id=solicitante._cache_auth["id"],
            sede=USH,
            estado=estado,
            detalles=detalles,
        )
        db.add(nueva)
        await db.commit()
        return nueva, solicitante, eq

    return _crear


async def _avisos(db) -> list[Notificacion]:
    stmt = select(Notificacion).order_by(Notificacion.id).execution_options(populate_existing=True)
    return list((await db.scalars(stmt)).all())


def _corta(instante: datetime) -> str:
    return instante.astimezone(ZONA_HORARIA_LAB).strftime("%d/%m %H:%M")


async def _patch_orden(client, usuario, orden_id: int, cuerpo: dict):
    return await client.patch(
        f"{BASE}/ordenes/{orden_id}/estado", json=cuerpo, headers=auth(usuario)
    )


async def _patch_linea(client, usuario, orden_id: int, detalle_id: int, cuerpo: dict):
    return await client.patch(
        f"{BASE}/ordenes/{orden_id}/detalles/{detalle_id}/estado",
        json=cuerpo,
        headers=auth(usuario),
    )


def _aprobacion(o: OrdenPedido, eq, **extra) -> dict:
    asignaciones = [
        {"detalle_id": d.id, "unidad_fisica_id": u.id}
        for d, u in zip(o.detalles, eq.unidades, strict=True)
    ]
    return {"estado": "aprobada", "asignaciones": asignaciones, **extra}


def _es_para(aviso: Notificacion, o: OrdenPedido, solicitante) -> None:
    assert aviso.usuario_id == solicitante._cache_auth["id"]
    assert (aviso.referencia_modulo, aviso.referencia_id) == ("loans", o.id)
    assert f"N° {o.id}" in aviso.mensaje
    assert aviso.leida_en is None


# ── Aprobar, rechazar y cancelar (T2.13) ─────────────────────────────────────


async def test_aprobar_avisa_al_solicitante_con_el_retiro(client, db, crear_usuario, orden):
    o, ana, eq = await orden(EstadoOrdenEnum.PENDIENTE, L.PENDIENTE)
    admin = await crear_usuario(A, USH)

    r = await _patch_orden(client, admin, o.id, _aprobacion(o, eq))

    assert r.status_code == 200, r.json()
    [aviso] = await _avisos(db)
    _es_para(aviso, o, ana)
    assert (aviso.tipo, aviso.severidad) == ("ORDEN_APROBADA", Severidad.NORMAL)
    assert f"Retiro: {_corta(RETIRO)}." in aviso.mensaje


async def test_aprobar_con_ajuste_avisa_el_horario_nuevo_como_critico(
    client, db, crear_usuario, orden
):  # PRE-18: un solo aviso, el del horario ajustado
    o, ana, eq = await orden(EstadoOrdenEnum.PENDIENTE, L.PENDIENTE, L.PENDIENTE)
    admin = await crear_usuario(A, USH)
    retiro = (RETIRO + timedelta(days=1)).replace(hour=11)
    devolucion = (retiro + timedelta(days=1)).replace(hour=14)
    ajuste = {"nuevo_retiro": retiro.isoformat(), "nueva_devolucion": devolucion.isoformat()}

    r = await _patch_orden(client, admin, o.id, _aprobacion(o, eq, **ajuste))

    assert r.status_code == 200, r.json()
    [aviso] = await _avisos(db)
    _es_para(aviso, o, ana)
    assert (aviso.tipo, aviso.severidad) == ("ORDEN_HORARIO_AJUSTADO", Severidad.CRITICA)
    assert f"Retiro: {_corta(retiro)}. Devolución: {_corta(devolucion)}." in aviso.mensaje


async def test_rechazar_avisa_con_el_motivo(client, db, crear_usuario, orden):
    o, ana, _ = await orden(EstadoOrdenEnum.PENDIENTE, L.PENDIENTE)
    admin = await crear_usuario(A, USH)

    r = await _patch_orden(client, admin, o.id, {"estado": "rechazada", "motivo": "Sin aval"})

    assert r.status_code == 200, r.json()
    [aviso] = await _avisos(db)
    _es_para(aviso, o, ana)
    assert (aviso.tipo, aviso.severidad) == ("ORDEN_RECHAZADA", Severidad.NORMAL)
    assert "Motivo: Sin aval." in aviso.mensaje


async def test_el_admin_que_cancela_una_aprobada_avisa_con_el_motivo(
    client, db, crear_usuario, orden
):
    o, ana, _ = await orden(EstadoOrdenEnum.APROBADA, L.RESERVADO)
    admin = await crear_usuario(A, USH)

    r = await _patch_orden(client, admin, o.id, {"estado": "cancelada", "motivo": "Corte de luz"})

    assert r.status_code == 200, r.json()
    [aviso] = await _avisos(db)
    _es_para(aviso, o, ana)
    assert (aviso.tipo, aviso.severidad) == ("ORDEN_CANCELADA", Severidad.NORMAL)
    assert "Motivo: Corte de luz." in aviso.mensaje


async def test_el_solicitante_que_cancela_su_orden_no_recibe_aviso(client, db, orden):
    o, ana, _ = await orden(EstadoOrdenEnum.PENDIENTE, L.PENDIENTE)

    r = await _patch_orden(client, ana, o.id, {"estado": "cancelada"})

    assert r.status_code == 200, r.json()
    assert await _avisos(db) == []


# ── Mostrador (T3.10) ────────────────────────────────────────────────────────


async def test_la_cancelacion_forzada_avisa_como_critica(client, db, crear_usuario, orden):
    # Con otra línea que sigue reservada: la orden no cierra, pero el aviso llega igual.
    o, ana, _ = await orden(EstadoOrdenEnum.APROBADA, L.RESERVADO, L.RESERVADO)
    admin = await crear_usuario(A, USH)

    r = await _patch_linea(
        client, admin, o.id, o.detalles[0].id, {"estado": "cancelado", "motivo": MOTIVO}
    )

    assert r.status_code == 200, r.json()
    assert r.json()["estado"] == "aprobada"
    [aviso] = await _avisos(db)
    _es_para(aviso, o, ana)
    assert (aviso.tipo, aviso.severidad) == ("ORDEN_CANCELACION_FORZADA", Severidad.CRITICA)
    assert f"Motivo: {MOTIVO}." in aviso.mensaje


@pytest.mark.parametrize(
    ("linea", "cuerpo"),
    [(L.RESERVADO, {"estado": "entregado"}), (L.ENTREGADO, {"estado": "devuelto"})],
)
async def test_entregar_y_devolver_no_avisan(client, db, crear_usuario, orden, linea, cuerpo):
    o, _, _ = await orden(EstadoOrdenEnum.APROBADA, linea)
    admin = await crear_usuario(A, USH)

    r = await _patch_linea(client, admin, o.id, o.detalles[0].id, cuerpo)

    assert r.status_code == 200, r.json()
    assert await _avisos(db) == []


# ── Sin transición no hay aviso (RN-N10) ─────────────────────────────────────


async def test_si_la_base_rechaza_la_aprobacion_no_queda_aviso(
    client, db, crear_usuario, crear_linea, orden
):  # AC-L23: el EXCLUDE rechaza el solapamiento en el commit y se deshace todo
    o, _, eq = await orden(EstadoOrdenEnum.PENDIENTE, L.PENDIENTE)
    await crear_linea(eq, eq.unidades[0], L.RESERVADO, retiro=RETIRO - timedelta(days=1))
    admin = await crear_usuario(A, USH)

    r = await _patch_orden(client, admin, o.id, _aprobacion(o, eq))

    assert r.status_code == 409, r.json()
    assert r.json()["code"] == "UNIDAD_NO_DISPONIBLE"
    assert await _avisos(db) == []


async def test_una_forzada_rechazada_no_deja_aviso(client, db, crear_usuario, orden):
    # La línea ya se entregó: 409 TRANSICION_INVALIDA y nada queda guardado.
    o, _, _ = await orden(EstadoOrdenEnum.APROBADA, L.ENTREGADO)
    admin = await crear_usuario(A, USH)

    r = await _patch_linea(
        client, admin, o.id, o.detalles[0].id, {"estado": "cancelado", "motivo": MOTIVO}
    )

    assert r.status_code == 409
    assert await _avisos(db) == []

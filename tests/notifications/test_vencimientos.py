"""SPEC-06 Fase C · Alertas de vencimiento y demora (NOV-03, §6.4.4) — NTF-35 y NTF-36.

`loans.lineas_entregadas_hasta` (C-N09) todavía no existe: se simula con el contrato de
§6.4.5, filtrando por ``hasta`` como lo hará `loans`.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select

from app.core.enums import RolUsuario
from app.core.settings import ahora_lab
from app.modules.notifications import cli, dependencias
from app.modules.notifications.models import Notificacion
from app.modules.notifications.vencimientos import avisar_vencimientos

pytestmark = pytest.mark.integracion


@dataclass(frozen=True)
class Linea:  # contrato de `loans.lineas_entregadas_hasta` (C-N09)
    linea_id: int
    orden_id: int
    solicitante_id: int
    devolucion_pactada: datetime


@pytest.fixture
def lineas(monkeypatch):
    """Simula `loans`: guarda líneas entregadas y devuelve las que vencen antes de ``hasta``."""
    registro: list[Linea] = []
    pedidos: list[datetime] = []

    async def _lineas_entregadas_hasta(db, hasta):
        pedidos.append(hasta)
        return [linea for linea in registro if linea.devolucion_pactada < hasta]

    monkeypatch.setattr(dependencias, "lineas_entregadas_hasta", _lineas_entregadas_hasta)

    def _agregar(usuario, orden_id: int, horas: float) -> None:
        registro.append(
            Linea(len(registro) + 1, orden_id, usuario._cache_auth["id"], ahora_lab() + timedelta(hours=horas))
        )

    _agregar.pedidos = pedidos  # type: ignore[attr-defined]
    return _agregar


async def _avisos(db) -> list[tuple[str, int, int, bool]]:
    db.expire_all()
    filas = await db.scalars(select(Notificacion).order_by(Notificacion.referencia_id))
    return [(n.tipo, n.referencia_id, n.usuario_id, n.correo_pendiente) for n in filas]


async def test_avisa_por_vencer_y_demorados_una_vez_por_orden(db, crear_usuario, lineas):  # NTF-35
    ana = await crear_usuario(RolUsuario.ESTUDIANTE)
    uid = ana._cache_auth["id"]
    lineas(ana, orden_id=1, horas=5)  # vence en 5 h → por vencer
    lineas(ana, orden_id=1, horas=6)  # misma orden: un solo aviso
    lineas(ana, orden_id=2, horas=-3)  # ya venció → demorado
    lineas(ana, orden_id=3, horas=48)  # fuera de las 24 h: todavía no

    r = await avisar_vencimientos(db)
    assert (r.por_vencer, r.demorados, r.repetidos) == (1, 1, 0)
    assert await _avisos(db) == [
        ("PRESTAMO_POR_VENCER", 1, uid, True),
        ("PRESTAMO_DEMORADO", 2, uid, True),
    ]
    pedido = lineas.pedidos[0]
    assert timedelta(hours=23, minutes=59) < pedido - ahora_lab() <= timedelta(hours=24)

    r = await avisar_vencimientos(db)  # otra corrida: no repite
    assert (r.por_vencer, r.demorados, r.repetidos) == (0, 0, 2)
    assert len(await _avisos(db)) == 2


async def test_la_ventana_sale_del_parametro(db, crear_usuario, lineas, set_parametro):  # NTF-35 (P8)
    ana = await crear_usuario(RolUsuario.ESTUDIANTE)
    lineas(ana, orden_id=9, horas=40)
    assert (await avisar_vencimientos(db)).por_vencer == 0
    await set_parametro("notificacion.aviso_vencimiento_horas", 48)
    assert (await avisar_vencimientos(db)).por_vencer == 1


async def test_cuando_vence_pasa_a_demorado(db, crear_usuario, lineas, monkeypatch):  # NTF-35
    ana = await crear_usuario(RolUsuario.ESTUDIANTE)
    lineas(ana, orden_id=4, horas=2)
    assert (await avisar_vencimientos(db)).por_vencer == 1
    from app.modules.notifications import vencimientos

    monkeypatch.setattr(vencimientos, "ahora_lab", lambda: ahora_lab() + timedelta(hours=3))
    r = await avisar_vencimientos(db)
    assert (r.por_vencer, r.demorados) == (0, 1)
    assert [a[0] for a in await _avisos(db)] == ["PRESTAMO_POR_VENCER", "PRESTAMO_DEMORADO"]


async def test_sin_la_funcion_de_loans_falla_claro(db):  # NTF-36
    with pytest.raises(dependencias.DependenciaPendiente, match="lineas_entregadas_hasta"):
        await avisar_vencimientos(db)


def test_parser_avisar_vencimientos():
    assert cli.construir_parser().parse_args(["avisar-vencimientos"]).comando == "avisar-vencimientos"

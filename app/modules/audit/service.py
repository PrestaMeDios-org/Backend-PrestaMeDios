"""Une los movimientos de cada módulo (USR-08; SPEC-14 RN-130…RN-135)."""

import base64
import binascii
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auditoria import Movimiento, TipoMovimiento
from app.core.deps import resolver_alcance_sede
from app.core.enums import RolUsuario, SedeEnum
from app.core.errors import AppError
from app.modules.audit.fuentes import Fuente, fuentes_para
from app.modules.config.service import obtener_parametro
from app.modules.users.models import Usuario
from app.modules.users.service import DatosPublicosUsuario, datos_publicos_por_ids

ClaveCursor = tuple[datetime, str, int]
"""``(fecha, tipo, clave_orden)``: ordena y desempata los movimientos (D-09, EC-79)."""


@dataclass(frozen=True, slots=True)
class FiltrosAuditoria:
    desde: datetime | None
    hasta: datetime | None
    sede: SedeEnum | None = None
    tipos: Collection[TipoMovimiento] = ()
    persona_id: int | None = None


@dataclass(frozen=True, slots=True)
class Pagina:
    items: list[Movimiento]
    actores: dict[int, DatosPublicosUsuario]
    siguiente: str | None
    fuentes_pendientes: list[str]


# ── Cursor ───────────────────────────────────────────────────────────────────


def _clave(m: Movimiento) -> ClaveCursor:
    return m.fecha, m.tipo.value, m.clave_orden


def _codificar(m: Movimiento) -> str:
    fecha, tipo, orden = _clave(m)
    return base64.urlsafe_b64encode(f"{fecha.isoformat()}|{tipo}|{orden}".encode()).decode()


def _decodificar(cursor: str) -> ClaveCursor:
    try:
        fecha, tipo, orden = base64.urlsafe_b64decode(cursor.encode()).decode().split("|")
        clave = datetime.fromisoformat(fecha), TipoMovimiento(tipo).value, int(orden)
        if clave[0].tzinfo is None:
            raise ValueError("fecha sin zona")
    except (ValueError, binascii.Error) as exc:
        raise AppError(422, "VALIDACION", "El cursor de la página no es válido.") from exc
    return clave


# ── Consulta ─────────────────────────────────────────────────────────────────


async def _validar_rango(db: AsyncSession, filtros: FiltrosAuditoria) -> tuple[datetime, datetime]:
    """RN-135: rango obligatorio, no invertido y de a lo sumo ``auditoria.max_dias_consulta``."""
    max_dias = int(await obtener_parametro(db, "auditoria.max_dias_consulta"))
    desde, hasta = filtros.desde, filtros.hasta
    if desde is None or hasta is None or not timedelta(0) < hasta - desde <= timedelta(max_dias):
        raise AppError(
            422,
            "RANGO_INVALIDO",
            f"Indicá desde y hasta, en orden y con {max_dias} días de diferencia como máximo.",
        )
    return desde, hasta


async def _leer_fuente(
    db: AsyncSession,
    fuente: Fuente,
    *,
    sedes: list[SedeEnum] | None,
    desde: datetime,
    hasta: datetime,
    filtros: FiltrosAuditoria,
    cursor: ClaveCursor | None,
    necesarios: int,
) -> list[Movimiento]:
    """Los ``necesarios`` movimientos más nuevos de la fuente que todavía no se mostraron.

    La fuente corta por cantidad y sólo conoce la fecha del cursor. Si llenó su límite, de la
    fecha más vieja que devolvió pueden faltar movimientos: esos se dejan afuera. Si así no
    alcanzan (muchos con la misma fecha, ya mostrados o de otro tipo), se le pide más (EC-79).
    """
    limite = necesarios + 2  # la fila del cursor y la fecha incompleta del final
    while True:
        lote = await fuente.movimientos(
            db,
            sedes=sedes,
            desde=desde,
            hasta=hasta,
            persona_id=filtros.persona_id,
            antes_de=cursor[0] if cursor else None,
            limite=limite,
        )
        completo = len(lote) < limite
        incompleta = None if completo else min(m.fecha for m in lote)
        utiles = [
            m
            for m in lote
            if m.fecha != incompleta
            and (not filtros.tipos or m.tipo in filtros.tipos)
            and (cursor is None or _clave(m) < cursor)
        ]
        if completo or len(utiles) >= necesarios:
            return utiles
        limite *= 4


async def consultar(
    db: AsyncSession,
    actor: Usuario,
    filtros: FiltrosAuditoria,
    *,
    antes_de: str | None = None,
    limite: int = 50,
) -> Pagina:
    """Movimientos visibles para ``actor``, del más nuevo al más viejo (RN-130…RN-135)."""
    desde, hasta = await _validar_rango(db, filtros)
    alcance: list[SedeEnum] | None = resolver_alcance_sede(actor, filtros.sede)
    if actor.rol == RolUsuario.SUPERADMIN and filtros.sede is None:
        alcance = None  # incluye los movimientos sin sede
    cursor = _decodificar(antes_de) if antes_de is not None else None
    fuentes, pendientes = fuentes_para(filtros.tipos)

    movimientos: list[Movimiento] = []
    for fuente in fuentes:
        if fuente.con_sede or alcance is None:
            movimientos += await _leer_fuente(
                db, fuente, sedes=alcance, desde=desde, hasta=hasta, filtros=filtros,
                cursor=cursor, necesarios=limite + 1,
            )
    movimientos.sort(key=_clave, reverse=True)
    items = movimientos[:limite]
    return Pagina(
        items=items,
        actores=await datos_publicos_por_ids(
            db, {m.actor_id for m in items if m.actor_id is not None}
        ),
        siguiente=_codificar(items[-1]) if len(movimientos) > limite else None,
        fuentes_pendientes=pendientes,
    )

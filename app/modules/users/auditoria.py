"""Movimientos de `users` para la auditoría global (USR-08, SPEC-14 §6.2, plan §6.2).

Contrato en ``app/core/auditoria.py``. Sólo lectura, sin ``commit``. La sede de un movimiento
es la **actual** del afectado, porque estas tablas no guardan la del momento (Q-04, EC-78).
"""

from collections.abc import Callable, Collection
from datetime import datetime
from typing import Any

from sqlalchemy import ColumnElement, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auditoria import Movimiento, TipoMovimiento, condiciones_de_rango, mas_recientes
from app.core.enums import EstadoCuenta, SedeEnum
from app.core.settings import ZONA_HORARIA_LAB
from app.modules.users.models import (
    DelegacionSuperadmin,
    Falta,
    LlamadoAtencion,
    Usuario,
    UsuarioHistorialCambios,
    UsuarioHistorialEstado,
)

E, T = EstadoCuenta, TipoMovimiento

_RESUMEN_ESTADO: dict[tuple[EstadoCuenta | None, EstadoCuenta], str] = {
    (None, E.PENDIENTE_APROBACION): "Se registró; la cuenta quedó pendiente de aprobación.",
    (E.RECHAZADO, E.PENDIENTE_APROBACION): "Se volvió a registrar tras un rechazo.",
    (None, E.ACTIVO): "Dio de alta la cuenta.",
    (E.PENDIENTE_APROBACION, E.ACTIVO): "Aprobó la cuenta.",
}
_RESUMEN_ESTADO_NUEVO: dict[EstadoCuenta, str] = {
    E.PENDIENTE_APROBACION: "Dejó la cuenta pendiente de aprobación.",
    E.ACTIVO: "Reactivó la cuenta.",
    E.RECHAZADO: "Rechazó la cuenta.",
    E.SUSPENDIDO: "Suspendió la cuenta.",
    E.INACTIVO: "Dio de baja la cuenta.",
}

# RN-133: se nombra el campo, nunca su valor.
_NOMBRE_CAMPO = {
    "dni": "DNI",
    "telefono": "teléfono",
    "password": "contraseña",
    "foto_id": "foto",
}

_FIN_DELEGACION = {
    "VENCIDA": "Venció la delegación del rol de Superadministrador.",
    "REVOCADA": "Revocó la delegación del rol de Superadministrador.",
    "CUENTA_INACTIVA": (
        "Terminó la delegación del rol de Superadministrador: la cuenta dejó de estar activa."
    ),
}


async def _leer(
    db: AsyncSession,
    modelo: Any,
    *,
    afectado_id: Any,
    fecha: Any,
    actor: Any,
    a_movimiento: Callable[[Any, str, SedeEnum | None], Movimiento],
    sedes: list[SedeEnum] | None,
    desde: datetime,
    hasta: datetime,
    persona_id: int | None,
    antes_de: datetime | None,
    limite: int,
    condiciones: tuple[ColumnElement[bool], ...] = (),
) -> list[Movimiento]:
    """Filas de ``modelo`` con el nombre y la sede de la persona afectada."""
    stmt = (
        select(modelo, Usuario.nombre, Usuario.apellido, Usuario.sede)
        .join(Usuario, Usuario.id == afectado_id)
        .where(*condiciones_de_rango(fecha, desde, hasta, antes_de), *condiciones)
        .order_by(fecha.desc(), modelo.id.desc())
        .limit(limite)
    )
    if sedes is not None:
        stmt = stmt.where(Usuario.sede.in_(sedes))
    if persona_id is not None:
        stmt = stmt.where(or_(afectado_id == persona_id, actor == persona_id))
    return [
        a_movimiento(fila, f"{nombre} {apellido}", sede)
        for fila, nombre, apellido, sede in (await db.execute(stmt)).all()
    ]


def _resumen_estado(fila: UsuarioHistorialEstado) -> str:
    return _RESUMEN_ESTADO.get(
        (fila.estado_anterior, fila.estado_nuevo), _RESUMEN_ESTADO_NUEVO[fila.estado_nuevo]
    )


def _resumen_edicion(fila: UsuarioHistorialCambios) -> str:
    campos = sorted((_NOMBRE_CAMPO.get(c, c) for c in fila.cambios), key=str.lower)
    return f"Editó los datos: {', '.join(campos)}."


async def movimientos_de_cuentas(
    db: AsyncSession,
    *,
    sedes: list[SedeEnum] | None,
    desde: datetime,
    hasta: datetime,
    persona_id: int | None = None,
    antes_de: datetime | None = None,
    limite: int = 50,
    tipos: Collection[TipoMovimiento] = (T.CUENTA_ESTADO, T.CUENTA_EDICION),
) -> list[Movimiento]:
    """Cambios de estado y ediciones de cuentas (USR-04, USR-05; RN-22, RN-34).

    Las suspensiones por sanción (``origen = 'USR-09'``) son de ``movimientos_de_sanciones``.
    ``tipos`` evita leer una tabla que el filtro va a descartar.
    """
    comunes: dict[str, Any] = dict(
        sedes=sedes, desde=desde, hasta=hasta, persona_id=persona_id, antes_de=antes_de,
        limite=limite,
    )
    leidos: list[Movimiento] = []
    if T.CUENTA_ESTADO in tipos:
        H = UsuarioHistorialEstado
        leidos += await _leer(
            db, H, afectado_id=H.usuario_id, fecha=H.created_at, actor=H.actor_id,
            condiciones=(H.origen.is_(None),),
            a_movimiento=lambda f, persona, sede: Movimiento(
                fecha=f.created_at, tipo=T.CUENTA_ESTADO, sede=sede, actor_id=f.actor_id,
                afectado=persona, resumen=_resumen_estado(f),
                referencia=("users", f.usuario_id), clave_orden=f.id,
            ),
            **comunes,
        )
    if T.CUENTA_EDICION in tipos:
        C = UsuarioHistorialCambios
        leidos += await _leer(
            db, C, afectado_id=C.usuario_id, fecha=C.created_at, actor=C.actor_id,
            a_movimiento=lambda f, persona, sede: Movimiento(
                fecha=f.created_at, tipo=T.CUENTA_EDICION, sede=sede, actor_id=f.actor_id,
                afectado=persona, resumen=_resumen_edicion(f),
                referencia=("users", f.usuario_id), clave_orden=f.id,
            ),
            **comunes,
        )
    return mas_recientes(leidos, limite)


def _resumen_falta(falta: Falta) -> str:
    if falta.motivo is None:  # RN-101: la formaron los llamados
        return "Falta por acumulación de llamados de atención."
    return f"Registró una falta: {falta.motivo}"


async def movimientos_de_sanciones(
    db: AsyncSession,
    *,
    sedes: list[SedeEnum] | None,
    desde: datetime,
    hasta: datetime,
    persona_id: int | None = None,
    antes_de: datetime | None = None,
    limite: int = 50,
) -> list[Movimiento]:
    """Llamados, faltas, sus anulaciones y suspensiones por sanción (USR-09, SPEC-13).

    Los motivos se muestran: el administrador ya los ve en la ficha (RN-133).
    """
    L, F, H = LlamadoAtencion, Falta, UsuarioHistorialEstado
    # (modelo, fecha, actor, resumen, condiciones); la posición va en `clave_orden`, porque
    # los ids de tablas distintas se repiten.
    eventos: tuple[tuple[Any, Any, Any, Callable[[Any], str], tuple], ...] = (
        (L, L.creado_en, L.registrado_por_id,
         lambda f: f"Registró un llamado de atención: {f.motivo}", ()),
        (L, L.anulado_en, L.anulado_por_id,
         lambda f: f"Anuló un llamado de atención: {f.motivo_anulacion}", ()),
        (F, F.creada_en, F.registrado_por_id, _resumen_falta, ()),
        (F, F.anulada_en, F.anulada_por_id,
         lambda f: f"Anuló una falta: {f.motivo_anulacion}", ()),
        (H, H.created_at, H.actor_id,
         lambda f: f"Suspendió la cuenta por sanción: {f.motivo}", (H.origen.is_not(None),)),
    )
    leidos: list[Movimiento] = []
    for n, (modelo, fecha, actor, resumen, condiciones) in enumerate(eventos):
        leidos += await _leer(
            db, modelo, afectado_id=modelo.usuario_id, fecha=fecha, actor=actor,
            condiciones=condiciones,
            a_movimiento=lambda f, persona, sede, n=n, fecha=fecha, actor=actor, resumen=resumen: (
                Movimiento(
                    fecha=getattr(f, fecha.key), tipo=T.SANCION, sede=sede,
                    actor_id=getattr(f, actor.key), afectado=persona, resumen=resumen(f),
                    referencia=("users", f.usuario_id), clave_orden=f.id * 10 + n,
                )
            ),
            sedes=sedes, desde=desde, hasta=hasta, persona_id=persona_id, antes_de=antes_de,
            limite=limite,
        )
    return mas_recientes(leidos, limite)


async def movimientos_de_delegaciones(
    db: AsyncSession,
    *,
    sedes: list[SedeEnum] | None,
    desde: datetime,
    hasta: datetime,
    persona_id: int | None = None,
    antes_de: datetime | None = None,
    limite: int = 50,
) -> list[Movimiento]:
    """Inicio y fin de cada delegación (GLO-01, SPEC-13). Sin sede: sólo ``SUPERADMIN`` (RN-130)."""
    if sedes is not None:
        return []
    D = DelegacionSuperadmin

    def _inicio(f: DelegacionSuperadmin) -> str:
        vence = f.vence_en.astimezone(ZONA_HORARIA_LAB).strftime("%d/%m/%Y %H:%M")
        return f"Delegó el rol de Superadministrador hasta el {vence}."

    leidos: list[Movimiento] = []
    for n, (fecha, actor, resumen) in enumerate(
        (
            (D.inicio_en, D.delegante_id, _inicio),
            (D.finalizada_en, D.finalizada_por_id, lambda f: _FIN_DELEGACION[f.motivo_fin]),
        )
    ):
        leidos += await _leer(
            db, D, afectado_id=D.delegado_id, fecha=fecha, actor=actor,
            a_movimiento=lambda f, persona, _sede, n=n, fecha=fecha, actor=actor, resumen=resumen: (
                Movimiento(
                    fecha=getattr(f, fecha.key), tipo=T.DELEGACION, sede=None,
                    actor_id=getattr(f, actor.key), afectado=persona, resumen=resumen(f),
                    referencia=("users", f.delegado_id), clave_orden=f.id * 10 + n,
                )
            ),
            sedes=None, desde=desde, hasta=hasta, persona_id=persona_id, antes_de=antes_de,
            limite=limite,
        )
    return mas_recientes(leidos, limite)

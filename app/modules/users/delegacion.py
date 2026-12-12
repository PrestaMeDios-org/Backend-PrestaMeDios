"""Delegación temporal del rol de Superadministrador (GLO-01, SPEC-13 Fase B, ADR-022 g).

La delegación se **materializa** (D-08): mientras dura, el delegado es ``SUPERADMIN`` sin
sede en ``usuarios``, así que todos los módulos lo tratan igual sin cambios. Al terminar
(vencimiento, revocación o cuenta no activa) vuelve a ``ADMIN_LOCAL`` con su sede original
(RN-114). Empezar y terminar revocan las sesiones del delegado (D-13).

Orden de bloqueo: siempre la fila de ``usuarios`` antes que la de la delegación, para que
``deps.py``, el login y la tarea programada no se crucen (RN-114).
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import permiso_insuficiente
from app.core.enums import EstadoCuenta, RolUsuario, SedeEnum
from app.core.errors import AppError
from app.core.settings import ZONA_HORARIA_LAB
from app.modules.users.models import DelegacionSuperadmin, Usuario
from app.modules.users.service import (
    DatosPublicosUsuario,
    _aplicar,
    _bloquear,
    _registrar_cambios,
    datos_publicos_por_ids,
)

E = EstadoCuenta
VENCIDA, REVOCADA, CUENTA_INACTIVA = "VENCIDA", "REVOCADA", "CUENTA_INACTIVA"


def es_delegado(usuario: Usuario) -> bool:
    """¿Es un Superadministrador por delegación? (RN-112, RN-116)."""
    return usuario.delegacion_vence_en is not None


def es_titular(usuario: Usuario) -> bool:
    """``SUPERADMIN`` sin delegación activa recibida (RN-112)."""
    return usuario.rol == RolUsuario.SUPERADMIN and not es_delegado(usuario)


def _fecha_legible(valor: datetime) -> str:
    return valor.astimezone(ZONA_HORARIA_LAB).strftime("%d/%m/%Y %H:%M")


async def _avisar(db: AsyncSession, usuario_id: int, tipo: str, vence_en: datetime) -> None:
    """Aviso al delegado (SPEC-06 §6.4.1). Import diferido: ``notifications`` importa ``users``."""
    from app.modules.notifications.enums import TipoNotificacion
    from app.modules.notifications.service import crear_notificacion

    await crear_notificacion(
        db, usuario_id, TipoNotificacion(tipo), {"vence_en": _fecha_legible(vence_en)}
    )


def _delegado_invalido() -> AppError:
    return AppError(
        422,
        "DELEGADO_INVALIDO",
        "Sólo se puede delegar en un Administrador Local activo sin otra delegación.",
    )


def _delegacion_activa() -> AppError:
    return AppError(
        409, "DELEGACION_ACTIVA", "Ya hay una delegación activa: primero hay que revocarla."
    )


async def _activa_del_delegado(db: AsyncSession, delegado_id: int) -> DelegacionSuperadmin | None:
    return await db.scalar(
        select(DelegacionSuperadmin)
        .where(
            DelegacionSuperadmin.delegado_id == delegado_id,
            DelegacionSuperadmin.finalizada_en.is_(None),
        )
        .execution_options(populate_existing=True)
    )


# ── Delegar (RN-112, RN-113, RN-115) ─────────────────────────────────────────


async def delegar(
    db: AsyncSession,
    actor: Usuario,
    *,
    delegado_id: int,
    vence_en: datetime,
    motivo: str | None,
) -> DelegacionSuperadmin:
    """Un titular delega su rol en un Administrador Local hasta ``vence_en``."""
    from app.modules.config.service import obtener_parametro

    if not es_titular(actor):
        raise permiso_insuficiente()
    ahora = datetime.now(UTC)
    max_dias = int(await obtener_parametro(db, "delegacion.max_dias"))
    if vence_en <= ahora or vence_en > ahora + timedelta(days=max_dias):
        raise AppError(
            422,
            "DURACION_INVALIDA",
            f"La delegación tiene que vencer en el futuro y dentro de {max_dias} días.",
        )
    if delegado_id == actor.id:
        raise _delegado_invalido()

    # Bloqueo en orden de id: dos delegaciones cruzadas no se trancan (plan §5.2).
    filas = await db.scalars(
        select(Usuario)
        .where(Usuario.id.in_([actor.id, delegado_id]))
        .order_by(Usuario.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    por_id = {u.id: u for u in filas.all()}
    titular, delegado = por_id[actor.id], por_id.get(delegado_id)
    try:
        if titular.estado != E.ACTIVO or not es_titular(titular):
            raise permiso_insuficiente()
        if delegado is None or delegado.rol != RolUsuario.ADMIN_LOCAL or delegado.estado != E.ACTIVO:
            raise _delegado_invalido()
        otorgada = await db.scalar(
            select(DelegacionSuperadmin.id).where(
                DelegacionSuperadmin.delegante_id == titular.id,
                DelegacionSuperadmin.finalizada_en.is_(None),
            )
        )
        if otorgada is not None:
            raise _delegacion_activa()
    except AppError:
        await db.rollback()
        raise

    assert delegado.sede is not None  # ADMIN_LOCAL: CHECK ck_usuarios_sede_segun_rol
    fila = DelegacionSuperadmin(
        delegante_id=titular.id,
        delegado_id=delegado.id,
        sede_original=delegado.sede,
        motivo=motivo,
        inicio_en=ahora,
        vence_en=vence_en,
    )
    db.add(fila)
    cambios: dict = {}
    _aplicar(delegado, "rol", RolUsuario.SUPERADMIN, cambios)
    _aplicar(delegado, "sede", None, cambios)
    delegado.delegacion_vence_en = vence_en
    delegado.token_version += 1  # D-13
    _registrar_cambios(db, delegado, cambios, actor_id=titular.id)
    await _avisar(db, delegado.id, "DELEGACION_INICIADA", vence_en)
    try:
        await db.commit()
    except IntegrityError as exc:  # índices únicos parciales (D-09)
        await db.rollback()
        raise _delegacion_activa() from exc
    await db.refresh(fila)
    return fila


# ── Terminar (RN-114, RN-117, RN-118) ────────────────────────────────────────


async def _terminar(
    db: AsyncSession,
    delegado: Usuario,
    fila: DelegacionSuperadmin,
    *,
    motivo_fin: str,
    actor_id: int | None,
) -> None:
    """Restaura rol y sede y cierra la fila. ``delegado`` ya está bloqueado. Sin ``commit``."""
    if fila.finalizada_en is not None:
        return
    cambios: dict = {}
    _aplicar(delegado, "rol", RolUsuario.ADMIN_LOCAL, cambios)
    _aplicar(delegado, "sede", SedeEnum(fila.sede_original), cambios)
    delegado.delegacion_vence_en = None
    delegado.token_version += 1  # D-13
    _registrar_cambios(db, delegado, cambios, actor_id=actor_id)
    fila.finalizada_en = datetime.now(UTC)
    fila.motivo_fin = motivo_fin
    fila.finalizada_por_id = actor_id
    await _avisar(db, delegado.id, "DELEGACION_FINALIZADA", fila.vence_en)
    await db.flush()


async def revocar(db: AsyncSession, actor: Usuario, delegacion_id: int) -> DelegacionSuperadmin:
    """La termina el titular que delegó u otro titular; nunca el delegado (RN-117, D-11)."""
    if not es_titular(actor):
        raise permiso_insuficiente()
    fila = await db.get(DelegacionSuperadmin, delegacion_id)
    if fila is None or fila.finalizada_en is not None:
        raise AppError(
            404, "DELEGACION_NO_ENCONTRADA", "La delegación no existe o ya terminó."
        )
    delegado = await _bloquear(db, fila.delegado_id)
    fila = await _activa_del_delegado(db, delegado.id)
    if fila is None or fila.id != delegacion_id:  # terminó mientras se esperaba el bloqueo
        await db.rollback()
        raise AppError(
            404, "DELEGACION_NO_ENCONTRADA", "La delegación no existe o ya terminó."
        )
    await _terminar(db, delegado, fila, motivo_fin=REVOCADA, actor_id=actor.id)
    await db.commit()
    await db.refresh(fila)
    return fila


async def terminar_por_cuenta_inactiva(
    db: AsyncSession, delegado: Usuario, actor_id: int | None
) -> None:
    """Suspender o dar de baja al delegado termina la delegación (RN-114, RN-118). Sin ``commit``.

    ``delegado`` ya viene bloqueado por ``cambiar_estado``.
    """
    fila = await _activa_del_delegado(db, delegado.id)
    if fila is not None:
        await _terminar(db, delegado, fila, motivo_fin=CUENTA_INACTIVA, actor_id=actor_id)


async def vencer_si_corresponde(
    db: AsyncSession, usuario: Usuario, ahora: datetime | None = None
) -> bool:
    """Termina la delegación vencida del usuario. Sin ``commit``; idempotente (RN-114 a y b).

    La usan ``deps.py`` en cada pedido y ``autenticar``. Sin delegación vencida no consulta
    nada (NFR-29).
    """
    ahora = ahora or datetime.now(UTC)
    if usuario.delegacion_vence_en is None or usuario.delegacion_vence_en > ahora:
        return False
    usuario = await _bloquear(db, usuario.id)
    if usuario.delegacion_vence_en is None or usuario.delegacion_vence_en > ahora:
        return False  # otro proceso la terminó mientras se esperaba el bloqueo
    fila = await _activa_del_delegado(db, usuario.id)
    if fila is None:
        return False
    await _terminar(db, usuario, fila, motivo_fin=VENCIDA, actor_id=None)
    return True


async def procesar_vencimientos_de_delegacion(
    db: AsyncSession, ahora: datetime | None = None
) -> int:
    """Tarea programada: vence las delegaciones cumplidas (RN-114 c). Sin ``commit``.

    Bloquea primero los usuarios (``SKIP LOCKED``), en el mismo orden que ``deps.py``.
    """
    ahora = ahora or datetime.now(UTC)
    vencidos = await db.scalars(
        select(Usuario)
        .where(Usuario.delegacion_vence_en.is_not(None), Usuario.delegacion_vence_en <= ahora)
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    )
    procesadas = 0
    for usuario in vencidos.all():
        fila = await _activa_del_delegado(db, usuario.id)
        if fila is not None:
            await _terminar(db, usuario, fila, motivo_fin=VENCIDA, actor_id=None)
            procesadas += 1
    return procesadas


# ── Lecturas (§6.3) ──────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class VistaDelegacion:
    id: int
    delegante: DatosPublicosUsuario | None
    delegado: DatosPublicosUsuario | None
    sede_original: SedeEnum
    motivo: str | None
    inicio_en: datetime
    vence_en: datetime
    finalizada_en: datetime | None
    motivo_fin: str | None
    finalizada_por_id: int | None
    activa: bool


def _vista(fila: DelegacionSuperadmin, personas: dict[int, DatosPublicosUsuario]) -> VistaDelegacion:
    return VistaDelegacion(
        id=fila.id,
        delegante=personas.get(fila.delegante_id),
        delegado=personas.get(fila.delegado_id),
        sede_original=SedeEnum(fila.sede_original),
        motivo=fila.motivo,
        inicio_en=fila.inicio_en,
        vence_en=fila.vence_en,
        finalizada_en=fila.finalizada_en,
        motivo_fin=fila.motivo_fin,
        finalizada_por_id=fila.finalizada_por_id,
        activa=fila.activa,
    )


async def vista(db: AsyncSession, fila: DelegacionSuperadmin) -> VistaDelegacion:
    personas = await datos_publicos_por_ids(db, [fila.delegante_id, fila.delegado_id])
    return _vista(fila, personas)


async def listar(db: AsyncSession) -> list[VistaDelegacion]:
    """Activas y pasadas, la más nueva primero, con nombre y apellido de las partes (P6)."""
    filas = list(
        await db.scalars(select(DelegacionSuperadmin).order_by(DelegacionSuperadmin.id.desc()))
    )
    ids = {f.delegante_id for f in filas} | {f.delegado_id for f in filas}
    personas = await datos_publicos_por_ids(db, ids)
    return [_vista(f, personas) for f in filas]


@dataclass(frozen=True, slots=True)
class DelegacionDeSesion:
    vence_en: datetime
    delegante: DatosPublicosUsuario | None


async def delegacion_de_sesion(db: AsyncSession, usuario: Usuario) -> DelegacionDeSesion | None:
    """Para el aviso del frontend en ``/auth/me`` (§6.4). Sin delegación, no consulta nada."""
    if not es_delegado(usuario):
        return None
    fila = await _activa_del_delegado(db, usuario.id)
    if fila is None:
        return None
    personas = await datos_publicos_por_ids(db, [fila.delegante_id])
    return DelegacionDeSesion(vence_en=fila.vence_en, delegante=personas.get(fila.delegante_id))

"""Llamados de atención, faltas y suspensión por sanción (USR-09, SPEC-13 Fase A).

Las cantidades se leen de ``config`` en cada registro (GLO-03, RN-108). La suspensión
reutiliza el estado ``SUSPENDIDO``, ``suspendido_hasta`` y la revocación con
``token_version`` de SPEC-01 (D-02); se distingue de una administrativa por
``usuarios_historial_estado.origen = 'USR-09'``.

Interfaz pública para otros módulos (reexportada por ``users.service``, §5.4):
``registrar_llamado_de_atencion`` (C20 de SPEC-05), ``registrar_falta_directa`` (RN-137) y
``semaforos_por_ids`` (PRE-20).
"""

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Literal

from sqlalchemy import ColumnElement, and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import EstadoCuenta, RolUsuario, SedeEnum
from app.core.errors import AppError
from app.core.settings import ZONA_HORARIA_LAB
from app.modules.users.models import (
    Falta,
    LlamadoAtencion,
    Usuario,
    UsuarioHistorialEstado,
)
from app.modules.users.service import (
    MOTIVO_FIN_SANCION,
    _bloquear,
    _en_jurisdiccion,
    _registrar_historial,
    usuario_no_encontrado,
)

E = EstadoCuenta
Semaforo = Literal["verde", "amarillo", "rojo"]

ORIGEN_SANCION = "USR-09"
MOTIVO_SUSPENSION_AUTOMATICA = "Suspensión automática por acumulación de faltas (USR-09)."
_ESTADOS_SANCIONABLES = (E.ACTIVO, E.SUSPENDIDO)
ROLES_SANCIONABLES = frozenset({RolUsuario.ESTUDIANTE, RolUsuario.DOCENTE})
"""Quiénes piden equipos y espacios, y por eso pueden recibir sanciones (RN-100, Q-06)."""


def _ahora() -> datetime:
    """Único reloj del módulo: los tests lo fijan para probar el cambio de año (RN-102)."""
    return datetime.now(UTC)


# ── Parámetros (RN-108) ──────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class Umbrales:
    llamados_por_falta: int
    faltas_para_suspension: int
    dias_suspension: int


async def _umbrales(db: AsyncSession) -> Umbrales:
    from app.modules.config.service import obtener_parametro

    return Umbrales(
        llamados_por_falta=int(await obtener_parametro(db, "sanciones.llamados_por_falta")),
        faltas_para_suspension=int(
            await obtener_parametro(db, "sanciones.faltas_para_suspension")
        ),
        dias_suspension=int(await obtener_parametro(db, "sanciones.dias_suspension")),
    )


# ── Condiciones y lecturas ───────────────────────────────────────────────────


def _es_pendiente() -> ColumnElement[bool]:
    return and_(LlamadoAtencion.falta_id.is_(None), LlamadoAtencion.anulado_en.is_(None))


def _anio_lab(ahora: datetime) -> tuple[datetime, datetime]:
    """Inicio del año calendario de ``ahora`` y del siguiente, en la zona del laboratorio."""
    anio = ahora.astimezone(ZONA_HORARIA_LAB).year
    return (
        datetime(anio, 1, 1, tzinfo=ZONA_HORARIA_LAB),
        datetime(anio + 1, 1, 1, tzinfo=ZONA_HORARIA_LAB),
    )


def _es_vigente(ahora: datetime) -> ColumnElement[bool]:
    """RN-102: sin usar en una suspensión automática, sin anular y del año en curso."""
    desde, hasta = _anio_lab(ahora)
    return and_(
        Falta.usada_en_suspension_en.is_(None),
        Falta.anulada_en.is_(None),
        Falta.creada_en >= desde,
        Falta.creada_en < hasta,
    )


def _falta_vigente(falta: Falta, ahora: datetime) -> bool:
    """La misma condición de ``_es_vigente`` sobre una falta ya cargada."""
    desde, hasta = _anio_lab(ahora)
    return (
        falta.usada_en_suspension_en is None
        and falta.anulada_en is None
        and desde <= falta.creada_en < hasta
    )


def _semaforo(estado: EstadoCuenta, pendientes: int, vigentes: int) -> Semaforo:
    """RN-107 (Q-08): rojo suspendido; amarillo desde el primer llamado pendiente o falta."""
    if estado == E.SUSPENDIDO:
        return "rojo"
    return "amarillo" if pendientes or vigentes else "verde"


async def _pendientes(db: AsyncSession, usuario_id: int) -> list[LlamadoAtencion]:
    filas = await db.scalars(
        select(LlamadoAtencion)
        .where(LlamadoAtencion.usuario_id == usuario_id, _es_pendiente())
        .order_by(LlamadoAtencion.id)
    )
    return list(filas)


async def _faltas_vigentes(db: AsyncSession, usuario_id: int, ahora: datetime) -> list[Falta]:
    filas = await db.scalars(
        select(Falta)
        .where(Falta.usuario_id == usuario_id, _es_vigente(ahora))
        .order_by(Falta.id)
    )
    return list(filas)


@dataclass(frozen=True, slots=True)
class EstadoDisciplinario:
    """Resumen de RN-107 con los umbrales vigentes, para la ficha y los avisos."""

    semaforo: Semaforo
    llamados_pendientes: int
    faltas_vigentes: int
    llamados_por_falta: int
    faltas_para_suspension: int


async def _estado(
    db: AsyncSession, usuario: Usuario, umbrales: Umbrales, ahora: datetime
) -> EstadoDisciplinario:
    pendientes = len(await _pendientes(db, usuario.id))
    vigentes = len(await _faltas_vigentes(db, usuario.id, ahora))
    return EstadoDisciplinario(
        semaforo=_semaforo(usuario.estado, pendientes, vigentes),
        llamados_pendientes=pendientes,
        faltas_vigentes=vigentes,
        llamados_por_falta=umbrales.llamados_por_falta,
        faltas_para_suspension=umbrales.faltas_para_suspension,
    )


# ── Avisos (RN-110, SPEC-06 §6.4) ────────────────────────────────────────────


def _fecha_legible(valor: datetime) -> str:
    return valor.astimezone(ZONA_HORARIA_LAB).strftime("%d/%m/%Y %H:%M")


async def _avisar(db: AsyncSession, usuario_id: int, tipo: str, datos: dict[str, str]) -> None:
    """Notificación en la transacción de quien llama, también por correo (RN-110, CS-02).

    Import diferido: ``notifications.service`` importa ``users.service``.
    """
    from app.modules.notifications.enums import TipoNotificacion
    from app.modules.notifications.service import crear_notificacion

    await crear_notificacion(db, usuario_id, TipoNotificacion(tipo), datos, por_correo=True)


# ── Suspensión común a RN-103 y RN-104 ───────────────────────────────────────


async def _suspender(
    db: AsyncSession,
    usuario: Usuario,
    *,
    motivo: str,
    actor_id: int | None,
    umbrales: Umbrales,
    ahora: datetime,
) -> datetime:
    """``ACTIVO → SUSPENDIDO`` por ``sanciones.dias_suspension`` días; revoca las sesiones."""
    hasta = ahora + timedelta(days=umbrales.dias_suspension)
    usuario.estado = E.SUSPENDIDO
    usuario.suspendido_hasta = hasta
    usuario.motivo_estado = motivo
    usuario.token_version += 1  # RN-08 de SPEC-01
    _registrar_historial(
        db, usuario, E.ACTIVO, E.SUSPENDIDO, motivo=motivo, actor_id=actor_id,
        origen=ORIGEN_SANCION,
    )
    await _avisar(
        db, usuario.id, "SANCION_SUSPENSION", {"motivo": motivo, "hasta": _fecha_legible(hasta)}
    )
    return hasta


# ── Falta nueva, común a RN-101 y RN-137 ─────────────────────────────────────


async def _crear_falta(
    db: AsyncSession,
    usuario: Usuario,
    falta: Falta,
    *,
    actor_id: int | None,
    umbrales: Umbrales,
    ahora: datetime,
) -> datetime | None:
    """Guarda la falta, la avisa y, si se llega al umbral, suspende (RN-104, RN-110).

    Devuelve el fin de la suspensión automática, o ``None`` si no la hubo. ``creada_en`` es
    el mismo ``ahora`` con el que se cuentan las vigentes: con el ``now()`` de la base (inicio
    de la transacción), una falta que cruza la medianoche del 31/12 no se contaría a sí misma.
    """
    falta.creada_en = ahora
    db.add(falta)
    await db.flush()
    vigentes = await _faltas_vigentes(db, usuario.id, ahora)
    await _avisar(
        db,
        usuario.id,
        "SANCION_FALTA",
        {
            "faltas_vigentes": str(len(vigentes)),
            "faltas_para_suspension": str(umbrales.faltas_para_suspension),
        },
    )
    # D-05: una cuenta ya suspendida no se extiende.
    if len(vigentes) < umbrales.faltas_para_suspension or usuario.estado != E.ACTIVO:
        return None
    for vigente in vigentes:
        vigente.usada_en_suspension_en = ahora  # Q-04: dejan de contar
    return await _suspender(
        db,
        usuario,
        motivo=MOTIVO_SUSPENSION_AUTOMATICA,
        actor_id=actor_id,
        umbrales=umbrales,
        ahora=ahora,
    )


# ── Registro de un llamado (RN-100…RN-104, RN-109, RN-110) ───────────────────


@dataclass(frozen=True, slots=True)
class ResultadoLlamado:
    llamado: LlamadoAtencion
    falta_creada: bool
    suspendido_hasta: datetime | None
    """Fin de la suspensión automática que disparó este llamado (RN-104), si la hubo."""
    estado: EstadoDisciplinario


def _motivo_valido(motivo: str) -> str:
    limpio = motivo.strip()
    if not limpio or len(limpio) > 500:
        raise ValueError("El motivo es obligatorio y tiene hasta 500 caracteres.")
    return limpio


async def _bloquear_sancionable(db: AsyncSession, usuario_id: int) -> Usuario:
    """Bloquea la fila (RN-109) o lanza ``ValueError`` si no es un estudiante o docente sancionable."""
    usuario = await db.scalar(
        select(Usuario)
        .where(Usuario.id == usuario_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if (
        usuario is None
        or usuario.rol not in ROLES_SANCIONABLES
        or usuario.estado not in _ESTADOS_SANCIONABLES
    ):
        raise ValueError(
            f"El usuario {usuario_id} no es un estudiante o docente sancionable (USR-09)."
        )
    return usuario


async def registrar_llamado_de_atencion(
    db: AsyncSession,
    usuario_id: int,
    *,
    motivo: str,
    orden_id: int | None = None,
    registrado_por_id: int | None = None,
) -> ResultadoLlamado:
    """Registra un llamado de atención (USR-09) en la transacción del llamador (§5.4, C20).

    - No hace ``commit`` ni ``rollback`` (como ``vincular_archivo``).
    - Bloquea la fila del usuario (RN-109) y aplica RN-101 y RN-104.
    - Llama a ``crear_notificacion`` con los avisos que correspondan (RN-110).
    - No valida jurisdicción: quien llama ya operó sobre una orden de ese usuario.
    - Lanza ``ValueError`` antes de escribir si el usuario no existe, no es un estudiante
      o docente activo o suspendido, o el motivo es inválido (EC-70).
    """
    motivo = _motivo_valido(motivo)
    usuario = await _bloquear_sancionable(db, usuario_id)
    umbrales = await _umbrales(db)
    ahora = _ahora()
    llamado = LlamadoAtencion(
        usuario_id=usuario.id,
        motivo=motivo,
        orden_id=orden_id,
        registrado_por_id=registrado_por_id,
    )
    db.add(llamado)
    await db.flush()

    pendientes = await _pendientes(db, usuario.id)
    await _avisar(
        db,
        usuario.id,
        "LLAMADO_ATENCION",
        {
            "motivo": motivo,
            "pendientes": str(len(pendientes)),
            "llamados_por_falta": str(umbrales.llamados_por_falta),
        },
    )

    falta_creada = False
    suspendido_hasta: datetime | None = None
    if len(pendientes) >= umbrales.llamados_por_falta:  # RN-101
        falta = Falta(usuario_id=usuario.id)
        suspendido_hasta = await _crear_falta(
            db,
            usuario,
            falta,
            actor_id=registrado_por_id,
            umbrales=umbrales,
            ahora=ahora,
        )
        for pendiente in pendientes:
            pendiente.falta_id = falta.id
        falta_creada = True
        await db.flush()

    return ResultadoLlamado(
        llamado=llamado,
        falta_creada=falta_creada,
        suspendido_hasta=suspendido_hasta,
        estado=await _estado(db, usuario, umbrales, ahora),
    )


# ── Falta directa por rotura o pérdida (RN-137) ──────────────────────────────


@dataclass(frozen=True, slots=True)
class ResultadoFalta:
    falta: "VistaFalta"
    suspendido_hasta: datetime | None
    """Fin de la suspensión automática que disparó esta falta (RN-104), si la hubo."""
    estado: EstadoDisciplinario


async def registrar_falta_directa(
    db: AsyncSession,
    usuario_id: int,
    *,
    motivo: str,
    orden_id: int | None = None,
    registrado_por_id: int | None = None,
) -> ResultadoFalta:
    """Registra una falta por rotura o pérdida de un equipo (USR-09, RN-137, §5.4).

    Mismo contrato que ``registrar_llamado_de_atencion``: sin ``commit``, sin validar
    jurisdicción, con la fila del usuario bloqueada (RN-109), y ``ValueError`` antes de
    escribir si el usuario o el motivo no valen. No toca los llamados pendientes.
    """
    motivo = _motivo_valido(motivo)
    usuario = await _bloquear_sancionable(db, usuario_id)
    umbrales = await _umbrales(db)
    ahora = _ahora()
    falta = Falta(
        usuario_id=usuario.id,
        motivo=motivo,
        orden_id=orden_id,
        registrado_por_id=registrado_por_id,
    )
    suspendido_hasta = await _crear_falta(
        db, usuario, falta, actor_id=registrado_por_id, umbrales=umbrales, ahora=ahora
    )
    await db.flush()
    return ResultadoFalta(
        falta=_vista_falta(falta, ahora),
        suspendido_hasta=suspendido_hasta,
        estado=await _estado(db, usuario, umbrales, ahora),
    )


# ── Operaciones de los administradores ───────────────────────────────────────


async def _sancionable_en_alcance(db: AsyncSession, actor: Usuario, usuario_id: int) -> Usuario:
    """RN-100: fuera de jurisdicción o de otro rol, ``404`` como el resto de ``users`` (P6)."""
    objetivo = await db.get(Usuario, usuario_id)
    if (
        objetivo is None
        or objetivo.rol not in ROLES_SANCIONABLES
        or not _en_jurisdiccion(actor, objetivo)
    ):
        raise usuario_no_encontrado()
    return objetivo


async def registrar_llamado(
    db: AsyncSession,
    actor: Usuario,
    usuario_id: int,
    *,
    motivo: str,
    orden_id: int | None,
) -> ResultadoLlamado:
    """``POST /users/{id}/llamados``: valida jurisdicción, registra y confirma (RN-100)."""
    objetivo = await _sancionable_en_alcance(db, actor, usuario_id)
    if objetivo.estado not in _ESTADOS_SANCIONABLES:
        raise usuario_no_encontrado()
    resultado = await registrar_llamado_de_atencion(
        db, usuario_id, motivo=motivo, orden_id=orden_id, registrado_por_id=actor.id
    )
    await db.commit()
    await db.refresh(resultado.llamado)
    return resultado


async def anular_llamado(
    db: AsyncSession, actor: Usuario, usuario_id: int, llamado_id: int, motivo: str
) -> LlamadoAtencion:
    """Anula un llamado pendiente; guarda quién y por qué (RN-106, D-06)."""
    await _sancionable_en_alcance(db, actor, usuario_id)
    await _bloquear(db, usuario_id)  # RN-109
    llamado = await db.get(LlamadoAtencion, llamado_id, populate_existing=True)
    if llamado is None or llamado.usuario_id != usuario_id:
        await db.rollback()
        raise AppError(404, "LLAMADO_NO_ENCONTRADO", "Llamado de atención no encontrado.")
    if llamado.anulado_en is not None or llamado.falta_id is not None:
        await db.rollback()
        raise AppError(
            409,
            "LLAMADO_NO_ANULABLE",
            "El llamado ya está anulado o forma parte de una falta.",
        )
    llamado.anulado_en = _ahora()
    llamado.anulado_por_id = actor.id
    llamado.motivo_anulacion = motivo
    await db.commit()
    await db.refresh(llamado)
    return llamado


async def registrar_falta(
    db: AsyncSession,
    actor: Usuario,
    usuario_id: int,
    *,
    motivo: str,
    orden_id: int | None,
) -> ResultadoFalta:
    """``POST /users/{id}/faltas``: valida jurisdicción, registra y confirma (RN-137)."""
    objetivo = await _sancionable_en_alcance(db, actor, usuario_id)
    if objetivo.estado not in _ESTADOS_SANCIONABLES:
        raise usuario_no_encontrado()
    resultado = await registrar_falta_directa(
        db, usuario_id, motivo=motivo, orden_id=orden_id, registrado_por_id=actor.id
    )
    await db.commit()
    return resultado


async def anular_falta(
    db: AsyncSession, actor: Usuario, usuario_id: int, falta_id: int, motivo: str
) -> "VistaFalta":
    """Anula una falta directa vigente; guarda quién y por qué (RN-138, D-16)."""
    await _sancionable_en_alcance(db, actor, usuario_id)
    await _bloquear(db, usuario_id)  # RN-109
    falta = await db.get(Falta, falta_id, populate_existing=True)
    if falta is None or falta.usuario_id != usuario_id:
        await db.rollback()
        raise AppError(404, "FALTA_NO_ENCONTRADA", "Falta no encontrada.")
    ahora = _ahora()
    if falta.motivo is None or not _falta_vigente(falta, ahora):
        await db.rollback()
        raise AppError(
            409,
            "FALTA_NO_ANULABLE",
            "Sólo se anula una falta directa vigente: ésta ya está anulada, se usó en una "
            "suspensión, es de un año anterior o la formaron llamados de atención.",
        )
    falta.anulada_en = ahora
    falta.anulada_por_id = actor.id
    falta.motivo_anulacion = motivo
    vista = _vista_falta(falta, ahora)
    await db.commit()
    return vista


async def suspender_por_sancion(
    db: AsyncSession, actor: Usuario, usuario_id: int, motivo: str
) -> Usuario:
    """Suspensión decidida por el administrador con al menos una falta vigente (RN-103)."""
    await _sancionable_en_alcance(db, actor, usuario_id)
    usuario = await _bloquear(db, usuario_id)  # RN-109
    if usuario.estado != E.ACTIVO:
        estado = usuario.estado.value
        await db.rollback()
        raise AppError(
            409,
            "TRANSICION_INVALIDA",
            "La cuenta no admite el cambio de estado solicitado.",
            estado_actual=estado,
        )
    umbrales = await _umbrales(db)
    ahora = _ahora()
    if not await _faltas_vigentes(db, usuario.id, ahora):
        await db.rollback()
        raise AppError(
            409, "SIN_FALTA_VIGENTE", "La cuenta no tiene faltas vigentes para suspenderla."
        )
    await _suspender(
        db, usuario, motivo=motivo, actor_id=actor.id, umbrales=umbrales, ahora=ahora
    )
    await db.commit()
    await db.refresh(usuario)
    return usuario


# ── Historial y semáforo (RN-107, P6) ────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class VistaFalta:
    id: int
    creada_en: datetime
    usada_en_suspension_en: datetime | None
    motivo: str | None
    """``None`` si la formaron llamados; una falta directa siempre lo tiene (RN-137)."""
    orden_id: int | None
    registrado_por_id: int | None
    anulada_en: datetime | None
    anulada_por_id: int | None
    motivo_anulacion: str | None
    vigente: bool


def _vista_falta(falta: Falta, ahora: datetime) -> VistaFalta:
    return VistaFalta(
        id=falta.id,
        creada_en=falta.creada_en,
        usada_en_suspension_en=falta.usada_en_suspension_en,
        motivo=falta.motivo,
        orden_id=falta.orden_id,
        registrado_por_id=falta.registrado_por_id,
        anulada_en=falta.anulada_en,
        anulada_por_id=falta.anulada_por_id,
        motivo_anulacion=falta.motivo_anulacion,
        vigente=_falta_vigente(falta, ahora),
    )


@dataclass(frozen=True, slots=True)
class VistaSuspension:
    id: int
    fecha: datetime
    motivo: str | None


@dataclass(frozen=True, slots=True)
class Disciplina:
    semaforo: Semaforo
    llamados_pendientes: int
    faltas_vigentes: int
    llamados_por_falta: int
    faltas_para_suspension: int
    suspendido_hasta: datetime | None
    llamados: list[LlamadoAtencion] = field(default_factory=list)
    faltas: list[VistaFalta] = field(default_factory=list)
    suspensiones: list[VistaSuspension] = field(default_factory=list)


async def historial_disciplinario(db: AsyncSession, usuario: Usuario) -> Disciplina:
    """Llamados (con anulados), faltas y suspensiones de origen USR-09, más el semáforo."""
    umbrales = await _umbrales(db)
    ahora = _ahora()
    estado = await _estado(db, usuario, umbrales, ahora)
    llamados = await db.scalars(
        select(LlamadoAtencion)
        .where(LlamadoAtencion.usuario_id == usuario.id)
        .order_by(LlamadoAtencion.creado_en.desc(), LlamadoAtencion.id.desc())
    )
    faltas = await db.scalars(
        select(Falta).where(Falta.usuario_id == usuario.id).order_by(Falta.id.desc())
    )
    suspensiones = await db.scalars(
        select(UsuarioHistorialEstado)
        .where(
            UsuarioHistorialEstado.usuario_id == usuario.id,
            UsuarioHistorialEstado.estado_nuevo == E.SUSPENDIDO,
            UsuarioHistorialEstado.origen == ORIGEN_SANCION,
        )
        .order_by(UsuarioHistorialEstado.id.desc())
    )
    return Disciplina(
        semaforo=estado.semaforo,
        llamados_pendientes=estado.llamados_pendientes,
        faltas_vigentes=estado.faltas_vigentes,
        llamados_por_falta=estado.llamados_por_falta,
        faltas_para_suspension=estado.faltas_para_suspension,
        suspendido_hasta=usuario.suspendido_hasta,
        llamados=list(llamados),
        faltas=[_vista_falta(f, ahora) for f in faltas],
        suspensiones=[
            VistaSuspension(id=s.id, fecha=s.created_at, motivo=s.motivo) for s in suspensiones
        ],
    )


async def disciplina_en_alcance(db: AsyncSession, actor: Usuario, usuario_id: int) -> Disciplina:
    """``GET /users/{id}/disciplina`` para administradores con jurisdicción."""
    return await historial_disciplinario(db, await _sancionable_en_alcance(db, actor, usuario_id))


async def _semaforos(
    db: AsyncSession,
    ids: Iterable[int],
    *,
    roles: Iterable[RolUsuario] = ROLES_SANCIONABLES,
    sede: SedeEnum | None = None,
) -> dict[int, Semaforo]:
    unicos = sorted(set(ids))
    if not unicos:
        return {}
    ahora = _ahora()
    pendientes = (
        select(func.count())
        .where(LlamadoAtencion.usuario_id == Usuario.id, _es_pendiente())
        .scalar_subquery()
    )
    vigentes = (
        select(func.count())
        .where(Falta.usuario_id == Usuario.id, _es_vigente(ahora))
        .scalar_subquery()
    )
    stmt = select(Usuario.id, Usuario.estado, pendientes, vigentes).where(
        Usuario.id.in_(unicos), Usuario.rol.in_(roles)
    )
    if sede is not None:
        stmt = stmt.where(Usuario.sede == sede)
    filas = await db.execute(stmt)
    return {uid: _semaforo(estado, p, v) for uid, estado, p, v in filas.all()}


async def semaforos_por_ids(db: AsyncSession, ids: Iterable[int]) -> dict[int, Semaforo]:
    """Color disciplinario de cada estudiante o docente (RN-107), sin motivos ni cantidades.

    Los ids de otros roles o que no existen se omiten. Una sola consulta. No filtra por quien
    mira: para mostrárselo a un docente está ``semaforos_en_alcance``.
    """
    return await _semaforos(db, ids)


async def semaforos_en_alcance(
    db: AsyncSession, actor: Usuario, ids: Iterable[int]
) -> dict[int, Semaforo]:
    """``GET /users/disciplina/semaforos``: fuera de la sede del actor se omiten (RN-107, P6).

    Un docente sólo ve a los estudiantes, no a otros docentes (Q-11).
    """
    sede = None if actor.rol == RolUsuario.SUPERADMIN else actor.sede
    roles = {RolUsuario.ESTUDIANTE} if actor.rol == RolUsuario.DOCENTE else ROLES_SANCIONABLES
    return await _semaforos(db, ids, roles=roles, sede=sede)


# ── Tarea programada (RN-105, §5.5) ──────────────────────────────────────────


async def procesar_vencimientos_de_suspension(
    db: AsyncSession, ahora: datetime | None = None
) -> int:
    """Pasa a ``ACTIVO`` las suspensiones vencidas, como ``autenticar``. Sin ``commit``.

    Idempotente; ``SKIP LOCKED`` evita esperar a una cuenta que otro proceso tiene tomada.
    """
    ahora = ahora or _ahora()
    vencidas = await db.scalars(
        select(Usuario)
        .where(
            Usuario.estado == E.SUSPENDIDO,
            Usuario.suspendido_hasta.is_not(None),
            Usuario.suspendido_hasta <= ahora,
        )
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    )
    procesadas = 0
    for usuario in vencidas.all():
        usuario.estado = E.ACTIVO
        usuario.suspendido_hasta = None
        usuario.motivo_estado = None
        _registrar_historial(
            db, usuario, E.SUSPENDIDO, E.ACTIVO, motivo=MOTIVO_FIN_SANCION, actor_id=None
        )
        procesadas += 1
    await db.flush()
    return procesadas

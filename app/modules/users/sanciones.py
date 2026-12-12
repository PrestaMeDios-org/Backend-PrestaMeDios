"""Llamados de atención, faltas y suspensión por sanción (USR-09, SPEC-13 Fase A).

Las cantidades se leen de ``config`` en cada registro (GLO-03, RN-108). La suspensión
reutiliza el estado ``SUSPENDIDO``, ``suspendido_hasta`` y la revocación con
``token_version`` de SPEC-01 (D-02); se distingue de una administrativa por
``usuarios_historial_estado.origen = 'USR-09'``.

Interfaz pública para otros módulos (reexportada por ``users.service``, §5.4):
``registrar_llamado_de_atencion`` (C20 de SPEC-05) y ``semaforos_por_ids`` (PRE-20).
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


# ── Parámetros (RN-108) ──────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class Umbrales:
    llamados_por_falta: int
    faltas_para_suspension: int
    dias_suspension: int
    vigencia_faltas_dias: int


async def _umbrales(db: AsyncSession) -> Umbrales:
    from app.modules.config.service import obtener_parametro

    return Umbrales(
        llamados_por_falta=int(await obtener_parametro(db, "sanciones.llamados_por_falta")),
        faltas_para_suspension=int(
            await obtener_parametro(db, "sanciones.faltas_para_suspension")
        ),
        dias_suspension=int(await obtener_parametro(db, "sanciones.dias_suspension")),
        vigencia_faltas_dias=int(await obtener_parametro(db, "sanciones.vigencia_faltas_dias")),
    )


async def _vigencia(db: AsyncSession) -> int:
    from app.modules.config.service import obtener_parametro

    return int(await obtener_parametro(db, "sanciones.vigencia_faltas_dias"))


# ── Condiciones y lecturas ───────────────────────────────────────────────────


def _es_pendiente() -> ColumnElement[bool]:
    return and_(LlamadoAtencion.falta_id.is_(None), LlamadoAtencion.anulado_en.is_(None))


def _es_vigente(vigencia_dias: int, ahora: datetime) -> ColumnElement[bool]:
    """RN-102: no usada en una suspensión automática y, si vencen, dentro del plazo."""
    condicion = Falta.usada_en_suspension_en.is_(None)
    if vigencia_dias > 0:
        condicion = and_(condicion, Falta.creada_en > ahora - timedelta(days=vigencia_dias))
    return condicion


def _falta_vigente(falta: Falta, vigencia_dias: int, ahora: datetime) -> bool:
    if falta.usada_en_suspension_en is not None:
        return False
    return vigencia_dias == 0 or falta.creada_en > ahora - timedelta(days=vigencia_dias)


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


async def _faltas_vigentes(
    db: AsyncSession, usuario_id: int, vigencia_dias: int, ahora: datetime
) -> list[Falta]:
    filas = await db.scalars(
        select(Falta)
        .where(Falta.usuario_id == usuario_id, _es_vigente(vigencia_dias, ahora))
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
    vigentes = len(await _faltas_vigentes(db, usuario.id, umbrales.vigencia_faltas_dias, ahora))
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
      activo o suspendido, o el motivo es inválido (EC-70).
    """
    motivo = _motivo_valido(motivo)
    usuario = await db.scalar(
        select(Usuario)
        .where(Usuario.id == usuario_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if (
        usuario is None
        or usuario.rol != RolUsuario.ESTUDIANTE
        or usuario.estado not in _ESTADOS_SANCIONABLES
    ):
        raise ValueError(f"El usuario {usuario_id} no es un estudiante sancionable (USR-09).")

    umbrales = await _umbrales(db)
    ahora = datetime.now(UTC)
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
        db.add(falta)
        await db.flush()
        for pendiente in pendientes:
            pendiente.falta_id = falta.id
        falta_creada = True
        vigentes = await _faltas_vigentes(db, usuario.id, umbrales.vigencia_faltas_dias, ahora)
        await _avisar(
            db,
            usuario.id,
            "SANCION_FALTA",
            {
                "faltas_vigentes": str(len(vigentes)),
                "faltas_para_suspension": str(umbrales.faltas_para_suspension),
            },
        )
        # RN-104; D-05: una cuenta ya suspendida no se extiende.
        if len(vigentes) >= umbrales.faltas_para_suspension and usuario.estado == E.ACTIVO:
            for vigente in vigentes:
                vigente.usada_en_suspension_en = ahora  # Q-04: dejan de contar
            suspendido_hasta = await _suspender(
                db,
                usuario,
                motivo=MOTIVO_SUSPENSION_AUTOMATICA,
                actor_id=registrado_por_id,
                umbrales=umbrales,
                ahora=ahora,
            )
        await db.flush()

    return ResultadoLlamado(
        llamado=llamado,
        falta_creada=falta_creada,
        suspendido_hasta=suspendido_hasta,
        estado=await _estado(db, usuario, umbrales, ahora),
    )


# ── Operaciones de los administradores ───────────────────────────────────────


async def _estudiante_en_alcance(db: AsyncSession, actor: Usuario, usuario_id: int) -> Usuario:
    """RN-100: fuera de jurisdicción o de otro rol, ``404`` como el resto de ``users`` (P6)."""
    objetivo = await db.get(Usuario, usuario_id)
    if (
        objetivo is None
        or objetivo.rol != RolUsuario.ESTUDIANTE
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
    objetivo = await _estudiante_en_alcance(db, actor, usuario_id)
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
    await _estudiante_en_alcance(db, actor, usuario_id)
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
    llamado.anulado_en = datetime.now(UTC)
    llamado.anulado_por_id = actor.id
    llamado.motivo_anulacion = motivo
    await db.commit()
    await db.refresh(llamado)
    return llamado


async def suspender_por_sancion(
    db: AsyncSession, actor: Usuario, usuario_id: int, motivo: str
) -> Usuario:
    """Suspensión decidida por el administrador con al menos una falta vigente (RN-103)."""
    await _estudiante_en_alcance(db, actor, usuario_id)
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
    ahora = datetime.now(UTC)
    if not await _faltas_vigentes(db, usuario.id, umbrales.vigencia_faltas_dias, ahora):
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
    vigente: bool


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
    ahora = datetime.now(UTC)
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
        faltas=[
            VistaFalta(
                id=f.id,
                creada_en=f.creada_en,
                usada_en_suspension_en=f.usada_en_suspension_en,
                vigente=_falta_vigente(f, umbrales.vigencia_faltas_dias, ahora),
            )
            for f in faltas
        ],
        suspensiones=[
            VistaSuspension(id=s.id, fecha=s.created_at, motivo=s.motivo) for s in suspensiones
        ],
    )


async def disciplina_en_alcance(db: AsyncSession, actor: Usuario, usuario_id: int) -> Disciplina:
    """``GET /users/{id}/disciplina`` para administradores con jurisdicción."""
    return await historial_disciplinario(db, await _estudiante_en_alcance(db, actor, usuario_id))


async def _semaforos(
    db: AsyncSession, ids: Iterable[int], *, sede: SedeEnum | None = None
) -> dict[int, Semaforo]:
    unicos = sorted(set(ids))
    if not unicos:
        return {}
    ahora = datetime.now(UTC)
    vigencia = await _vigencia(db)
    pendientes = (
        select(func.count())
        .where(LlamadoAtencion.usuario_id == Usuario.id, _es_pendiente())
        .scalar_subquery()
    )
    vigentes = (
        select(func.count())
        .where(Falta.usuario_id == Usuario.id, _es_vigente(vigencia, ahora))
        .scalar_subquery()
    )
    stmt = select(Usuario.id, Usuario.estado, pendientes, vigentes).where(
        Usuario.id.in_(unicos), Usuario.rol == RolUsuario.ESTUDIANTE
    )
    if sede is not None:
        stmt = stmt.where(Usuario.sede == sede)
    filas = await db.execute(stmt)
    return {uid: _semaforo(estado, p, v) for uid, estado, p, v in filas.all()}


async def semaforos_por_ids(db: AsyncSession, ids: Iterable[int]) -> dict[int, Semaforo]:
    """Color disciplinario de cada estudiante (RN-107), sin motivos ni cantidades.

    Los ids que no son de estudiantes o no existen se omiten. Una sola consulta.
    """
    return await _semaforos(db, ids)


async def semaforos_en_alcance(
    db: AsyncSession, actor: Usuario, ids: Iterable[int]
) -> dict[int, Semaforo]:
    """``GET /users/disciplina/semaforos``: fuera de la sede del actor se omiten (RN-107, P6)."""
    sede = None if actor.rol == RolUsuario.SUPERADMIN else actor.sede
    return await _semaforos(db, ids, sede=sede)


# ── Tarea programada (RN-105, §5.5) ──────────────────────────────────────────


async def procesar_vencimientos_de_suspension(
    db: AsyncSession, ahora: datetime | None = None
) -> int:
    """Pasa a ``ACTIVO`` las suspensiones vencidas, como ``autenticar``. Sin ``commit``.

    Idempotente; ``SKIP LOCKED`` evita esperar a una cuenta que otro proceso tiene tomada.
    """
    ahora = ahora or datetime.now(UTC)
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

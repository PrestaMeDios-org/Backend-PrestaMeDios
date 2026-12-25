"""Calendario de días no hábiles por sede (GLO-03, PRE-06; SPEC-15).

API pública para el resto de los módulos: ``dia_no_habil``, ``dias_no_habiles`` y
``siguiente_dia_habil``. No hacen ``commit`` ni ``flush`` y emiten a lo sumo dos
consultas, cualquiera sea el rango (NFR-37). El resto son las operaciones del panel.
"""

from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import RolUsuario, SedeEnum
from app.core.errors import AppError
from app.modules.config.models import DiaNoHabil
from app.modules.config.schemas import (
    CargaAnualCreate,
    CargaAnualResponse,
    DiaNoHabilCreate,
    RegistroResponse,
)
from app.modules.config.service import obtener_parametro
from app.modules.users.models import Usuario
from app.modules.users.schemas import PersonaPublica
from app.modules.users.service import datos_publicos_por_ids

CLAVE_FINES_DE_SEMANA = "atencion.fines_de_semana"
MOTIVO_FIN_DE_SEMANA = "Fin de semana"
_SABADO = 5


# ── API pública (SPEC-15 §4) ─────────────────────────────────────────────────


async def dia_no_habil(db: AsyncSession, sede: SedeEnum, dia: date) -> str | None:
    """Motivo por el que ``dia`` no es hábil en ``sede`` (RN-140), o ``None`` si lo es."""
    return (await dias_no_habiles(db, sede, dia, dia)).get(dia)


async def dias_no_habiles(
    db: AsyncSession, sede: SedeEnum, desde: date, hasta: date
) -> dict[date, str]:
    """Días no hábiles de ``[desde, hasta]``, fines de semana incluidos, con su motivo (RN-140).

    En orden de fecha. Si un registro cae en fin de semana, gana su motivo; si varios
    cubren el mismo día, el que empezó antes.
    """
    atiende_fin_de_semana = await obtener_parametro(db, CLAVE_FINES_DE_SEMANA)
    registros = await _vigentes(db, sede, desde, hasta)
    motivos: dict[date, str] = {}
    for n in range(desde.toordinal(), hasta.toordinal() + 1):
        dia = date.fromordinal(n)
        motivo = _motivo(dia, registros, bool(atiende_fin_de_semana))
        if motivo is not None:
            motivos[dia] = motivo
    return motivos


async def siguiente_dia_habil(db: AsyncSession, sede: SedeEnum, dia: date) -> date:
    """Primer día hábil posterior a ``dia`` (RN-146).

    Termina siempre: los registros son finitos y cada uno dura a lo sumo 60 días.
    """
    atiende_fin_de_semana = await obtener_parametro(db, CLAVE_FINES_DE_SEMANA)
    siguiente = dia + timedelta(days=1)
    registros = await _vigentes(db, sede, siguiente)
    while _motivo(siguiente, registros, bool(atiende_fin_de_semana)) is not None:
        siguiente += timedelta(days=1)
    return siguiente


async def _vigentes(
    db: AsyncSession, sede: SedeEnum, desde: date, hasta: date | None = None
) -> Sequence[DiaNoHabil]:
    """Registros activos de la sede (o de las dos) que tocan ``[desde, hasta]``."""
    consulta = select(DiaNoHabil).where(
        DiaNoHabil.anulado_en.is_(None),
        or_(DiaNoHabil.sede == sede, DiaNoHabil.sede.is_(None)),
        DiaNoHabil.hasta >= desde,
    )
    if hasta is not None:
        consulta = consulta.where(DiaNoHabil.desde <= hasta)
    return (await db.scalars(consulta.order_by(DiaNoHabil.desde, DiaNoHabil.id))).all()


def _motivo(dia: date, registros: Sequence[DiaNoHabil], atiende_fin_de_semana: bool) -> str | None:
    for registro in registros:
        if registro.desde <= dia <= registro.hasta:
            return registro.motivo
    if dia.weekday() >= _SABADO and not atiende_fin_de_semana:
        return MOTIVO_FIN_DE_SEMANA
    return None


# ── Panel (SPEC-15 §5) ───────────────────────────────────────────────────────


async def registros(db: AsyncSession, anio: int) -> list[RegistroResponse]:
    """Registros que tocan el año, de las dos sedes y con los anulados (RN-147)."""
    filas = await db.scalars(
        select(DiaNoHabil)
        .where(DiaNoHabil.desde <= date(anio, 12, 31), DiaNoHabil.hasta >= date(anio, 1, 1))
        .order_by(DiaNoHabil.desde, DiaNoHabil.id)
    )
    return await _con_personas(db, filas.all())


async def crear(db: AsyncSession, actor: Usuario, datos: DiaNoHabilCreate) -> RegistroResponse:
    """Alta de un registro (RN-141, RN-142)."""
    _exigir_alcance(actor, datos.sede)
    creados = await _insertar(db, actor, [datos])
    if not creados:
        raise AppError(409, "REGISTRO_DUPLICADO", "Ya hay un registro activo igual para esas fechas.")
    respuesta = await _con_personas(db, creados)
    await db.commit()
    return respuesta[0]


async def crear_lote(
    db: AsyncSession, actor: Usuario, datos: CargaAnualCreate
) -> CargaAnualResponse:
    """Carga anual (RN-143): una transacción; lo que ya estaba cargado se omite y se informa."""
    creados = await _insertar(db, actor, datos.registros)
    respuesta = await _con_personas(db, creados)
    await db.commit()

    nuevos = {_clave(registro) for registro in creados}
    omitidos = []
    for pedido in datos.registros:
        if _clave(pedido) in nuevos:
            nuevos.remove(_clave(pedido))  # una segunda línea igual cuenta como omitida
        else:
            omitidos.append(pedido)
    return CargaAnualResponse(creados=respuesta, omitidos=omitidos)


async def anular(db: AsyncSession, actor: Usuario, registro_id: int) -> RegistroResponse:
    """El registro deja de contar, sin borrarse (RN-144)."""
    registro = await db.scalar(
        select(DiaNoHabil).where(DiaNoHabil.id == registro_id).with_for_update()
    )
    if registro is None:
        raise AppError(404, "REGISTRO_NO_ENCONTRADO", "Registro no encontrado.")
    _exigir_alcance(actor, registro.sede)
    if registro.anulado_en is not None:
        raise AppError(409, "REGISTRO_YA_ANULADO", "El registro ya estaba anulado.")
    registro.anulado_por_id = actor.id
    registro.anulado_en = datetime.now(UTC)
    await db.flush()
    respuesta = await _con_personas(db, [registro])
    await db.commit()
    return respuesta[0]


def _exigir_alcance(actor: Usuario, sede: SedeEnum | None) -> None:
    """RN-142. No sirve ``sede_para_alta``: acá "sin sede" es "las dos", no un olvido (PD-02)."""
    if actor.rol != RolUsuario.SUPERADMIN and sede != actor.sede:
        raise AppError(
            403, "SEDE_FUERA_DE_ALCANCE", "Sólo podés cargar y anular registros de tu sede."
        )


def _clave(r: DiaNoHabil | DiaNoHabilCreate) -> tuple[date, date, str, str]:
    """Lo que hace iguales a dos registros activos (índice ``uq_dias_no_habiles_vigente``)."""
    assert r.hasta is not None  # DiaNoHabilCreate la completa al validar
    return r.desde, r.hasta, r.tipo.value, r.sede.value if r.sede else ""


async def _insertar(
    db: AsyncSession, actor: Usuario, pedidos: Sequence[DiaNoHabilCreate]
) -> list[DiaNoHabil]:
    """Inserta los que no tengan un registro activo igual y devuelve sólo los nuevos.

    ``ON CONFLICT`` cubre también las líneas repetidas del pedido y otra carga simultánea.
    Siempre en el mismo orden, para que dos cargas a la vez no se bloqueen entre sí.
    """
    filas = await db.scalars(
        insert(DiaNoHabil)
        .values([p.model_dump() | {"creado_por_id": actor.id} for p in sorted(pedidos, key=_clave)])
        .on_conflict_do_nothing(
            index_elements=["tipo", "sede", "desde", "hasta"],
            index_where=DiaNoHabil.anulado_en.is_(None),
        )
        .returning(DiaNoHabil)
    )
    return sorted(filas.all(), key=lambda r: (r.desde, r.id))


async def _con_personas(
    db: AsyncSession, filas: Sequence[DiaNoHabil]
) -> list[RegistroResponse]:
    ids = {i for r in filas for i in (r.creado_por_id, r.anulado_por_id) if i is not None}
    personas = {
        i: PersonaPublica.model_validate(p)
        for i, p in (await datos_publicos_por_ids(db, ids)).items()
    }
    return [
        RegistroResponse(
            id=r.id,
            tipo=r.tipo,
            sede=r.sede,
            desde=r.desde,
            hasta=r.hasta,
            motivo=r.motivo,
            creado_por=personas.get(r.creado_por_id),
            creado_en=r.creado_en,
            anulado_por=personas.get(r.anulado_por_id),
            anulado_en=r.anulado_en,
        )
        for r in filas
    ]

"""Anotaciones privadas e internas (GLO-05, SPEC-14 Fase A).

Visibilidad (RN-122): el autor ve todas las suyas; una nota del equipo la ven los
administradores con jurisdicción sobre su sede (sede nula = ambas). Una nota que el actor no
puede ver responde ``404`` (RN-126, P6), nunca ``403``.
"""

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import ColumnElement, Select, and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import permiso_insuficiente
from app.core.enums import RolUsuario, SedeEnum
from app.core.errors import AppError
from app.modules.notes.enums import VisibilidadNota
from app.modules.notes.models import Nota
from app.modules.notes.schemas import NotaCreate, NotaUpdate, normalizar_etiquetas
from app.modules.users.models import Usuario
from app.modules.users.service import DatosPublicosUsuario, datos_publicos_por_ids

V = VisibilidadNota
MAX_ETIQUETAS_SUGERIDAS = 50


def nota_no_encontrada() -> AppError:
    return AppError(404, "NOTA_NO_ENCONTRADA", "Nota no encontrada.")


def _sede_fuera_de_alcance() -> AppError:
    return AppError(
        403, "SEDE_FUERA_DE_ALCANCE", "No tenés jurisdicción sobre la sede solicitada."
    )


def _es_super(actor: Usuario) -> bool:
    return actor.rol == RolUsuario.SUPERADMIN


def condicion_visible(actor: Usuario) -> ColumnElement[bool]:
    """Notas que ``actor`` puede ver (RN-122, D-03: nadie lee las personales ajenas)."""
    del_equipo = Nota.visibilidad == V.EQUIPO
    if not _es_super(actor):
        del_equipo = and_(del_equipo, or_(Nota.sede.is_(None), Nota.sede == actor.sede))
    return or_(Nota.autor_id == actor.id, del_equipo)


def _sede_para(actor: Usuario, pedida: SedeEnum | None, indicada: bool) -> SedeEnum | None:
    """Sede de una nota del equipo (RN-123, D-06)."""
    if _es_super(actor):
        return pedida  # None = ambas sedes
    if indicada and pedida is not None and pedida != actor.sede:
        raise _sede_fuera_de_alcance()
    return actor.sede


def _escapar_like(texto: str) -> str:
    return texto.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


# ── Vistas ───────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class VistaNota:
    id: int
    titulo: str
    contenido: str
    etiquetas: list[str]
    visibilidad: VisibilidadNota
    sede: SedeEnum | None
    version: int
    autor: DatosPublicosUsuario | None
    archivada_en: datetime | None
    creada_en: datetime
    actualizada_en: datetime
    puede_editar: bool


async def vistas(db: AsyncSession, actor: Usuario, notas: list[Nota]) -> list[VistaNota]:
    autores = await datos_publicos_por_ids(db, {n.autor_id for n in notas})
    return [
        VistaNota(
            id=n.id,
            titulo=n.titulo,
            contenido=n.contenido,
            etiquetas=list(n.etiquetas),
            visibilidad=n.visibilidad,
            sede=n.sede,
            version=n.version,
            autor=autores.get(n.autor_id),
            archivada_en=n.archivada_en,
            creada_en=n.creada_en,
            actualizada_en=n.actualizada_en,
            puede_editar=n.autor_id == actor.id,
        )
        for n in notas
    ]


async def vista(db: AsyncSession, actor: Usuario, nota: Nota) -> VistaNota:
    return (await vistas(db, actor, [nota]))[0]


# ── Lecturas (A3, A4) ────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class FiltrosNotas:
    q: str | None = None
    etiqueta: str | None = None
    visibilidad: VisibilidadNota | None = None
    mias: bool = False
    archivadas: bool = False
    limit: int = 20
    offset: int = 0


def _filtrar(stmt: Select, actor: Usuario, f: FiltrosNotas) -> Select:
    stmt = stmt.where(condicion_visible(actor))
    stmt = stmt.where(
        Nota.archivada_en.is_not(None) if f.archivadas else Nota.archivada_en.is_(None)
    )
    if f.q:
        patron = f"%{_escapar_like(f.q)}%"
        stmt = stmt.where(
            or_(Nota.titulo.ilike(patron, escape="\\"), Nota.contenido.ilike(patron, escape="\\"))
        )
    if f.etiqueta:
        try:
            (etiqueta,) = normalizar_etiquetas([f.etiqueta])
        except ValueError as exc:  # "#" o más de 30 caracteres: 422, no 500
            raise AppError(422, "VALIDACION", str(exc)) from exc
        stmt = stmt.where(Nota.etiquetas.contains([etiqueta]))
    if f.visibilidad is not None:
        stmt = stmt.where(Nota.visibilidad == f.visibilidad)
    if f.mias:
        stmt = stmt.where(Nota.autor_id == actor.id)
    return stmt


async def listar(db: AsyncSession, actor: Usuario, f: FiltrosNotas) -> tuple[list[VistaNota], int]:
    """Notas visibles, las más recientes primero, con el total (GLO-05, A3)."""
    total = await db.scalar(_filtrar(select(func.count()).select_from(Nota), actor, f))
    notas = await db.scalars(
        _filtrar(select(Nota), actor, f)
        .order_by(Nota.creada_en.desc(), Nota.id.desc())
        .limit(f.limit)
        .offset(f.offset)
    )
    return await vistas(db, actor, list(notas)), total or 0


async def obtener(db: AsyncSession, actor: Usuario, nota_id: int, *, bloquear: bool = False) -> Nota:
    stmt = select(Nota).where(Nota.id == nota_id, condicion_visible(actor))
    if bloquear:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    nota = await db.scalar(stmt)
    if nota is None:
        raise nota_no_encontrada()
    return nota


async def etiquetas_visibles(db: AsyncSession, actor: Usuario) -> list[tuple[str, int]]:
    """Etiquetas de las notas visibles y no archivadas, las más usadas primero (A4, P6)."""
    etiqueta = func.unnest(Nota.etiquetas).label("etiqueta")
    usadas = (
        select(etiqueta)
        .where(condicion_visible(actor), Nota.archivada_en.is_(None))
        .subquery()
    )
    cantidad = func.count().label("cantidad")
    filas = await db.execute(
        select(usadas.c.etiqueta, cantidad)
        .group_by(usadas.c.etiqueta)
        .order_by(cantidad.desc(), usadas.c.etiqueta)
        .limit(MAX_ETIQUETAS_SUGERIDAS)
    )
    return [(e, c) for e, c in filas.all()]


# ── Escrituras (RN-121…RN-125) ───────────────────────────────────────────────


async def crear(db: AsyncSession, actor: Usuario, datos: NotaCreate) -> Nota:
    sede = (
        _sede_para(actor, datos.sede, "sede" in datos.model_fields_set)
        if datos.visibilidad == V.EQUIPO
        else None
    )
    nota = Nota(
        autor_id=actor.id,
        titulo=datos.titulo,
        contenido=datos.contenido,
        etiquetas=datos.etiquetas,
        visibilidad=datos.visibilidad,
        sede=sede,
    )
    db.add(nota)
    await db.commit()
    await db.refresh(nota)
    return nota


async def editar(db: AsyncSession, actor: Usuario, nota_id: int, datos: NotaUpdate) -> Nota:
    """Sólo el autor; la segunda de dos ediciones con la misma versión responde ``409``."""
    try:
        nota = await obtener(db, actor, nota_id, bloquear=True)
        if nota.autor_id != actor.id:
            raise permiso_insuficiente()
        if datos.version != nota.version:
            raise AppError(
                409,
                "CONFLICTO_VERSION",
                "La nota fue modificada en otra pestaña. Recargala para ver los cambios.",
                version_actual=nota.version,
            )
        campos = datos.model_fields_set
        visibilidad = datos.visibilidad if datos.visibilidad is not None else nota.visibilidad
        if visibilidad == V.PERSONAL:
            if "sede" in campos and datos.sede is not None:
                raise AppError(422, "VALIDACION", "Una nota personal no tiene sede.")
            sede = None
        elif "sede" in campos or nota.visibilidad == V.PERSONAL:
            sede = _sede_para(actor, datos.sede, "sede" in campos)
        else:
            sede = nota.sede
    except AppError:
        await db.rollback()
        raise

    for campo in ("titulo", "contenido", "etiquetas"):
        valor = getattr(datos, campo)
        if campo in campos and valor is not None:
            setattr(nota, campo, valor)
    nota.visibilidad = visibilidad
    nota.sede = sede
    nota.version += 1
    await db.commit()
    await db.refresh(nota)
    return nota


async def archivar(db: AsyncSession, actor: Usuario, nota_id: int, *, archivar: bool) -> Nota:
    """El autor, o un ``SUPERADMIN`` en una nota del equipo (RN-125, D-04)."""
    try:
        nota = await obtener(db, actor, nota_id, bloquear=True)
        moderacion = _es_super(actor) and nota.visibilidad == V.EQUIPO
        if nota.autor_id != actor.id and not moderacion:
            raise permiso_insuficiente()
    except AppError:
        await db.rollback()
        raise
    if archivar:
        nota.archivada_en = datetime.now(UTC)
        nota.archivada_por_id = actor.id
    else:
        nota.archivada_en = None
        nota.archivada_por_id = None
    await db.commit()
    await db.refresh(nota)
    return nota

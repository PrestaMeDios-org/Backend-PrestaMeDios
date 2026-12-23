"""Rutas de ``notes`` (GLO-05, SPEC-14 §4.3). Sólo administradores (RN-120)."""

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import require_roles
from app.core.enums import RolUsuario
from app.core.errors import error_responses
from app.database import get_db
from app.modules.notes import service
from app.modules.notes.enums import VisibilidadNota
from app.modules.notes.schemas import (
    EtiquetaCantidad,
    NotaCreate,
    NotaResponse,
    NotaUpdate,
    PaginaNotas,
)
from app.modules.users.models import Usuario

router = APIRouter()
_solo_admins = require_roles(RolUsuario.ADMIN_LOCAL, RolUsuario.SUPERADMIN)


@router.get(
    "/notas",
    response_model=PaginaNotas,
    summary="Notas visibles para mí",
    responses=error_responses(401, 403),
)
async def listar_notas(
    q: str | None = Query(default=None, min_length=2, max_length=100),
    etiqueta: str | None = Query(default=None, min_length=1, max_length=40),
    visibilidad: VisibilidadNota | None = Query(default=None),
    mias: bool = Query(default=False, description="Sólo las que escribí yo."),
    archivadas: bool = Query(default=False, description="Sólo las archivadas."),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    actor: Usuario = Depends(_solo_admins),
    db: AsyncSession = Depends(get_db),
) -> PaginaNotas:
    """Mis notas y las del equipo de mi sede, las más recientes primero (GLO-05, RN-122)."""
    filtros = service.FiltrosNotas(
        q=q, etiqueta=etiqueta, visibilidad=visibilidad, mias=mias, archivadas=archivadas,
        limit=limit, offset=offset,
    )
    items, total = await service.listar(db, actor, filtros)
    return PaginaNotas(
        items=[NotaResponse.model_validate(v) for v in items], total=total, limit=limit,
        offset=offset,
    )


@router.post(
    "/notas",
    response_model=NotaResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Crear una nota",
    responses=error_responses(401, 403, 422),
)
async def crear_nota(
    payload: NotaCreate,
    actor: Usuario = Depends(_solo_admins),
    db: AsyncSession = Depends(get_db),
) -> service.VistaNota:
    """Personal o del equipo (GLO-05, RN-121…RN-123)."""
    return await service.vista(db, actor, await service.crear(db, actor, payload))


@router.get(
    "/notas/{nota_id}",
    response_model=NotaResponse,
    summary="Detalle de una nota",
    responses=error_responses(401, 403, 404),
)
async def obtener_nota(
    nota_id: int,
    actor: Usuario = Depends(_solo_admins),
    db: AsyncSession = Depends(get_db),
) -> service.VistaNota:
    """Una nota que no puedo ver responde ``404 NOTA_NO_ENCONTRADA`` (RN-126)."""
    return await service.vista(db, actor, await service.obtener(db, actor, nota_id))


@router.patch(
    "/notas/{nota_id}",
    response_model=NotaResponse,
    summary="Editar una nota propia",
    responses=error_responses(401, 403, 404, 409, 422),
)
async def editar_nota(
    nota_id: int,
    payload: NotaUpdate,
    actor: Usuario = Depends(_solo_admins),
    db: AsyncSession = Depends(get_db),
) -> service.VistaNota:
    """Sólo el autor, con la ``version`` que leyó (RN-124)."""
    return await service.vista(db, actor, await service.editar(db, actor, nota_id, payload))


@router.post(
    "/notas/{nota_id}/archivo",
    response_model=NotaResponse,
    summary="Archivar una nota",
    responses=error_responses(401, 403, 404),
)
async def archivar_nota(
    nota_id: int,
    actor: Usuario = Depends(_solo_admins),
    db: AsyncSession = Depends(get_db),
) -> service.VistaNota:
    """El autor, o un Superadministrador en una nota del equipo (RN-125, D-04)."""
    nota = await service.archivar(db, actor, nota_id, archivar=True)
    return await service.vista(db, actor, nota)


@router.delete(
    "/notas/{nota_id}/archivo",
    response_model=NotaResponse,
    summary="Desarchivar una nota",
    responses=error_responses(401, 403, 404),
)
async def desarchivar_nota(
    nota_id: int,
    actor: Usuario = Depends(_solo_admins),
    db: AsyncSession = Depends(get_db),
) -> service.VistaNota:
    """Las mismas reglas que archivar (RN-125)."""
    nota = await service.archivar(db, actor, nota_id, archivar=False)
    return await service.vista(db, actor, nota)


@router.get(
    "/etiquetas",
    response_model=list[EtiquetaCantidad],
    summary="Etiquetas usadas en las notas que veo",
    responses=error_responses(401, 403),
)
async def etiquetas(
    actor: Usuario = Depends(_solo_admins),
    db: AsyncSession = Depends(get_db),
) -> list[EtiquetaCantidad]:
    """Para el autocompletado, sólo de notas visibles (GLO-05, A4, P6)."""
    return [
        EtiquetaCantidad(etiqueta=e, cantidad=c)
        for e, c in await service.etiquetas_visibles(db, actor)
    ]

"""Rutas de ``audit`` (USR-08, SPEC-14 §6.3). Sólo administradores (RN-130)."""

from fastapi import APIRouter, Depends, Query, Response
from pydantic import AwareDatetime
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auditoria import TipoMovimiento
from app.core.deps import require_roles
from app.core.enums import RolUsuario, SedeEnum
from app.core.errors import error_responses
from app.core.settings import ZONA_HORARIA_LAB
from app.database import get_db
from app.modules.audit import csv, service
from app.modules.audit.schemas import MovimientoResponse, PaginaMovimientos, ReferenciaMovimiento
from app.modules.users.models import Usuario
from app.modules.users.schemas import PersonaPublica

router = APIRouter()
_solo_admins = require_roles(RolUsuario.ADMIN_LOCAL, RolUsuario.SUPERADMIN)


def _filtros(
    desde: AwareDatetime | None = Query(
        default=None,
        description="Obligatorio, con zona horaria. Incluido.",
        examples=["2026-12-17T00:00:00-03:00"],
    ),
    hasta: AwareDatetime | None = Query(
        default=None,
        description="Obligatorio, con zona horaria. Excluido; hasta `auditoria.max_dias_consulta` "
        "días después de `desde`.",
        examples=["2026-12-25T00:00:00-03:00"],
    ),
    sede: SedeEnum | None = Query(default=None),
    tipo: list[TipoMovimiento] = Query(default=[], description="Uno o varios; vacío = todos."),
    persona_id: int | None = Query(
        default=None, ge=1, description="Quien hizo el movimiento o a quien afectó."
    ),
) -> service.FiltrosAuditoria:
    # Sin rango responde `422 RANGO_INVALIDO`, no el 422 genérico (SPEC-14 §7).
    return service.FiltrosAuditoria(
        desde=desde, hasta=hasta, sede=sede, tipos=frozenset(tipo), persona_id=persona_id
    )


@router.get(
    "/movimientos",
    response_model=PaginaMovimientos,
    summary="Movimientos del sistema",
    responses=error_responses(401, 403, 422),
)
async def listar_movimientos(
    filtros: service.FiltrosAuditoria = Depends(_filtros),
    antes_de: str | None = Query(
        default=None, max_length=200, description="El `siguiente` de la página anterior."
    ),
    limit: int = Query(default=50, ge=1, le=200),
    actor: Usuario = Depends(_solo_admins),
    db: AsyncSession = Depends(get_db),
) -> PaginaMovimientos:
    """Del más nuevo al más viejo. El ``ADMIN_LOCAL`` ve los de su sede (USR-08, RN-130)."""
    pagina = await service.consultar(db, actor, filtros, antes_de=antes_de, limite=limit)
    return PaginaMovimientos(
        items=[
            MovimientoResponse(
                fecha=m.fecha,
                tipo=m.tipo,
                sede=m.sede,
                actor=(
                    PersonaPublica.model_validate(pagina.actores[m.actor_id])
                    if m.actor_id in pagina.actores
                    else None
                ),
                afectado=m.afectado,
                resumen=m.resumen,
                referencia=(
                    ReferenciaMovimiento(modulo=m.referencia[0], id=m.referencia[1])
                    if m.referencia
                    else None
                ),
            )
            for m in pagina.items
        ],
        siguiente=pagina.siguiente,
        fuentes_pendientes=pagina.fuentes_pendientes,
    )


@router.get(
    "/movimientos.csv",
    response_class=Response,
    summary="Exportar los movimientos a CSV",
    responses={
        200: {"content": {"text/csv": {}}, "description": "Hasta 10 000 filas, para Excel."},
        **error_responses(401, 403, 422),
    },
)
async def exportar_movimientos(
    filtros: service.FiltrosAuditoria = Depends(_filtros),
    actor: Usuario = Depends(_solo_admins),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """Con los mismos filtros y la misma jurisdicción que la lista (RN-136)."""
    contenido = await csv.exportar(db, actor, filtros)
    assert filtros.desde is not None and filtros.hasta is not None  # validado en `consultar`
    dias = "_".join(
        f.astimezone(ZONA_HORARIA_LAB).strftime("%Y-%m-%d") for f in (filtros.desde, filtros.hasta)
    )
    return Response(
        content=contenido,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="auditoria_{dias}.csv"'},
    )

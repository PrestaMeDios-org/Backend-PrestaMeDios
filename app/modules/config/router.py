"""Endpoints REST de ``config``: parámetros globales (GLO-03, SPEC-01 §6.12–6.14) y días no
hábiles (SPEC-15 §5).

Montado en ``/api/v1/config``.
"""

from datetime import date

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import get_current_user, require_roles
from app.core.enums import RolUsuario, SedeEnum
from app.core.errors import AppError, error_responses
from app.database import get_db
from app.modules.config import calendario, service
from app.modules.config.models import ParametroGlobal, ParametroGlobalHistorial
from app.modules.config.schemas import (
    CargaAnualCreate,
    CargaAnualResponse,
    DatosSedeResponse,
    DiaNoHabilCreate,
    DiaNoHabilResponse,
    ParametroHistorialItem,
    ParametroResponse,
    ParametroUpdate,
    RegistroResponse,
)
from app.modules.users.models import Usuario

router = APIRouter()
_solo_admins = require_roles(RolUsuario.ADMIN_LOCAL, RolUsuario.SUPERADMIN)
_MAX_DIAS_CONSULTA = 366


@router.get(
    "/sedes",
    response_model=list[DatosSedeResponse],
    summary="Horario y correo de contacto de cada sede",
    responses=error_responses(401),
    dependencies=[Depends(get_current_user)],
)
async def listar_sedes(db: AsyncSession = Depends(get_db)) -> list[service.DatosSede]:
    """Horario de atención y correo de contacto de cada sede, en el orden de ``SedeEnum``
    (GLO-02, GLO-03; SPEC-09 RN-83). No son datos personales: cualquier usuario
    autenticado ve las dos sedes (EC-56)."""
    return list((await service.datos_de_sedes(db)).values())


@router.get(
    "/parametros",
    response_model=list[ParametroResponse],
    summary="Listar parámetros globales",
    responses=error_responses(401),
    dependencies=[Depends(get_current_user)],
)
async def listar_parametros(db: AsyncSession = Depends(get_db)) -> list[ParametroGlobal]:
    """Cualquier usuario activo puede leerlos: el frontend los usa para acotar calendarios (GLO-03)."""
    return await service.listar(db)


@router.get(
    "/parametros/{clave}",
    response_model=ParametroResponse,
    summary="Obtener un parámetro global",
    responses=error_responses(401, 404),
    dependencies=[Depends(get_current_user)],
)
async def obtener_parametro(clave: str, db: AsyncSession = Depends(get_db)) -> ParametroGlobal:
    return await service.obtener(db, clave)


@router.put(
    "/parametros/{clave}",
    response_model=ParametroResponse,
    summary="Modificar un parámetro global (sólo Superadministrador)",
    responses=error_responses(401, 403, 404, 409),
)
async def actualizar_parametro(
    clave: str,
    payload: ParametroUpdate,
    actor: Usuario = Depends(require_roles(RolUsuario.SUPERADMIN)),
    db: AsyncSession = Depends(get_db),
) -> ParametroGlobal:
    """Bloqueo optimista por ``version``; rige para operaciones nuevas (RN-21, D-05)."""
    return await service.actualizar(db, actor, clave, payload)


@router.get(
    "/parametros/{clave}/historial",
    response_model=list[ParametroHistorialItem],
    summary="Historial de modificaciones de un parámetro",
    responses=error_responses(401, 403, 404),
    dependencies=[Depends(require_roles(RolUsuario.ADMIN_LOCAL, RolUsuario.SUPERADMIN))],
)
async def historial_parametro(
    clave: str,
    limit: int = Query(default=50, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
) -> list[ParametroGlobalHistorial]:
    return await service.historial(db, clave, limit)


# ── Días no hábiles (SPEC-15) ────────────────────────────────────────────────


@router.get(
    "/dias-no-habiles",
    response_model=list[DiaNoHabilResponse],
    summary="Días no hábiles de una sede",
    responses=error_responses(401, 422),
    dependencies=[Depends(get_current_user)],
)
async def listar_dias_no_habiles(
    sede: SedeEnum = Query(..., examples=["Ushuaia"]),
    desde: date = Query(..., examples=["2027-03-01"]),
    hasta: date = Query(..., description="Inclusive; hasta 366 días.", examples=["2027-03-31"]),
    db: AsyncSession = Depends(get_db),
) -> list[DiaNoHabilResponse]:
    """Feriados, asuetos, cierres y fines de semana, un ítem por día (PRE-06, RN-147).

    Cualquier usuario autenticado consulta las dos sedes: no son datos personales.
    """
    if not 0 <= (hasta - desde).days < _MAX_DIAS_CONSULTA:
        raise AppError(
            422,
            "RANGO_INVALIDO",
            f"Indicá desde y hasta, en orden y con {_MAX_DIAS_CONSULTA} días como máximo.",
        )
    dias = await calendario.dias_no_habiles(db, sede, desde, hasta)
    return [DiaNoHabilResponse(fecha=fecha, motivo=motivo) for fecha, motivo in dias.items()]


@router.get(
    "/dias-no-habiles/registros",
    response_model=list[RegistroResponse],
    summary="Registros de días no hábiles de un año",
    responses=error_responses(401, 403),
    dependencies=[Depends(_solo_admins)],
)
async def listar_registros(
    anio: int = Query(..., ge=1, le=9999, examples=[2027]), db: AsyncSession = Depends(get_db)
) -> list[RegistroResponse]:
    """De las dos sedes y con los anulados (GLO-03, RN-147)."""
    return await calendario.registros(db, anio)


@router.post(
    "/dias-no-habiles/registros",
    response_model=RegistroResponse,
    status_code=201,
    summary="Cargar un feriado, asueto o cierre",
    responses=error_responses(401, 403, 409),
)
async def crear_registro(
    payload: DiaNoHabilCreate,
    actor: Usuario = Depends(_solo_admins),
    db: AsyncSession = Depends(get_db),
) -> RegistroResponse:
    """El ``ADMIN_LOCAL``, sólo para su sede (GLO-03, RN-142). No cambia lo ya aprobado (RN-145)."""
    return await calendario.crear(db, actor, payload)


@router.post(
    "/dias-no-habiles/registros/lote",
    response_model=CargaAnualResponse,
    status_code=201,
    summary="Cargar los feriados y asuetos de un año (sólo Superadministrador)",
    responses=error_responses(401, 403),
)
async def crear_registros_del_anio(
    payload: CargaAnualCreate,
    actor: Usuario = Depends(require_roles(RolUsuario.SUPERADMIN)),
    db: AsyncSession = Depends(get_db),
) -> CargaAnualResponse:
    """Todo o nada. Repetir la carga no duplica: informa los omitidos (GLO-03, RN-143)."""
    return await calendario.crear_lote(db, actor, payload)


@router.patch(
    "/dias-no-habiles/registros/{registro_id}/anulacion",
    response_model=RegistroResponse,
    summary="Anular un registro",
    responses=error_responses(401, 403, 404, 409),
)
async def anular_registro(
    registro_id: int,
    actor: Usuario = Depends(_solo_admins),
    db: AsyncSession = Depends(get_db),
) -> RegistroResponse:
    """Deja de contar y se conserva, con quién y cuándo (GLO-03, RN-144)."""
    return await calendario.anular(db, actor, registro_id)

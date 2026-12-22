"""Endpoints REST de autenticación y gestión de usuarios (SPEC-01 §6.3).

- ``auth_router``  → montado en ``/api/v1/auth``  (USR-01, USR-05).
- ``users_router`` → montado en ``/api/v1/users`` (USR-04, USR-05, GLO-01).
"""

from fastapi import APIRouter, BackgroundTasks, Depends, File, Query, Request, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import (
    SesionActual,
    get_current_user_permitiendo_cambio,
    get_sesion_actual,
    get_sesion_operativa,
    require_roles,
)
from app.core.enums import EstadoCuenta, RolUsuario, SedeEnum
from app.core.errors import error_responses
from app.database import get_db
from app.modules.files.router import content_length
from app.modules.users import delegacion, sanciones, service
from app.modules.users.models import Usuario
from app.modules.users.schemas import (
    CambioEstadoRequest,
    CambioPasswordRequest,
    ConfirmacionRecuperacion,
    MENSAJE_RECUPERACION_NEUTRO,
    MensajeResponse,
    SolicitudRecuperacion,
    PerfilUpdate,
    UsuarioAdminUpdate,
    LoginRequest,
    PaginaUsuarios,
    RegistroRequest,
    TokenResponse,
    UsuarioAdminCreate,
    UsuarioDetalle,
    UsuarioPublico,
    DisciplinaPropiaResponse,
    DisciplinaResponse,
    EstadoDisciplinarioResponse,
    FaltaCreate,
    FaltaResponse,
    LlamadoCreate,
    LlamadoResponse,
    MotivoRequest,
    ResultadoFaltaResponse,
    ResultadoLlamadoResponse,
    Semaforo,
    UsuarioDirectorio,
    DelegacionCreate,
    DelegacionDeSesion,
    DelegacionResponse,
    UsuarioSesion,
)

auth_router = APIRouter()
users_router = APIRouter()

_sesion_activa = require_roles(*RolUsuario)
_solo_admins = require_roles(RolUsuario.ADMIN_LOCAL, RolUsuario.SUPERADMIN)
_solo_superadmin = require_roles(RolUsuario.SUPERADMIN)


# ── /auth ────────────────────────────────────────────────────────────────────


@auth_router.post(
    "/register",
    response_model=UsuarioPublico,
    status_code=status.HTTP_201_CREATED,
    summary="Autorregistro de Estudiante o Docente",
    responses=error_responses(409),
)
async def registrar(payload: RegistroRequest, db: AsyncSession = Depends(get_db)) -> Usuario:
    """Crea la cuenta en estado ``PENDIENTE_APROBACION``; no emite token (USR-01, USR-05).

    Si existe una cuenta ``RECHAZADO`` con ese email/DNI, se reabre la solicitud (D-04).
    """
    return await service.registrar(db, payload)


@auth_router.post(
    "/login",
    response_model=TokenResponse,
    summary="Inicio de sesión (JWT)",
    responses=error_responses(401, 403),
)
async def login(payload: LoginRequest, db: AsyncSession = Depends(get_db)) -> TokenResponse:
    """Verifica credenciales y estado de la cuenta y emite un access token (USR-01)."""
    return await _token_response(db, await service.autenticar(db, payload.email, payload.password))


async def _usuario_sesion(db: AsyncSession, usuario: Usuario) -> UsuarioSesion:
    """Perfil con la delegación activa, si la hay (SPEC-13 §6.3)."""
    activa = await delegacion.delegacion_de_sesion(db, usuario)
    return UsuarioSesion.model_validate(usuario).model_copy(
        update={"delegacion": DelegacionDeSesion.model_validate(activa) if activa else None}
    )


@auth_router.get(
    "/me",
    response_model=UsuarioSesion,
    summary="Perfil de la sesión actual",
    responses=error_responses(401),
)
async def me(
    usuario: Usuario = Depends(get_current_user_permitiendo_cambio),
    db: AsyncSession = Depends(get_db),
) -> UsuarioSesion:
    """Devuelve el perfil vigente en base de datos del usuario autenticado (UC-04).

    Disponible aun con cambio obligatorio de contraseña pendiente (SPEC-02 RN-33). Un
    Superadministrador delegado recibe ``delegacion`` con el vencimiento (GLO-01).
    """
    return await _usuario_sesion(db, usuario)


@auth_router.patch(
    "/me",
    response_model=UsuarioPublico,
    summary="Editar mis datos de contacto",
    responses=error_responses(401, 403, 409),
)
async def actualizar_perfil(
    payload: PerfilUpdate,
    usuario: Usuario = Depends(_sesion_activa),
    db: AsyncSession = Depends(get_db),
) -> Usuario:
    """Teléfono y email; el email exige la contraseña actual (USR-03, SPEC-02 UC-10)."""
    return await service.actualizar_perfil(db, usuario, payload)


@auth_router.post(
    "/me/password",
    response_model=TokenResponse,
    summary="Cambiar mi contraseña",
    responses=error_responses(401, 403),
)
async def cambiar_password(
    payload: CambioPasswordRequest,
    usuario: Usuario = Depends(get_current_user_permitiendo_cambio),
    db: AsyncSession = Depends(get_db),
) -> TokenResponse:
    """Emite un token nuevo y cierra las demás sesiones (USR-03, SPEC-02 UC-11)."""
    return await _token_response(db, await service.cambiar_password(db, usuario, payload))


async def _token_response(db: AsyncSession, sesion: service.Sesion) -> TokenResponse:
    return TokenResponse(
        access_token=sesion.access_token,
        expires_in=sesion.expires_in,
        usuario=await _usuario_sesion(db, sesion.usuario),
    )


@auth_router.post(
    "/renovar",
    response_model=TokenResponse,
    summary="Renovar el access token de la sesión actual",
    responses=error_responses(401),
)
async def renovar(
    sesion: SesionActual = Depends(get_sesion_actual),
    db: AsyncSession = Depends(get_db),
) -> TokenResponse:
    """Cambia un token vigente por otro nuevo con el mismo inicio de sesión (D-06 de SPEC-01).

    Disponible aun con cambio obligatorio de contraseña pendiente. Pasadas
    ``JWT_SESION_MAX_HORAS`` desde el login responde ``401 TOKEN_SESION_MAXIMA`` y hay que
    volver a iniciar sesión (SPEC-03 RN-65…RN-68).
    """
    return await _token_response(db, service.renovar_sesion(sesion))


@auth_router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Cerrar esta sesión en el servidor",
    responses=error_responses(401),
)
async def logout(
    sesion: SesionActual = Depends(get_sesion_actual),
    db: AsyncSession = Depends(get_db),
) -> None:
    """Cierra la sesión del token en el servidor y, con ella, todas las copias de la pestaña.

    Las sesiones del mismo usuario en otros dispositivos siguen abiertas. Disponible aun con
    cambio obligatorio de contraseña pendiente (D-07). Después, los tokens de esta sesión
    responden ``401 TOKEN_SESION_CERRADA`` (SPEC-12 RN-94…RN-96, ADR-015).
    """
    await service.cerrar_sesion(db, sesion)


@auth_router.post(
    "/me/sesiones/cerrar",
    response_model=TokenResponse,
    summary="Cerrar todas mis sesiones",
    responses=error_responses(401, 403),
)
async def cerrar_sesiones(
    sesion: SesionActual = Depends(get_sesion_operativa),
    db: AsyncSession = Depends(get_db),
) -> TokenResponse:
    """Invalida todos los tokens emitidos y devuelve uno nuevo para esta pestaña (SPEC-03 RN-69).

    Sirve para cerrar una sesión olvidada en una computadora compartida (D-14).
    """
    return await _token_response(db, await service.cerrar_sesiones(db, sesion))


@auth_router.put(
    "/me/foto",
    response_model=UsuarioPublico,
    summary="Subir o reemplazar mi foto de perfil",
    responses=error_responses(401, 403, 422),
)
async def subir_foto(
    archivo: UploadFile = File(..., description="JPEG, PNG o WebP de hasta 2 MB."),
    largo: int | None = Depends(content_length),
    usuario: Usuario = Depends(_sesion_activa),
    db: AsyncSession = Depends(get_db),
) -> Usuario:
    """Se guarda como JPEG de hasta 512 px sin metadatos y reemplaza a la anterior (USR-03).

    El tipo se decide por los bytes (RN-55); la foto anterior se borra (RN-59).
    """
    return await service.reemplazar_foto(db, usuario, archivo, content_length=largo)


@auth_router.delete(
    "/me/foto",
    response_model=UsuarioPublico,
    summary="Quitar mi foto de perfil",
    responses=error_responses(401, 403),
)
async def quitar_foto(
    usuario: Usuario = Depends(_sesion_activa),
    db: AsyncSession = Depends(get_db),
) -> Usuario:
    """Deja ``foto_id = null`` y borra el archivo (USR-03, RN-59)."""
    return await service.quitar_foto(db, usuario)


@auth_router.post(
    "/recuperacion",
    response_model=MensajeResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Pedir un enlace para restablecer la contraseña",
    responses=error_responses(422, 429),
)
async def solicitar_recuperacion(
    payload: SolicitudRecuperacion,
    request: Request,
    tareas: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
) -> MensajeResponse:
    """Público (excepción a P4.1). Responde lo mismo exista o no la cuenta (USR-02, RN-44).

    El correo se manda después de responder, para que el tiempo no delate la cuenta
    (RN-72, NFR-20). Límite por email y por IP en la última hora (RN-49).
    """
    ip = request.client.host if request.client else "desconocida"  # RN-54
    pendiente = await service.solicitar_recuperacion(db, payload.email, ip)
    if pendiente is not None:
        tareas.add_task(service.enviar_correo_recuperacion, pendiente)
    return MensajeResponse(detail=MENSAJE_RECUPERACION_NEUTRO)



@auth_router.post(
    "/recuperacion/confirmar",
    response_model=MensajeResponse,
    summary="Restablecer la contraseña con el enlace recibido",
    responses=error_responses(422),
)
async def confirmar_recuperacion(
    payload: ConfirmacionRecuperacion, db: AsyncSession = Depends(get_db)
) -> MensajeResponse:
    """Público (excepción a P4.1). Cierra todas las sesiones y no inicia una nueva (RN-52).

    Token inexistente, vencido, usado o de una cuenta no activa: ``422
    TOKEN_RECUPERACION_INVALIDO`` (RN-51). El token viaja en el cuerpo, nunca en la URL
    (RN-47).
    """
    await service.confirmar_recuperacion(db, payload.token, payload.password_nueva)
    return MensajeResponse(detail=service.MENSAJE_RECUPERACION_CONFIRMADA)


# ── /users ───────────────────────────────────────────────────────────────────


@users_router.get(
    "",
    response_model=PaginaUsuarios,
    summary="Directorio de usuarios con aislamiento de sede",
    responses=error_responses(401, 403),
)
async def listar_usuarios(
    sede: SedeEnum | None = Query(default=None),
    rol: RolUsuario | None = Query(default=None),
    estado: EstadoCuenta | None = Query(
        default=None, description="`PENDIENTE_APROBACION` = bandeja de validación."
    ),
    q: str | None = Query(default=None, min_length=2, max_length=100),
    ordenar_por: service.OrdenDirectorio = Query(default="apellido"),
    direccion: service.Direccion = Query(default="asc"),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    actor: Usuario = Depends(_solo_admins),
    db: AsyncSession = Depends(get_db),
) -> PaginaUsuarios:
    """``ADMIN_LOCAL`` ve sólo su sede; ``SUPERADMIN`` ambas o la filtrada (USR-04, GLO-01)."""
    items, total = await service.listar_directorio(
        db,
        actor,
        sede=sede,
        rol=rol,
        estado=estado,
        q=q,
        ordenar_por=ordenar_por,
        direccion=direccion,
        limit=limit,
        offset=offset,
    )
    colores = await sanciones.semaforos_por_ids(db, (u.id for u in items))  # SPEC-13 RN-107
    return PaginaUsuarios(
        items=[
            UsuarioDirectorio.model_validate(u).model_copy(
                update={"estado_disciplinario": colores.get(u.id)}
            )
            for u in items
        ],
        total=total,
        limit=limit,
        offset=offset,
    )


# ── SPEC-13 · rutas fijas: van antes de `/{usuario_id}` ──────────────────────


@users_router.get(
    "/me/disciplina",
    response_model=DisciplinaPropiaResponse,
    summary="Mi historial disciplinario",
    responses=error_responses(401, 403),
)
async def mi_disciplina(
    usuario: Usuario = Depends(_sesion_activa),
    db: AsyncSession = Depends(get_db),
) -> sanciones.Disciplina:
    """Llamados, faltas y suspensiones propias, sin datos de quien los registró (USR-09, P6)."""
    return await sanciones.historial_disciplinario(db, usuario)


@users_router.get(
    "/disciplina/semaforos",
    response_model=dict[str, Semaforo],
    summary="Semáforo disciplinario de varios estudiantes",
    responses=error_responses(401, 403, 422),
)
async def semaforos(
    ids: str = Query(
        ...,
        pattern=r"^[1-9][0-9]{0,9}(,[1-9][0-9]{0,9}){0,99}$",
        description="Hasta 100 ids separados por coma.",
        examples=["12,15,40"],
    ),
    actor: Usuario = Depends(
        require_roles(RolUsuario.DOCENTE, RolUsuario.ADMIN_LOCAL, RolUsuario.SUPERADMIN)
    ),
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    """Sólo el color (USR-09, RN-107). Los ids fuera de la sede del actor o que no son de
    estudiantes se omiten, sin ``403`` ni ``404``, para no revelar su existencia (P6)."""
    colores = await sanciones.semaforos_en_alcance(db, actor, (int(i) for i in ids.split(",")))
    return {str(uid): color for uid, color in colores.items()}


# ── SPEC-13 · Delegación temporal del Superadministrador (GLO-01) ────────────


@users_router.post(
    "/delegaciones",
    response_model=DelegacionResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Delegar mi rol de Superadministrador hasta una fecha",
    responses=error_responses(401, 403, 409, 422),
)
async def delegar(
    payload: DelegacionCreate,
    actor: Usuario = Depends(_solo_superadmin),
    db: AsyncSession = Depends(get_db),
) -> delegacion.VistaDelegacion:
    """Sólo un titular, en un Administrador Local activo (GLO-01, RN-112…RN-115).

    El delegado pasa a ``SUPERADMIN`` sin sede hasta ``vence_en`` (a lo sumo
    ``delegacion.max_dias`` días) y sus sesiones se cierran.
    """
    fila = await delegacion.delegar(
        db, actor, delegado_id=payload.delegado_id, vence_en=payload.vence_en,
        motivo=payload.motivo,
    )
    return await delegacion.vista(db, fila)


@users_router.post(
    "/delegaciones/{delegacion_id}/revocacion",
    response_model=DelegacionResponse,
    summary="Revocar una delegación antes de que venza",
    responses=error_responses(401, 403, 404),
)
async def revocar_delegacion(
    delegacion_id: int,
    actor: Usuario = Depends(_solo_superadmin),
    db: AsyncSession = Depends(get_db),
) -> delegacion.VistaDelegacion:
    """La revoca un titular; el delegado no (GLO-01, RN-117, D-11)."""
    return await delegacion.vista(db, await delegacion.revocar(db, actor, delegacion_id))


@users_router.get(
    "/delegaciones",
    response_model=list[DelegacionResponse],
    summary="Delegaciones activas y pasadas",
    responses=error_responses(401, 403),
)
async def listar_delegaciones(
    _: Usuario = Depends(_solo_superadmin),
    db: AsyncSession = Depends(get_db),
) -> list[delegacion.VistaDelegacion]:
    """Con nombre y apellido de las partes, la más nueva primero (GLO-01, P6)."""
    return await delegacion.listar(db)


async def _detalle(db: AsyncSession, usuario: Usuario) -> UsuarioDetalle:
    colores = await sanciones.semaforos_por_ids(db, [usuario.id])
    return UsuarioDetalle.model_validate(usuario).model_copy(
        update={"estado_disciplinario": colores.get(usuario.id)}
    )


@users_router.get(
    "/{usuario_id}",
    response_model=UsuarioDetalle,
    summary="Detalle administrativo de una cuenta",
    responses=error_responses(401, 403, 404),
)
async def obtener_usuario(
    usuario_id: int,
    actor: Usuario = Depends(_solo_admins),
    db: AsyncSession = Depends(get_db),
) -> UsuarioDetalle:
    """Fuera de la jurisdicción del ``ADMIN_LOCAL`` responde 404 (RN-11)."""
    return await _detalle(db, await service.obtener_en_alcance(db, actor, usuario_id))


@users_router.post(
    "",
    response_model=UsuarioDetalle,
    status_code=status.HTTP_201_CREATED,
    summary="Alta directa de cuenta (sólo Superadministrador)",
    responses=error_responses(401, 403, 409),
)
async def crear_usuario(
    payload: UsuarioAdminCreate,
    actor: Usuario = Depends(_solo_superadmin),
    db: AsyncSession = Depends(get_db),
) -> Usuario:
    """Crea la cuenta en ``ACTIVO`` con alcance obligatorio: sede o "Ambas sedes" (GLO-01)."""
    return await service.crear_por_admin(db, actor, payload)


@users_router.patch(
    "/{usuario_id}/estado",
    response_model=UsuarioDetalle,
    summary="Aprobar, rechazar, suspender, dar de baja o reactivar una cuenta",
    responses=error_responses(401, 403, 404, 409),
)
async def cambiar_estado(
    usuario_id: int,
    payload: CambioEstadoRequest,
    actor: Usuario = Depends(_solo_admins),
    db: AsyncSession = Depends(get_db),
) -> Usuario:
    """Transiciones de SPEC-01 §3.2 con jurisdicción por sede (USR-04, USR-05, GLO-01)."""
    return await service.cambiar_estado(db, actor, usuario_id, payload)


# ── SPEC-13 · Llamados de atención, faltas y suspensión (USR-09) ─────────────


@users_router.post(
    "/{usuario_id}/llamados",
    response_model=ResultadoLlamadoResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Registrar un llamado de atención",
    responses=error_responses(401, 403, 404, 422),
)
async def registrar_llamado(
    usuario_id: int,
    payload: LlamadoCreate,
    actor: Usuario = Depends(_solo_admins),
    db: AsyncSession = Depends(get_db),
) -> ResultadoLlamadoResponse:
    """Llamado a un estudiante de la jurisdicción del actor (USR-09, RN-100).

    Al llegar a ``sanciones.llamados_por_falta`` pendientes se crea una falta, y al llegar
    a ``sanciones.faltas_para_suspension`` faltas vigentes la cuenta se suspende sola
    (RN-101, RN-104). Cada evento se avisa al estudiante (RN-110).
    """
    resultado = await sanciones.registrar_llamado(
        db, actor, usuario_id, motivo=payload.motivo, orden_id=payload.orden_id
    )
    return ResultadoLlamadoResponse(
        llamado=LlamadoResponse.model_validate(resultado.llamado),
        falta_creada=resultado.falta_creada,
        suspendido_hasta=resultado.suspendido_hasta,
        estado_disciplinario=EstadoDisciplinarioResponse.model_validate(resultado.estado),
    )


@users_router.patch(
    "/{usuario_id}/llamados/{llamado_id}/anulacion",
    response_model=LlamadoResponse,
    summary="Anular un llamado de atención pendiente",
    responses=error_responses(401, 403, 404, 409, 422),
)
async def anular_llamado(
    usuario_id: int,
    llamado_id: int,
    payload: MotivoRequest,
    actor: Usuario = Depends(_solo_admins),
    db: AsyncSession = Depends(get_db),
):
    """Un llamado que ya forma parte de una falta no se anula: ``409 LLAMADO_NO_ANULABLE``
    (USR-09, RN-106, D-06)."""
    return await sanciones.anular_llamado(db, actor, usuario_id, llamado_id, payload.motivo)


@users_router.post(
    "/{usuario_id}/faltas",
    response_model=ResultadoFaltaResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Registrar una falta directa por rotura o pérdida",
    responses=error_responses(401, 403, 404, 422),
)
async def registrar_falta(
    usuario_id: int,
    payload: FaltaCreate,
    actor: Usuario = Depends(_solo_admins),
    db: AsyncSession = Depends(get_db),
) -> ResultadoFaltaResponse:
    """Falta sin llamados previos a un estudiante de la jurisdicción del actor (USR-09, RN-137).

    No toca los llamados pendientes. Al llegar a ``sanciones.faltas_para_suspension`` faltas
    vigentes la cuenta se suspende sola (RN-104). Se avisa al estudiante (RN-110).
    """
    resultado = await sanciones.registrar_falta(
        db, actor, usuario_id, motivo=payload.motivo, orden_id=payload.orden_id
    )
    return ResultadoFaltaResponse(
        falta=FaltaResponse.model_validate(resultado.falta),
        suspendido_hasta=resultado.suspendido_hasta,
        estado_disciplinario=EstadoDisciplinarioResponse.model_validate(resultado.estado),
    )


@users_router.patch(
    "/{usuario_id}/faltas/{falta_id}/anulacion",
    response_model=FaltaResponse,
    summary="Anular una falta directa vigente",
    responses=error_responses(401, 403, 404, 409, 422),
)
async def anular_falta(
    usuario_id: int,
    falta_id: int,
    payload: MotivoRequest,
    actor: Usuario = Depends(_solo_admins),
    db: AsyncSession = Depends(get_db),
) -> sanciones.VistaFalta:
    """Una falta usada en una suspensión, ya anulada o formada por llamados no se anula:
    ``409 FALTA_NO_ANULABLE`` (USR-09, RN-138, D-16)."""
    return await sanciones.anular_falta(db, actor, usuario_id, falta_id, payload.motivo)


@users_router.post(
    "/{usuario_id}/sanciones/suspender",
    response_model=UsuarioDetalle,
    summary="Suspender por sanción (con una falta vigente)",
    responses=error_responses(401, 403, 404, 409, 422),
)
async def suspender_por_sancion(
    usuario_id: int,
    payload: MotivoRequest,
    actor: Usuario = Depends(_solo_admins),
    db: AsyncSession = Depends(get_db),
) -> UsuarioDetalle:
    """Suspende por ``sanciones.dias_suspension`` días y revoca las sesiones (USR-09, RN-103).

    Sin falta vigente responde ``409 SIN_FALTA_VIGENTE``. Para levantarla antes, ``PATCH
    /users/{id}/estado`` con ``ACTIVO`` (RN-105).
    """
    return await _detalle(
        db, await sanciones.suspender_por_sancion(db, actor, usuario_id, payload.motivo)
    )


@users_router.get(
    "/{usuario_id}/disciplina",
    response_model=DisciplinaResponse,
    summary="Historial disciplinario de un estudiante",
    responses=error_responses(401, 403, 404),
)
async def disciplina(
    usuario_id: int,
    actor: Usuario = Depends(_solo_admins),
    db: AsyncSession = Depends(get_db),
) -> sanciones.Disciplina:
    """Llamados (con anulados), faltas, suspensiones por sanción y semáforo (USR-09)."""
    return await sanciones.disciplina_en_alcance(db, actor, usuario_id)


@users_router.patch(
    "/{usuario_id}",
    response_model=UsuarioDetalle,
    summary="Editar el perfil de una cuenta (datos, rol, sede, reseteo de contraseña)",
    responses=error_responses(401, 403, 404, 409),
)
async def editar_usuario(
    usuario_id: int,
    payload: UsuarioAdminUpdate,
    actor: Usuario = Depends(_solo_admins),
    db: AsyncSession = Depends(get_db),
) -> Usuario:
    """Edición administrativa con jurisdicción por sede y auditoría (USR-04, SPEC-02 UC-12)."""
    return await service.editar_por_admin(db, actor, usuario_id, payload)


@users_router.delete(
    "/{usuario_id}/foto",
    response_model=UsuarioDetalle,
    summary="Quitar la foto de perfil de una cuenta",
    responses=error_responses(401, 403, 404),
)
async def quitar_foto_de_usuario(
    usuario_id: int,
    actor: Usuario = Depends(_solo_admins),
    db: AsyncSession = Depends(get_db),
) -> Usuario:
    """Con jurisdicción por sede; el ``ADMIN_LOCAL`` sólo sobre estudiantes y docentes (RN-64)."""
    return await service.quitar_foto_por_admin(db, actor, usuario_id)

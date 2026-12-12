"""Dependencias de autenticación y autorización para todos los módulos (SPEC-01 §6.2, §12.1).

Uso típico en un router::

    @router.post("/...", dependencies=[Depends(require_roles(RolUsuario.ADMIN_LOCAL,
                                                             RolUsuario.SUPERADMIN))])

    async def endpoint(usuario: Usuario = Depends(get_current_user)): ...

La autorización usa SIEMPRE los datos vigentes en base de datos; ``rol`` y
``sede`` del token son sólo informativos para el frontend.
"""

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import EstadoCuenta, RolUsuario, SedeEnum
from app.core.errors import AppError
from app.core.security import decodificar_token, token_invalido
from app.database import get_db
from app.modules.users.models import SesionCerrada, Usuario

bearer_scheme = HTTPBearer(auto_error=False, description="Access token JWT (SPEC-01 §6.2).")

_WWW_AUTH = {"WWW-Authenticate": "Bearer"}


@dataclass(frozen=True, slots=True)
class SesionActual:
    """Usuario autenticado, el inicio de su sesión (``auth_time``, SPEC-03 §7) y su ``sid``.

    ``sid`` es ``None`` en tokens emitidos antes de la Fase B de SPEC-12 (EC-63).
    """

    usuario: Usuario
    auth_time: int
    sid: uuid.UUID | None = None


async def _sesion_autenticada(
    credentials: HTTPAuthorizationCredentials | None,
    db: AsyncSession,
) -> SesionActual:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise AppError(401, "NO_AUTENTICADO", "Se requiere iniciar sesión.", headers=_WWW_AUTH)

    payload = decodificar_token(credentials.credentials)

    usuario = await db.get(Usuario, payload.sub)
    if usuario is None:
        raise token_invalido()
    # SPEC-13 RN-114 a: una delegación vencida termina en el primer pedido del delegado. Sin
    # delegación sólo compara una columna ya cargada (NFR-29). Import diferido: `users`
    # importa este módulo.
    if usuario.delegacion_vence_en is not None and usuario.delegacion_vence_en <= datetime.now(UTC):
        from app.modules.users.delegacion import vencer_si_corresponde

        await vencer_si_corresponde(db, usuario)
        await db.commit()
        raise AppError(
            401,
            "TOKEN_REVOCADO",
            "La sesión fue cerrada por un cambio en tu cuenta.",
            headers=_WWW_AUTH,
        )
    if usuario.token_version != payload.tv or usuario.estado != EstadoCuenta.ACTIVO:
        raise AppError(
            401,
            "TOKEN_REVOCADO",
            "La sesión fue cerrada por un cambio en tu cuenta.",
            headers=_WWW_AUTH,
        )
    if payload.sid is not None and await db.get(SesionCerrada, payload.sid) is not None:
        raise AppError(  # SPEC-12 RN-96, NFR-26: una lectura por clave primaria
            401, "TOKEN_SESION_CERRADA", "La sesión se cerró.", headers=_WWW_AUTH
        )
    return SesionActual(usuario=usuario, auth_time=payload.auth_time, sid=payload.sid)


def _exigir_password_resuelta(usuario: Usuario) -> None:
    """SPEC-02 RN-33: con el cambio obligatorio pendiente sólo se puede cambiar la contraseña."""
    if usuario.debe_cambiar_password:
        raise AppError(
            403,
            "CAMBIO_PASSWORD_REQUERIDO",
            "Tenés que cambiar tu contraseña antes de continuar.",
        )


async def get_current_user_permitiendo_cambio(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: AsyncSession = Depends(get_db),
) -> Usuario:
    """Usuario autenticado aunque tenga pendiente el cambio obligatorio de contraseña.

    Sólo para ``GET /auth/me`` y ``POST /auth/me/password`` (SPEC-02 RN-33).
    """
    return (await _sesion_autenticada(credentials, db)).usuario


async def get_sesion_actual(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: AsyncSession = Depends(get_db),
) -> SesionActual:
    """Sesión vigente con su ``auth_time``, aun con cambio obligatorio pendiente.

    Mismas validaciones que ``get_current_user_permitiendo_cambio`` (estado ``ACTIVO`` y
    ``token_version``). Para ``POST /auth/renovar`` (SPEC-03 §7.2, RN-67).
    """
    return await _sesion_autenticada(credentials, db)


async def get_sesion_operativa(sesion: SesionActual = Depends(get_sesion_actual)) -> SesionActual:
    """Como ``get_sesion_actual``, pero exige el cambio de contraseña resuelto (SPEC-02 RN-33)."""
    _exigir_password_resuelta(sesion.usuario)
    return sesion


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: AsyncSession = Depends(get_db),
) -> Usuario:
    """Resuelve el usuario autenticado y activo a partir del header ``Authorization``.

    Bloquea a quien deba cambiar su contraseña (SPEC-02 RN-33): así ningún
    endpoint protegido puede olvidar esa regla.
    """
    usuario = (await _sesion_autenticada(credentials, db)).usuario
    _exigir_password_resuelta(usuario)
    return usuario


def require_roles(*roles: RolUsuario) -> Callable[..., Awaitable[Usuario]]:
    """Dependencia que exige que el usuario autenticado tenga alguno de ``roles``."""
    permitidos = frozenset(roles)

    async def _verificar(usuario: Usuario = Depends(get_current_user)) -> Usuario:
        if usuario.rol not in permitidos:
            raise permiso_insuficiente()
        return usuario

    return _verificar


def permiso_insuficiente() -> AppError:
    return AppError(403, "PERMISO_INSUFICIENTE", "No tenés permisos para realizar esta acción.")


def resolver_alcance_sede(usuario: Usuario, sede_solicitada: SedeEnum | None) -> list[SedeEnum]:
    """Sedes sobre las que ``usuario`` puede operar en esta consulta (RN-10, GLO-01).

    - ``SUPERADMIN``: la sede solicitada o, si no indica, ambas.
    - Resto de los roles: siempre su propia sede; pedir otra explícitamente
      responde ``403 SEDE_FUERA_DE_ALCANCE``.
    """
    if usuario.rol == RolUsuario.SUPERADMIN:
        return [sede_solicitada] if sede_solicitada is not None else list(SedeEnum)

    assert usuario.sede is not None  # garantizado por CHECK ck_usuarios_sede_segun_rol
    if sede_solicitada is not None and sede_solicitada != usuario.sede:
        raise AppError(
            403, "SEDE_FUERA_DE_ALCANCE", "No tenés jurisdicción sobre la sede solicitada."
        )
    return [usuario.sede]


def sede_para_alta(usuario: Usuario, sede_indicada: SedeEnum | None) -> SedeEnum:
    """Sede de un recurso nuevo (PRE-19, SPEC-02 §2, RN-31).

    - ``ADMIN_LOCAL``: su sede; indicar otra responde ``403 SEDE_FUERA_DE_ALCANCE``.
    - ``SUPERADMIN``: obligatoria (``422 SEDE_REQUERIDA``).
    """
    if usuario.rol == RolUsuario.SUPERADMIN:
        if sede_indicada is None:
            raise AppError(422, "SEDE_REQUERIDA", "Indicá la sede del recurso.")
        return sede_indicada
    assert usuario.sede is not None
    if sede_indicada is not None and sede_indicada != usuario.sede:
        raise AppError(
            403, "SEDE_FUERA_DE_ALCANCE", "No tenés jurisdicción sobre la sede solicitada."
        )
    return usuario.sede


def puede_ver_sede(usuario: Usuario, sede: SedeEnum | None) -> bool:
    """¿El recurso de ``sede`` está dentro de la jurisdicción de ``usuario``?"""
    return usuario.rol == RolUsuario.SUPERADMIN or (sede is not None and sede == usuario.sede)

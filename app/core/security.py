"""Hash de contraseñas (Argon2id) y tokens JWT (SPEC-01 §6.2, RN-03, RN-06, NFR-01).

Nunca registrar en logs contraseñas, hashes ni tokens (NFR-02).
"""

import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import lru_cache

import jwt
from pwdlib import PasswordHash
from pwdlib.hashers.argon2 import Argon2Hasher

from app.core.enums import RolUsuario, SedeEnum
from app.core.errors import AppError
from app.core.settings import JWT_ALGORITHM, JWT_ISSUER, get_settings

_password_hash = PasswordHash((Argon2Hasher(),))

JWT_LEEWAY_SECONDS = 30
_WWW_AUTH = {"WWW-Authenticate": "Bearer"}


# ── Contraseñas ──────────────────────────────────────────────────────────────


def hash_password(password: str) -> str:
    """Devuelve el hash Argon2id (formato PHC) de ``password``."""
    return _password_hash.hash(password)


def verify_password(password: str, password_hash: str) -> tuple[bool, str | None]:
    """Verifica en tiempo constante. Devuelve ``(valida, nuevo_hash | None)``.

    ``nuevo_hash`` se informa cuando el hash usa parámetros obsoletos y debe
    regenerarse de forma transparente (NFR-01).
    """
    try:
        return _password_hash.verify_and_update(password, password_hash)
    except Exception:  # hash corrupto o de formato desconocido
        return False, None


@lru_cache
def _dummy_hash() -> str:
    return hash_password(secrets.token_urlsafe(32))


def verify_dummy(password: str) -> None:
    """Iguala el tiempo de respuesta cuando el email no existe (RN-06)."""
    verify_password(password, _dummy_hash())


# ── JWT ──────────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class TokenPayload:
    sub: int
    tv: int
    auth_time: int
    """Inicio de la sesión (epoch en segundos); sin el claim, el ``iat`` (SPEC-03 RN-68)."""
    sid: uuid.UUID | None = None
    """Identificador de la sesión (SPEC-12 RN-93); ``None`` en tokens anteriores a la Fase B."""


def crear_access_token(
    *,
    usuario_id: int,
    rol: RolUsuario,
    sede: SedeEnum | None,
    token_version: int,
    sid: str,
    auth_time: int | None = None,
) -> tuple[str, int]:
    """Emite un access token. Devuelve ``(token, expires_in_segundos)``.

    ``auth_time`` es el inicio de la sesión: el login lo omite (vale el ``iat``) y la
    renovación lo conserva del token anterior (SPEC-03 RN-65). ``sid`` identifica la sesión:
    nuevo en el login y el cambio de contraseña, el mismo al renovar (SPEC-12 RN-93).
    """
    settings = get_settings()
    ahora = datetime.now(UTC)
    iat = int(ahora.timestamp())
    expires_in = settings.jwt_access_token_expire_minutes * 60
    claims = {
        "sub": str(usuario_id),
        "rol": rol.value,
        "sede": sede.value if sede is not None else None,
        "tv": token_version,
        "iss": JWT_ISSUER,
        "iat": iat,
        "auth_time": auth_time if auth_time is not None else iat,
        "exp": int((ahora + timedelta(seconds=expires_in)).timestamp()),
        "jti": str(uuid.uuid4()),
        "sid": sid,
    }
    token = jwt.encode(claims, settings.jwt_secret_key, algorithm=JWT_ALGORITHM)
    return token, expires_in


def decodificar_token(token: str) -> TokenPayload:
    """Valida firma, algoritmo, emisor y expiración (§6.2, pasos 2–3)."""
    settings = get_settings()
    try:
        claims = jwt.decode(
            token,
            settings.jwt_secret_key,
            algorithms=[JWT_ALGORITHM],
            issuer=JWT_ISSUER,
            leeway=JWT_LEEWAY_SECONDS,
            options={"require": ["sub", "tv", "iss", "iat", "exp"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise AppError(
            401, "TOKEN_EXPIRADO", "La sesión expiró. Iniciá sesión nuevamente.", headers=_WWW_AUTH
        ) from exc
    except jwt.InvalidTokenError as exc:
        raise token_invalido() from exc

    try:
        return TokenPayload(
            sub=int(claims["sub"]),
            tv=int(claims["tv"]),
            auth_time=_entero(claims.get("auth_time", claims["iat"])),  # RN-68
            sid=_sid(claims.get("sid")),
        )
    except (TypeError, ValueError) as exc:
        raise token_invalido() from exc


def _sid(valor: object) -> uuid.UUID | None:
    """El ``sid`` del token, o ``None`` si falta o no es un UUID (SPEC-12 RN-93, plan §5.1)."""
    if not isinstance(valor, str):
        return None
    try:
        return uuid.UUID(valor)
    except ValueError:
        return None


def _entero(valor: object) -> int:
    """Un claim numérico entero; ``bool`` y cadenas no valen."""
    if isinstance(valor, bool) or not isinstance(valor, (int, float)):
        raise TypeError("claim no numérico")
    return int(valor)


def token_invalido() -> AppError:
    return AppError(
        401, "TOKEN_INVALIDO", "La sesión no es válida. Iniciá sesión nuevamente.", headers=_WWW_AUTH
    )

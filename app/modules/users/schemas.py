"""Contratos API (API-First) del módulo `users` (SPEC-01 §6.4–6.11).

- Entradas estrictas: ``extra="forbid"`` y trim (protección contra *mass assignment*).
- Salidas: ``from_attributes=True`` para serializar modelos ORM.
- ``password_hash`` nunca forma parte de ninguna respuesta (NFR-02).
"""

from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    EmailStr,
    StringConstraints,
    Field,
    field_validator,
    model_validator,
)

from app.core.enums import EstadoCuenta, RolUsuario, SedeEnum

_INPUT_CONFIG = ConfigDict(extra="forbid", str_strip_whitespace=True)

# `[0-9]` en lugar de `\d`: el motor de regex de Pydantic es Unicode-aware.
NombrePersona = Annotated[
    str,
    Field(min_length=1, max_length=100, pattern=r"^\p{L}[\p{L}' \-]*$", examples=["Lucía"]),
]
Dni = Annotated[str, Field(pattern=r"^[0-9]{7,8}$", examples=["40123456"])]
Telefono = Annotated[str, Field(pattern=r"^\+?[0-9 \-]{6,20}$", examples=["+54 2901 555123"])]
Password = Annotated[str, Field(min_length=8, max_length=128, examples=["Camara2026!"])]
Motivo = Annotated[str, Field(min_length=3, max_length=500)]


def _normalizar_email(valor: object) -> object:
    """RN-04: trim + minúsculas antes de validar unicidad, persistir o autenticar."""
    return valor.strip().lower() if isinstance(valor, str) else valor


def validar_politica_password(password: str, email: str | None) -> None:
    """RN-03: 8–128 caracteres, al menos una letra y un dígito, distinta del email."""
    if not any(c.isalpha() for c in password) or not any(c.isdigit() for c in password):
        raise ValueError("La contraseña debe contener al menos una letra y un número.")
    if email is not None and password.strip().lower() == email.lower():
        raise ValueError("La contraseña no puede ser igual al email.")


class _DatosCuentaBase(BaseModel):
    model_config = _INPUT_CONFIG

    email: EmailStr = Field(..., max_length=254, examples=["lucia.perez@untdf.edu.ar"])
    password: Password
    nombre: NombrePersona
    apellido: NombrePersona
    dni: Dni
    telefono: Telefono  # obligatorio en toda cuenta nueva (USR-05, SPEC-09 RN-86)

    _norm_email = field_validator("email", mode="before")(_normalizar_email)

    @model_validator(mode="after")
    def _politica_password(self) -> "_DatosCuentaBase":
        validar_politica_password(self.password, self.email)
        return self


class RegistroRequest(_DatosCuentaBase):
    """Autorregistro (UC-01). Sólo ``ESTUDIANTE`` o ``DOCENTE`` (RN-01) y sede obligatoria."""

    rol: Literal[RolUsuario.ESTUDIANTE, RolUsuario.DOCENTE] = Field(..., examples=["ESTUDIANTE"])
    sede: SedeEnum = Field(..., examples=["Ushuaia"])


class UsuarioAdminCreate(_DatosCuentaBase):
    """Alta directa por ``SUPERADMIN`` (UC-06). ``sede=null`` ⇔ "Ambas sedes" ⇔ ``SUPERADMIN``."""

    rol: RolUsuario = Field(..., examples=["ADMIN_LOCAL"])
    sede: SedeEnum | None = Field(default=None, examples=["Río Grande"])

    @model_validator(mode="after")
    def _alcance_segun_rol(self) -> "UsuarioAdminCreate":
        if self.rol == RolUsuario.SUPERADMIN and self.sede is not None:
            raise ValueError("Un SUPERADMIN tiene alcance sobre ambas sedes: `sede` debe ser null.")
        if self.rol != RolUsuario.SUPERADMIN and self.sede is None:
            raise ValueError("`sede` es obligatoria para roles distintos de SUPERADMIN.")
        return self


class LoginRequest(BaseModel):
    """Credenciales de inicio de sesión (UC-03). Sin política de complejidad (§6.6)."""

    model_config = _INPUT_CONFIG

    email: EmailStr = Field(..., max_length=254, examples=["lucia.perez@untdf.edu.ar"])
    password: str = Field(..., min_length=1, max_length=128, examples=["Camara2026!"])

    _norm_email = field_validator("email", mode="before")(_normalizar_email)


class UsuarioResumen(BaseModel):
    """Ítem del directorio (UC-05)."""

    model_config = ConfigDict(from_attributes=True)

    id: int = Field(..., examples=[42])
    email: str = Field(..., examples=["lucia.perez@untdf.edu.ar"])
    nombre: str = Field(..., examples=["Lucía"])
    apellido: str = Field(..., examples=["Pérez"])
    dni: str = Field(..., examples=["40123456"])
    rol: RolUsuario = Field(..., examples=["ESTUDIANTE"])
    sede: SedeEnum | None = Field(..., examples=["Ushuaia"])
    estado: EstadoCuenta = Field(..., examples=["PENDIENTE_APROBACION"])
    created_at: datetime = Field(..., examples=["2026-10-07T13:45:00Z"])
    foto_id: UUID | None = Field(
        default=None,
        examples=["3f2b8c1e-5d4a-4b6f-9a1e-2c7d8e9f0a1b"],
        description="Foto de perfil vigente; se descarga por `/api/v1/files` (USR-03).",
    )


class UsuarioPublico(UsuarioResumen):
    """Perfil propio (``/auth/register``, ``/auth/login``, ``/auth/me``)."""

    telefono: str | None = Field(default=None, examples=["+54 2901 555123"])
    debe_cambiar_password: bool = Field(default=False, examples=[False])


class UsuarioDetalle(UsuarioPublico):
    """Vista administrativa de una cuenta."""

    motivo_estado: str | None = Field(default=None, examples=[None])
    suspendido_hasta: datetime | None = Field(default=None, examples=[None])
    ultimo_login_en: datetime | None = Field(default=None, examples=["2026-10-07T14:00:00Z"])
    aprobado_por_id: int | None = Field(default=None, examples=[1])
    aprobado_en: datetime | None = Field(default=None, examples=["2026-10-07T13:50:00Z"])
    updated_at: datetime = Field(..., examples=["2026-10-07T13:50:00Z"])
    estado_disciplinario: Literal["verde", "amarillo", "rojo"] | None = Field(
        default=None,
        examples=["amarillo"],
        description=(
            "Semáforo de USR-09 (SPEC-13 RN-107). Lo calculan el detalle (`GET /users/{id}`) y "
            "la suspensión por sanción; `null` para quien no es estudiante."
        ),
    )


Semaforo = Literal["verde", "amarillo", "rojo"]


class UsuarioDirectorio(UsuarioResumen):
    """Ítem del directorio con el semáforo disciplinario (SPEC-13 RN-107)."""

    estado_disciplinario: Semaforo | None = Field(
        default=None,
        examples=["verde"],
        description="Sólo estudiantes; `null` para los demás roles (USR-09).",
    )


class PaginaUsuarios(BaseModel):
    """Envolvente paginada del directorio (D-09)."""

    items: list[UsuarioDirectorio]
    total: int = Field(..., examples=[1])
    limit: int = Field(..., examples=[20])
    offset: int = Field(..., examples=[0])


class PersonaPublica(BaseModel):
    """Nombre y apellido de otra persona (P6: sin DNI, email ni teléfono)."""

    model_config = ConfigDict(from_attributes=True)

    id: int = Field(..., examples=[1])
    nombre: str = Field(..., examples=["Natalia"])
    apellido: str = Field(..., examples=["Ader"])


class DelegacionDeSesion(BaseModel):
    """Delegación activa del usuario de la sesión, para el aviso del frontend (SPEC-13 §6.3)."""

    model_config = ConfigDict(from_attributes=True)

    vence_en: datetime = Field(..., examples=["2027-01-31T19:00:00Z"])
    delegante: PersonaPublica | None


class UsuarioSesion(UsuarioPublico):
    """Perfil de la sesión (``/auth/me`` y respuestas con token)."""

    delegacion: DelegacionDeSesion | None = Field(
        default=None,
        description="Sólo si el usuario es Superadministrador por delegación (GLO-01).",
    )


class TokenResponse(BaseModel):
    """Respuesta de login exitoso (§6.6)."""

    access_token: str = Field(..., examples=["eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9..."])
    token_type: Literal["bearer"] = "bearer"
    expires_in: int = Field(..., examples=[1800])
    usuario: UsuarioSesion


EstadoDestino = Literal[
    EstadoCuenta.ACTIVO, EstadoCuenta.RECHAZADO, EstadoCuenta.SUSPENDIDO, EstadoCuenta.INACTIVO
]
_ESTADOS_CON_MOTIVO = {EstadoCuenta.RECHAZADO, EstadoCuenta.SUSPENDIDO, EstadoCuenta.INACTIVO}


class CambioEstadoRequest(BaseModel):
    """Transición administrativa de estado (UC-02, UC-07; §3.2)."""

    model_config = _INPUT_CONFIG

    nuevo_estado: EstadoDestino = Field(..., examples=["SUSPENDIDO"])
    motivo: Motivo | None = Field(
        default=None, examples=["Devolución con 3 días de demora (Res. CICSE 056/2023)."]
    )
    suspendido_hasta: AwareDatetime | None = Field(default=None, examples=["2026-10-20T03:00:00Z"])

    @model_validator(mode="after")
    def _reglas(self) -> "CambioEstadoRequest":
        if self.nuevo_estado in _ESTADOS_CON_MOTIVO and not self.motivo:
            raise ValueError(f"`motivo` es obligatorio para pasar a {self.nuevo_estado.value} (RN-14).")
        if self.suspendido_hasta is not None:
            if self.nuevo_estado != EstadoCuenta.SUSPENDIDO:
                raise ValueError("`suspendido_hasta` sólo se admite con nuevo_estado SUSPENDIDO.")
            if self.suspendido_hasta <= datetime.now(UTC):
                raise ValueError("`suspendido_hasta` debe ser una fecha futura.")
        return self


# ── SPEC-02 · Gestión de cuenta ──────────────────────────────────────────────


# USR-05, SPEC-09 RN-88: el teléfono se puede cambiar, pero no borrar. Las cuentas
# anteriores a SPEC-09 pueden no tenerlo (RN-87): sólo se valida si viene en el cuerpo.
_TELEFONO_NO_VACIO = "El teléfono no puede quedar vacío."


class PerfilUpdate(BaseModel):
    """Edición de datos de contacto propios (UC-10, USR-03).

    Sólo ``telefono`` y ``email``; el resto de los datos están protegidos.
    Cambiar el email exige ``password_actual`` (RN-32).
    """

    model_config = _INPUT_CONFIG

    telefono: Telefono | None = Field(default=None, examples=["+54 2901 555123"])
    email: EmailStr | None = Field(default=None, max_length=254, examples=["lucia@gmail.com"])
    password_actual: str | None = Field(default=None, min_length=1, max_length=128)

    _norm_email = field_validator("email", mode="before")(_normalizar_email)

    @model_validator(mode="after")
    def _reglas(self) -> "PerfilUpdate":
        enviados = self.model_fields_set - {"password_actual"}
        if not enviados:
            raise ValueError("Indicá al menos un dato a modificar (telefono o email).")
        if "password_actual" in self.model_fields_set and "email" not in self.model_fields_set:
            raise ValueError("`password_actual` sólo se usa para cambiar el email.")
        if "email" in self.model_fields_set and self.email is None:
            raise ValueError("El email no puede quedar vacío.")
        if "telefono" in self.model_fields_set and self.telefono is None:
            raise ValueError(_TELEFONO_NO_VACIO)
        return self


class CambioPasswordRequest(BaseModel):
    """Cambio de contraseña propia (UC-11)."""

    model_config = _INPUT_CONFIG

    password_actual: str = Field(..., min_length=1, max_length=128)
    password_nueva: Password

    @model_validator(mode="after")
    def _reglas(self) -> "CambioPasswordRequest":
        validar_politica_password(self.password_nueva, None)
        if self.password_nueva == self.password_actual:
            raise ValueError("La contraseña nueva debe ser distinta de la actual.")
        return self


class UsuarioAdminUpdate(BaseModel):
    """Edición administrativa de un perfil (UC-12, USR-04). Al menos un campo."""

    model_config = _INPUT_CONFIG

    nombre: NombrePersona | None = None
    apellido: NombrePersona | None = None
    dni: Dni | None = None
    telefono: Telefono | None = None
    email: EmailStr | None = Field(default=None, max_length=254)
    rol: RolUsuario | None = None
    sede: SedeEnum | None = None
    password_nueva: Password | None = None

    _norm_email = field_validator("email", mode="before")(_normalizar_email)

    @model_validator(mode="after")
    def _reglas(self) -> "UsuarioAdminUpdate":
        if not self.model_fields_set:
            raise ValueError("Indicá al menos un dato a modificar.")
        if "telefono" in self.model_fields_set and self.telefono is None:
            raise ValueError(_TELEFONO_NO_VACIO)
        no_anulables = {"nombre", "apellido", "dni", "email", "rol", "password_nueva"}
        for campo in no_anulables & self.model_fields_set:
            if getattr(self, campo) is None:
                raise ValueError(f"`{campo}` no puede ser null.")
        if self.password_nueva is not None:
            validar_politica_password(self.password_nueva, self.email)
        return self


# ── SPEC-03 · Recuperación de contraseña (USR-02, Fase B1) ───────────────────

MENSAJE_RECUPERACION_NEUTRO = (
    "Si el email corresponde a una cuenta activa, te enviamos un enlace para restablecer "
    "la contraseña. Revisá también la carpeta de spam."
)


class SolicitudRecuperacion(BaseModel):
    """Pedido de enlace de recuperación (spec §5.3). La respuesta es siempre neutra (RN-44)."""

    model_config = _INPUT_CONFIG

    email: EmailStr = Field(..., max_length=254, examples=["lucia.perez@untdf.edu.ar"])

    _norm_email = field_validator("email", mode="before")(_normalizar_email)


class ConfirmacionRecuperacion(BaseModel):
    """Contraseña nueva con el token del enlace (spec §5.3, RN-47).

    La política de RN-03 se valida acá, antes de tocar el token: un ``422`` no lo
    consume (AC-77). Que no sea igual al email lo controla el servicio, que conoce la
    cuenta, también antes de consumirlo.
    """

    model_config = _INPUT_CONFIG

    token: str = Field(
        ..., min_length=20, max_length=200, examples=["c2VjcmV0by1kZS1lamVtcGxv..."]
    )
    password_nueva: Password

    @model_validator(mode="after")
    def _politica_password(self) -> "ConfirmacionRecuperacion":
        validar_politica_password(self.password_nueva, None)
        return self


class MensajeResponse(BaseModel):
    """Respuesta con un mensaje para mostrar."""

    detail: str = Field(..., examples=[MENSAJE_RECUPERACION_NEUTRO])



# ── SPEC-13 · Llamados de atención, faltas y suspensión (USR-09) ─────────────

MotivoSancion = Annotated[str, StringConstraints(min_length=1, max_length=500)]


class LlamadoCreate(BaseModel):
    """Registro de un llamado de atención (RN-100)."""

    model_config = _INPUT_CONFIG

    motivo: MotivoSancion = Field(..., examples=["Devolvió la cámara dos días tarde."])
    orden_id: int | None = Field(
        default=None, ge=1, examples=[17], description="Orden de `loans` relacionada (D-03)."
    )


class FaltaCreate(BaseModel):
    """Registro de una falta directa por rotura o pérdida de un equipo (RN-137)."""

    model_config = _INPUT_CONFIG

    motivo: MotivoSancion = Field(..., examples=["Devolvió el lente con el vidrio roto."])
    orden_id: int | None = Field(
        default=None, ge=1, examples=[17], description="Orden de `loans` relacionada (D-03)."
    )


class MotivoRequest(BaseModel):
    """Motivo obligatorio de una anulación (RN-106, RN-138) o una suspensión decidida (RN-103)."""

    model_config = _INPUT_CONFIG

    motivo: MotivoSancion = Field(..., examples=["Se registró al estudiante equivocado."])


class LlamadoPropio(BaseModel):
    """Llamado visto por el propio estudiante: sin datos de quien lo registró (P6)."""

    model_config = ConfigDict(from_attributes=True)

    id: int = Field(..., examples=[8])
    motivo: str = Field(..., examples=["Devolvió la cámara dos días tarde."])
    orden_id: int | None = Field(default=None, examples=[17])
    estado: Literal["pendiente", "en_falta", "anulado"] = Field(..., examples=["pendiente"])
    falta_id: int | None = Field(default=None, examples=[None])
    creado_en: datetime = Field(..., examples=["2026-12-11T14:00:00Z"])
    anulado_en: datetime | None = Field(default=None, examples=[None])
    motivo_anulacion: str | None = Field(default=None, examples=[None])


class LlamadoResponse(LlamadoPropio):
    """Llamado en la ficha administrativa."""

    registrado_por_id: int | None = Field(default=None, examples=[3])
    anulado_por_id: int | None = Field(default=None, examples=[None])


class FaltaPropia(BaseModel):
    """Falta vista por el propio estudiante: sin datos de quien la registró (P6)."""

    model_config = ConfigDict(from_attributes=True)

    id: int = Field(..., examples=[2])
    creada_en: datetime = Field(..., examples=["2026-12-11T14:00:00Z"])
    usada_en_suspension_en: datetime | None = Field(default=None, examples=[None])
    motivo: str | None = Field(
        default=None,
        examples=["Devolvió el lente con el vidrio roto."],
        description="Sólo en una falta directa (RN-137); `null` si la formaron llamados.",
    )
    orden_id: int | None = Field(default=None, examples=[17])
    anulada_en: datetime | None = Field(default=None, examples=[None])
    motivo_anulacion: str | None = Field(default=None, examples=[None])
    vigente: bool = Field(
        ...,
        examples=[True],
        description="Cuenta para la suspensión: sin usar, sin anular y del año en curso (RN-102).",
    )


class FaltaResponse(FaltaPropia):
    """Falta en la ficha administrativa."""

    registrado_por_id: int | None = Field(default=None, examples=[3])
    anulada_por_id: int | None = Field(default=None, examples=[None])


class SuspensionResponse(BaseModel):
    """Suspensión por sanción, tomada de `usuarios_historial_estado` (D-02)."""

    model_config = ConfigDict(from_attributes=True)

    id: int = Field(..., examples=[31])
    fecha: datetime = Field(..., examples=["2026-12-11T14:00:00Z"])
    motivo: str | None = Field(default=None, examples=["Suspensión automática por acumulación de faltas (USR-09)."])


class EstadoDisciplinarioResponse(BaseModel):
    """Resumen de RN-107 con los umbrales vigentes (`sanciones.*`)."""

    model_config = ConfigDict(from_attributes=True)

    semaforo: Semaforo = Field(..., examples=["amarillo"])
    llamados_pendientes: int = Field(..., examples=[1])
    faltas_vigentes: int = Field(..., examples=[0])
    llamados_por_falta: int = Field(..., examples=[3])
    faltas_para_suspension: int = Field(..., examples=[2])


class DisciplinaPropiaResponse(EstadoDisciplinarioResponse):
    """`GET /users/me/disciplina` (P6)."""

    suspendido_hasta: datetime | None = Field(default=None, examples=[None])
    llamados: list[LlamadoPropio]
    faltas: list[FaltaPropia]
    suspensiones: list[SuspensionResponse]


class DisciplinaResponse(DisciplinaPropiaResponse):
    """`GET /users/{id}/disciplina` (administradores con jurisdicción)."""

    llamados: list[LlamadoResponse]
    faltas: list[FaltaResponse]


class ResultadoFaltaResponse(BaseModel):
    """Falta directa registrada y sus consecuencias (RN-137, RN-104)."""

    model_config = ConfigDict(from_attributes=True)

    falta: FaltaResponse
    suspendido_hasta: datetime | None = Field(
        default=None,
        examples=[None],
        description="Fin de la suspensión automática que disparó esta falta, si la hubo.",
    )
    estado_disciplinario: EstadoDisciplinarioResponse


class ResultadoLlamadoResponse(BaseModel):
    """Llamado registrado y sus consecuencias (RN-101, RN-104)."""

    model_config = ConfigDict(from_attributes=True)

    llamado: LlamadoResponse
    falta_creada: bool = Field(..., examples=[False])
    suspendido_hasta: datetime | None = Field(
        default=None,
        examples=[None],
        description="Fin de la suspensión automática que disparó este llamado, si la hubo.",
    )
    estado_disciplinario: EstadoDisciplinarioResponse


# ── SPEC-13 · Delegación temporal del Superadministrador (GLO-01) ────────────


class DelegacionCreate(BaseModel):
    """Delegar el rol de Superadministrador hasta una fecha (RN-112, RN-115)."""

    model_config = _INPUT_CONFIG

    delegado_id: int = Field(..., ge=1, examples=[12])
    vence_en: AwareDatetime = Field(..., examples=["2027-01-31T19:00:00-03:00"])
    motivo: Annotated[str, StringConstraints(max_length=300)] | None = Field(
        default=None, examples=["Vacaciones de enero"]
    )


class DelegacionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int = Field(..., examples=[1])
    delegante: PersonaPublica | None
    delegado: PersonaPublica | None
    sede_original: SedeEnum = Field(..., examples=["Ushuaia"])
    motivo: str | None = Field(default=None, examples=["Vacaciones de enero"])
    inicio_en: datetime = Field(..., examples=["2027-01-02T12:00:00Z"])
    vence_en: datetime = Field(..., examples=["2027-01-31T22:00:00Z"])
    finalizada_en: datetime | None = Field(default=None, examples=[None])
    motivo_fin: Literal["VENCIDA", "REVOCADA", "CUENTA_INACTIVA"] | None = Field(
        default=None, examples=[None]
    )
    finalizada_por_id: int | None = Field(default=None, examples=[None])
    activa: bool = Field(..., examples=[True])

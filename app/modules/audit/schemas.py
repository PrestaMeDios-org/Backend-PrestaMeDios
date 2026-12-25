"""Esquemas del módulo ``audit`` (USR-08, SPEC-14 §6.3)."""

from datetime import datetime

from pydantic import BaseModel, Field

from app.core.auditoria import TipoMovimiento
from app.core.enums import SedeEnum
from app.modules.users.schemas import PersonaPublica


class ReferenciaMovimiento(BaseModel):
    """Recurso del movimiento, para abrirlo desde el panel."""

    modulo: str = Field(..., examples=["users"])
    id: int = Field(..., examples=[12])


class MovimientoResponse(BaseModel):
    """Movimiento de sólo lectura (RN-131). Sin DNI, email, teléfono ni contraseñas (RN-133)."""

    fecha: datetime = Field(..., examples=["2026-12-24T14:00:00Z"])
    tipo: TipoMovimiento = Field(..., examples=["CUENTA_ESTADO"])
    sede: SedeEnum | None = Field(..., examples=["Ushuaia"], description="Nula: sin sede.")
    actor: PersonaPublica | None = Field(..., description="Quién lo hizo. Nulo: el sistema.")
    afectado: str = Field(..., examples=["Lucía Pérez"])
    resumen: str = Field(..., examples=["Aprobó la cuenta."])
    referencia: ReferenciaMovimiento | None


class PaginaMovimientos(BaseModel):
    items: list[MovimientoResponse]
    siguiente: str | None = Field(
        ...,
        examples=[None],
        description="Cursor opaco para `antes_de`. Nulo: no hay más (D-09).",
    )
    fuentes_pendientes: list[str] = Field(
        ...,
        examples=[["loans", "spaces"]],
        description="Módulos que todavía no exponen sus movimientos (RN-134).",
    )

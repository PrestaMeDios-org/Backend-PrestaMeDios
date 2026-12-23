"""Esquemas del módulo ``notes`` (GLO-05, SPEC-14 §4.3)."""

from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from app.core.enums import SedeEnum
from app.modules.notes.enums import VisibilidadNota
from app.modules.notes.models import MAX_ETIQUETAS
from app.modules.users.schemas import PersonaPublica

_INPUT_CONFIG = ConfigDict(extra="forbid", str_strip_whitespace=True)

Titulo = Annotated[str, StringConstraints(min_length=1, max_length=150)]
Contenido = Annotated[str, StringConstraints(min_length=1, max_length=5000)]
LARGO_ETIQUETA = 30


def normalizar_etiquetas(etiquetas: list[str]) -> list[str]:
    """Minúsculas, sin ``#`` inicial ni espacios en los extremos, sin repetir (RN-121)."""
    resultado: list[str] = []
    for cruda in etiquetas:
        etiqueta = cruda.strip().lstrip("#").strip().lower()
        if not etiqueta:
            raise ValueError("Una etiqueta no puede quedar vacía.")
        if len(etiqueta) > LARGO_ETIQUETA:
            raise ValueError(f"Cada etiqueta tiene hasta {LARGO_ETIQUETA} caracteres.")
        if etiqueta not in resultado:
            resultado.append(etiqueta)
    return resultado


class _ConEtiquetas(BaseModel):
    @field_validator("etiquetas", mode="after", check_fields=False)
    @classmethod
    def _normalizar(cls, valor: list[str] | None) -> list[str] | None:
        return None if valor is None else normalizar_etiquetas(valor)


class NotaCreate(_ConEtiquetas):
    """Nota nueva (GLO-05, RN-121…RN-123)."""

    model_config = _INPUT_CONFIG

    titulo: Titulo = Field(..., examples=["Trípode con la rosca gastada"])
    contenido: Contenido = Field(..., examples=["No ajusta bien; avisar antes de prestarlo."])
    etiquetas: list[str] = Field(
        default_factory=list, max_length=MAX_ETIQUETAS, examples=[["pañol", "mantenimiento"]]
    )
    visibilidad: VisibilidadNota = Field(..., examples=["EQUIPO"])
    sede: SedeEnum | None = Field(
        default=None,
        examples=["Ushuaia"],
        description=(
            "Sólo en una nota del equipo. El Administrador Local usa la suya; el "
            "Superadministrador elige una sede o `null` (ambas sedes)."
        ),
    )

    @model_validator(mode="after")
    def _sede_solo_equipo(self) -> "NotaCreate":
        if self.visibilidad == VisibilidadNota.PERSONAL and self.sede is not None:
            raise ValueError("Una nota personal no tiene sede.")
        return self


class NotaUpdate(_ConEtiquetas):
    """Edición del autor con bloqueo optimista (RN-124)."""

    model_config = _INPUT_CONFIG

    version: int = Field(..., ge=1, examples=[1])
    titulo: Titulo | None = Field(default=None, examples=["Trípode a reparar"])
    contenido: Contenido | None = Field(default=None, examples=[None])
    etiquetas: list[str] | None = Field(default=None, max_length=MAX_ETIQUETAS, examples=[None])
    visibilidad: VisibilidadNota | None = Field(default=None, examples=[None])
    sede: SedeEnum | None = Field(default=None, examples=[None])


class NotaResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int = Field(..., examples=[7])
    titulo: str = Field(..., examples=["Trípode con la rosca gastada"])
    contenido: str = Field(..., examples=["No ajusta bien; avisar antes de prestarlo."])
    etiquetas: list[str] = Field(..., examples=[["pañol", "mantenimiento"]])
    visibilidad: VisibilidadNota = Field(..., examples=["EQUIPO"])
    sede: SedeEnum | None = Field(default=None, examples=["Ushuaia"])
    version: int = Field(..., examples=[1])
    autor: PersonaPublica | None
    archivada_en: datetime | None = Field(default=None, examples=[None])
    creada_en: datetime = Field(..., examples=["2026-12-15T14:00:00Z"])
    actualizada_en: datetime = Field(..., examples=["2026-12-15T14:00:00Z"])
    puede_editar: bool = Field(..., examples=[True], description="Sólo el autor edita (RN-124).")


class PaginaNotas(BaseModel):
    items: list[NotaResponse]
    total: int = Field(..., examples=[1])
    limit: int = Field(..., examples=[20])
    offset: int = Field(..., examples=[0])


class EtiquetaCantidad(BaseModel):
    etiqueta: str = Field(..., examples=["pañol"])
    cantidad: int = Field(..., examples=[3])

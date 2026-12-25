"""Contratos API de ``config``: parámetros globales (GLO-03, SPEC-01 §6.12–6.14) y días no
hábiles (SPEC-15 §5)."""

from datetime import date, datetime, time
from typing import Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
    StrictStr,
    model_validator,
)

from app.core.enums import SedeEnum, TipoParametro
from app.modules.config.enums import TipoDiaNoHabil
from app.modules.users.schemas import PersonaPublica

ValorParametro = StrictBool | StrictInt | StrictFloat | StrictStr


class ParametroResponse(BaseModel):
    """Parámetro con su valor tipado y metadatos de versión."""

    model_config = ConfigDict(from_attributes=True)

    clave: str = Field(..., examples=["prestamo.general.max_dias"])
    tipo: TipoParametro = Field(..., examples=["ENTERO"])
    valor: bool | int | float | str = Field(..., examples=[4])
    descripcion: str = Field(..., examples=["Duración máxima de un préstamo general (PRE-07)."])
    unidad: str | None = Field(default=None, examples=["días"])
    valor_min: float | None = Field(default=None, examples=[1])
    valor_max: float | None = Field(default=None, examples=[15])
    editable: bool = Field(..., examples=[True])
    version: int = Field(..., examples=[1])
    actualizado_por_id: int | None = Field(default=None, examples=[None])
    actualizado_en: datetime = Field(..., examples=["2026-10-07T13:45:00Z"])


class ParametroUpdate(BaseModel):
    """Modificación con bloqueo optimista (UC-09). ``valor`` no se convierte de tipo (RN-19)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    valor: ValorParametro = Field(..., examples=[3])
    version: int = Field(..., ge=1, examples=[1])
    motivo: str | None = Field(
        default=None,
        max_length=300,
        examples=["Temporada alta de rodajes: se acorta el plazo general."],
    )


class ParametroHistorialItem(BaseModel):
    """Entrada del historial de un parámetro (RN-22)."""

    model_config = ConfigDict(from_attributes=True)

    version: int = Field(..., examples=[2])
    valor_anterior: bool | int | float | str = Field(..., examples=[4])
    valor_nuevo: bool | int | float | str = Field(..., examples=[3])
    motivo: str | None = Field(default=None, examples=["Temporada alta de rodajes."])
    actor_id: int | None = Field(default=None, examples=[1])
    created_at: datetime = Field(..., examples=["2026-10-07T14:00:00Z"])


class DatosSedeResponse(BaseModel):
    """Horario y correo de contacto de una sede (GLO-02, GLO-03; SPEC-09 §4.5)."""

    model_config = ConfigDict(from_attributes=True)

    sede: SedeEnum = Field(..., examples=["Río Grande"])
    horario_apertura: time = Field(..., examples=["10:00:00"])
    horario_cierre: time = Field(..., examples=["17:00:00"])
    correo_contacto: str | None = Field(default=None, examples=["laboratorio@example.com"])


# ── Días no hábiles (SPEC-15 §5) ─────────────────────────────────────────────

MAX_DIAS_REGISTRO = 60
MAX_REGISTROS_LOTE = 60


class DiaNoHabilCreate(BaseModel):
    """Un feriado, asueto o cierre (RN-141).

    ``sede`` se manda siempre: ``null`` es "las dos sedes" (PD-02).
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    tipo: TipoDiaNoHabil = Field(..., examples=["CIERRE"])
    sede: SedeEnum | None = Field(..., examples=["Ushuaia"])
    desde: date = Field(..., examples=["2027-03-01"])
    hasta: date | None = Field(
        default=None, description="Inclusive. Si falta, es igual a `desde`.", examples=["2027-03-03"]
    )
    motivo: str = Field(..., min_length=1, max_length=200, examples=["Paro docente"])

    @model_validator(mode="after")
    def _rango(self) -> Self:
        if self.hasta is None:
            self.hasta = self.desde
        if self.hasta < self.desde:
            raise ValueError("`hasta` no puede ser anterior a `desde`.")
        if (self.hasta - self.desde).days >= MAX_DIAS_REGISTRO:
            raise ValueError(f"Un registro abarca hasta {MAX_DIAS_REGISTRO} días.")
        return self


class CargaAnualCreate(BaseModel):
    """Feriados y asuetos de un año, todo o nada (RN-143). Los cierres van de a uno (PD-04)."""

    model_config = ConfigDict(extra="forbid")

    anio: int = Field(..., ge=1, le=9999, examples=[2027])
    registros: list[DiaNoHabilCreate] = Field(..., min_length=1, max_length=MAX_REGISTROS_LOTE)

    @model_validator(mode="after")
    def _del_anio(self) -> Self:
        for r in self.registros:
            if r.tipo == TipoDiaNoHabil.CIERRE:
                raise ValueError("La carga anual sólo admite feriados y asuetos.")
            if r.desde.year != self.anio or (r.hasta or r.desde).year != self.anio:
                raise ValueError(f"{r.desde:%d/%m/%Y} no entra en {self.anio}.")
        return self


class RegistroResponse(BaseModel):
    """Registro del calendario, para los administradores (RN-147)."""

    id: int = Field(..., examples=[1])
    tipo: TipoDiaNoHabil = Field(..., examples=["CIERRE"])
    sede: SedeEnum | None = Field(..., description="`null`: las dos sedes.", examples=["Ushuaia"])
    desde: date = Field(..., examples=["2027-03-01"])
    hasta: date = Field(..., examples=["2027-03-03"])
    motivo: str = Field(..., examples=["Paro docente"])
    creado_por: PersonaPublica | None = Field(default=None)
    creado_en: datetime = Field(..., examples=["2027-02-20T13:00:00Z"])
    anulado_por: PersonaPublica | None = Field(default=None)
    anulado_en: datetime | None = Field(default=None, examples=[None])


class CargaAnualResponse(BaseModel):
    """Resultado de la carga anual: lo nuevo y lo que ya estaba (RN-143)."""

    creados: list[RegistroResponse]
    omitidos: list[DiaNoHabilCreate]


class DiaNoHabilResponse(BaseModel):
    """Un día no hábil, sin quién lo cargó (RN-147)."""

    fecha: date = Field(..., examples=["2027-03-01"])
    motivo: str = Field(..., examples=["Paro docente"])

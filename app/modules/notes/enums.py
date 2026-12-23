"""Enums del módulo ``notes`` (SPEC-14 §4.2). Valores en mayúsculas, como ``core``."""

from enum import StrEnum


class VisibilidadNota(StrEnum):
    """Quién ve una nota (GLO-05, RN-122, D-02)."""

    PERSONAL = "PERSONAL"
    EQUIPO = "EQUIPO"

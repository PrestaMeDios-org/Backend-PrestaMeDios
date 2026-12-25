"""Enums del módulo ``config``."""

from enum import StrEnum


class TipoDiaNoHabil(StrEnum):
    """Por qué un día no es hábil (SPEC-15 RN-141)."""

    FERIADO = "FERIADO"
    ASUETO = "ASUETO"
    CIERRE = "CIERRE"

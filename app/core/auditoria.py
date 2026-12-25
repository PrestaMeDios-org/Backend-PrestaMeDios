"""Contrato de la auditoría global (USR-08, SPEC-14 §6.2, D-08).

Cada módulo expone ``movimientos(...)`` (``FuenteMovimientos``) en su ``service.py`` y
``audit`` los une: no hay tabla central de eventos (RN-132, D-07). El contrato vive acá para
que ninguna fuente dependa de ``audit``.

Qué cumple una fuente:

- Filtra en su consulta por ``[desde, hasta)``, por ``sedes`` (``None`` = sin filtro; con una
  lista, los movimientos sin sede no se devuelven) y por ``persona_id`` (actor o afectado).
- Con ``antes_de``, sólo movimientos con ``fecha <= antes_de``. Incluye los de esa misma
  fecha: ``audit`` descarta los que ya mostró (EC-79).
- Devuelve del más nuevo al más viejo y a lo sumo ``limite``. Menos que ``limite`` significa
  que no hay más.
- No hace ``commit``. El ``resumen`` no lleva DNI, email, teléfono ni contraseñas (RN-133).

``condiciones_de_rango`` y ``mas_recientes`` resuelven las partes comunes.
"""

from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from sqlalchemy import ColumnElement

from app.core.enums import SedeEnum


class TipoMovimiento(StrEnum):
    """Tipos de movimiento (SPEC-14 §6.2)."""

    CUENTA_ESTADO = "CUENTA_ESTADO"
    CUENTA_EDICION = "CUENTA_EDICION"
    SANCION = "SANCION"
    DELEGACION = "DELEGACION"
    PARAMETRO = "PARAMETRO"
    ORDEN = "ORDEN"
    ENTREGA = "ENTREGA"
    RESERVA = "RESERVA"
    BLOQUEO = "BLOQUEO"


@dataclass(frozen=True, slots=True)
class Movimiento:
    """Registro de sólo lectura de algo que pasó en el sistema (RN-131)."""

    fecha: datetime
    tipo: TipoMovimiento
    sede: SedeEnum | None
    actor_id: int | None
    """Quién lo hizo; ``None`` = "Sistema"."""
    afectado: str
    """A quién o a qué: "Lucía Pérez", "Orden N° 42", "prestamo.general.max_dias"."""
    resumen: str
    referencia: tuple[str, int] | None
    """``(módulo, id)`` del recurso, para abrirlo desde el panel."""
    clave_orden: int
    """Id de la fila de origen, para el cursor (D-09). Única dentro de su ``tipo``: si un tipo
    sale de varias tablas o una fila da varios movimientos, combinarla (``id * 10 + n``)."""


FuenteMovimientos = Callable[..., Awaitable[list[Movimiento]]]
"""``movimientos(db, *, sedes, desde, hasta, persona_id=None, antes_de=None, limite=50)``."""


def condiciones_de_rango(
    columna: ColumnElement[datetime], desde: datetime, hasta: datetime, antes_de: datetime | None
) -> list[ColumnElement[bool]]:
    """``[desde, hasta)`` y, con cursor, hasta ``antes_de`` inclusive."""
    condiciones = [columna >= desde, columna < hasta]
    if antes_de is not None:
        condiciones.append(columna <= antes_de)
    return condiciones


def mas_recientes(movimientos: Iterable[Movimiento], limite: int) -> list[Movimiento]:
    """Une lo que una fuente leyó en varias consultas, cada una ya limitada a ``limite``."""
    return sorted(movimientos, key=lambda m: m.fecha, reverse=True)[:limite]

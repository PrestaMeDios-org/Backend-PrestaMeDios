"""Funciones públicas de otros módulos que usa la Fase C (SPEC-06 §6.4.5).

Es el **único** lugar de `notifications` que llama a `users` y a `loans` para la Fase C:
si cambian su nombre o su firma, se ajusta acá. `notifications` no lee tablas ajenas
(P3.3, D-N12, D-N13).

| Ítem  | Módulo (perfil)     | Función                                   |
| C-N08 | `users` (Perfil 1)  | ``emails_por_ids(db, ids)``               |
| C-N09 | `loans` (Perfil 3)  | ``lineas_entregadas_hasta(db, hasta)``    |

Mientras una función no exista, la llamada lanza ``DependenciaPendiente`` con un
mensaje claro: el comando termina con código ≠ 0 y el monitoreo avisa (NTF-36).
"""

import importlib
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from datetime import datetime
from typing import Any, Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import EstadoCuenta


class DependenciaPendiente(RuntimeError):
    """Falta una función pública que la Fase C pidió a otro módulo."""


class Destinatario(Protocol):
    """Lo que devuelve ``users.emails_por_ids`` por cada id (C-N08)."""

    id: int
    email: str
    estado: EstadoCuenta


class LineaEntregada(Protocol):
    """Lo que devuelve ``loans.lineas_entregadas_hasta`` por cada línea (C-N09)."""

    linea_id: int
    orden_id: int
    solicitante_id: int
    devolucion_pactada: datetime


def _funcion(modulo: str, nombre: str, item: str) -> Callable[..., Awaitable[Any]]:
    funcion = getattr(importlib.import_module(modulo), nombre, None)
    if funcion is None:
        raise DependenciaPendiente(
            f"Falta la función pública `{modulo}.{nombre}` ({item}, SPEC-06 §6.4.5). "
            "Hasta que exista, este comando no puede trabajar."
        )
    return funcion


async def emails_por_ids(db: AsyncSession, ids: Iterable[int]) -> Mapping[int, Destinatario]:
    """Email y estado de cada usuario, para el correo de sus avisos (C-N08, RN-N19)."""
    funcion = _funcion("app.modules.users.service", "emails_por_ids", "C-N08 del Perfil 1")
    return await funcion(db, list(ids))


async def lineas_entregadas_hasta(db: AsyncSession, hasta: datetime) -> Sequence[LineaEntregada]:
    """Líneas entregadas con devolución pactada anterior a ``hasta`` (C-N09, RN-N20)."""
    funcion = _funcion("app.modules.loans.service", "lineas_entregadas_hasta", "C-N09 del Perfil 3")
    return await funcion(db, hasta)

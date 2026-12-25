"""Fuentes de la auditoría (SPEC-14 §6.2, plan §6.3).

Las de `loans` y `spaces` son pedidos a sus dueños (CH-04, CH-05): se buscan en cada consulta
y, mientras falten, se informan como pendientes (RN-134). Cuando el módulo exponga
``movimientos`` en su ``service.py`` aparece en el panel sin tocar nada acá.
"""

from collections.abc import Collection
from dataclasses import dataclass
from functools import partial

from app.core.auditoria import FuenteMovimientos, TipoMovimiento
from app.modules.config import service as config_service
from app.modules.loans import service as loans_service
from app.modules.spaces import service as spaces_service
from app.modules.users import auditoria as users_auditoria

T = TipoMovimiento


@dataclass(frozen=True, slots=True)
class Fuente:
    movimientos: FuenteMovimientos
    tipos: frozenset[TipoMovimiento]
    con_sede: bool = True
    """``False``: sus movimientos no tienen sede y sólo los ve el ``SUPERADMIN`` (RN-130)."""


# Una entrada por tipo de cuenta: filtrar por uno no lee la tabla del otro.
_DEL_PERFIL_1: tuple[Fuente, ...] = (
    *(
        Fuente(partial(users_auditoria.movimientos_de_cuentas, tipos=(tipo,)), frozenset({tipo}))
        for tipo in (T.CUENTA_ESTADO, T.CUENTA_EDICION)
    ),
    Fuente(users_auditoria.movimientos_de_sanciones, frozenset({T.SANCION})),
    Fuente(users_auditoria.movimientos_de_delegaciones, frozenset({T.DELEGACION}), con_sede=False),
    Fuente(config_service.movimientos, frozenset({T.PARAMETRO}), con_sede=False),
)

_DE_OTROS_PERFILES = (
    ("loans", loans_service, frozenset({T.ORDEN, T.ENTREGA})),
    ("spaces", spaces_service, frozenset({T.RESERVA, T.BLOQUEO})),
)


def fuentes_para(tipos: Collection[TipoMovimiento]) -> tuple[list[Fuente], list[str]]:
    """Fuentes que pueden aportar ``tipos`` (vacío = todos) y módulos que todavía no la exponen."""
    pedidos = frozenset(tipos) or frozenset(TipoMovimiento)
    disponibles = [f for f in _DEL_PERFIL_1 if f.tipos & pedidos]
    pendientes: list[str] = []
    for nombre, modulo, propios in _DE_OTROS_PERFILES:
        if not propios & pedidos:
            continue
        movimientos = getattr(modulo, "movimientos", None)
        if movimientos is None:
            pendientes.append(nombre)
        else:
            disponibles.append(Fuente(movimientos, propios))
    return disponibles, pendientes

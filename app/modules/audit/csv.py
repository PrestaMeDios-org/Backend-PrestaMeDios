"""Exportación de la auditoría a CSV (USR-08, SPEC-14 RN-136, D-10)."""

import csv
import io

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auditoria import TipoMovimiento
from app.core.settings import ZONA_HORARIA_LAB
from app.modules.audit.service import FiltrosAuditoria, consultar
from app.modules.users.models import Usuario

MAX_FILAS = 10_000
FILAS_POR_CONSULTA = 1_000

ENCABEZADO = ("Fecha", "Tipo", "Sede", "Actor", "Afectado", "Resumen")

T = TipoMovimiento
NOMBRE_TIPO: dict[TipoMovimiento, str] = {
    T.CUENTA_ESTADO: "Estado de cuenta",
    T.CUENTA_EDICION: "Edición de cuenta",
    T.SANCION: "Sanción",
    T.DELEGACION: "Delegación",
    T.PARAMETRO: "Parámetro",
    T.ORDEN: "Orden",
    T.ENTREGA: "Entrega",
    T.RESERVA: "Reserva",
    T.BLOQUEO: "Bloqueo",
}


def _celda(texto: str) -> str:
    """Un texto que empieza como fórmula se exporta como texto: los nombres y los motivos los
    escriben los usuarios, y Excel los ejecutaría."""
    return f"'{texto}" if texto.startswith(("=", "+", "-", "@", "\t", "\r")) else texto


async def exportar(db: AsyncSession, actor: Usuario, filtros: FiltrosAuditoria) -> bytes:
    """Los mismos movimientos que ``consultar``, hasta ``MAX_FILAS``.

    UTF-8 con BOM y separado por ``;``, que es lo que Excel espera con la configuración
    regional de Argentina. Se arma entero antes de responder: un error a mitad de camino da
    un ``500`` y no un archivo cortado que parezca completo (EC-80).
    """
    salida = io.StringIO()
    escritor = csv.writer(salida, delimiter=";")
    escritor.writerow(ENCABEZADO)
    escritas, cursor = 0, None
    while escritas < MAX_FILAS:
        pagina = await consultar(
            db, actor, filtros, antes_de=cursor, limite=min(FILAS_POR_CONSULTA, MAX_FILAS - escritas)
        )
        for m in pagina.items:
            persona = pagina.actores.get(m.actor_id) if m.actor_id is not None else None
            escritor.writerow(
                (
                    m.fecha.astimezone(ZONA_HORARIA_LAB).strftime("%Y-%m-%d %H:%M:%S"),
                    NOMBRE_TIPO[m.tipo],
                    m.sede.value if m.sede else "",
                    _celda(f"{persona.nombre} {persona.apellido}") if persona else "Sistema",
                    _celda(m.afectado),
                    _celda(m.resumen),
                )
            )
        escritas += len(pagina.items)
        cursor = pagina.siguiente
        if cursor is None:
            break
    return salida.getvalue().encode("utf-8-sig")

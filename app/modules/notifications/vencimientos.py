"""Alertas de vencimiento y demora de los préstamos (NOV-03, SPEC-06 Fase C, §6.4.4).

Lo corre ``python -m app.modules.notifications.cli avisar-vencimientos`` desde el crontab
(D-N16). `notifications` no lee tablas de `loans`: usa su función pública
``lineas_entregadas_hasta`` (C-N09, D-N12) por medio de ``dependencias``.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.settings import ZONA_HORARIA_LAB, ahora_lab
from app.modules.config.service import obtener_parametro
from app.modules.notifications import dependencias
from app.modules.notifications.enums import TipoNotificacion
from app.modules.notifications.schemas import ReferenciaNotificacion
from app.modules.notifications.service import crear_notificacion

PARAMETRO_HORAS = "notificacion.aviso_vencimiento_horas"  # P8: 24 h por defecto


@dataclass
class ResultadoAvisos:
    por_vencer: int = 0
    demorados: int = 0
    repetidos: int = 0  # ya avisados en una corrida anterior (`unica`, RN-N16)


def _fecha(valor: datetime) -> str:
    """"12/11 15:00" en la zona del laboratorio, como las demás plantillas (§6.2)."""
    return valor.astimezone(ZONA_HORARIA_LAB).strftime("%d/%m %H:%M")


async def avisar_vencimientos(db: AsyncSession) -> ResultadoAvisos:
    """Avisa a cada solicitante sus préstamos por vencer y demorados (RN-N20).

    - Pide a `loans` las líneas entregadas con devolución pactada anterior a
      ``ahora + notificacion.aviso_vencimiento_horas`` y las agrupa por orden y solicitante,
      con la devolución más próxima.
    - Devolución futura → ``PRESTAMO_POR_VENCER``; ya pasada → ``PRESTAMO_DEMORADO``.
      Siempre con correo y ``unica``: cada aviso sale una vez por orden aunque el comando
      corra muchas veces.
    - Confirma al final; lanza ``DependenciaPendiente`` si falta la función de `loans`.
    """
    horas = int(await obtener_parametro(db, PARAMETRO_HORAS))
    ahora = ahora_lab()
    lineas = await dependencias.lineas_entregadas_hasta(db, ahora + timedelta(hours=horas))

    devolucion_por_orden: dict[tuple[int, int], datetime] = {}
    for linea in lineas:
        clave = (linea.orden_id, linea.solicitante_id)
        actual = devolucion_por_orden.get(clave)
        if actual is None or linea.devolucion_pactada < actual:
            devolucion_por_orden[clave] = linea.devolucion_pactada

    resultado = ResultadoAvisos()
    for (orden_id, solicitante_id), devolucion in sorted(devolucion_por_orden.items()):
        demorado = devolucion <= ahora
        notificacion = await crear_notificacion(
            db,
            solicitante_id,
            TipoNotificacion.PRESTAMO_DEMORADO if demorado else TipoNotificacion.PRESTAMO_POR_VENCER,
            {"numero_orden": str(orden_id), "devolucion": _fecha(devolucion)},
            referencia=ReferenciaNotificacion(modulo="loans", id=orden_id),
            por_correo=True,
            unica=True,
        )
        if notificacion is None:
            resultado.repetidos += 1
        elif demorado:
            resultado.demorados += 1
        else:
            resultado.por_vencer += 1
    await db.commit()
    return resultado

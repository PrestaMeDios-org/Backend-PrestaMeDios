"""Bandeja de salida del correo de las notificaciones (SPEC-06 Fase C, §6.4.3).

La tabla ``notificaciones`` es la bandeja (D-N01): ``crear_notificacion(..., por_correo=True)``
deja el correo pendiente dentro de la transacción del llamador, y este proceso lo envía
**después**, cuando la notificación ya está confirmada (RN-N10, SPEC-03 RN-72). Lo corre
``python -m app.modules.notifications.cli enviar-correos`` desde el crontab (D-N16).
"""

from dataclasses import dataclass

from sqlalchemy import case, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.email import ErrorEnvioCorreo, TipoCorreo, enviar_correo
from app.core.enums import EstadoCuenta
from app.core.settings import ahora_lab
from app.modules.notifications import dependencias
from app.modules.notifications.enums import Severidad
from app.modules.notifications.models import Notificacion

LOTE = 50
MAX_INTENTOS = 3  # D-N15
ERROR_MAX = 300  # largo de `notificaciones.correo_error`
SIN_DESTINATARIO = "Cuenta dada de baja o inexistente: no se envía el correo."


@dataclass
class ResultadoEnvio:
    enviados: int = 0
    reintentar: int = 0  # fallaron y quedan pendientes
    fallidos: int = 0  # llegaron a MAX_INTENTOS
    omitidos: int = 0  # cuenta INACTIVO o inexistente
    corte_por_limite: bool = False  # se llegó al límite diario del proveedor

    @property
    def procesados(self) -> int:
        return self.enviados + self.reintentar + self.fallidos + self.omitidos


async def enviar_correos_pendientes(db: AsyncSession, *, lote: int = LOTE) -> ResultadoEnvio:
    """Envía hasta ``lote`` correos pendientes, de a uno y cada uno en su transacción.

    - RN-N17: toma cada pendiente con ``FOR UPDATE SKIP LOCKED`` (dos corridas no mandan
      el mismo correo), primero las críticas y después las más viejas.
    - RN-N18: envío correcto → ``correo_enviado_en``. Límite diario o contador del cupo
      (``ErrorEnvioCorreo.motivo`` distinto de ``smtp``) → corta y deja todo pendiente,
      sin contar un intento (SPEC-11 X2). Error del servidor → suma un intento; al
      tercero deja de estar pendiente con el error guardado.
    - RN-N19: no envía a cuentas ``INACTIVO`` ni inexistentes; a ``SUSPENDIDO`` sí.

    Lanza ``DependenciaPendiente`` si falta ``users.emails_por_ids`` (C-N08).
    """
    resultado = ResultadoEnvio()
    vistos: list[int] = []
    critica_primero = case((Notificacion.severidad == Severidad.CRITICA, 0), else_=1)

    while resultado.procesados < lote:
        consulta = select(Notificacion).where(Notificacion.correo_pendiente.is_(True))
        if vistos:  # una que falló en esta corrida no se reintenta en la misma corrida
            consulta = consulta.where(Notificacion.id.not_in(vistos))
        notificacion = await db.scalar(
            consulta.order_by(critica_primero, Notificacion.creada_en, Notificacion.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if notificacion is None:
            break
        vistos.append(notificacion.id)

        try:
            destinatarios = await dependencias.emails_por_ids(db, [notificacion.usuario_id])
        except dependencias.DependenciaPendiente:
            await db.rollback()
            raise
        destinatario = destinatarios.get(notificacion.usuario_id)
        if destinatario is None or destinatario.estado == EstadoCuenta.INACTIVO:
            notificacion.correo_pendiente = False
            notificacion.correo_error = SIN_DESTINATARIO
            resultado.omitidos += 1
            await db.commit()
            continue

        try:
            await enviar_correo(
                TipoCorreo.NOTIFICACION,
                destinatario.email,
                {"titulo": notificacion.titulo, "mensaje": notificacion.mensaje},
                usuario_id=notificacion.usuario_id,
            )
        except ErrorEnvioCorreo as exc:
            if exc.motivo != "smtp":  # límite diario o contador: se reintenta otro día
                await db.rollback()
                resultado.corte_por_limite = True
                break
            notificacion.correo_intentos += 1
            notificacion.correo_error = str(exc)[:ERROR_MAX]
            if notificacion.correo_intentos >= MAX_INTENTOS:
                notificacion.correo_pendiente = False
                resultado.fallidos += 1
            else:
                resultado.reintentar += 1
            await db.commit()
            continue

        notificacion.correo_pendiente = False
        notificacion.correo_enviado_en = ahora_lab()
        notificacion.correo_error = None
        resultado.enviados += 1
        await db.commit()

    return resultado

"""SPEC-06 Fase C · Bandeja de salida del correo (§6.4.3) — NTF-30…NTF-33 y NTF-36.

`users.emails_por_ids` (C-N08) se simula con el contrato de §6.4.5 para controlar los
destinatarios; la función real se prueba en `tests/users/test_emails_por_ids.py`.
El transporte es el backend ``memoria`` (``tests/conftest.py``): no sale ningún correo real.
"""

from dataclasses import dataclass

import pytest
from sqlalchemy import select

from app.core.email import ErrorEnvioCorreo
from app.core.enums import EstadoCuenta, RolUsuario
from app.modules.notifications import cli, correo, dependencias
from app.modules.notifications.correo import MAX_INTENTOS, SIN_DESTINATARIO, enviar_correos_pendientes
from app.modules.notifications.enums import TipoNotificacion
from app.modules.notifications.models import Notificacion
from app.modules.users import service as users_service

pytestmark = pytest.mark.integracion

T = TipoNotificacion


@dataclass(frozen=True)
class Destinatario:  # contrato de `users.emails_por_ids` (C-N08)
    id: int
    email: str
    estado: EstadoCuenta


@pytest.fixture
def destinatarios(monkeypatch):
    """Simula `users.emails_por_ids`: devuelve sólo los usuarios registrados acá."""
    registro: dict[int, Destinatario] = {}

    async def _emails_por_ids(db, ids):
        return {i: registro[i] for i in ids if i in registro}

    monkeypatch.setattr(dependencias, "emails_por_ids", _emails_por_ids)

    def _registrar(usuario, estado: EstadoCuenta = EstadoCuenta.ACTIVO) -> str:
        uid = usuario._cache_auth["id"]
        registro[uid] = Destinatario(uid, f"usuario{uid}@untdf.edu.ar", estado)
        return registro[uid].email

    return _registrar


async def _fila(db, notificacion_id: int) -> Notificacion:
    db.expire_all()
    return await db.scalar(select(Notificacion).where(Notificacion.id == notificacion_id))


# ── NTF-30 · Envío ───────────────────────────────────────────────────────────


async def test_envia_criticas_primero_y_no_repite(db, crear_usuario, notificar, destinatarios, correos):  # NTF-30
    ana, beto = await crear_usuario(RolUsuario.ESTUDIANTE), await crear_usuario(RolUsuario.ESTUDIANTE)
    email_ana, email_beto = destinatarios(ana), destinatarios(beto)
    normal = (await notificar(ana, T.LLAMADO_ATENCION, por_correo=True)).id
    critica = (await notificar(beto, T.SANCION_SUSPENSION, por_correo=True)).id
    await notificar(ana, T.ORDEN_APROBADA)  # sin correo: no se toca

    r = await enviar_correos_pendientes(db)
    assert (r.enviados, r.procesados, r.corte_por_limite) == (2, 2, False)
    assert [c.destinatario for c in correos] == [email_beto, email_ana]  # crítica primero
    assert correos[0].asunto.endswith("Cuenta suspendida")
    assert "<motivo>" in correos[0].cuerpo
    for n in (normal, critica):
        fila = await _fila(db, n)
        assert fila.correo_pendiente is False and fila.correo_enviado_en is not None

    assert (await enviar_correos_pendientes(db)).procesados == 0  # idempotente
    assert len(correos) == 2


async def test_respeta_el_lote(db, crear_usuario, notificar, destinatarios, correos):  # NTF-30
    u = await crear_usuario(RolUsuario.ESTUDIANTE)
    destinatarios(u)
    for _ in range(3):
        await notificar(u, T.ORDEN_APROBADA, por_correo=True)
    assert (await enviar_correos_pendientes(db, lote=2)).enviados == 2
    assert (await enviar_correos_pendientes(db, lote=2)).enviados == 1


# ── NTF-31 · Límite diario (SPEC-11 X2) ──────────────────────────────────────


async def test_limite_diario_corta_y_deja_pendiente(db, crear_usuario, notificar, destinatarios, monkeypatch):  # NTF-31
    u = await crear_usuario(RolUsuario.ESTUDIANTE)
    destinatarios(u)
    primera = (await notificar(u, T.ORDEN_APROBADA, por_correo=True)).id
    segunda = (await notificar(u, T.ORDEN_APROBADA, por_correo=True)).id
    enviados = []

    async def _transporte(tipo, destinatario, contexto, *, usuario_id=None):
        if enviados:
            raise ErrorEnvioCorreo("Se alcanzó el límite diario de correos.", motivo="limite_diario")
        enviados.append(destinatario)

    monkeypatch.setattr(correo, "enviar_correo", _transporte)
    r = await enviar_correos_pendientes(db)
    assert (r.enviados, r.corte_por_limite) == (1, True)
    fila = await _fila(db, segunda)
    assert fila.correo_pendiente is True and fila.correo_intentos == 0 and fila.correo_error is None
    assert (await _fila(db, primera)).correo_enviado_en is not None


# ── NTF-32 · Reintentos ──────────────────────────────────────────────────────


async def test_error_del_servidor_reintenta_hasta_tres_veces(db, crear_usuario, notificar, destinatarios, monkeypatch):  # NTF-32
    u = await crear_usuario(RolUsuario.ESTUDIANTE)
    destinatarios(u)
    n = (await notificar(u, T.ORDEN_APROBADA, por_correo=True)).id

    async def _falla(*args, **kwargs):
        raise ErrorEnvioCorreo("Falló el envío por SMTP (TimeoutError).")

    monkeypatch.setattr(correo, "enviar_correo", _falla)
    for intento in range(1, MAX_INTENTOS + 1):
        r = await enviar_correos_pendientes(db)
        assert r.procesados == 1  # en la misma corrida no se reintenta
        fila = await _fila(db, n)
        assert fila.correo_intentos == intento and "SMTP" in fila.correo_error
        assert fila.correo_pendiente is (intento < MAX_INTENTOS)
    assert r.fallidos == 1
    assert (await enviar_correos_pendientes(db)).procesados == 0


# ── NTF-33 · Destinatarios (RN-N19, D-N14) ───────────────────────────────────


async def test_destinatarios_segun_el_estado_de_la_cuenta(db, crear_usuario, notificar, destinatarios, correos):  # NTF-33
    suspendido = await crear_usuario(RolUsuario.ESTUDIANTE, estado=EstadoCuenta.SUSPENDIDO)
    baja = await crear_usuario(RolUsuario.ESTUDIANTE, estado=EstadoCuenta.INACTIVO)
    sin_dato = await crear_usuario(RolUsuario.ESTUDIANTE)
    email_suspendido = destinatarios(suspendido, EstadoCuenta.SUSPENDIDO)
    destinatarios(baja, EstadoCuenta.INACTIVO)
    a_suspendido = (await notificar(suspendido, T.SANCION_SUSPENSION, por_correo=True)).id
    a_baja = (await notificar(baja, T.ORDEN_APROBADA, por_correo=True)).id
    a_sin_dato = (await notificar(sin_dato, T.ORDEN_APROBADA, por_correo=True)).id

    r = await enviar_correos_pendientes(db)
    assert (r.enviados, r.omitidos) == (1, 2)
    assert [c.destinatario for c in correos] == [email_suspendido]  # el suspendido sí recibe
    assert (await _fila(db, a_suspendido)).correo_enviado_en is not None
    for n in (a_baja, a_sin_dato):
        fila = await _fila(db, n)
        assert fila.correo_pendiente is False and fila.correo_error == SIN_DESTINATARIO


# ── NTF-36 · Dependencia pendiente (C-N08) ───────────────────────────────────


async def test_sin_la_funcion_de_users_falla_claro_y_no_toca_nada(
    db, crear_usuario, notificar, monkeypatch
):  # NTF-36
    # `users.emails_por_ids` ya existe (C-N08): se quita para simular que falta.
    monkeypatch.delattr(users_service, "emails_por_ids")
    u = await crear_usuario(RolUsuario.ESTUDIANTE)
    n = (await notificar(u, T.ORDEN_APROBADA, por_correo=True)).id
    with pytest.raises(dependencias.DependenciaPendiente, match="emails_por_ids"):
        await enviar_correos_pendientes(db)
    assert (await _fila(db, n)).correo_pendiente is True


# ── Comando ──────────────────────────────────────────────────────────────────


def test_parser_del_comando():
    args = cli.construir_parser().parse_args(["enviar-correos", "--lote", "5"])
    assert (args.comando, args.lote) == ("enviar-correos", 5)
    with pytest.raises(SystemExit):
        cli.construir_parser().parse_args(["enviar-correos", "--lote", "0"])


async def test_el_comando_termina_con_2_si_falta_una_dependencia(monkeypatch, capsys):  # NTF-36
    async def _falta(args):
        raise dependencias.DependenciaPendiente("Falta la función pública `x.y`.")

    monkeypatch.setitem(cli.COMANDOS, "enviar-correos", _falta)
    codigo = await cli._main(cli.construir_parser().parse_args(["enviar-correos"]))
    assert codigo == 2 and "x.y" in capsys.readouterr().err

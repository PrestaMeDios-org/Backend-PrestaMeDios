"""C-N08 de SPEC-06 §6.4.5 · ``users.emails_por_ids`` para el correo de los avisos.

Contrato: ``{id: objeto con id, email, estado}``, sin ``commit``, una consulta y los
inexistentes se omiten. Como en ``test_datos_publicos.py``, la función se llama con una
sesión **nueva**, distinta de ``db``, que ya tiene a los usuarios en su *identity map*.
"""

import dataclasses
from collections.abc import AsyncIterator, Iterator

import pytest
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.enums import EstadoCuenta, RolUsuario, SedeEnum
from app.modules.config.models import ParametroGlobal
from app.modules.notifications import dependencias
from app.modules.users.models import Usuario
from app.modules.users.service import DestinatarioCorreo, emails_por_ids

pytestmark = pytest.mark.integracion


@pytest.fixture
async def sesion(sessionmaker_: async_sessionmaker[AsyncSession]) -> AsyncIterator[AsyncSession]:
    """Sesión limpia, como la que recibe `notifications` en `enviar-correos`."""
    async with sessionmaker_() as session:
        yield session


@pytest.fixture
def consultas(engine: AsyncEngine) -> Iterator[list[str]]:
    """SQL emitido mientras el test corre."""
    emitidas: list[str] = []

    def _registrar(conn, cursor, statement, parameters, context, executemany) -> None:
        emitidas.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", _registrar)
    yield emitidas
    event.remove(engine.sync_engine, "before_cursor_execute", _registrar)


def _esperado(usuario: Usuario) -> DestinatarioCorreo:
    return DestinatarioCorreo(id=usuario.id, email=usuario.email, estado=usuario.estado)


# C-N08 · contrato
async def test_devuelve_id_email_y_estado_de_la_base(crear_usuario, sesion):
    ana = await crear_usuario(email="ana@example.com")
    beto = await crear_usuario(email="beto@example.com")

    resultado = await emails_por_ids(sesion, [ana.id, beto.id])

    assert resultado == {
        ana.id: DestinatarioCorreo(id=ana.id, email="ana@example.com", estado=EstadoCuenta.ACTIVO),
        beto.id: DestinatarioCorreo(id=beto.id, email="beto@example.com", estado=EstadoCuenta.ACTIVO),
    }
    assert all(type(r.estado) is EstadoCuenta for r in resultado.values())


# C-N08 · RN-N19: decide quien llama, así que no filtra por estado ni por sede
async def test_no_filtra_por_estado_ni_por_sede(crear_usuario, sesion):
    usuarios = [await crear_usuario(estado=estado) for estado in EstadoCuenta]
    usuarios.append(await crear_usuario(RolUsuario.ADMIN_LOCAL, SedeEnum.RIO_GRANDE))
    usuarios.append(await crear_usuario(RolUsuario.SUPERADMIN, None))

    resultado = await emails_por_ids(sesion, [u.id for u in usuarios])

    assert resultado == {u.id: _esperado(u) for u in usuarios}


# C-N08 · los inexistentes se omiten
async def test_ids_inexistentes_se_omiten(crear_usuario, sesion):
    ana = await crear_usuario()

    assert await emails_por_ids(sesion, [ana.id, 9_999]) == {ana.id: _esperado(ana)}
    assert await emails_por_ids(sesion, [9_999, 10_000]) == {}


# C-N08 · entrada vacía, sin consultar
@pytest.mark.parametrize("vacio", [[], set(), ()])
async def test_entrada_vacia_devuelve_vacio_sin_consultar(sesion, consultas, vacio):
    consultas.clear()
    assert await emails_por_ids(sesion, vacio) == {}
    assert consultas == []


# C-N08 · una consulta, con ids repetidos y en cualquier iterable
@pytest.mark.parametrize("forma", ["lista", "conjunto", "generador"])
async def test_una_sola_consulta_sin_cargar_la_entidad(crear_usuario, sesion, consultas, forma):
    ana = await crear_usuario()
    base = [ana.id, ana.id, *range(100_000, 105_000)]
    ids = {"lista": list(base), "conjunto": set(base), "generador": (i for i in base)}[forma]
    consultas.clear()

    resultado = await emails_por_ids(sesion, ids)

    assert resultado == {ana.id: _esperado(ana)}
    assert len(consultas) == 1
    sql = consultas[0].lower()
    for columna in ("dni", "telefono", "password_hash", "nombre"):
        assert columna not in sql
    assert not any(isinstance(obj, Usuario) for obj in sesion.identity_map.values())


# C-N08 · sin commit, rollback ni flush
async def test_no_confirma_ni_emite_la_transaccion_del_llamador(
    crear_usuario, sesion, sessionmaker_
):
    ana = await crear_usuario()
    clave = (await sesion.scalars(select(ParametroGlobal.clave).limit(1))).one()
    parametro = await sesion.get(ParametroGlobal, clave)
    assert parametro is not None
    original = parametro.descripcion
    parametro.descripcion = "Cambio pendiente del llamador"

    assert await emails_por_ids(sesion, [ana.id]) == {ana.id: _esperado(ana)}
    assert sesion.in_transaction()
    assert parametro in sesion.dirty
    await sesion.rollback()

    async with sessionmaker_() as otra:
        guardado = await otra.get(ParametroGlobal, clave)
        assert guardado is not None and guardado.descripcion == original


# C-N08 · objeto inmutable con sólo los tres campos del contrato
def test_destinatario_tiene_solo_id_email_y_estado_e_inmutable():
    assert [c.name for c in dataclasses.fields(DestinatarioCorreo)] == ["id", "email", "estado"]
    destinatario = DestinatarioCorreo(id=1, email="a@example.com", estado=EstadoCuenta.ACTIVO)
    with pytest.raises(dataclasses.FrozenInstanceError):
        destinatario.email = "otro@example.com"  # type: ignore[misc]


# C-N08 · NTF-36: `notifications` encuentra la función real y deja de fallar
async def test_notifications_usa_la_funcion_real(crear_usuario, sesion):
    ana = await crear_usuario()

    resultado = await dependencias.emails_por_ids(sesion, [ana.id])

    assert resultado == {ana.id: _esperado(ana)}

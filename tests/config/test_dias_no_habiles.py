"""SPEC-15 · días hábiles, feriados y cierres por sede (GLO-03, PRE-06).

AC-200…AC-207, EC-84…EC-86, NFR-37 y concurrencia. AC-208 (migración) está en
``tests/test_migraciones.py`` y ``test_semilla.py``.

Fechas fijas de 2027: el 1/3 es lunes, el 5/3 viernes y el 6/3 sábado.
"""

import asyncio
from collections.abc import AsyncIterator, Iterator
from datetime import date, timedelta

import pytest
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.enums import RolUsuario, SedeEnum
from app.modules.config.calendario import dia_no_habil, dias_no_habiles, siguiente_dia_habil
from app.modules.config.enums import TipoDiaNoHabil
from app.modules.config.models import DiaNoHabil
from app.modules.inventory.enums import EstadoUnidadEnum
from app.modules.loans.enums import EstadoDetalleEnum
from app.modules.loans.models import DetallePrestamo
from app.modules.users.models import Usuario
from tests.conftest import auth, dia

pytestmark = pytest.mark.integracion

URL = "/api/v1/config/dias-no-habiles"
REGISTROS = f"{URL}/registros"
LOTE = f"{REGISTROS}/lote"
R = RolUsuario
USH, RG = SedeEnum.USHUAIA, SedeEnum.RIO_GRANDE

LUNES = date(2027, 3, 1)
MIERCOLES = date(2027, 3, 3)
JUEVES = date(2027, 3, 4)
VIERNES = date(2027, 3, 5)
SABADO = date(2027, 3, 6)


def _cuerpo(**cambios) -> dict:
    return {
        "tipo": "CIERRE",
        "sede": USH.value,
        "desde": LUNES.isoformat(),
        "motivo": "Paro docente",
    } | cambios


def _feriado(fecha: str, motivo: str = "Feriado", **cambios) -> dict:
    return _cuerpo(tipo="FERIADO", sede=None, desde=fecha, motivo=motivo) | cambios


@pytest.fixture
async def sesion(
    db: AsyncSession, sessionmaker_: async_sessionmaker[AsyncSession]
) -> AsyncIterator[AsyncSession]:
    """Sesión limpia, distinta de ``db``, como la que recibe un servicio de otro módulo."""
    async with sessionmaker_() as session:
        yield session


@pytest.fixture
def consultas(engine: AsyncEngine) -> Iterator[list[str]]:
    emitidas: list[str] = []

    def _registrar(conn, cursor, statement, parameters, context, executemany) -> None:
        emitidas.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", _registrar)
    yield emitidas
    event.remove(engine.sync_engine, "before_cursor_execute", _registrar)


@pytest.fixture
def cargar(db: AsyncSession):
    async def _cargar(
        desde: date,
        hasta: date | None = None,
        *,
        sede: SedeEnum | None = USH,
        tipo: TipoDiaNoHabil = TipoDiaNoHabil.CIERRE,
        motivo: str = "Paro docente",
    ) -> DiaNoHabil:
        registro = DiaNoHabil(tipo=tipo, sede=sede, desde=desde, hasta=hasta or desde, motivo=motivo)
        db.add(registro)
        await db.commit()
        return registro

    return _cargar


async def _filas(db: AsyncSession) -> int:
    return await db.scalar(select(func.count()).select_from(DiaNoHabil)) or 0


# ── Funciones públicas (§4) ──────────────────────────────────────────────────


async def test_fin_de_semana_segun_el_parametro(sesion, set_parametro, sessionmaker_):  # AC-200
    assert await dia_no_habil(sesion, USH, SABADO) == "Fin de semana"
    assert await dia_no_habil(sesion, USH, SABADO + timedelta(days=1)) == "Fin de semana"
    assert await dia_no_habil(sesion, USH, MIERCOLES) is None

    await set_parametro("atencion.fines_de_semana", True)
    async with sessionmaker_() as otra:
        assert await dia_no_habil(otra, USH, SABADO) is None


async def test_alcance_por_sede(sesion, cargar):  # AC-201
    await cargar(LUNES)
    await cargar(MIERCOLES, sede=None, tipo=TipoDiaNoHabil.FERIADO, motivo="Feriado nacional")

    assert await dia_no_habil(sesion, USH, LUNES) == "Paro docente"
    assert await dia_no_habil(sesion, RG, LUNES) is None
    for sede in SedeEnum:
        assert await dia_no_habil(sesion, sede, MIERCOLES) == "Feriado nacional"


async def test_un_cierre_de_varios_dias(sesion, cargar):  # AC-202
    await cargar(LUNES, MIERCOLES)

    # Recortado al rango pedido, y con los fines de semana.
    assert await dias_no_habiles(sesion, USH, LUNES + timedelta(days=1), SABADO) == {
        LUNES + timedelta(days=1): "Paro docente",
        MIERCOLES: "Paro docente",
        SABADO: "Fin de semana",
    }
    assert await dia_no_habil(sesion, USH, JUEVES) is None


async def test_el_motivo_del_registro_gana_al_fin_de_semana(sesion, cargar):  # plan §5.1
    await cargar(SABADO, motivo="Mantenimiento")
    assert await dia_no_habil(sesion, USH, SABADO) == "Mantenimiento"


async def test_siguiente_dia_habil(sesion, cargar):  # AC-206
    martes = date(2027, 3, 9)
    assert await siguiente_dia_habil(sesion, USH, VIERNES) == date(2027, 3, 8)

    await cargar(date(2027, 3, 8), sede=None, tipo=TipoDiaNoHabil.FERIADO)
    assert await siguiente_dia_habil(sesion, USH, VIERNES) == martes

    # Cierres encadenados, uno de ellos empezado antes del día consultado.
    await cargar(JUEVES, martes)
    await cargar(date(2027, 3, 10), date(2027, 4, 30))
    assert await siguiente_dia_habil(sesion, USH, VIERNES) == date(2027, 5, 3)
    assert await siguiente_dia_habil(sesion, RG, VIERNES) == martes


async def test_dos_registros_sobre_el_mismo_dia(client, crear_usuario, cargar, sessionmaker_):  # EC-84
    admin = await crear_usuario(R.SUPERADMIN)
    paro = await cargar(LUNES)
    feriado = await cargar(LUNES, tipo=TipoDiaNoHabil.FERIADO, motivo="Feriado")

    esperado = {paro.id: "Feriado", feriado.id: None}
    for registro_id, motivo in esperado.items():
        r = await client.patch(f"{REGISTROS}/{registro_id}/anulacion", headers=auth(admin))
        assert r.status_code == 200
        async with sessionmaker_() as otra:
            assert await dia_no_habil(otra, USH, LUNES) == motivo


async def test_a_lo_sumo_dos_consultas(sessionmaker_, cargar, consultas):  # NFR-37
    for semana in range(20):
        await cargar(LUNES + timedelta(weeks=semana), motivo=f"Cierre {semana}")
    funciones = {
        "un día": lambda s: dia_no_habil(s, USH, LUNES),
        "rango de un día": lambda s: dias_no_habiles(s, USH, LUNES, LUNES),
        "rango de 366 días": lambda s: dias_no_habiles(s, USH, LUNES, LUNES + timedelta(days=365)),
        "siguiente": lambda s: siguiente_dia_habil(s, USH, LUNES),
    }
    for nombre, funcion in funciones.items():
        async with sessionmaker_() as limpia:
            consultas.clear()
            await funcion(limpia)
            assert 1 <= len(consultas) <= 2, (nombre, consultas)


# ── Permisos y alcance (RN-142, RN-147) ──────────────────────────────────────


async def test_admin_local_solo_en_su_sede(client, crear_usuario, cargar, db):  # AC-203
    local = await crear_usuario(R.ADMIN_LOCAL, USH)
    r = await client.post(REGISTROS, json=_cuerpo(), headers=auth(local))
    assert r.status_code == 201, r.text
    propio = r.json()
    assert propio["sede"] == USH and propio["hasta"] == LUNES.isoformat()
    assert propio["creado_por"]["id"] == local.id and propio["anulado_por"] is None
    r = await client.patch(f"{REGISTROS}/{propio['id']}/anulacion", headers=auth(local))
    assert r.status_code == 200

    for sede in (RG, None):
        r = await client.post(REGISTROS, json=_cuerpo(sede=sede), headers=auth(local))
        assert (r.status_code, r.json()["code"]) == (403, "SEDE_FUERA_DE_ALCANCE")
        ajeno = await cargar(MIERCOLES, sede=sede)
        r = await client.patch(f"{REGISTROS}/{ajeno.id}/anulacion", headers=auth(local))
        assert (r.status_code, r.json()["code"]) == (403, "SEDE_FUERA_DE_ALCANCE")
        await db.refresh(ajeno)
        assert ajeno.anulado_en is None

    lote = {"anio": 2027, "registros": [_feriado("2027-05-25", sede=USH.value)]}
    r = await client.post(LOTE, json=lote, headers=auth(local))
    assert (r.status_code, r.json()["code"]) == (403, "PERMISO_INSUFICIENTE")
    assert await _filas(db) == 3


@pytest.mark.parametrize("rol", [R.DOCENTE, R.ESTUDIANTE])
async def test_sin_rol_de_administrador(client, crear_usuario, cargar, rol):  # AC-203
    registro = await cargar(LUNES)
    actor = auth(await crear_usuario(rol))
    lote = {"anio": 2027, "registros": [_feriado("2027-05-25")]}
    respuestas = [
        await client.post(REGISTROS, json=_cuerpo(), headers=actor),
        await client.post(LOTE, json=lote, headers=actor),
        await client.patch(f"{REGISTROS}/{registro.id}/anulacion", headers=actor),
        await client.get(REGISTROS, params={"anio": 2027}, headers=actor),
    ]
    assert [r.status_code for r in respuestas] == [403] * 4


async def test_lectura_para_cualquier_autenticado(client, crear_usuario, cargar):  # AC-207
    await cargar(LUNES)
    await cargar(LUNES, sede=RG, motivo="Mantenimiento")
    estudiante = auth(await crear_usuario(R.ESTUDIANTE, USH))
    rango = {"desde": LUNES.isoformat(), "hasta": SABADO.isoformat()}

    for sede, motivo in ((USH, "Paro docente"), (RG, "Mantenimiento")):
        r = await client.get(URL, params={"sede": sede, **rango}, headers=estudiante)
        assert r.status_code == 200
        assert r.json() == [
            {"fecha": "2027-03-01", "motivo": motivo},
            {"fecha": "2027-03-06", "motivo": "Fin de semana"},
        ]
    assert (await client.get(URL, params={"sede": USH, **rango})).status_code == 401
    assert (await client.get(REGISTROS, params={"anio": 2027})).status_code == 401


async def test_rango_de_la_lectura(client, crear_usuario):  # §5
    actor = auth(await crear_usuario())

    async def _pedir(desde: str, hasta: str):
        params = {"sede": USH, "desde": desde, "hasta": hasta}
        return await client.get(URL, params=params, headers=actor)

    assert (await _pedir("2028-01-01", "2028-12-31")).status_code == 200  # 366 días
    for desde, hasta in (("2028-01-01", "2029-01-01"), ("2027-03-02", "2027-03-01")):
        r = await _pedir(desde, hasta)
        assert (r.status_code, r.json()["code"]) == (422, "RANGO_INVALIDO")
    r = await client.get(URL, params={"desde": "2027-03-01", "hasta": "2027-03-02"}, headers=actor)
    assert r.status_code == 422  # sin sede
    # El último día que admite el tipo `date` no rompe la cuenta.
    assert (await _pedir("9999-12-30", "9999-12-31")).status_code == 200


# ── Alta y anulación (RN-141, RN-144) ────────────────────────────────────────


@pytest.mark.parametrize(
    "cambios",
    [
        {"motivo": "   "},
        {"motivo": "x" * 201},
        {"hasta": "2027-02-28"},
        {"hasta": "2027-04-30"},  # 61 días
        {"tipo": "OTRO"},
        {"creado_por_id": 1},
    ],
)
async def test_alta_invalida(client, crear_usuario, db, cambios):  # RN-141
    actor = auth(await crear_usuario(R.SUPERADMIN))
    r = await client.post(REGISTROS, json=_cuerpo(**cambios), headers=actor)
    assert r.status_code == 422
    assert await _filas(db) == 0


async def test_la_sede_se_manda_siempre(client, crear_usuario):  # PD-02
    actor = auth(await crear_usuario(R.SUPERADMIN))
    cuerpo = _cuerpo()
    del cuerpo["sede"]
    assert (await client.post(REGISTROS, json=cuerpo, headers=actor)).status_code == 422
    r = await client.post(REGISTROS, json=_cuerpo(sede=None), headers=actor)
    assert r.status_code == 201 and r.json()["sede"] is None


async def test_sesenta_dias_y_fechas_pasadas(client, crear_usuario):  # RN-141, PD-03
    actor = auth(await crear_usuario(R.SUPERADMIN))
    r = await client.post(REGISTROS, json=_cuerpo(hasta="2027-04-29"), headers=actor)
    assert r.status_code == 201
    r = await client.post(REGISTROS, json=_cuerpo(desde="2020-03-16"), headers=actor)
    assert r.status_code == 201


async def test_alta_duplicada(client, crear_usuario, db):  # RN-141
    actor = auth(await crear_usuario(R.SUPERADMIN))
    for sede in (None, USH.value):  # la sede nula también cuenta como igual
        assert (
            await client.post(REGISTROS, json=_cuerpo(sede=sede), headers=actor)
        ).status_code == 201
        r = await client.post(REGISTROS, json=_cuerpo(sede=sede, motivo="Otro"), headers=actor)
        assert (r.status_code, r.json()["code"]) == (409, "REGISTRO_DUPLICADO")
    assert await _filas(db) == 2


async def test_anular_conserva_la_fila(client, crear_usuario, cargar, db, sesion):  # AC-205
    admin = await crear_usuario(R.SUPERADMIN)
    registro = await cargar(LUNES)
    url = f"{REGISTROS}/{registro.id}/anulacion"

    r = await client.patch(url, headers=auth(admin))
    assert r.status_code == 200
    assert r.json()["anulado_por"]["id"] == admin.id and r.json()["anulado_en"]
    assert await dia_no_habil(sesion, USH, LUNES) is None
    await db.refresh(registro)
    assert registro.anulado_por_id == admin.id and registro.motivo == "Paro docente"

    r = await client.patch(url, headers=auth(admin))
    assert (r.status_code, r.json()["code"]) == (409, "REGISTRO_YA_ANULADO")
    r = await client.patch(f"{REGISTROS}/9999/anulacion", headers=auth(admin))
    assert (r.status_code, r.json()["code"]) == (404, "REGISTRO_NO_ENCONTRADO")
    # Corregir es anular y cargar de nuevo.
    assert (await client.post(REGISTROS, json=_cuerpo(), headers=auth(admin))).status_code == 201


async def test_borrar_la_cuenta_no_reactiva_el_registro(client, crear_usuario, cargar, db):  # PD-05
    admin = await crear_usuario(R.SUPERADMIN)
    registro = await cargar(LUNES)
    await client.patch(f"{REGISTROS}/{registro.id}/anulacion", headers=auth(admin))

    await db.delete(await db.get(Usuario, admin.id))
    await db.commit()
    await db.refresh(registro)
    assert registro.anulado_por_id is None and registro.anulado_en is not None


async def test_registros_del_anio(client, crear_usuario, cargar):  # §5, RN-147
    local = await crear_usuario(R.ADMIN_LOCAL, USH, nombre="Lucas")
    await cargar(date(2025, 12, 20), date(2025, 12, 31), motivo="Afuera")
    cruza = await cargar(date(2026, 12, 28), date(2027, 1, 8), motivo="Receso", sede=RG)
    r = await client.post(REGISTROS, json=_cuerpo(), headers=auth(local))
    propio = r.json()["id"]
    await client.patch(f"{REGISTROS}/{propio}/anulacion", headers=auth(local))

    r = await client.get(REGISTROS, params={"anio": 2027}, headers=auth(local))
    assert [x["id"] for x in r.json()] == [cruza.id, propio]
    assert r.json()[0]["creado_por"] is None
    persona = {"id": local.id, "nombre": "Lucas", "apellido": local.apellido}
    assert r.json()[1]["creado_por"] == r.json()[1]["anulado_por"] == persona
    r = await client.get(REGISTROS, params={"anio": 2026}, headers=auth(local))
    assert [x["id"] for x in r.json()] == [cruza.id]


# ── Carga anual (RN-143) ─────────────────────────────────────────────────────


async def test_repetir_la_carga_anual(client, crear_usuario, db):  # AC-204
    actor = auth(await crear_usuario(R.SUPERADMIN))
    lote = {
        "anio": 2027,
        "registros": [
            _feriado("2027-07-09", "Independencia"),
            _feriado("2027-05-25", "Revolución de Mayo"),
            _feriado("2027-05-25", "Repetida en el pedido"),
            _feriado("2027-05-25", "Asueto", tipo="ASUETO", sede=USH.value),
        ],
    }
    r = await client.post(LOTE, json=lote, headers=actor)
    assert r.status_code == 201, r.text
    assert {x["motivo"] for x in r.json()["creados"]} == {
        "Revolución de Mayo", "Asueto", "Independencia",
    }
    assert [x["motivo"] for x in r.json()["omitidos"]] == ["Repetida en el pedido"]

    r = await client.post(LOTE, json=lote, headers=actor)
    assert r.status_code == 201
    assert r.json()["creados"] == [] and len(r.json()["omitidos"]) == 4
    assert await _filas(db) == 3


@pytest.mark.parametrize(
    "malo",
    [
        _feriado("2028-05-25"),
        _feriado("2027-12-30", hasta="2028-01-02"),
        _feriado("2027-05-26", motivo=""),
        _feriado("2027-05-26", tipo="CIERRE"),  # PD-04
    ],
)
async def test_carga_anual_todo_o_nada(client, crear_usuario, db, malo):  # AC-204
    actor = auth(await crear_usuario(R.SUPERADMIN))
    lote = {"anio": 2027, "registros": [_feriado("2027-05-25"), malo]}
    assert (await client.post(LOTE, json=lote, headers=actor)).status_code == 422
    assert await _filas(db) == 0


async def test_tope_de_la_carga_anual(client, crear_usuario):  # §5
    actor = auth(await crear_usuario(R.SUPERADMIN))
    dias = [(date(2027, 1, 1) + timedelta(days=i)).isoformat() for i in range(61)]
    for cantidad, estado in ((61, 422), (60, 201), (0, 422)):
        lote = {"anio": 2027, "registros": [_feriado(d) for d in dias[:cantidad]]}
        assert (await client.post(LOTE, json=lote, headers=actor)).status_code == estado


# ── Lo ya aprobado no cambia (RN-145) ────────────────────────────────────────


async def test_un_cierre_no_toca_los_prestamos(
    client, crear_usuario, crear_equipamiento, crear_linea, db
):  # EC-85, EC-86
    equipo = await crear_equipamiento(
        estados=(EstadoUnidadEnum.PRESTADO, EstadoUnidadEnum.DISPONIBLE)
    )
    await crear_linea(equipo, equipo.unidades[0], EstadoDetalleEnum.ENTREGADO)
    await crear_linea(equipo, equipo.unidades[1], EstadoDetalleEnum.RESERVADO)
    columnas = select(
        DetallePrestamo.id, DetallePrestamo.estado, DetallePrestamo.retiro_pactado,
        DetallePrestamo.devolucion_pactada, DetallePrestamo.entregado_en,
    ).order_by(DetallePrestamo.id)
    antes = (await db.execute(columnas)).all()

    actor = auth(await crear_usuario(R.ADMIN_LOCAL, USH))
    for desde in (dia(0), date(2026, 12, 1)):  # hoy, y el día de los préstamos
        cuerpo = _cuerpo(desde=desde.isoformat(), hasta=(desde + timedelta(days=3)).isoformat())
        assert (await client.post(REGISTROS, json=cuerpo, headers=actor)).status_code == 201
    await db.rollback()
    assert (await db.execute(columnas)).all() == antes


# ── Concurrencia ─────────────────────────────────────────────────────────────


async def test_dos_altas_iguales_a_la_vez(client, crear_usuario, db):
    actor = auth(await crear_usuario(R.SUPERADMIN))
    respuestas = await asyncio.gather(
        *(client.post(REGISTROS, json=_cuerpo(sede=None), headers=actor) for _ in range(2))
    )
    assert sorted(r.status_code for r in respuestas) == [201, 409]
    assert await _filas(db) == 1


async def test_dos_anulaciones_a_la_vez(client, crear_usuario, cargar):
    actor = auth(await crear_usuario(R.SUPERADMIN))
    registro = await cargar(LUNES)
    url = f"{REGISTROS}/{registro.id}/anulacion"
    respuestas = await asyncio.gather(*(client.patch(url, headers=actor) for _ in range(2)))
    assert sorted(r.status_code for r in respuestas) == [200, 409]


async def test_dos_cargas_anuales_cruzadas(client, crear_usuario, db):
    """En orden inverso: sin un orden común de inserción se bloquearían entre sí."""
    actor = auth(await crear_usuario(R.SUPERADMIN))
    dias = [(date(2027, 1, 1) + timedelta(days=i)).isoformat() for i in range(60)]
    respuestas = await asyncio.gather(
        *(
            client.post(
                LOTE, json={"anio": 2027, "registros": [_feriado(d) for d in orden]}, headers=actor
            )
            for orden in (dias, dias[::-1])
        )
    )
    assert [r.status_code for r in respuestas] == [201, 201]
    assert sum(len(r.json()["creados"]) for r in respuestas) == 60
    assert await _filas(db) == 60

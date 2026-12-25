"""SPEC-14 Fase C · Auditoría global (USR-08).

AC-181…AC-188; RN-130…RN-136; EC-78…EC-80. La migración ``0028`` la cubren
``tests/test_migraciones.py`` y ``tests/config/test_semilla.py``.
"""

import base64
import csv
import io
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text, update

from app.core.auditoria import Movimiento, TipoMovimiento
from app.core.enums import EstadoCuenta, RolUsuario, SedeEnum
from app.modules.audit import csv as audit_csv
from app.modules.audit import fuentes
from app.modules.config.models import ParametroGlobalHistorial
from app.modules.users.models import (
    DelegacionSuperadmin,
    UsuarioHistorialCambios,
    UsuarioHistorialEstado,
)
from tests.conftest import auth

pytestmark = pytest.mark.integracion

R, E, T = RolUsuario, EstadoCuenta, TipoMovimiento
U, RG = SedeEnum.USHUAIA, SedeEnum.RIO_GRANDE
MOVIMIENTOS = "/api/v1/audit/movimientos"
CSV = f"{MOVIMIENTOS}.csv"


def _rango(dias: float = 7) -> dict[str, str]:
    ahora = datetime.now(UTC)
    return {
        "desde": (ahora - timedelta(days=dias)).isoformat(),
        "hasta": (ahora + timedelta(minutes=5)).isoformat(),
    }


async def _pedir(client, actor, **params) -> dict:
    r = await client.get(MOVIMIENTOS, params={**_rango(), **params}, headers=auth(actor))
    assert r.status_code == 200, r.text
    return r.json()


async def _items(client, actor, **params) -> list[dict]:
    return (await _pedir(client, actor, **params))["items"]


async def _recorrer(client, actor, **params) -> list[dict]:
    """Todas las páginas, siguiendo el cursor."""
    todos: list[dict] = []
    cursor: dict[str, str] = {}
    params = {**_rango(), **params}
    for _ in range(100):
        pagina = await _pedir(client, actor, **params, **cursor)
        todos += pagina["items"]
        if pagina["siguiente"] is None:
            return todos
        cursor = {"antes_de": pagina["siguiente"]}
    pytest.fail("El cursor no termina.")


def _clave(item: dict) -> tuple:
    return item["fecha"], item["tipo"], item["afectado"], item["resumen"]


async def _estado(client, actor, usuario, nuevo: str, **extra) -> None:
    r = await client.patch(
        f"/api/v1/users/{usuario._cache_auth['id']}/estado",
        json={"nuevo_estado": nuevo, **extra},
        headers=auth(actor),
    )
    assert r.status_code == 200, r.text


async def _historial(db, usuario, cuantos: int, fecha: datetime, **extra) -> None:
    """``cuantos`` cambios de estado con la misma fecha."""
    db.add_all(
        UsuarioHistorialEstado(
            usuario_id=usuario._cache_auth["id"],
            estado_anterior=E.ACTIVO,
            estado_nuevo=E.INACTIVO,
            created_at=fecha,
            **extra,
        )
        for _ in range(cuantos)
    )
    await db.commit()


@pytest.fixture
async def admins(crear_usuario):
    """Administradores de Ushuaia y de Río Grande, y un Superadministrador."""
    return (
        await crear_usuario(R.ADMIN_LOCAL, U, nombre="Victoria", apellido="Sur"),
        await crear_usuario(R.ADMIN_LOCAL, RG, nombre="Facundo", apellido="Norte"),
        await crear_usuario(R.SUPERADMIN, nombre="Natalia", apellido="Titular"),
    )


class TestMovimientos:  # RN-131, §6.2
    async def test_cuentas_y_parametros_del_mas_nuevo_al_mas_viejo(  # AC-181
        self, client, crear_usuario, admins
    ):
        _, _, titular = admins
        lucia = await crear_usuario(
            estado=E.PENDIENTE_APROBACION, nombre="Lucía", apellido="Pérez"
        )
        lucia_id = lucia.id
        await _estado(client, titular, lucia, "ACTIVO")
        r = await client.patch(
            f"/api/v1/users/{lucia_id}", json={"nombre": "Luciana"}, headers=auth(titular)
        )
        assert r.status_code == 200, r.text
        await _estado(client, titular, lucia, "SUSPENDIDO", motivo="Revisión administrativa")
        r = await client.put(
            "/api/v1/config/parametros/prestamo.general.max_dias",
            json={"valor": 5, "version": 1},
            headers=auth(titular),
        )
        assert r.status_code == 200, r.text

        items = await _items(client, titular)

        assert [i["tipo"] for i in items] == [
            "PARAMETRO", "CUENTA_ESTADO", "CUENTA_EDICION", "CUENTA_ESTADO",
        ]
        assert [i["fecha"] for i in items] == sorted((i["fecha"] for i in items), reverse=True)
        assert all(
            i["actor"] == {"id": titular.id, "nombre": "Natalia", "apellido": "Titular"}
            for i in items
        )
        parametro, suspension, edicion, aprobacion = items
        assert parametro["afectado"] == "prestamo.general.max_dias"
        assert parametro["resumen"] == "Cambió el valor de 4 a 5 (días)."
        assert parametro["sede"] is None and parametro["referencia"] is None
        assert suspension["resumen"] == "Suspendió la cuenta."
        assert aprobacion["resumen"] == "Aprobó la cuenta."
        assert edicion["resumen"] == "Editó los datos: nombre."
        for cuenta in (suspension, edicion, aprobacion):
            assert cuenta["afectado"] == "Luciana Pérez"
            assert cuenta["sede"] == "Ushuaia"
            assert cuenta["referencia"] == {"modulo": "users", "id": lucia_id}

    async def test_sin_actor_lo_hizo_el_sistema(self, client, db, crear_usuario, admins):
        await _historial(db, await crear_usuario(), 1, datetime.now(UTC))
        [item] = await _items(client, admins[2])
        assert item["actor"] is None

    @pytest.mark.parametrize(
        ("anterior", "nuevo", "resumen"),
        [
            (None, E.PENDIENTE_APROBACION, "Se registró; la cuenta quedó pendiente de aprobación."),
            (E.RECHAZADO, E.PENDIENTE_APROBACION, "Se volvió a registrar tras un rechazo."),
            (None, E.ACTIVO, "Dio de alta la cuenta."),
            (E.PENDIENTE_APROBACION, E.RECHAZADO, "Rechazó la cuenta."),
            (E.ACTIVO, E.INACTIVO, "Dio de baja la cuenta."),
            (E.SUSPENDIDO, E.ACTIVO, "Reactivó la cuenta."),
            (E.INACTIVO, E.ACTIVO, "Reactivó la cuenta."),
        ],
    )
    async def test_resumen_de_cada_transicion(
        self, client, db, crear_usuario, admins, anterior, nuevo, resumen
    ):
        db.add(
            UsuarioHistorialEstado(
                usuario_id=(await crear_usuario()).id, estado_anterior=anterior, estado_nuevo=nuevo
            )
        )
        await db.commit()
        [item] = await _items(client, admins[2])
        assert item["resumen"] == resumen


class TestAlcance:  # RN-130
    @pytest.fixture
    async def movimientos_de_todos(self, db, crear_usuario, admins):
        sur, norte, titular = admins
        for sede, nombre in ((U, "Ushuaiense"), (RG, "Riograndense")):
            await _historial(db, await crear_usuario(sede=sede, nombre=nombre), 1, datetime.now(UTC))
        await _historial(db, titular, 1, datetime.now(UTC))
        db.add(
            ParametroGlobalHistorial(
                clave="prestamo.general.max_dias", valor_anterior=4, valor_nuevo=5, version=2,
                actor_id=titular.id,
            )
        )
        db.add(
            DelegacionSuperadmin(
                delegante_id=titular.id, delegado_id=sur.id, sede_original=U,
                vence_en=datetime.now(UTC) + timedelta(days=3),
            )
        )
        await db.commit()

    async def test_el_admin_local_ve_solo_su_sede(  # AC-182
        self, client, admins, movimientos_de_todos
    ):
        sur, norte, _ = admins
        assert [i["afectado"].split()[0] for i in await _items(client, sur)] == ["Ushuaiense"]
        assert [i["afectado"].split()[0] for i in await _items(client, norte)] == ["Riograndense"]

    async def test_el_admin_local_no_recibe_tipos_sin_sede_aunque_los_pida(  # AC-182
        self, client, admins, movimientos_de_todos
    ):
        assert await _items(client, admins[0], tipo=["PARAMETRO", "DELEGACION"]) == []

    async def test_el_superadmin_ve_todo_o_la_sede_que_filtra(  # AC-182
        self, client, admins, movimientos_de_todos
    ):
        titular = admins[2]
        assert sorted(i["tipo"] for i in await _items(client, titular)) == [
            "CUENTA_ESTADO", "CUENTA_ESTADO", "CUENTA_ESTADO", "DELEGACION", "PARAMETRO",
        ]
        filtrados = await _items(client, titular, sede="Río Grande")
        assert [i["sede"] for i in filtrados] == ["Río Grande"]

    async def test_otra_sede_y_otros_roles(self, client, crear_usuario, admins):
        r = await client.get(
            MOVIMIENTOS, params={**_rango(), "sede": "Río Grande"}, headers=auth(admins[0])
        )
        assert (r.status_code, r.json()["code"]) == (403, "SEDE_FUERA_DE_ALCANCE")
        for rol in (R.ESTUDIANTE, R.DOCENTE):
            usuario = await crear_usuario(rol)
            for ruta in (MOVIMIENTOS, CSV):
                r = await client.get(ruta, params=_rango(), headers=auth(usuario))
                assert (r.status_code, r.json()["code"]) == (403, "PERMISO_INSUFICIENTE")


class TestFiltros:  # RN-135
    async def test_por_tipo_persona_y_rango(self, client, db, crear_usuario, admins):  # AC-183
        sur, _, titular = admins
        ana, beto = await crear_usuario(nombre="Ana"), await crear_usuario(nombre="Beto")
        ahora = datetime.now(UTC)
        await _historial(db, ana, 1, ahora - timedelta(days=1), actor_id=sur.id)
        await _historial(db, beto, 1, ahora - timedelta(days=5), actor_id=titular.id)
        db.add(
            UsuarioHistorialCambios(
                usuario_id=beto.id, actor_id=beto.id, cambios={"telefono": ["1", "2"]}
            )
        )
        await db.commit()

        async def nombres(**params) -> list[str]:
            return [i["afectado"].split()[0] for i in await _items(client, titular, **params)]

        assert await nombres(tipo="CUENTA_EDICION") == ["Beto"]
        assert await nombres(tipo=["CUENTA_ESTADO", "CUENTA_EDICION"]) == ["Beto", "Ana", "Beto"]
        assert await nombres(persona_id=ana.id) == ["Ana"]  # afectado
        assert await nombres(persona_id=sur.id) == ["Ana"]  # actor
        assert await nombres(
            desde=(ahora - timedelta(days=6)).isoformat(),
            hasta=(ahora - timedelta(days=2)).isoformat(),
        ) == ["Beto"]

    async def test_desde_incluye_y_hasta_excluye(self, client, db, crear_usuario, admins):
        fecha = datetime(2026, 12, 1, 15, tzinfo=UTC)
        await _historial(db, await crear_usuario(), 1, fecha)
        otro = fecha + timedelta(hours=1)
        antes = fecha - timedelta(hours=1)
        titular = admins[2]
        assert len(await _items(client, titular, desde=fecha.isoformat(), hasta=otro.isoformat())) == 1
        assert await _items(client, titular, desde=antes.isoformat(), hasta=fecha.isoformat()) == []

    async def test_rango_invalido(self, client, admins, set_parametro):  # AC-183
        ahora = datetime.now(UTC)
        titular = admins[2]

        async def codigo(ruta: str = MOVIMIENTOS, **params) -> tuple[int, str | None]:
            r = await client.get(ruta, params=params, headers=auth(titular))
            return r.status_code, r.json().get("code") if r.status_code != 200 else None

        def rango(dias: float) -> dict[str, str]:
            return {"desde": (ahora - timedelta(days=dias)).isoformat(), "hasta": ahora.isoformat()}

        invalido = (422, "RANGO_INVALIDO")
        assert await codigo(**rango(90)) == (200, None)
        assert await codigo(**rango(90.01)) == invalido
        assert await codigo(CSV, **rango(90.01)) == invalido
        assert await codigo(**rango(-1)) == invalido
        assert await codigo(**rango(0)) == invalido
        assert await codigo() == invalido
        assert await codigo(desde=ahora.isoformat()) == invalido
        await set_parametro("auditoria.max_dias_consulta", 10)  # GLO-03
        assert await codigo(**rango(11)) == invalido

    async def test_cursor_invalido(self, client, admins):
        sin_zona = base64.urlsafe_b64encode(b"2026-12-01T12:00:00|ORDEN|1").decode()
        for cursor in ("no-es-un-cursor", "YWJj", "ñ", sin_zona):
            r = await client.get(
                MOVIMIENTOS, params={**_rango(), "antes_de": cursor}, headers=auth(admins[2])
            )
            assert (r.status_code, r.json()["code"]) == (422, "VALIDACION"), cursor


class TestCursor:  # RN-135, D-09, EC-79
    @pytest.mark.parametrize("limit", [1, 2, 3, 7, 50])
    async def test_misma_fecha_sin_repetir_ni_saltear(  # AC-184
        self, client, db, crear_usuario, admins, limit
    ):
        """Más movimientos con la misma fecha que filas por página, y de varios tipos."""
        titular = admins[2]
        persona = await crear_usuario()
        fecha = datetime.now(UTC) - timedelta(days=1)
        await _historial(db, persona, 9, fecha)
        await _historial(db, persona, 2, fecha + timedelta(hours=1))
        await _historial(db, persona, 2, fecha - timedelta(hours=1))
        db.add_all(
            UsuarioHistorialCambios(
                usuario_id=persona.id, cambios={"telefono": ["1", str(n)]}, created_at=fecha
            )
            for n in range(4)
        )
        db.add_all(
            ParametroGlobalHistorial(
                clave="prestamo.general.max_dias", valor_anterior=4, valor_nuevo=n, version=n,
                created_at=fecha,
            )
            for n in range(5, 9)
        )
        await db.commit()


        todos = await _recorrer(client, titular, limit=limit)

        assert len(todos) == 21
        tipos = [i["tipo"] for i in todos]
        assert (tipos.count("CUENTA_ESTADO"), tipos.count("CUENTA_EDICION")) == (13, 4)
        assert sorted(i["resumen"] for i in todos if i["tipo"] == "PARAMETRO") == [
            f"Cambió el valor de 4 a {n} (días)." for n in range(5, 9)
        ]
        orden = [(i["fecha"], i["tipo"]) for i in todos]
        assert orden == sorted(orden, reverse=True)

    async def test_un_movimiento_nuevo_no_corre_las_paginas(self, client, db, crear_usuario, admins):
        titular, persona = admins[2], await crear_usuario()
        ahora = datetime.now(UTC)
        for n in range(1, 5):
            await _historial(db, persona, 1, ahora - timedelta(hours=n))
        rango = _rango()
        primera = await _pedir(client, titular, limit=2, **rango)
        await _historial(db, persona, 1, ahora)
        segunda = await _pedir(client, titular, limit=2, antes_de=primera["siguiente"], **rango)
        fechas = [i["fecha"] for i in primera["items"] + segunda["items"]]
        assert len(set(fechas)) == 4
        assert segunda["siguiente"] is None

    async def test_limite_de_pagina(self, client, db, crear_usuario, admins):
        await _historial(db, await crear_usuario(), 60, datetime.now(UTC))
        assert len(await _items(client, admins[2])) == 50
        for limit in (0, 201):
            r = await client.get(
                MOVIMIENTOS, params={**_rango(), "limit": limit}, headers=auth(admins[2])
            )
            assert r.status_code == 422


class TestPrivacidad:  # RN-133, NFR-36
    async def test_una_edicion_muestra_el_campo_y_no_el_valor(  # AC-185
        self, client, crear_usuario, admins
    ):
        sur = admins[0]
        lucia = await crear_usuario(email="anterior@untdf.edu.ar")
        r = await client.patch(
            f"/api/v1/users/{lucia.id}",
            json={"email": "nuevo@untdf.edu.ar", "telefono": "+54 2901 555123", "dni": "38111222"},
            headers=auth(sur),
        )
        assert r.status_code == 200, r.text

        r = await client.get(MOVIMIENTOS, params=_rango(), headers=auth(sur))

        [item] = r.json()["items"]
        assert item["resumen"] == "Editó los datos: DNI, email, teléfono."
        for dato in ("anterior@", "nuevo@", "555123", "38111222"):
            assert dato not in r.text

    async def test_contrasena_foto_rol_y_sede(self, client, db, crear_usuario, admins):
        persona = await crear_usuario()
        for cambios in (
            {"password": ["***", "***"]},
            {"foto_id": [None, "6f0c"]},
            {"rol": ["ESTUDIANTE", "DOCENTE"], "sede": ["Río Grande", "Ushuaia"]},
        ):
            db.add(UsuarioHistorialCambios(usuario_id=persona.id, cambios=cambios))
            await db.commit()
        assert [i["resumen"] for i in await _items(client, admins[2])] == [
            "Editó los datos: rol, sede.",
            "Editó los datos: foto.",
            "Editó los datos: contraseña.",
        ]

    async def test_el_correo_de_contacto_no_muestra_el_valor(self, client, admins):
        r = await client.put(
            "/api/v1/config/parametros/contacto.ushuaia.email",
            json={"valor": "laboratorio@untdf.edu.ar", "version": 1},
            headers=auth(admins[2]),
        )
        assert r.status_code == 200, r.text
        r = await client.get(MOVIMIENTOS, params=_rango(), headers=auth(admins[2]))
        [item] = r.json()["items"]
        assert item["afectado"] == "contacto.ushuaia.email"
        assert item["resumen"] == "Cambió el valor."
        assert "laboratorio@" not in r.text


def _orden(n: int = 1, *, sede: SedeEnum = U, fecha: datetime | None = None) -> Movimiento:
    return Movimiento(
        fecha=fecha or datetime.now(UTC), tipo=T.ORDEN, sede=sede, actor_id=None,
        afectado=f"Orden N° {n}", resumen="Aprobó la orden.", referencia=("loans", n), clave_orden=n,
    )


class TestFuentesAjenas:  # RN-134, EC-80
    async def test_faltan_loans_y_spaces(  # AC-186
        self, client, db, crear_usuario, admins, monkeypatch
    ):
        for modulo in (fuentes.loans_service, fuentes.spaces_service):
            monkeypatch.delattr(modulo, "movimientos", raising=False)
        await _historial(db, await crear_usuario(), 1, datetime.now(UTC))
        pagina = await _pedir(client, admins[0])
        assert len(pagina["items"]) == 1
        assert pagina["fuentes_pendientes"] == ["loans", "spaces"]
        # Con un filtro de tipo sólo se avisa de las fuentes que podrían aportar ese tipo.
        assert (await _pedir(client, admins[0], tipo="RESERVA"))["fuentes_pendientes"] == ["spaces"]
        assert (await _pedir(client, admins[0], tipo="CUENTA_ESTADO"))["fuentes_pendientes"] == []

    async def test_aparecen_solas_cuando_el_modulo_las_expone(self, client, admins, monkeypatch):
        """Z-02: sin cambios en ``audit``. La fuente recibe el contrato de §6.2."""
        recibido: dict = {}

        async def movimientos(
            db, *, sedes, desde, hasta, persona_id=None, antes_de=None, limite=50
        ) -> list[Movimiento]:
            recibido.update(sedes=sedes, persona_id=persona_id, antes_de=antes_de)
            return [_orden(7)]

        monkeypatch.setattr(fuentes.loans_service, "movimientos", movimientos, raising=False)
        monkeypatch.delattr(fuentes.spaces_service, "movimientos", raising=False)

        pagina = await _pedir(client, admins[0], persona_id=3)

        assert pagina["fuentes_pendientes"] == ["spaces"]
        [item] = pagina["items"]
        assert (item["tipo"], item["afectado"]) == ("ORDEN", "Orden N° 7")
        assert item["referencia"] == {"modulo": "loans", "id": 7}
        assert recibido == {"sedes": [U], "persona_id": 3, "antes_de": None}

    async def test_un_error_de_la_fuente_no_se_oculta(self, client, admins, monkeypatch):  # EC-80
        async def movimientos(db, **_):
            raise RuntimeError("falla de loans")

        monkeypatch.setattr(fuentes.loans_service, "movimientos", movimientos, raising=False)
        with pytest.raises(RuntimeError, match="falla de loans"):
            await client.get(MOVIMIENTOS, params=_rango(), headers=auth(admins[2]))


class TestCsv:  # RN-136
    async def _leer(self, client, actor, **params) -> list[dict[str, str]]:
        r = await client.get(CSV, params={**_rango(), **params}, headers=auth(actor))
        assert r.status_code == 200, r.text
        assert r.headers["content-type"] == "text/csv; charset=utf-8"
        assert r.headers["content-disposition"].startswith('attachment; filename="auditoria_')
        assert r.content.startswith(b"\xef\xbb\xbf")  # BOM, para Excel
        return list(csv.DictReader(io.StringIO(r.content.decode("utf-8-sig")), delimiter=";"))

    async def test_respeta_filtro_y_jurisdiccion(self, client, db, crear_usuario, admins):  # AC-187
        sur, _, titular = admins
        fecha = datetime(2026, 12, 1, 2, 30, tzinfo=UTC)
        rango = {"desde": "2026-11-30T00:00:00Z", "hasta": "2026-12-02T00:00:00Z"}
        lucia = await crear_usuario(nombre="Lucía", apellido="Pérez")
        await _historial(db, lucia, 1, fecha, actor_id=titular.id)
        await _historial(db, await crear_usuario(sede=RG), 1, fecha)

        [fila] = await self._leer(client, sur, **rango)

        assert fila == {
            "Fecha": "2026-11-30 23:30:00",  # hora del laboratorio
            "Tipo": "Estado de cuenta",
            "Sede": "Ushuaia",
            "Actor": "Natalia Titular",
            "Afectado": "Lucía Pérez",
            "Resumen": "Dio de baja la cuenta.",
        }
        assert len(await self._leer(client, titular, **rango)) == 2
        assert await self._leer(client, titular, **rango, tipo="PARAMETRO") == []

    async def test_tope_de_filas(  # AC-187, D-10
        self, client, db, crear_usuario, admins, monkeypatch
    ):
        assert audit_csv.MAX_FILAS == 10_000
        monkeypatch.setattr(audit_csv, "MAX_FILAS", 5)
        monkeypatch.setattr(audit_csv, "FILAS_POR_CONSULTA", 2)
        persona = await crear_usuario()
        for n in range(8):
            await _historial(db, persona, 1, datetime.now(UTC) - timedelta(hours=n))
        filas = await self._leer(client, admins[2])
        assert len(filas) == 5
        assert [f["Fecha"] for f in filas] == sorted((f["Fecha"] for f in filas), reverse=True)

    async def test_no_exporta_formulas(self, client, db, crear_usuario, admins):
        """Un nombre lo escribe cualquiera al registrarse: Excel no lo puede ejecutar."""
        await _historial(
            db, await crear_usuario(nombre="=HYPERLINK(1)", apellido="X"), 1, datetime.now(UTC)
        )
        [fila] = await self._leer(client, admins[2])
        assert fila["Afectado"] == "'=HYPERLINK(1) X"
        assert fila["Actor"] == "Sistema"


class TestSanciones:  # AC-188, SPEC-13 Fase A
    async def test_llamados_faltas_y_suspension(self, client, crear_usuario, admins):
        sur, norte, _ = admins
        lucia = await crear_usuario(nombre="Lucía", apellido="Pérez")
        base = f"/api/v1/users/{lucia.id}"
        h = auth(sur)

        async def mandar(metodo: str, ruta: str, motivo: str) -> dict:
            r = await client.request(metodo, base + ruta, json={"motivo": motivo}, headers=h)
            assert r.status_code in (200, 201), r.text
            return r.json()

        llamado = await mandar("POST", "/llamados", "No retiró el equipo")
        await mandar(
            "PATCH", f"/llamados/{llamado['llamado']['id']}/anulacion", "Había avisado"
        )
        falta = await mandar("POST", "/faltas", "Rompió el trípode")
        await mandar("PATCH", f"/faltas/{falta['falta']['id']}/anulacion", "Fue otra persona")
        await mandar("POST", "/faltas", "Perdió la batería")
        await mandar("POST", "/faltas", "Rompió la lente")

        items = await _items(client, sur)

        assert {i["tipo"] for i in items} == {"SANCION"}
        # La suspensión y los avisos de una misma transacción llevan fechas casi iguales.
        assert sorted(i["resumen"] for i in items) == [
            "Anuló un llamado de atención: Había avisado",
            "Anuló una falta: Fue otra persona",
            "Registró un llamado de atención: No retiró el equipo",
            "Registró una falta: Perdió la batería",
            "Registró una falta: Rompió el trípode",
            "Registró una falta: Rompió la lente",
            "Suspendió la cuenta por sanción: "
            "Suspensión automática por acumulación de faltas (USR-09).",
        ]
        assert all(i["afectado"] == "Lucía Pérez" and i["sede"] == "Ushuaia" for i in items)
        assert all(i["actor"]["nombre"] == "Victoria" for i in items)
        assert await _items(client, norte) == []

    async def test_falta_por_acumulacion_y_cursor_con_ids_repetidos(
        self, client, db, crear_usuario, admins
    ):
        """El tercer llamado crea la falta: ids iguales en tablas distintas, misma fecha."""
        sur = admins[0]
        lucia = await crear_usuario()
        for n in range(3):
            r = await client.post(
                f"/api/v1/users/{lucia.id}/llamados", json={"motivo": f"Demora {n}"},
                headers=auth(sur),
            )
            assert r.status_code == 201, r.text
        await db.execute(text("UPDATE llamados_atencion SET creado_en = '2026-12-01T12:00Z'"))
        await db.execute(text("UPDATE faltas SET creada_en = '2026-12-01T12:00Z'"))
        await db.commit()
        rango = {"desde": "2026-12-01T00:00:00Z", "hasta": "2026-12-02T00:00:00Z"}

        todos = await _recorrer(client, sur, limit=1, **rango)

        assert sorted(i["resumen"] for i in todos) == [
            "Falta por acumulación de llamados de atención.",
            "Registró un llamado de atención: Demora 0",
            "Registró un llamado de atención: Demora 1",
            "Registró un llamado de atención: Demora 2",
        ]


class TestDelegaciones:  # AC-188, SPEC-13 Fase B
    async def test_inicio_y_cada_fin(self, client, db, admins):
        sur, norte, titular = admins
        inicio = datetime(2026, 12, 1, 12, tzinfo=UTC)
        for delegado, motivo_fin, actor, horas in (
            (sur, "REVOCADA", titular.id, 1),
            (norte, "VENCIDA", None, 2),
            (sur, "CUENTA_INACTIVA", titular.id, 3),
        ):
            db.add(
                DelegacionSuperadmin(
                    delegante_id=titular.id, delegado_id=delegado.id, sede_original=U,
                    inicio_en=inicio, vence_en=inicio + timedelta(days=2),
                    finalizada_en=inicio + timedelta(hours=horas), motivo_fin=motivo_fin,
                    finalizada_por_id=actor,
                )
            )
        await db.commit()
        rango = {"desde": "2026-12-01T00:00:00Z", "hasta": "2026-12-02T00:00:00Z"}

        items = await _items(client, titular, **rango)

        assert {i["tipo"] for i in items} == {"DELEGACION"}
        assert [
            (i["afectado"], i["actor"] and i["actor"]["nombre"], i["resumen"]) for i in items[:3]
        ] == [
            ("Victoria Sur", "Natalia",
             "Terminó la delegación del rol de Superadministrador: la cuenta dejó de estar activa."),
            ("Facundo Norte", None, "Venció la delegación del rol de Superadministrador."),
            ("Victoria Sur", "Natalia", "Revocó la delegación del rol de Superadministrador."),
        ]
        assert [i["resumen"] for i in items[3:]] == [
            "Delegó el rol de Superadministrador hasta el 03/12/2026 09:00."
        ] * 3
        assert len(await _items(client, titular, persona_id=norte.id, **rango)) == 2
        assert len(await _recorrer(client, titular, limit=1, **rango)) == 6

    async def test_el_admin_local_no_las_ve(self, client, db, admins):  # RN-130
        sur, _, titular = admins
        r = await client.post(
            "/api/v1/users/delegaciones",
            json={
                "delegado_id": admins[1].id,
                "vence_en": (datetime.now(UTC) + timedelta(days=2)).isoformat(),
            },
            headers=auth(titular),
        )
        assert r.status_code == 201, r.text
        assert await _items(client, sur) == []
        assert "DELEGACION" in [i["tipo"] for i in await _items(client, titular)]


async def test_la_sede_es_la_actual_del_afectado(client, db, crear_usuario, admins):  # EC-78, Q-04
    persona = await crear_usuario(sede=U)
    await _historial(db, persona, 1, datetime.now(UTC))
    await db.execute(
        update(type(persona)).where(type(persona).id == persona.id).values(sede=RG)
    )
    await db.commit()
    sur, norte, _ = admins
    assert await _items(client, sur) == []
    [item] = await _items(client, norte)
    assert item["sede"] == "Río Grande"

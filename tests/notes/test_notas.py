"""SPEC-14 Fase A · Anotaciones privadas e internas (GLO-05).

AC-169…AC-178; RN-120…RN-127; EC-77. AC-179 (migración ``0027``) lo cubre
``tests/test_migraciones.py``.
"""

import asyncio

import pytest

from app.core.enums import RolUsuario, SedeEnum
from tests.conftest import auth

pytestmark = pytest.mark.integracion

R = RolUsuario
U, RG = SedeEnum.USHUAIA, SedeEnum.RIO_GRANDE
NOTAS = "/api/v1/notes/notas"
ETIQUETAS = "/api/v1/notes/etiquetas"


def _nota(**extra) -> dict:
    return {
        "titulo": "Trípode con la rosca gastada",
        "contenido": "El Manfrotto 190X no ajusta bien; avisar antes de prestarlo.",
        "etiquetas": ["Pañol", "#mantenimiento"],
        "visibilidad": "EQUIPO",
        **extra,
    }


async def _crear(client, actor, **extra) -> dict:
    r = await client.post(NOTAS, json=_nota(**extra), headers=auth(actor))
    assert r.status_code == 201, r.text
    return r.json()


async def _ids(client, actor, **params) -> list[int]:
    r = await client.get(NOTAS, params=params, headers=auth(actor))
    assert r.status_code == 200, r.text
    return [n["id"] for n in r.json()["items"]]


@pytest.fixture
async def admins(crear_usuario):
    """Dos administradores de Ushuaia, uno de Río Grande y un Superadministrador."""
    return (
        await crear_usuario(R.ADMIN_LOCAL, U),
        await crear_usuario(R.ADMIN_LOCAL, U),
        await crear_usuario(R.ADMIN_LOCAL, RG),
        await crear_usuario(R.SUPERADMIN),
    )


class TestVisibilidad:  # RN-122, RN-123, RN-126
    async def test_nota_del_equipo_de_la_sede(self, client, admins):  # AC-169
        ush1, ush2, _, _ = admins
        nota = await _crear(client, ush1)

        assert nota["sede"] == "Ushuaia" and nota["visibilidad"] == "EQUIPO"
        assert nota["autor"]["id"] == ush1.id and "dni" not in nota["autor"]
        assert nota["etiquetas"] == ["pañol", "mantenimiento"]
        assert nota["version"] == 1 and nota["puede_editar"] is True
        assert nota["id"] in await _ids(client, ush2)
        r = await client.get(f"{NOTAS}/{nota['id']}", headers=auth(ush2))
        assert r.status_code == 200 and r.json()["puede_editar"] is False

    async def test_admin_local_no_elige_otra_sede(self, client, admins):  # AC-169, D-06
        ush1, *_ = admins
        r = await client.post(NOTAS, json=_nota(sede="Río Grande"), headers=auth(ush1))
        assert r.status_code == 403 and r.json()["code"] == "SEDE_FUERA_DE_ALCANCE"
        assert (await _crear(client, ush1, sede="Ushuaia"))["sede"] == "Ushuaia"

    async def test_otra_sede_no_la_ve(self, client, admins):  # AC-170
        ush1, _, rg, sa = admins
        nota = await _crear(client, ush1)
        assert nota["id"] not in await _ids(client, rg)
        r = await client.get(f"{NOTAS}/{nota['id']}", headers=auth(rg))
        assert r.status_code == 404 and r.json()["code"] == "NOTA_NO_ENCONTRADA"
        assert nota["id"] in await _ids(client, sa)

    async def test_personal_no_la_ve_nadie_mas(self, client, admins):  # AC-171, D-03
        ush1, ush2, _, sa = admins
        nota = await _crear(client, ush1, visibilidad="PERSONAL")
        assert nota["sede"] is None
        for otro in (ush2, sa):
            assert nota["id"] not in await _ids(client, otro)
            r = await client.get(f"{NOTAS}/{nota['id']}", headers=auth(otro))
            assert r.status_code == 404
        assert nota["id"] in await _ids(client, ush1)

    async def test_personal_no_lleva_sede(self, client, admins):  # RN-123
        ush1, *_ = admins
        r = await client.post(
            NOTAS, json=_nota(visibilidad="PERSONAL", sede="Ushuaia"), headers=auth(ush1)
        )
        assert r.status_code == 422

    async def test_ambas_sedes(self, client, admins):  # AC-172
        ush1, _, rg, sa = admins
        nota = await _crear(client, sa, sede=None)
        assert nota["sede"] is None
        for actor in (ush1, rg):
            assert nota["id"] in await _ids(client, actor)
        de_rg = await _crear(client, sa, sede="Río Grande")
        assert de_rg["id"] not in await _ids(client, ush1)
        assert de_rg["id"] in await _ids(client, rg)


class TestContenido:  # RN-121
    @pytest.mark.parametrize(
        "cambio",
        [
            {"titulo": ""},
            {"titulo": "   "},
            {"titulo": "x" * 151},
            {"contenido": ""},
            {"contenido": "x" * 5001},
            {"etiquetas": [f"e{i}" for i in range(11)]},
            {"etiquetas": ["x" * 31]},
            {"etiquetas": ["#"]},
            {"visibilidad": "PUBLICA"},
        ],
    )
    async def test_invalido(self, client, admins, cambio):  # AC-173
        ush1, *_ = admins
        assert (await client.post(NOTAS, json=_nota(**cambio), headers=auth(ush1))).status_code == 422

    async def test_etiquetas_normalizadas(self, client, admins):  # AC-173
        ush1, *_ = admins
        nota = await _crear(client, ush1, etiquetas=[" Pañol ", "#PAÑOL", "Río Grande", "pañol"])
        assert nota["etiquetas"] == ["pañol", "río grande"]


class TestEdicion:  # RN-124
    async def test_solo_el_autor_edita(self, client, admins):  # AC-174
        ush1, ush2, rg, sa = admins
        nota = await _crear(client, ush1)
        url = f"{NOTAS}/{nota['id']}"

        r = await client.patch(
            url, json={"version": 1, "titulo": "Trípode a reparar", "etiquetas": ["Taller"]},
            headers=auth(ush1),
        )
        assert r.status_code == 200, r.text
        assert r.json()["titulo"] == "Trípode a reparar" and r.json()["version"] == 2
        assert r.json()["etiquetas"] == ["taller"]

        for otro, codigo in ((ush2, 403), (sa, 403), (rg, 404)):
            r = await client.patch(url, json={"version": 2, "titulo": "x"}, headers=auth(otro))
            assert r.status_code == codigo, (otro.id, r.text)

    async def test_version_vieja(self, client, admins):  # AC-174
        ush1, *_ = admins
        nota = await _crear(client, ush1)
        url = f"{NOTAS}/{nota['id']}"
        assert (await client.patch(url, json={"version": 1, "titulo": "A"}, headers=auth(ush1))).status_code == 200
        r = await client.patch(url, json={"version": 1, "titulo": "B"}, headers=auth(ush1))
        assert r.status_code == 409 and r.json()["code"] == "CONFLICTO_VERSION"
        assert r.json()["version_actual"] == 2

    async def test_dos_pestanas_a_la_vez(self, client, admins):  # EC-77
        ush1, *_ = admins
        nota = await _crear(client, ush1)
        url = f"{NOTAS}/{nota['id']}"
        respuestas = await asyncio.gather(
            client.patch(url, json={"version": 1, "titulo": "A"}, headers=auth(ush1)),
            client.patch(url, json={"version": 1, "titulo": "B"}, headers=auth(ush1)),
        )
        assert sorted(r.status_code for r in respuestas) == [200, 409]

    async def test_pasar_a_personal_la_oculta(self, client, admins):  # RN-124
        ush1, ush2, *_ = admins
        nota = await _crear(client, ush1)
        r = await client.patch(
            f"{NOTAS}/{nota['id']}", json={"version": 1, "visibilidad": "PERSONAL"},
            headers=auth(ush1),
        )
        assert r.status_code == 200 and r.json()["sede"] is None
        assert nota["id"] not in await _ids(client, ush2)

    async def test_superadmin_cambia_la_sede_de_su_nota(self, client, admins):  # RN-123
        _, _, rg, sa = admins
        nota = await _crear(client, sa, sede="Ushuaia")
        r = await client.patch(
            f"{NOTAS}/{nota['id']}", json={"version": 1, "sede": "Río Grande"}, headers=auth(sa)
        )
        assert r.status_code == 200 and r.json()["sede"] == "Río Grande"
        assert nota["id"] in await _ids(client, rg)


class TestArchivo:  # RN-125, D-04
    async def test_archivar_y_desarchivar(self, client, admins):  # AC-175
        ush1, ush2, *_ = admins
        nota = await _crear(client, ush1)
        url = f"{NOTAS}/{nota['id']}/archivo"

        r = await client.post(url, headers=auth(ush1))
        assert r.status_code == 200 and r.json()["archivada_en"] is not None
        assert nota["id"] not in await _ids(client, ush2)
        assert nota["id"] in await _ids(client, ush2, archivadas="true")

        r = await client.delete(url, headers=auth(ush1))
        assert r.status_code == 200 and r.json()["archivada_en"] is None
        assert nota["id"] in await _ids(client, ush2)

    async def test_superadmin_archiva_una_del_equipo(self, client, admins):  # AC-175, D-04
        ush1, ush2, _, sa = admins
        nota = await _crear(client, ush1)
        url = f"{NOTAS}/{nota['id']}/archivo"
        assert (await client.post(url, headers=auth(ush2))).status_code == 403
        assert (await client.post(url, headers=auth(sa))).status_code == 200

    async def test_personal_ajena_no_se_archiva(self, client, admins):  # RN-125
        ush1, _, _, sa = admins
        nota = await _crear(client, ush1, visibilidad="PERSONAL")
        assert (await client.post(f"{NOTAS}/{nota['id']}/archivo", headers=auth(sa))).status_code == 404


class TestBusqueda:  # A3, A4
    async def test_filtros_y_paginacion(self, client, admins):  # AC-176
        ush1, ush2, *_ = admins
        a = await _crear(client, ush1, titulo="Cámara Canon", etiquetas=["equipos"])
        b = await _crear(client, ush2, contenido="La canon 50% cargada", etiquetas=["baterías"])
        c = await _crear(client, ush1, titulo="Personal", visibilidad="PERSONAL", etiquetas=["equipos"])

        assert set(await _ids(client, ush1, q="canon")) == {a["id"], b["id"]}
        assert await _ids(client, ush1, q="50%") == [b["id"]]
        assert set(await _ids(client, ush1, etiqueta="Equipos")) == {a["id"], c["id"]}
        assert await _ids(client, ush1, visibilidad="PERSONAL") == [c["id"]]
        assert set(await _ids(client, ush1, mias="true")) == {a["id"], c["id"]}

        r = await client.get(NOTAS, params={"limit": 2}, headers=auth(ush1))
        assert r.json()["total"] == 3 and len(r.json()["items"]) == 2
        assert [n["id"] for n in r.json()["items"]] == [c["id"], b["id"]]  # más nuevas primero
        r = await client.get(NOTAS, params={"limit": 2, "offset": 2}, headers=auth(ush1))
        assert [n["id"] for n in r.json()["items"]] == [a["id"]]

    async def test_etiquetas_visibles(self, client, admins):  # AC-177, P6
        ush1, ush2, rg, _ = admins
        await _crear(client, ush1, etiquetas=["equipos", "taller"])
        await _crear(client, ush2, etiquetas=["equipos"])
        await _crear(client, ush1, visibilidad="PERSONAL", etiquetas=["secreto"])
        await _crear(client, rg, etiquetas=["otra-sede"])

        r = await client.get(ETIQUETAS, headers=auth(ush2))
        assert r.status_code == 200
        assert r.json() == [
            {"etiqueta": "equipos", "cantidad": 2},
            {"etiqueta": "taller", "cantidad": 1},
        ]


class TestPermisos:  # RN-120
    @pytest.mark.parametrize("rol", [R.ESTUDIANTE, R.DOCENTE])
    async def test_solo_administradores(self, client, crear_usuario, admins, rol):  # AC-178
        ush1, *_ = admins
        nota = await _crear(client, ush1)
        actor = await crear_usuario(rol, U)
        cabecera = auth(actor)
        for r in (
            await client.get(NOTAS, headers=cabecera),
            await client.post(NOTAS, json=_nota(), headers=cabecera),
            await client.get(f"{NOTAS}/{nota['id']}", headers=cabecera),
            await client.patch(f"{NOTAS}/{nota['id']}", json={"version": 1}, headers=cabecera),
            await client.post(f"{NOTAS}/{nota['id']}/archivo", headers=cabecera),
            await client.get(ETIQUETAS, headers=cabecera),
        ):
            assert r.status_code == 403, r.text

    async def test_sin_sesion(self, client):
        assert (await client.get(NOTAS)).status_code == 401

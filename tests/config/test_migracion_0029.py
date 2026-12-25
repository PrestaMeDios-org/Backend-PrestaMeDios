"""SPEC-09 v1.1.0 · Migración ``0029_config_contacto_general`` — AC-198 (migración), P7.4.

Sólo mueve datos: se corre de verdad sobre la base de tests, como en
``test_migracion_0017.py``. El fixture ``db`` ya siembra la clave, así que cada test
empieza por el ``downgrade``.
"""

import importlib.util
from pathlib import Path

import pytest
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from sqlalchemy import func, select

from app.core.enums import TipoParametro
from app.modules.config.models import ParametroGlobal, ParametroGlobalHistorial

pytestmark = pytest.mark.integracion

RUTA = Path(__file__).parents[2] / "alembic" / "versions" / "0029_config_contacto_general.py"
CLAVE = "contacto.general.email"


def _cargar():
    spec = importlib.util.spec_from_file_location("contacto_general_migration", RUTA)
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


M = _cargar()


async def _correr(db, paso: str) -> None:
    def _sync(conn) -> None:
        M.op = Operations(MigrationContext.configure(conn))
        getattr(M, paso)()

    conn = await db.connection()
    await conn.run_sync(_sync)
    await db.commit()
    db.expire_all()


async def test_ciclo_y_valor_inicial(db):  # AC-198, RN-139, P7.4
    total = await db.scalar(select(func.count()).select_from(ParametroGlobal))
    db.add(
        ParametroGlobalHistorial(
            clave=CLAVE, valor_anterior="", valor_nuevo="lab@example.com", version=2
        )
    )
    await db.commit()

    await _correr(db, "downgrade")
    assert await db.get(ParametroGlobal, CLAVE) is None
    assert await db.scalar(select(func.count()).select_from(ParametroGlobal)) == total - 1
    assert await db.scalar(select(func.count()).select_from(ParametroGlobalHistorial)) == 0

    await _correr(db, "upgrade")
    p = await db.get(ParametroGlobal, CLAVE)
    assert (p.tipo, p.valor, p.editable, p.version) == (TipoParametro.TEXTO, "", True, 1)
    assert await db.scalar(select(func.count()).select_from(ParametroGlobal)) == total

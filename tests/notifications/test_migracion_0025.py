"""SPEC-06 Fase C · Migración `0025_notifications_correo` — NTF-34.

El ciclo real ``upgrade`` → ``downgrade`` → ``upgrade`` y la igualdad con los modelos los
cubre ``tests/test_migraciones.py`` para todas las migraciones. Acá se verifica que el
script declare lo mismo que el modelo y que el ``CHECK`` funcione en PostgreSQL.
"""

import importlib.util
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.modules.notifications.models import Notificacion

RUTA = Path(__file__).parents[2] / "alembic" / "versions" / "0025_notifications_correo.py"


def _cargar():
    spec = importlib.util.spec_from_file_location("notifications_correo_migration", RUTA)
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


def test_columnas_y_checks_como_el_modelo():  # NTF-34
    modulo = _cargar()
    assert {c.name for c in modulo.COLUMNAS} == {
        "correo_pendiente",
        "correo_enviado_en",
        "correo_error",
        "correo_intentos",
    } <= {c.name for c in Notificacion.__table__.columns}
    del_modelo = {
        (c.name if c.name.startswith("ck_") else f"ck_notificaciones_{c.name}"): str(c.sqltext)
        for c in Notificacion.__table__.constraints
        if c.__class__.__name__ == "CheckConstraint" and "correo" in c.name
    }
    assert dict(modulo.CHECKS) == del_modelo
    assert modulo.INDICE in {i.name for i in Notificacion.__table__.indexes}


@pytest.mark.integracion
async def test_no_puede_estar_pendiente_y_enviado(db, crear_usuario):  # NTF-34
    u = await crear_usuario()
    with pytest.raises(IntegrityError, match="ck_notificaciones_correo_coherente"):
        await db.execute(
            text(
                "INSERT INTO notificaciones (usuario_id, tipo, severidad, titulo, mensaje, "
                "correo_pendiente, correo_enviado_en) VALUES (:u, 'ORDEN_APROBADA', 'NORMAL', "
                "'t', 'm', true, now())"
            ),
            {"u": u._cache_auth["id"]},
        )
    await db.rollback()

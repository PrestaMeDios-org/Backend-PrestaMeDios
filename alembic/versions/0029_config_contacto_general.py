"""config: correo de contacto general del laboratorio (SPEC-09 v1.1.0, RN-139, D-13, GLO-03)

Clave ``contacto.general.email`` en ``parametros_globales``, vacía ("sin configurar",
D-05): la carga el Superadministrador en el panel. No cambia ``GET /config/sedes``.

Va después de ``0027_notes_init`` (SPEC-14 Fase A). ``0028_audit_parametro`` (SPEC-14 Fase C,
en otra rama) también cuelga de la ``0027``: la segunda rama en entrar a ``develop`` tiene que
reencadenar su ``down_revision`` para que quede una sola cabeza (plan de SPEC-09 §9.2).

Revision ID: 0029_config_contacto_general
Revises: 0027_notes_init
Create Date: 2026-12-22
"""

import json
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0029_config_contacto_general"
down_revision: Union[str, None] = "0027_notes_init"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Copia congelada. `tests/config/test_semilla.py` la compara con la semilla.
CLAVES_NUEVAS = [
    ("contacto.general.email", "TEXTO", "",
     "Correo de contacto general del laboratorio, además del de cada sede (GLO-03). "
     "Vacío: sin configurar.",
     None, None, None),
]


def upgrade() -> None:
    insertar = sa.text(
        "INSERT INTO parametros_globales "
        "(clave, tipo, valor, descripcion, unidad, valor_min, valor_max) "
        "VALUES (:clave, CAST(:tipo AS parametro_tipo_enum), CAST(:valor AS jsonb), "
        ":descripcion, :unidad, :valor_min, :valor_max)"
    )
    bind = op.get_bind()
    for clave, tipo, valor, descripcion, unidad, vmin, vmax in CLAVES_NUEVAS:
        bind.execute(
            insertar,
            {
                "clave": clave, "tipo": tipo, "valor": json.dumps(valor),
                "descripcion": descripcion, "unidad": unidad,
                "valor_min": vmin, "valor_max": vmax,
            },
        )


def downgrade() -> None:
    # El historial de la clave se borra por ON DELETE CASCADE.
    op.get_bind().execute(
        sa.text("DELETE FROM parametros_globales WHERE clave IN :claves").bindparams(
            sa.bindparam("claves", expanding=True)
        ),
        {"claves": [c[0] for c in CLAVES_NUEVAS]},
    )

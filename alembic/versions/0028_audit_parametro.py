"""config: rango máximo de una consulta de la auditoría (SPEC-14 §6.1 RN-135, Fase C, USR-08)

Clave ``auditoria.max_dias_consulta`` en ``parametros_globales``. Sin tablas: la auditoría une
los historiales que ya guarda cada módulo (RN-132, D-07).

Revision ID: 0028_audit_parametro
Revises: 0027_notes_init
Create Date: 2026-12-24
"""

import json
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0028_audit_parametro"
down_revision: Union[str, None] = "0027_notes_init"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Copia congelada. `tests/config/test_semilla.py` la compara con la semilla.
CLAVES_NUEVAS = [
    ("auditoria.max_dias_consulta", "ENTERO", 90,
     "Rango máximo de fechas de una consulta de la auditoría (USR-08).",
     "días", 1, 366),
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
    op.get_bind().execute(
        sa.text("DELETE FROM parametros_globales WHERE clave IN :claves").bindparams(
            sa.bindparam("claves", expanding=True)
        ),
        {"claves": [c[0] for c in CLAVES_NUEVAS]},
    )

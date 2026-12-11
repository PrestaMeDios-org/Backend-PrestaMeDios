"""notifications: bandeja de salida del correo (SPEC-06 Fase C, §6.4.3 y §7)

En ``notificaciones``:

- ``correo_pendiente``: el aviso se pidió también por correo y todavía no salió (RN-N15).
- ``correo_enviado_en``, ``correo_error`` y ``correo_intentos``: resultado del envío que
  hace ``python -m app.modules.notifications.cli enviar-correos`` (RN-N18).
- ``CHECK`` ``correo_coherente`` y ``correo_intentos_no_negativos`` (P7.1).
- Índice parcial ``ix_notificaciones_correo_pendiente``: el comando sólo recorre las
  pendientes, críticas primero.

Las filas existentes quedan sin correo pendiente. La 0023 y la 0024 están reservadas por
SPEC-12 y SPEC-13; ``down_revision`` apunta a la cabeza real de ``develop`` al
implementar y se verifica con ``alembic heads`` antes de mergear (plan §8.1).

Revision ID: 0025_notifications_correo
Revises: 0022_loans_ciclo_entrega
Create Date: 2026-12-08
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0025_notifications_correo"
down_revision: Union[str, None] = "0022_loans_ciclo_entrega"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLA = "notificaciones"
INDICE = "ix_notificaciones_correo_pendiente"

COLUMNAS: tuple[sa.Column, ...] = (
    sa.Column("correo_pendiente", sa.Boolean(), nullable=False, server_default=sa.false()),
    sa.Column("correo_enviado_en", sa.DateTime(timezone=True), nullable=True),
    sa.Column("correo_error", sa.String(300), nullable=True),
    sa.Column("correo_intentos", sa.SmallInteger(), nullable=False, server_default=sa.text("0")),
)

# SQL directo para los CHECK: con `op.create_check_constraint` la NAMING_CONVENTION
# volvería a prefijar el nombre (hallazgo de la migración 0010).
CHECKS: tuple[tuple[str, str], ...] = (
    ("ck_notificaciones_correo_coherente", "NOT (correo_pendiente AND correo_enviado_en IS NOT NULL)"),
    ("ck_notificaciones_correo_intentos_no_negativos", "correo_intentos >= 0"),
)


def upgrade() -> None:
    for columna in COLUMNAS:
        op.add_column(TABLA, columna)
    for nombre, condicion in CHECKS:
        op.execute(f"ALTER TABLE {TABLA} ADD CONSTRAINT {nombre} CHECK ({condicion})")
    op.create_index(
        INDICE,
        TABLA,
        ["severidad", "creada_en"],
        postgresql_where=sa.text("correo_pendiente"),
    )


def downgrade() -> None:
    op.drop_index(INDICE, table_name=TABLA)
    for nombre, _ in reversed(CHECKS):
        op.execute(f"ALTER TABLE {TABLA} DROP CONSTRAINT {nombre}")
    for columna in reversed(COLUMNAS):
        op.drop_column(TABLA, columna.name)

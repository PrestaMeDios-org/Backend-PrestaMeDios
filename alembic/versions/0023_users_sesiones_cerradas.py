"""users: sesiones cerradas en el servidor (SPEC-12 §5.2, Fase B)

- ``sesiones_cerradas``: el ``sid`` de cada sesión cerrada con ``POST /auth/logout``
  (RN-94), hasta que vence (``vence_en``, RN-95). Sin datos que mover.

``down_revision`` es la cabeza de ``develop`` al abrir el PR (plan §8): la ``0025`` de
SPEC-06 Fase C se mergeó antes, así que esta va después aunque el número sea menor.

Revision ID: 0023_users_sesiones_cerradas
Revises: 0025_notifications_correo
Create Date: 2026-12-07
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0023_users_sesiones_cerradas"
down_revision: Union[str, None] = "0025_notifications_correo"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "sesiones_cerradas",
        sa.Column("sid", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("usuario_id", sa.Integer(), nullable=False),
        sa.Column(
            "cerrada_en", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("vence_en", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("sid", name="pk_sesiones_cerradas"),
        sa.ForeignKeyConstraint(
            ["usuario_id"],
            ["usuarios.id"],
            name="fk_sesiones_cerradas_usuario_id_usuarios",
            ondelete="CASCADE",
        ),
    )
    op.create_index("ix_sesiones_cerradas_usuario_id", "sesiones_cerradas", ["usuario_id"])
    op.create_index("ix_sesiones_cerradas_vence_en", "sesiones_cerradas", ["vence_en"])


def downgrade() -> None:
    op.drop_table("sesiones_cerradas")

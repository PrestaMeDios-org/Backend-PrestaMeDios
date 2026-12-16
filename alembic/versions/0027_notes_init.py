"""notes: anotaciones privadas e internas de los administradores (SPEC-14 §4.2, Fase A, GLO-05)

- ``notas``: título, contenido, etiquetas (``varchar(30)[]``, índice GIN), visibilidad
  ``PERSONAL``/``EQUIPO`` (``nota_visibilidad_enum``), sede (sólo del equipo; nula = ambas),
  ``version`` para el bloqueo optimista (RN-124) y archivo en lugar de borrado (RN-125).

Los ``CHECK`` van en SQL directo (DT-26). ``sede_enum`` ya existe.

Revision ID: 0027_notes_init
Revises: 0026_users_delegacion
Create Date: 2026-12-15
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0027_notes_init"
down_revision: Union[str, None] = "0026_users_delegacion"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

VISIBILIDAD = postgresql.ENUM("PERSONAL", "EQUIPO", name="nota_visibilidad_enum")

CHECKS: tuple[tuple[str, str], ...] = (
    ("ck_notas_titulo_no_vacio", "length(btrim(titulo)) > 0"),
    ("ck_notas_contenido_no_vacio", "length(btrim(contenido)) > 0"),
    ("ck_notas_etiquetas_maximo", "cardinality(etiquetas) <= 10"),
    ("ck_notas_sede_solo_equipo", "visibilidad = 'EQUIPO' OR sede IS NULL"),
    ("ck_notas_archivo_coherente", "(archivada_en IS NULL) = (archivada_por_id IS NULL)"),
    ("ck_notas_version_positiva", "version >= 1"),
)


def upgrade() -> None:
    VISIBILIDAD.create(op.get_bind())
    op.create_table(
        "notas",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("autor_id", sa.Integer(), nullable=False),
        sa.Column("titulo", sa.String(150), nullable=False),
        sa.Column("contenido", sa.String(5000), nullable=False),
        sa.Column(
            "etiquetas", postgresql.ARRAY(sa.String(30)), nullable=False,
            server_default=sa.text("'{}'"),
        ),
        sa.Column(
            "visibilidad",
            postgresql.ENUM(name="nota_visibilidad_enum", create_type=False),
            nullable=False,
        ),
        sa.Column("sede", postgresql.ENUM(name="sede_enum", create_type=False), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("archivada_en", sa.DateTime(timezone=True), nullable=True),
        sa.Column("archivada_por_id", sa.Integer(), nullable=True),
        sa.Column(
            "creada_en", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "actualizada_en", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.func.now(),
        ),
        sa.PrimaryKeyConstraint("id", name="pk_notas"),
        sa.ForeignKeyConstraint(
            ["autor_id"], ["usuarios.id"], name="fk_notas_autor_id_usuarios", ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["archivada_por_id"], ["usuarios.id"],
            name="fk_notas_archivada_por_id_usuarios", ondelete="RESTRICT",
        ),
    )
    op.create_index("ix_notas_autor_id_archivada_en", "notas", ["autor_id", "archivada_en"])
    op.create_index(
        "ix_notas_visibilidad_sede_archivada_en", "notas", ["visibilidad", "sede", "archivada_en"]
    )
    op.create_index("ix_notas_etiquetas", "notas", ["etiquetas"], postgresql_using="gin")
    for nombre, condicion in CHECKS:
        op.execute(f"ALTER TABLE notas ADD CONSTRAINT {nombre} CHECK ({condicion})")


def downgrade() -> None:
    op.drop_table("notas")
    VISIBILIDAD.drop(op.get_bind())

"""users: delegación temporal del rol de Superadministrador (SPEC-13 §6.2, Fase B, GLO-01)

- ``delegaciones_superadmin``: historial de delegaciones con índices únicos parciales
  (una activa por delegado y una por titular, D-09) y ``CHECK`` de coherencia del fin.
- ``usuarios.delegacion_vence_en``: copia de ``vence_en`` en el delegado (NFR-29), con
  ``CHECK (delegacion_vence_en IS NULL OR rol = 'SUPERADMIN')``.
- Clave ``delegacion.max_dias`` en ``parametros_globales`` (RN-115, Q-07).

Es la ``0026`` y no la ``0025`` que preveía el plan: esa la tomó SPEC-06 Fase C. Los
``CHECK`` van en SQL directo (DT-26).

Revision ID: 0026_users_delegacion
Revises: 0024_users_sanciones
Create Date: 2026-12-12
"""

import json
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0026_users_delegacion"
down_revision: Union[str, None] = "0024_users_sanciones"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Copia congelada (SPEC-13 §4). `tests/config/test_semilla.py` la compara con la semilla.
CLAVES_NUEVAS = [
    ("delegacion.max_dias", "ENTERO", 60,
     "Duración máxima de una delegación del rol de Superadministrador (GLO-01).",
     "días", 1, 180),
]

CHECKS: tuple[tuple[str, str, str], ...] = (
    (
        "delegaciones_superadmin",
        "ck_delegaciones_superadmin_vencimiento_posterior",
        "vence_en > inicio_en",
    ),
    (
        "delegaciones_superadmin",
        "ck_delegaciones_superadmin_fin_coherente",
        "(finalizada_en IS NULL AND motivo_fin IS NULL AND finalizada_por_id IS NULL) OR "
        "(finalizada_en IS NOT NULL AND motivo_fin IN ('VENCIDA', 'REVOCADA', 'CUENTA_INACTIVA'))",
    ),
    (
        "usuarios",
        "ck_usuarios_delegacion_coherente",
        "delegacion_vence_en IS NULL OR rol = 'SUPERADMIN'",
    ),
)


def upgrade() -> None:
    op.create_table(
        "delegaciones_superadmin",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("delegante_id", sa.Integer(), nullable=False),
        sa.Column("delegado_id", sa.Integer(), nullable=False),
        sa.Column(
            "sede_original",
            postgresql.ENUM(name="sede_enum", create_type=False),
            nullable=False,
        ),
        sa.Column("motivo", sa.String(300), nullable=True),
        sa.Column(
            "inicio_en", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("vence_en", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finalizada_en", sa.DateTime(timezone=True), nullable=True),
        sa.Column("motivo_fin", sa.String(20), nullable=True),
        sa.Column("finalizada_por_id", sa.Integer(), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_delegaciones_superadmin"),
        sa.ForeignKeyConstraint(
            ["delegante_id"], ["usuarios.id"],
            name="fk_delegaciones_superadmin_delegante_id_usuarios", ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["delegado_id"], ["usuarios.id"],
            name="fk_delegaciones_superadmin_delegado_id_usuarios", ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["finalizada_por_id"], ["usuarios.id"],
            name="fk_delegaciones_superadmin_finalizada_por_id_usuarios", ondelete="RESTRICT",
        ),
    )
    for nombre, columna in (
        ("uq_delegaciones_superadmin_delegado_activa", "delegado_id"),
        ("uq_delegaciones_superadmin_delegante_activa", "delegante_id"),
    ):
        op.create_index(
            nombre, "delegaciones_superadmin", [columna], unique=True,
            postgresql_where=sa.text("finalizada_en IS NULL"),
        )
    op.add_column(
        "usuarios", sa.Column("delegacion_vence_en", sa.DateTime(timezone=True), nullable=True)
    )
    for tabla, nombre, condicion in CHECKS:
        op.execute(f"ALTER TABLE {tabla} ADD CONSTRAINT {nombre} CHECK ({condicion})")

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
    op.execute("ALTER TABLE usuarios DROP CONSTRAINT ck_usuarios_delegacion_coherente")
    op.drop_column("usuarios", "delegacion_vence_en")
    op.drop_table("delegaciones_superadmin")

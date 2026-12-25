"""config: calendario de días no hábiles por sede (SPEC-15 §3, GLO-03, PRE-06)

- ``dias_no_habiles``: feriados, asuetos y cierres, por sede o para las dos (sede nula). No se
  borran: se anulan (RN-144). Dos registros activos iguales no conviven, tampoco con sede nula
  (``NULLS NOT DISTINCT``, PostgreSQL ≥ 15).
- Clave ``atencion.fines_de_semana`` en ``parametros_globales`` (RN-140).

Los ``CHECK`` van en SQL directo (DT-26). ``sede_enum`` ya existe.

La ``0029`` (SPEC-09 v1.1.0) va por otra rama y cuelga de la ``0026``: la que entre segunda a
``develop`` reencadena su ``down_revision``.

Revision ID: 0030_config_dias_no_habiles
Revises: 0028_audit_parametro
Create Date: 2026-12-24
"""

import json
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0030_config_dias_no_habiles"
down_revision: Union[str, None] = "0028_audit_parametro"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TIPO = postgresql.ENUM("FERIADO", "ASUETO", "CIERRE", name="tipo_dia_no_habil_enum")

CHECKS: tuple[tuple[str, str], ...] = (
    ("ck_dias_no_habiles_rango_valido", "hasta >= desde AND hasta - desde < 60"),
    ("ck_dias_no_habiles_motivo_no_vacio", "length(btrim(motivo)) > 0"),
    (
        "ck_dias_no_habiles_anulacion_coherente",
        "anulado_por_id IS NULL OR anulado_en IS NOT NULL",
    ),
)

# Copia congelada. `tests/config/test_semilla.py` la compara con la semilla.
CLAVES_NUEVAS = [
    ("atencion.fines_de_semana", "BOOLEANO", False,
     "El laboratorio atiende sábados y domingos: cuentan como días hábiles (GLO-03, PRE-06).",
     None, None, None),
]


def upgrade() -> None:
    bind = op.get_bind()
    TIPO.create(bind)
    op.create_table(
        "dias_no_habiles",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column(
            "tipo", postgresql.ENUM(name="tipo_dia_no_habil_enum", create_type=False),
            nullable=False,
        ),
        sa.Column("sede", postgresql.ENUM(name="sede_enum", create_type=False), nullable=True),
        sa.Column("desde", sa.Date(), nullable=False),
        sa.Column("hasta", sa.Date(), nullable=False),
        sa.Column("motivo", sa.String(200), nullable=False),
        sa.Column("creado_por_id", sa.Integer(), nullable=True),
        sa.Column(
            "creado_en", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("anulado_por_id", sa.Integer(), nullable=True),
        sa.Column("anulado_en", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_dias_no_habiles")),
        sa.ForeignKeyConstraint(
            ["creado_por_id"], ["usuarios.id"],
            name=op.f("fk_dias_no_habiles_creado_por_id_usuarios"), ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["anulado_por_id"], ["usuarios.id"],
            name=op.f("fk_dias_no_habiles_anulado_por_id_usuarios"), ondelete="SET NULL",
        ),
    )
    for nombre, condicion in CHECKS:
        op.execute(f"ALTER TABLE dias_no_habiles ADD CONSTRAINT {nombre} CHECK ({condicion})")
    op.create_index(
        "ix_dias_no_habiles_vigentes", "dias_no_habiles", ["desde", "hasta"],
        postgresql_where=sa.text("anulado_en IS NULL"),
    )
    op.create_index(
        "uq_dias_no_habiles_vigente", "dias_no_habiles", ["tipo", "sede", "desde", "hasta"],
        unique=True, postgresql_where=sa.text("anulado_en IS NULL"),
        postgresql_nulls_not_distinct=True,
    )

    insertar = sa.text(
        "INSERT INTO parametros_globales "
        "(clave, tipo, valor, descripcion, unidad, valor_min, valor_max) "
        "VALUES (:clave, CAST(:tipo AS parametro_tipo_enum), CAST(:valor AS jsonb), "
        ":descripcion, :unidad, :valor_min, :valor_max)"
    )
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
    bind = op.get_bind()
    bind.execute(
        sa.text("DELETE FROM parametros_globales WHERE clave = ANY(:claves)"),
        {"claves": [fila[0] for fila in CLAVES_NUEVAS]},
    )
    op.drop_table("dias_no_habiles")
    TIPO.drop(bind)

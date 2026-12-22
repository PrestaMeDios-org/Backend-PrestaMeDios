"""users: llamados de atención, faltas y parámetros de sanciones (SPEC-13 §4 y §5.2, Fase A)

- ``faltas`` y ``llamados_atencion`` (USR-09): ``ON DELETE RESTRICT`` hacia ``usuarios``
  (RN-111), ``CHECK`` de coherencia de la anulación e índices parciales de pendientes y
  vigentes. Una falta con ``motivo`` es directa (rotura o pérdida, RN-137).
- ``usuarios_historial_estado.origen``: ``'USR-09'`` en las suspensiones por sanción (D-02).
- Claves ``sanciones.*`` en ``parametros_globales`` (GLO-03, RN-108).

Los ``CHECK`` van en SQL directo: con ``op.create_check_constraint`` la
``NAMING_CONVENTION`` volvería a prefijar el nombre (DT-26).

Revision ID: 0024_users_sanciones
Revises: 0023_users_sesiones_cerradas
Create Date: 2026-12-11
"""

import json
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0024_users_sanciones"
down_revision: Union[str, None] = "0023_users_sesiones_cerradas"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Copia congelada (SPEC-13 §4): (clave, tipo, valor, descripcion, unidad, valor_min,
# valor_max). `tests/config/test_semilla.py` la compara con `PARAMETROS_SEMILLA`.
CLAVES_NUEVAS = [
    ("sanciones.llamados_por_falta", "ENTERO", 3,
     "Llamados de atención pendientes que se convierten en una falta (USR-09, ADR-022 d).",
     "llamados", 1, 10),
    ("sanciones.faltas_para_suspension", "ENTERO", 2,
     "Faltas vigentes que suspenden la cuenta automáticamente (USR-09, ADR-022 d).",
     "faltas", 1, 10),
    ("sanciones.dias_suspension", "ENTERO", 30,
     "Duración de una suspensión por sanción, decidida o automática (USR-09).",
     "días", 1, 180),
]

CHECKS: tuple[tuple[str, str, str], ...] = (
    ("llamados_atencion", "ck_llamados_atencion_motivo_no_vacio", "length(btrim(motivo)) > 0"),
    (
        "llamados_atencion",
        "ck_llamados_atencion_anulacion_coherente",
        "(anulado_en IS NULL AND anulado_por_id IS NULL AND motivo_anulacion IS NULL) OR "
        "(anulado_en IS NOT NULL AND anulado_por_id IS NOT NULL "
        "AND motivo_anulacion IS NOT NULL)",
    ),
    (
        "llamados_atencion",
        "ck_llamados_atencion_anulado_sin_falta",
        "anulado_en IS NULL OR falta_id IS NULL",
    ),
    (
        "faltas",
        "ck_faltas_motivo_no_vacio",
        "motivo IS NULL OR length(btrim(motivo)) > 0",
    ),
    (
        "faltas",
        "ck_faltas_anulacion_coherente",
        "(anulada_en IS NULL AND anulada_por_id IS NULL AND motivo_anulacion IS NULL) OR "
        "(anulada_en IS NOT NULL AND anulada_por_id IS NOT NULL "
        "AND motivo_anulacion IS NOT NULL)",
    ),
    (
        "faltas",
        "ck_faltas_anulada_directa_sin_usar",
        "anulada_en IS NULL OR (motivo IS NOT NULL AND usada_en_suspension_en IS NULL)",
    ),
    (
        "usuarios_historial_estado",
        "ck_usuarios_historial_estado_origen_valido",
        "origen IS NULL OR origen = 'USR-09'",
    ),
)


def upgrade() -> None:
    op.create_table(
        "faltas",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("usuario_id", sa.Integer(), nullable=False),
        sa.Column("usada_en_suspension_en", sa.DateTime(timezone=True), nullable=True),
        sa.Column("motivo", sa.String(500), nullable=True),
        sa.Column("orden_id", sa.Integer(), nullable=True),
        sa.Column("registrado_por_id", sa.Integer(), nullable=True),
        sa.Column("anulada_en", sa.DateTime(timezone=True), nullable=True),
        sa.Column("anulada_por_id", sa.Integer(), nullable=True),
        sa.Column("motivo_anulacion", sa.String(500), nullable=True),
        sa.Column(
            "creada_en", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.PrimaryKeyConstraint("id", name="pk_faltas"),
        sa.ForeignKeyConstraint(
            ["usuario_id"], ["usuarios.id"],
            name="fk_faltas_usuario_id_usuarios", ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["registrado_por_id"], ["usuarios.id"],
            name="fk_faltas_registrado_por_id_usuarios", ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["anulada_por_id"], ["usuarios.id"],
            name="fk_faltas_anulada_por_id_usuarios", ondelete="SET NULL",
        ),
    )
    op.create_index("ix_faltas_usuario_id", "faltas", ["usuario_id"])
    op.create_index(
        "ix_faltas_vigentes", "faltas", ["usuario_id"],
        postgresql_where=sa.text("usada_en_suspension_en IS NULL AND anulada_en IS NULL"),
    )

    op.create_table(
        "llamados_atencion",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("usuario_id", sa.Integer(), nullable=False),
        sa.Column("motivo", sa.String(500), nullable=False),
        sa.Column("orden_id", sa.Integer(), nullable=True),
        sa.Column("registrado_por_id", sa.Integer(), nullable=True),
        sa.Column("falta_id", sa.BigInteger(), nullable=True),
        sa.Column("anulado_en", sa.DateTime(timezone=True), nullable=True),
        sa.Column("anulado_por_id", sa.Integer(), nullable=True),
        sa.Column("motivo_anulacion", sa.String(500), nullable=True),
        sa.Column(
            "creado_en", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.PrimaryKeyConstraint("id", name="pk_llamados_atencion"),
        sa.ForeignKeyConstraint(
            ["usuario_id"], ["usuarios.id"],
            name="fk_llamados_atencion_usuario_id_usuarios", ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["registrado_por_id"], ["usuarios.id"],
            name="fk_llamados_atencion_registrado_por_id_usuarios", ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["falta_id"], ["faltas.id"],
            name="fk_llamados_atencion_falta_id_faltas", ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["anulado_por_id"], ["usuarios.id"],
            name="fk_llamados_atencion_anulado_por_id_usuarios", ondelete="SET NULL",
        ),
    )
    op.create_index("ix_llamados_atencion_usuario_id", "llamados_atencion", ["usuario_id"])
    op.create_index(
        "ix_llamados_atencion_pendientes", "llamados_atencion", ["usuario_id"],
        postgresql_where=sa.text("falta_id IS NULL AND anulado_en IS NULL"),
    )

    op.add_column("usuarios_historial_estado", sa.Column("origen", sa.String(20), nullable=True))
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
    # El historial de las claves se borra por ON DELETE CASCADE.
    op.get_bind().execute(
        sa.text("DELETE FROM parametros_globales WHERE clave IN :claves").bindparams(
            sa.bindparam("claves", expanding=True)
        ),
        {"claves": [c[0] for c in CLAVES_NUEVAS]},
    )
    op.execute(
        "ALTER TABLE usuarios_historial_estado "
        "DROP CONSTRAINT ck_usuarios_historial_estado_origen_valido"
    )
    op.drop_column("usuarios_historial_estado", "origen")
    op.drop_table("llamados_atencion")
    op.drop_table("faltas")

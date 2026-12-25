"""Modelo del módulo ``notes`` (GLO-05, SPEC-14 §4.2).

Una nota es personal (sólo su autor) o del equipo (los administradores con jurisdicción
sobre su sede; sede nula = ambas). No hay borrado físico: se archiva (RN-125, P7).
"""

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    String,
    func,
    text,
)
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from app.core.enums import SedeEnum, enum_values
from app.database import Base
from app.modules.notes.enums import VisibilidadNota
from app.modules.users.models import SEDE_ENUM_COMPARTIDO

VISIBILIDAD_NOTA_ENUM = SAEnum(
    VisibilidadNota, values_callable=enum_values, name="nota_visibilidad_enum"
)

MAX_ETIQUETAS = 10


class Nota(Base):
    """Nota interna de un administrador (GLO-05, RN-120…RN-127)."""

    __tablename__ = "notas"
    __table_args__ = (
        CheckConstraint("length(btrim(titulo)) > 0", name="titulo_no_vacio"),
        CheckConstraint("length(btrim(contenido)) > 0", name="contenido_no_vacio"),
        CheckConstraint(f"cardinality(etiquetas) <= {MAX_ETIQUETAS}", name="etiquetas_maximo"),
        CheckConstraint("visibilidad = 'EQUIPO' OR sede IS NULL", name="sede_solo_equipo"),
        CheckConstraint(
            "(archivada_en IS NULL) = (archivada_por_id IS NULL)", name="archivo_coherente"
        ),
        CheckConstraint("version >= 1", name="version_positiva"),
        Index("ix_notas_autor_id_archivada_en", "autor_id", "archivada_en"),
        Index("ix_notas_visibilidad_sede_archivada_en", "visibilidad", "sede", "archivada_en"),
        Index("ix_notas_etiquetas", "etiquetas", postgresql_using="gin"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=False), primary_key=True)
    autor_id: Mapped[int] = mapped_column(ForeignKey("usuarios.id", ondelete="RESTRICT"))
    titulo: Mapped[str] = mapped_column(String(150))
    contenido: Mapped[str] = mapped_column(String(5000))
    etiquetas: Mapped[list[str]] = mapped_column(
        ARRAY(String(30)), default=list, server_default=text("'{}'")
    )
    visibilidad: Mapped[VisibilidadNota] = mapped_column(VISIBILIDAD_NOTA_ENUM)
    sede: Mapped[SedeEnum | None] = mapped_column(SEDE_ENUM_COMPARTIDO)
    version: Mapped[int] = mapped_column(Integer, default=1, server_default=text("1"))
    archivada_en: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    archivada_por_id: Mapped[int | None] = mapped_column(
        ForeignKey("usuarios.id", ondelete="RESTRICT")
    )
    creada_en: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    actualizada_en: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

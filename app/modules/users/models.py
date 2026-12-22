"""Modelos ORM del módulo `users` (SPEC-01 §4.2, §4.3).

Tablas: ``usuarios``, ``usuarios_historial_estado``, ``usuarios_historial_cambios``,
para USR-02, ``tokens_recuperacion`` e ``intentos_recuperacion`` (SPEC-03 §5.2) y
``sesiones_cerradas`` (SPEC-12 §5.2); ``llamados_atencion`` y ``faltas`` (USR-09, SPEC-13 §5.2);
``delegaciones_superadmin`` (GLO-01, SPEC-13 §6.2).
No hay borrado físico
de usuarios: la baja es lógica (``INACTIVO``, RN-17).
"""

import uuid
from datetime import datetime

from sqlalchemy import (
    CHAR,
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    String,
    false,
    func,
    text,
)
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import ENUM as PGEnum
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.enums import EstadoCuenta, RolUsuario, SedeEnum, enum_values
from app.database import Base

# Registra `archivos` en la metadata: `usuarios.foto_id` la referencia (SPEC-03 §6.2).
from app.modules.files import models as _files_models  # noqa: E402, F401

ROL_USUARIO_ENUM = SAEnum(RolUsuario, values_callable=enum_values, name="rol_usuario_enum")
ESTADO_CUENTA_ENUM = SAEnum(EstadoCuenta, values_callable=enum_values, name="estado_cuenta_enum")
# `sede_enum` es compartido con `inventory.unidades_fisicas`: lo crea la
# migración de forma idempotente, por eso no se emite CREATE TYPE desde aquí.
SEDE_ENUM_COMPARTIDO = PGEnum(
    SedeEnum, values_callable=enum_values, name="sede_enum", create_type=False
)


class Usuario(Base):
    """Cuenta de usuario con rol y alcance de sede (USR-01, USR-05, GLO-01)."""

    __tablename__ = "usuarios"
    __table_args__ = (
        CheckConstraint("email = lower(email)", name="email_minusculas"),
        CheckConstraint("dni ~ '^[0-9]{7,8}$'", name="dni_numerico"),
        CheckConstraint(
            "(rol = 'SUPERADMIN' AND sede IS NULL) OR (rol <> 'SUPERADMIN' AND sede IS NOT NULL)",
            name="sede_segun_rol",
        ),
        CheckConstraint(
            "suspendido_hasta IS NULL OR estado = 'SUSPENDIDO'", name="suspension_coherente"
        ),
        CheckConstraint("token_version >= 0", name="token_version_no_negativa"),
        CheckConstraint(
            "delegacion_vence_en IS NULL OR rol = 'SUPERADMIN'", name="delegacion_coherente"
        ),
        Index("ix_usuarios_sede_rol_estado", "sede", "rol", "estado"),
        Index("ix_usuarios_estado_created_at", "estado", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, Identity(always=False), primary_key=True)
    email: Mapped[str] = mapped_column(String(254), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    nombre: Mapped[str] = mapped_column(String(100))
    apellido: Mapped[str] = mapped_column(String(100))
    dni: Mapped[str] = mapped_column(String(8), unique=True)
    telefono: Mapped[str | None] = mapped_column(String(20))
    rol: Mapped[RolUsuario] = mapped_column(ROL_USUARIO_ENUM)
    sede: Mapped[SedeEnum | None] = mapped_column(SEDE_ENUM_COMPARTIDO)
    estado: Mapped[EstadoCuenta] = mapped_column(
        ESTADO_CUENTA_ENUM,
        default=EstadoCuenta.PENDIENTE_APROBACION,
        server_default=text("'PENDIENTE_APROBACION'"),
    )
    motivo_estado: Mapped[str | None] = mapped_column(String(500))
    suspendido_hasta: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    token_version: Mapped[int] = mapped_column(default=0, server_default=text("0"))
    debe_cambiar_password: Mapped[bool] = mapped_column(default=False, server_default=false())
    ultimo_login_en: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    aprobado_por_id: Mapped[int | None] = mapped_column(
        ForeignKey("usuarios.id", ondelete="SET NULL")
    )
    aprobado_en: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # SPEC-13 §6.2: copia de `vence_en` mientras el usuario es un Superadministrador delegado,
    # para que `deps.py` compare el vencimiento sin otra consulta (NFR-29).
    delegacion_vence_en: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Foto vigente (USR-03). `use_alter`: ciclo con `archivos.propietario_id`.
    foto_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("archivos.id", ondelete="SET NULL", use_alter=True),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class UsuarioHistorialEstado(Base):
    """Traza inmutable de transiciones de estado de cuentas (RN-22, USR-08)."""

    __tablename__ = "usuarios_historial_estado"
    __table_args__ = (
        CheckConstraint("origen IS NULL OR origen = 'USR-09'", name="origen_valido"),
        Index(
            "ix_usuarios_historial_estado_usuario_id_created_at", "usuario_id", "created_at"
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=False), primary_key=True)
    usuario_id: Mapped[int] = mapped_column(ForeignKey("usuarios.id", ondelete="CASCADE"))
    estado_anterior: Mapped[EstadoCuenta | None] = mapped_column(ESTADO_CUENTA_ENUM)
    estado_nuevo: Mapped[EstadoCuenta] = mapped_column(ESTADO_CUENTA_ENUM)
    motivo: Mapped[str | None] = mapped_column(String(500))
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id", ondelete="SET NULL"))
    # SPEC-13 D-02: ``'USR-09'`` distingue una suspensión por sanción de una administrativa.
    origen: Mapped[str | None] = mapped_column(String(20))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class UsuarioHistorialCambios(Base):
    """Traza inmutable de ediciones de perfil (SPEC-02 RN-34, USR-08).

    ``cambios`` = ``{campo: [antes, después]}``; nunca contiene contraseñas.
    """

    __tablename__ = "usuarios_historial_cambios"
    __table_args__ = (
        Index(
            "ix_usuarios_historial_cambios_usuario_id_created_at", "usuario_id", "created_at"
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=False), primary_key=True)
    usuario_id: Mapped[int] = mapped_column(ForeignKey("usuarios.id", ondelete="CASCADE"))
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id", ondelete="SET NULL"))
    cambios: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class TokenRecuperacion(Base):
    """Token de recuperación de contraseña (USR-02, SPEC-03 RN-46…RN-48).

    Se guarda sólo el SHA-256 del token, nunca el token.
    """

    __tablename__ = "tokens_recuperacion"
    __table_args__ = (
        Index("ix_tokens_recuperacion_usuario_id_usado_en", "usuario_id", "usado_en"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=False), primary_key=True)
    usuario_id: Mapped[int] = mapped_column(ForeignKey("usuarios.id", ondelete="CASCADE"))
    token_hash: Mapped[str] = mapped_column(CHAR(64), unique=True)
    expira_en: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    usado_en: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class IntentoRecuperacion(Base):
    """Solicitud de recuperación, para el límite por email y por IP (SPEC-03 RN-49).

    Guarda un HMAC del email normalizado, no el email. Sin FK: se cuenta exista o no
    la cuenta.
    """

    __tablename__ = "intentos_recuperacion"
    __table_args__ = (
        Index("ix_intentos_recuperacion_email_hash_created_at", "email_hash", "created_at"),
        Index("ix_intentos_recuperacion_ip_created_at", "ip", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=False), primary_key=True)
    email_hash: Mapped[str] = mapped_column(CHAR(64))
    ip: Mapped[str] = mapped_column(String(45))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class SesionCerrada(Base):
    """Sesión cerrada en el servidor con ``POST /auth/logout`` (SPEC-12 §5.2, RN-94…RN-96).

    Guarda el ``sid`` del token. Pasado ``vence_en`` (``auth_time`` + ``JWT_SESION_MAX_HORAS``
    + ``JWT_ACCESS_TOKEN_EXPIRE_MINUTES``, spec v1.0.3) ningún token de la sesión es válido, y
    la fila se borra en el próximo cierre (RN-95).
    """

    __tablename__ = "sesiones_cerradas"

    sid: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    usuario_id: Mapped[int] = mapped_column(
        ForeignKey("usuarios.id", ondelete="CASCADE"), index=True
    )
    cerrada_en: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    vence_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class Falta(Base):
    """Falta de un estudiante (USR-09, SPEC-13 §5.2).

    La forman ``sanciones.llamados_por_falta`` llamados (RN-101, sin ``motivo``) o la registra
    un administrador por rotura o pérdida de un equipo (falta directa, con ``motivo``,
    RN-137). Cuenta durante el año calendario en que se creó, mientras no se haya usado en
    una suspensión automática ni esté anulada (RN-102, RN-104, RN-138). ``orden_id`` no
    tiene FK: es de ``loans`` (D-03). Nunca se borra (RN-111).
    """

    __tablename__ = "faltas"
    __table_args__ = (
        CheckConstraint("motivo IS NULL OR length(btrim(motivo)) > 0", name="motivo_no_vacio"),
        CheckConstraint(
            "(anulada_en IS NULL AND anulada_por_id IS NULL AND motivo_anulacion IS NULL) OR "
            "(anulada_en IS NOT NULL AND anulada_por_id IS NOT NULL "
            "AND motivo_anulacion IS NOT NULL)",
            name="anulacion_coherente",
        ),
        CheckConstraint(
            "anulada_en IS NULL OR (motivo IS NOT NULL AND usada_en_suspension_en IS NULL)",
            name="anulada_directa_sin_usar",
        ),
        Index(
            "ix_faltas_vigentes",
            "usuario_id",
            postgresql_where=text("usada_en_suspension_en IS NULL AND anulada_en IS NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=False), primary_key=True)
    usuario_id: Mapped[int] = mapped_column(
        ForeignKey("usuarios.id", ondelete="RESTRICT"), index=True
    )
    usada_en_suspension_en: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    motivo: Mapped[str | None] = mapped_column(String(500))
    orden_id: Mapped[int | None] = mapped_column(Integer)
    registrado_por_id: Mapped[int | None] = mapped_column(
        ForeignKey("usuarios.id", ondelete="SET NULL")
    )
    anulada_en: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    anulada_por_id: Mapped[int | None] = mapped_column(
        ForeignKey("usuarios.id", ondelete="SET NULL")
    )
    motivo_anulacion: Mapped[str | None] = mapped_column(String(500))
    creada_en: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class LlamadoAtencion(Base):
    """Llamado de atención a un estudiante (USR-09, SPEC-13 §5.2).

    Pendiente mientras no esté anulado ni forme parte de una falta. ``orden_id`` no tiene
    FK: es de ``loans`` y sólo orienta (D-03). Nunca se borra (RN-111).
    """

    __tablename__ = "llamados_atencion"
    __table_args__ = (
        CheckConstraint("length(btrim(motivo)) > 0", name="motivo_no_vacio"),
        CheckConstraint(
            "(anulado_en IS NULL AND anulado_por_id IS NULL AND motivo_anulacion IS NULL) OR "
            "(anulado_en IS NOT NULL AND anulado_por_id IS NOT NULL "
            "AND motivo_anulacion IS NOT NULL)",
            name="anulacion_coherente",
        ),
        CheckConstraint("anulado_en IS NULL OR falta_id IS NULL", name="anulado_sin_falta"),
        Index(
            "ix_llamados_atencion_pendientes",
            "usuario_id",
            postgresql_where=text("falta_id IS NULL AND anulado_en IS NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=False), primary_key=True)
    usuario_id: Mapped[int] = mapped_column(
        ForeignKey("usuarios.id", ondelete="RESTRICT"), index=True
    )
    motivo: Mapped[str] = mapped_column(String(500))
    orden_id: Mapped[int | None] = mapped_column(Integer)
    registrado_por_id: Mapped[int | None] = mapped_column(
        ForeignKey("usuarios.id", ondelete="SET NULL")
    )
    falta_id: Mapped[int | None] = mapped_column(ForeignKey("faltas.id", ondelete="RESTRICT"))
    anulado_en: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    anulado_por_id: Mapped[int | None] = mapped_column(
        ForeignKey("usuarios.id", ondelete="SET NULL")
    )
    motivo_anulacion: Mapped[str | None] = mapped_column(String(500))
    creado_en: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    @property
    def estado(self) -> str:
        """``pendiente``, ``en_falta`` o ``anulado`` (RN-101, RN-106)."""
        if self.anulado_en is not None:
            return "anulado"
        return "en_falta" if self.falta_id is not None else "pendiente"


class DelegacionSuperadmin(Base):
    """Delegación temporal del rol de Superadministrador en un Administrador Local (GLO-01).

    Mientras está activa (``finalizada_en`` nulo), el delegado es ``SUPERADMIN`` sin sede en
    ``usuarios`` (D-08); al terminar vuelve a ``ADMIN_LOCAL`` con ``sede_original`` (RN-114).
    A lo sumo una activa por delegado y una por titular (D-09).
    """

    __tablename__ = "delegaciones_superadmin"
    __table_args__ = (
        CheckConstraint("vence_en > inicio_en", name="vencimiento_posterior"),
        CheckConstraint(
            "(finalizada_en IS NULL AND motivo_fin IS NULL AND finalizada_por_id IS NULL) OR "
            "(finalizada_en IS NOT NULL AND motivo_fin IN ('VENCIDA', 'REVOCADA', 'CUENTA_INACTIVA'))",
            name="fin_coherente",
        ),
        Index(
            "uq_delegaciones_superadmin_delegado_activa",
            "delegado_id",
            unique=True,
            postgresql_where=text("finalizada_en IS NULL"),
        ),
        Index(
            "uq_delegaciones_superadmin_delegante_activa",
            "delegante_id",
            unique=True,
            postgresql_where=text("finalizada_en IS NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=False), primary_key=True)
    delegante_id: Mapped[int] = mapped_column(ForeignKey("usuarios.id", ondelete="RESTRICT"))
    delegado_id: Mapped[int] = mapped_column(ForeignKey("usuarios.id", ondelete="RESTRICT"))
    sede_original: Mapped[SedeEnum] = mapped_column(SEDE_ENUM_COMPARTIDO)
    motivo: Mapped[str | None] = mapped_column(String(300))
    inicio_en: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    vence_en: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finalizada_en: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    motivo_fin: Mapped[str | None] = mapped_column(String(20))
    finalizada_por_id: Mapped[int | None] = mapped_column(
        ForeignKey("usuarios.id", ondelete="RESTRICT")
    )

    @property
    def activa(self) -> bool:
        return self.finalizada_en is None

"""Declarative base, constraint naming convention and column helpers."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

import sqlalchemy as sa
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = sa.MetaData(naming_convention=NAMING_CONVENTION)
    type_annotation_map = {datetime: sa.DateTime(timezone=True)}


def enum_type(enum_cls: type[StrEnum], name: str | None = None) -> sa.Enum:
    """VARCHAR + CHECK constraint storing enum *values* (portable, no native PG enum to migrate)."""
    return sa.Enum(
        enum_cls,
        name=name or enum_cls.__name__.lower(),
        native_enum=False,
        create_constraint=True,
        validate_strings=True,
        values_callable=lambda e: [m.value for m in e],
        length=max(len(m.value) for m in enum_cls),
    )


def pk() -> Mapped[int]:
    return mapped_column(sa.BigInteger, sa.Identity(always=False), primary_key=True)


def created_at() -> Mapped[datetime]:
    return mapped_column(sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def updated_at() -> Mapped[datetime]:
    return mapped_column(sa.DateTime(timezone=True), server_default=sa.func.now(), onupdate=sa.func.now(),
                         nullable=False)


def money(nullable: bool = False, default: int | None = 0) -> Mapped[int]:
    kw = {"server_default": sa.text(str(default))} if default is not None else {}
    return mapped_column(sa.BigInteger, nullable=nullable, **kw)


def flag(default: bool = False) -> Mapped[bool]:
    return mapped_column(sa.Boolean, nullable=False, server_default=sa.true() if default else sa.false())

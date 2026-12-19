"""Declarative SQLAlchemy 2.x base class and shared column conventions."""

from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    """Base ORM class for all Tymora database models."""

"""Shared FastAPI dependencies."""
from app.core.db import get_db
from app.services.identity import Principal, get_principal, require_admin

__all__ = ["get_db", "Principal", "get_principal", "require_admin"]

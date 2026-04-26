# Re-exports shared DDL for pytest (same as production; tests seed their own rows).
from schema_sql import SCHEMA

__all__ = ['SCHEMA']

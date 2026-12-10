"""Utilidades compartidas por los agentes de migración NoSQL."""
import re

from app.agents.schema_model import Schema
from app.db.relational import quote_ident, sandbox_connection


def load_relational_data(dialect: str, schema: Schema) -> dict:
    """Lee todas las filas reales del sandbox relacional: {tabla: [dict]}."""
    data = {}
    with sandbox_connection(dialect) as conn:
        with conn.cursor() as cur:
            for t in schema.tables:
                cur.execute(f"SELECT * FROM {quote_ident(dialect, t)}")
                names = [d[0] for d in cur.description]
                data[t] = [dict(zip(names, (_raw(v) for v in r))) for r in cur.fetchall()]
    return data


def _raw(v):
    if isinstance(v, memoryview):
        return v.tobytes()
    return v


def snake(name: str) -> str:
    s = re.sub(r"[^0-9a-zA-Z_]", "_", name).lower()
    return s if not s[:1].isdigit() else "t_" + s


def pascal(name: str) -> str:
    return "".join(p.capitalize() for p in re.split(r"[^0-9a-zA-Z]+", name) if p) or "Entidad"


def upper_snake(name: str) -> str:
    return re.sub(r"[^0-9A-Z_]", "_", name.upper()).strip("_")


def strip_id(col: str) -> str:
    c = col.lower()
    c = re.sub(r"^(id_|fk_|cod_|codigo_)", "", c)
    c = re.sub(r"(_id|_fk|_cod|_codigo|id)$", "", c)
    return c.strip("_") or col


DESCRIPTIVE_HINTS = ("nombre", "name", "titulo", "title", "apellido", "email", "correo",
                     "descripcion", "categoria", "ciudad", "estado", "fecha", "precio")


def descriptive_columns(schema: Schema, table: str, limit: int = 3) -> list:
    """Columnas 'legibles' de una tabla para desnormalizar (nombre, título, etc.)."""
    t = schema.tables[table]
    keys = set(t.pk) | t.fk_columns
    candidates = [c.name for c in t.columns if c.name not in keys]
    ranked = sorted(candidates, key=lambda c: next(
        (i for i, h in enumerate(DESCRIPTIVE_HINTS) if h in c.lower()), 99))
    return ranked[:limit]

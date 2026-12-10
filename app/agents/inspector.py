"""Agente 2: materializa el DDL corregido en el sandbox de Docker e inspecciona
el catálogo del sistema (information_schema) para reconstruir tablas, tipos, PK y FK."""
import re
from collections import defaultdict

from app.agents.schema_model import Column, ForeignKey, Schema, Table
from app.agents.sql_utils import ddl_statements
from app.db.relational import (POSTGRES, reset_sandbox, sandbox_connection,
                               sandbox_schema_name)


def materialize(sql: str, dialect: str, log=lambda m: None) -> int:
    reset_sandbox(dialect)
    stmts = ddl_statements(sql)
    log(f"Sandbox reiniciado. Aplicando {len(stmts)} sentencias DDL…")
    with sandbox_connection(dialect) as conn:
        with conn.cursor() as cur:
            for s in stmts:
                cur.execute(s)
    return len(stmts)


def _rows(conn, query: str, params: tuple) -> list:
    with conn.cursor() as cur:
        cur.execute(query, params)
        return list(cur.fetchall())


Q_TABLES = """SELECT table_name FROM information_schema.tables
              WHERE table_schema = %s AND table_type = 'BASE TABLE' ORDER BY table_name"""

Q_COLUMNS_PG = """SELECT table_name, column_name, data_type, udt_name, is_nullable, column_default,
                  character_maximum_length, numeric_precision, numeric_scale, is_identity
                  FROM information_schema.columns WHERE table_schema = %s
                  ORDER BY table_name, ordinal_position"""

Q_COLUMNS_MY = """SELECT table_name, column_name, data_type, column_type, is_nullable, column_default,
                  character_maximum_length, numeric_precision, numeric_scale, extra
                  FROM information_schema.columns WHERE table_schema = %s
                  ORDER BY table_name, ordinal_position"""

Q_KEYS = """SELECT tc.table_name, tc.constraint_name, tc.constraint_type, kcu.column_name
            FROM information_schema.table_constraints tc
            JOIN information_schema.key_column_usage kcu
              ON tc.constraint_name = kcu.constraint_name AND tc.table_schema = kcu.table_schema
             AND tc.table_name = kcu.table_name
            WHERE tc.table_schema = %s AND tc.constraint_type IN ('PRIMARY KEY', 'UNIQUE')
            ORDER BY tc.table_name, tc.constraint_name, kcu.ordinal_position"""

Q_FK_PG = """SELECT kcu.table_name, kcu.constraint_name, kcu.column_name,
                    kcu2.table_name, kcu2.column_name
             FROM information_schema.referential_constraints rc
             JOIN information_schema.key_column_usage kcu
               ON kcu.constraint_name = rc.constraint_name AND kcu.constraint_schema = rc.constraint_schema
             JOIN information_schema.key_column_usage kcu2
               ON kcu2.constraint_name = rc.unique_constraint_name
              AND kcu2.constraint_schema = rc.unique_constraint_schema
              AND kcu2.ordinal_position = kcu.position_in_unique_constraint
             WHERE rc.constraint_schema = %s
             ORDER BY kcu.table_name, kcu.constraint_name, kcu.ordinal_position"""

Q_FK_MY = """SELECT table_name, constraint_name, column_name, referenced_table_name,
                    referenced_column_name
             FROM information_schema.key_column_usage
             WHERE table_schema = %s AND referenced_table_name IS NOT NULL
             ORDER BY table_name, constraint_name, ordinal_position"""

Q_CHECKS = """SELECT tc.table_name, cc.check_clause
              FROM information_schema.table_constraints tc
              JOIN information_schema.check_constraints cc
                ON cc.constraint_name = tc.constraint_name AND cc.constraint_schema = tc.constraint_schema
              WHERE tc.table_schema = %s AND tc.constraint_type = 'CHECK'"""

Q_PG_ENUMS = """SELECT t.typname, e.enumlabel FROM pg_type t
                JOIN pg_enum e ON e.enumtypid = t.oid
                JOIN pg_namespace n ON n.oid = t.typnamespace
                WHERE n.nspname = %s ORDER BY t.typname, e.enumsortorder"""


def inspect_schema(dialect: str) -> Schema:
    schema_name = sandbox_schema_name(dialect)
    schema = Schema(dialect=dialect)
    with sandbox_connection(dialect) as conn:
        for (tname,) in _rows(conn, Q_TABLES, (schema_name,)):
            schema.tables[tname] = Table(name=tname)

        if dialect == POSTGRES:
            enums = defaultdict(list)
            for typ, label in _rows(conn, Q_PG_ENUMS, (schema_name,)):
                enums[typ].append(label)
            for (t, c, dt, udt, nul, default, mlen, prec, scale, ident) in _rows(conn, Q_COLUMNS_PG, (schema_name,)):
                if t not in schema.tables:
                    continue
                auto = ident == "YES" or (default or "").startswith("nextval(")
                norm = udt if dt in ("USER-DEFINED", "ARRAY") else dt
                schema.tables[t].columns.append(Column(
                    c, norm.lower(), udt, nul == "YES", default, mlen, prec, scale, auto,
                    enums.get(udt, [])))
            fk_query = Q_FK_PG
        else:
            for (t, c, dt, ctype, nul, default, mlen, prec, scale, extra) in _rows(conn, Q_COLUMNS_MY, (schema_name,)):
                if t not in schema.tables:
                    continue
                enum_vals = re.findall(r"'((?:[^']|'')*)'", ctype) if dt in ("enum", "set") else []
                schema.tables[t].columns.append(Column(
                    c, dt.lower(), ctype, nul == "YES", default, mlen, prec, scale,
                    "auto_increment" in (extra or "").lower(), enum_vals))
            fk_query = Q_FK_MY

        constraints = defaultdict(list)
        ctypes = {}
        for t, cname, ctype, col in _rows(conn, Q_KEYS, (schema_name,)):
            constraints[(t, cname)].append(col)
            ctypes[(t, cname)] = ctype
        for (t, cname), cols in constraints.items():
            if t not in schema.tables:
                continue
            if ctypes[(t, cname)] == "PRIMARY KEY":
                schema.tables[t].pk = cols
            else:
                schema.tables[t].uniques.append(cols)

        fks = {}
        for t, cname, col, rt, rc in _rows(conn, fk_query, (schema_name,)):
            if t not in schema.tables:
                continue
            fk = fks.setdefault((t, cname), ForeignKey(cname, [], rt, []))
            fk.columns.append(col)
            fk.ref_columns.append(rc)
        for (t, _), fk in fks.items():
            schema.tables[t].fks.append(fk)

        try:
            for t, clause in _rows(conn, Q_CHECKS, (schema_name,)):
                if t in schema.tables and not re.search(r"IS NOT NULL\)?$", clause.strip(), re.I):
                    schema.tables[t].checks.append(clause)
        except Exception:
            pass  # MySQL < 8.0.16 no expone check_constraints
    return schema


def row_counts(dialect: str, schema: Schema) -> dict:
    from app.db.relational import quote_ident
    counts = {}
    with sandbox_connection(dialect) as conn:
        with conn.cursor() as cur:
            for t in schema.tables:
                cur.execute(f"SELECT COUNT(*) FROM {quote_ident(dialect, t)}")
                counts[t] = cur.fetchone()[0]
    return counts

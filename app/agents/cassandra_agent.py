"""Agente 5: migración columnar a Apache Cassandra (modelo query-driven, sin JOIN ni FK).

Por cada patrón de acceso se crea una tabla desnormalizada:
  Q1  "Obtener <entidad> por su id"          → <t>_por_id        PK((pk))
  Q2  "Listar <hijos> de un <padre>"         → <hijo>_por_<padre> PK((fk), pk_hijo) + datos del padre
  Q3  "Listar <B> asociados a un <A>" (N:M)  → <b>_por_<a> y <a>_por_<b> a partir de la tabla puente
"""
import datetime as dt
import re
import uuid
from decimal import Decimal

from app.agents.nosql_common import descriptive_columns, load_relational_data, snake
from app.agents.schema_model import Schema
from app.config import OUTPUT_DIR, settings

ROW_ID = "fila_id"


def cql_type(col) -> str:
    t = col.data_type
    unsigned = "unsigned" in (col.column_type or "").lower()
    if t in ("tinyint", "smallint", "int2", "mediumint", "year", "smallserial"):
        return "int"
    if t in ("int", "integer", "int4", "serial"):
        return "bigint" if unsigned else "int"
    if t in ("bigint", "int8", "bigserial"):
        return "varint" if unsigned else "bigint"
    if t in ("numeric", "decimal", "money"):
        return "decimal"
    if t in ("float", "real", "float4"):
        return "float"
    if t in ("double", "double precision", "float8"):
        return "double"
    if t in ("boolean", "bool"):
        return "boolean"
    if t == "date":
        return "date"
    if t in ("timestamp", "datetime", "timestamp without time zone", "timestamp with time zone",
             "timestamptz"):
        return "timestamp"
    if t == "uuid":
        return "uuid"
    if t in ("bytea", "blob", "tinyblob", "mediumblob", "longblob", "binary", "varbinary"):
        return "blob"
    return "text"


def q(name: str) -> str:
    return '"' + snake(name) + '"'


def _table_name(name: str) -> str:
    return snake(name)[:48]


def plan(schema: Schema) -> list[dict]:
    """Devuelve la lista de tablas CQL: {name, columns{col:type}, partition, clustering,
    source, query, why, build(row_ctx)}"""
    tables = []
    types = {t: {c.name: cql_type(c) for c in schema.tables[t].columns} for t in schema.tables}
    for t in schema.tables.values():
        if not t.pk:
            types[t.name][ROW_ID] = "uuid"

    def keycols(tname):
        return schema.tables[tname].pk or [ROW_ID]

    # Q1: acceso por identificador
    for t in schema.tables.values():
        if schema.is_junction(t.name):
            continue
        pk = keycols(t.name)
        tables.append({
            "name": _table_name(f"{t.name}_por_id"), "source": t.name, "kind": "base",
            "columns": dict(types[t.name]), "partition": pk, "clustering": [],
            "query": f"SELECT * FROM {_table_name(t.name + '_por_id')} WHERE {' AND '.join(snake(c) + ' = ?' for c in pk)};",
            "why": f"Q: obtener un(a) {t.name} por su identificador. Partición = PK relacional "
                   f"({', '.join(pk)}): distribución uniforme y lectura de una sola partición.",
        })

    # Q2: hijos por padre (una tabla por cada FK)
    for t in schema.tables.values():
        if schema.is_junction(t.name):
            continue
        for fk in t.fks:
            parent = fk.ref_table
            extra = {f"{parent}_{c}": types[parent][c] for c in descriptive_columns(schema, parent)}
            cols = dict(types[t.name])
            for k, v in extra.items():
                if k not in cols:
                    cols[k] = v
            clustering = [c for c in keycols(t.name) if c not in fk.columns]
            name = _table_name(f"{t.name}_por_{parent}" if fk.ref_table != t.name
                               else f"{t.name}_por_{fk.columns[0]}")
            if any(x["name"] == name for x in tables):
                name = _table_name(f"{t.name}_por_{'_'.join(fk.columns)}")
            tables.append({
                "name": name, "source": t.name, "kind": "child", "fk": fk,
                "parent_cols": {k: c for k, c in zip(extra, descriptive_columns(schema, parent))},
                "columns": cols, "partition": list(fk.columns), "clustering": clustering,
                "query": f"SELECT * FROM {name} WHERE {' AND '.join(snake(c) + ' = ?' for c in fk.columns)};",
                "why": f"Q: listar {t.name} de un(a) {parent}. Partición = FK ({', '.join(fk.columns)}) "
                       f"→ todos los {t.name} del mismo {parent} quedan juntos; clustering = "
                       f"({', '.join(clustering) or '—'}) garantiza unicidad y orden. Se desnormalizan "
                       f"{list(extra) or 'ningún'} campo(s) del padre para evitar el JOIN.",
            })

    # Q3: tablas puente N:M en ambos sentidos
    for t in schema.tables.values():
        if not schema.is_junction(t.name):
            continue
        for a, b in ((t.fks[0], t.fks[1]), (t.fks[1], t.fks[0])):
            other = b.ref_table
            extra = {f"{other}_{c}": types[other][c] for c in descriptive_columns(schema, other)}
            cols = dict(types[t.name])
            for k, v in extra.items():
                if k not in cols:
                    cols[k] = v
            clustering = list(b.columns) + [c for c in keycols(t.name)
                                            if c not in a.columns and c not in b.columns]
            name = _table_name(f"{other}_por_{a.ref_table}")
            tables.append({
                "name": name, "source": t.name, "kind": "junction", "fk": b,
                "parent_cols": {k: c for k, c in zip(extra, descriptive_columns(schema, other))},
                "columns": cols, "partition": list(a.columns), "clustering": clustering,
                "query": f"SELECT * FROM {name} WHERE {' AND '.join(snake(c) + ' = ?' for c in a.columns)};",
                "why": f"Q: listar {other} asociados a un(a) {a.ref_table} (N:M vía {t.name}). "
                       f"Partición = ({', '.join(a.columns)}), clustering = ({', '.join(clustering)}); "
                       f"incluye atributos de la relación y {list(extra)} de {other}.",
            })
    return tables


def _ddl(ks: str, t: dict) -> str:
    cols = ",\n  ".join(f"{q(c)} {ty}" for c, ty in t["columns"].items())
    part = ", ".join(q(c) for c in t["partition"])
    clus = "".join(", " + q(c) for c in t["clustering"])
    return f'CREATE TABLE IF NOT EXISTS "{ks}"."{t["name"]}" (\n  {cols},\n  PRIMARY KEY (({part}){clus})\n);'


def _convert(v, ctype):
    if v is None:
        return None
    if ctype == "text":
        if isinstance(v, (bytes, bytearray)):
            return v.hex()
        return v if isinstance(v, str) else str(v)
    if ctype in ("int", "bigint", "varint"):
        return int(v)
    if ctype == "decimal":
        return Decimal(str(v))
    if ctype in ("float", "double"):
        return float(v)
    if ctype == "boolean":
        return bool(v)
    if ctype == "uuid":
        return v if isinstance(v, uuid.UUID) else uuid.UUID(str(v))
    if ctype == "date" and isinstance(v, dt.datetime):
        return v.date()
    return v


def _rows_for(t: dict, data: dict, schema: Schema) -> list[dict]:
    src = data[t["source"]]
    if t["kind"] == "base":
        rows = [dict(r) for r in src]
    else:
        fk = t["fk"]
        index = {tuple(p[c] for c in fk.ref_columns): p for p in data[fk.ref_table]}
        rows = []
        for r in src:
            row = dict(r)
            parent = index.get(tuple(r[c] for c in fk.columns))
            for k, c in t["parent_cols"].items():
                row.setdefault(k, parent.get(c) if parent else None)
            rows.append(row)
    keys = t["partition"] + t["clustering"]
    out = []
    for r in rows:
        conv = {c: _convert(r.get(c), ty) for c, ty in t["columns"].items()}
        if all(conv.get(k) is not None for k in keys):  # Cassandra no admite claves nulas
            out.append(conv)
    return out


def _literal(v) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float, Decimal)):
        return str(v)
    if isinstance(v, uuid.UUID):
        return str(v)
    if isinstance(v, (bytes, bytearray)):
        return "0x" + v.hex()
    if isinstance(v, dt.datetime):
        return "'" + v.strftime("%Y-%m-%d %H:%M:%S") + "'"
    if isinstance(v, dt.date):
        return "'" + v.isoformat() + "'"
    return "'" + str(v).replace("'", "''") + "'"


def migrate(dialect: str, schema: Schema, log=lambda m: None) -> dict:
    ks = settings.cassandra_keyspace
    tables = plan(schema)
    data = load_relational_data(dialect, schema)
    for tname, t in schema.tables.items():
        if not t.pk:
            for r in data[tname]:
                r[ROW_ID] = uuid.uuid4()

    script = [f'DROP KEYSPACE IF EXISTS "{ks}";',
              f"CREATE KEYSPACE \"{ks}\" WITH replication = "
              "{'class': 'SimpleStrategy', 'replication_factor': 1};"]
    payload = []
    for t in tables:
        script.append(_ddl(ks, t))
        rows = _rows_for(t, data, schema)
        payload.append((t, rows))
        cols = list(t["columns"])
        for r in rows:
            script.append(f'INSERT INTO "{ks}"."{t["name"]}" ({", ".join(q(c) for c in cols)}) '
                          f'VALUES ({", ".join(_literal(r[c]) for c in cols)});')
    cql_text = "\n".join(script) + "\n"
    (OUTPUT_DIR / "cassandra_modelo.cql").write_text(cql_text, encoding="utf-8")

    counts = {}
    try:
        from app.db.nosql import cassandra_session
        cluster, session = cassandra_session()
        try:
            session.execute(script[0], timeout=120)
            session.execute(script[1], timeout=60)
            for t, rows in payload:
                session.execute(_ddl(ks, t), timeout=60)
                cols = list(t["columns"])
                stmt = session.prepare(
                    f'INSERT INTO "{ks}"."{t["name"]}" ({", ".join(q(c) for c in cols)}) '
                    f'VALUES ({", ".join("?" for _ in cols)})')
                for r in rows:
                    session.execute(stmt, [r[c] for c in cols])
                counts[t["name"]] = session.execute(
                    f'SELECT COUNT(*) FROM "{ks}"."{t["name"]}"').one()[0]
                log(f"   tabla {t['name']}: {counts[t['name']]} filas")
            method = "cassandra-driver"
        finally:
            cluster.shutdown()
    except Exception as exc:
        log(f"   Driver no disponible ({type(exc).__name__}: {str(exc)[:120]}). "
            "Usando cqlsh dentro del contenedor…")
        from app.db.nosql import cqlsh_execute
        cqlsh_execute(cql_text)
        count_script = "".join(f'SELECT COUNT(*) FROM "{ks}"."{t["name"]}";\n' for t, _ in payload)
        found = re.findall(r"^\s*(\d+)\s*$", cqlsh_execute(count_script), flags=re.M)
        for (t, rows), c in zip(payload, found if len(found) == len(payload) else [None] * len(payload)):
            counts[t["name"]] = int(c) if c is not None else len(rows)
            log(f"   tabla {t['name']}: {counts[t['name']]} filas (COUNT en cqlsh)")
        method = "cqlsh (docker exec)"

    justification = [f"KEYSPACE '{ks}' (SimpleStrategy, RF=1 para entorno de un nodo). "
                     f"Modelo query-driven sin JOIN ni FK; carga vía {method}."]
    for t in tables:
        justification.append(
            f"• {t['name']}: PRIMARY KEY (({', '.join(t['partition'])})"
            f"{''.join(', ' + c for c in t['clustering'])})\n    {t['why']}\n    {t['query']}")
    return {"tables": counts, "keyspace": ks,
            "keys": {t["name"]: {"partition": t["partition"], "clustering": t["clustering"]}
                     for t in tables},
            "justification": "\n".join(justification)}

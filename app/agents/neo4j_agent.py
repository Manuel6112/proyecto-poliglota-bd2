"""Agente 6: migración a grafos en Neo4j.

- Cada tabla de entidad → nodos con etiqueta PascalCase (clientes → :Clientes).
- Cada FK → relación dirigida hijo → padre, :TIENE_<COLUMNA> con propiedades de trazabilidad.
- Cada tabla puente N:M → relación directa entre los dos extremos cuyo tipo es el nombre
  de la tabla y cuyas propiedades son los atributos de la relación (cantidad, fecha...).
"""
import datetime as dt
import json
import uuid
from decimal import Decimal

from app.agents.nosql_common import load_relational_data, pascal, strip_id, upper_snake
from app.agents.schema_model import Schema
from app.config import OUTPUT_DIR
from app.db.nosql import neo4j_driver

ROW_ID = "_fila"


def bt(name: str) -> str:
    return "`" + name.replace("`", "``") + "`"


def to_neo(v):
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, uuid.UUID):
        return str(v)
    if isinstance(v, (dict,)):
        return json.dumps(v, default=str)
    if isinstance(v, (list, tuple)):
        return [to_neo(x) for x in v]
    if isinstance(v, (bytearray, memoryview)):
        return bytes(v)
    return v


def plan(schema: Schema) -> dict:
    nodes, rels, reasons = {}, [], []
    for name, t in schema.tables.items():
        if schema.is_junction(name):
            continue
        nodes[name] = {"label": pascal(name), "key": t.pk or [ROW_ID]}
    for name, t in schema.tables.items():
        if schema.is_junction(name):
            a, b = t.fks
            attrs = [c.name for c in t.columns if c.name not in t.fk_columns]
            rels.append({"type": upper_snake(name), "source": name, "kind": "junction",
                         "from_fk": a, "to_fk": b, "attrs": attrs})
            reasons.append(f"• {name} (N:M) → (:{pascal(a.ref_table)})-[:{upper_snake(name)}"
                           f"{' {' + ', '.join(attrs) + '}' if attrs else ''}]->(:{pascal(b.ref_table)}). "
                           "La tabla puente desaparece como nodo: sus atributos viven en la relación.")
            continue
        for fk in t.fks:
            rtype = "TIENE_" + upper_snake(strip_id(fk.columns[0]) if len(fk.columns) == 1
                                           else fk.ref_table)
            rels.append({"type": rtype, "source": name, "kind": "fk", "fk": fk})
            reasons.append(f"• FK {name}({', '.join(fk.columns)}) → (:{pascal(name)})-[:{rtype}]->"
                           f"(:{pascal(fk.ref_table)})" + (" (relación recursiva)" if fk.ref_table == name else ""))
    for name, n in nodes.items():
        reasons.insert(0, f"• Nodo :{n['label']} ← tabla {name} (clave única: {', '.join(n['key'])})")
    return {"nodes": nodes, "rels": rels, "reasons": reasons}


def _match(alias: str, label: str, props: list, param_prefix: str) -> str:
    cond = ", ".join(f"{bt(p)}: {param_prefix}.{bt(p)}" for p in props)
    return f"({alias}:{bt(label)} {{{cond}}})"


def migrate(dialect: str, schema: Schema, log=lambda m: None) -> dict:
    p = plan(schema)
    data = load_relational_data(dialect, schema)
    for name, t in schema.tables.items():
        if not t.pk:
            for i, r in enumerate(data[name], 1):
                r[ROW_ID] = i
    cypher_log = []
    driver = neo4j_driver()
    counts = {"nodos": {}, "relaciones": {}}
    try:
        with driver.session() as s:
            s.run("MATCH (n) DETACH DELETE n").consume()
            for rec in list(s.run("SHOW CONSTRAINTS YIELD name RETURN name")):
                s.run(f"DROP CONSTRAINT {bt(rec['name'])} IF EXISTS").consume()
            for rec in list(s.run("SHOW INDEXES YIELD name, type, owningConstraint "
                                  "WHERE type <> 'LOOKUP' AND owningConstraint IS NULL RETURN name")):
                s.run(f"DROP INDEX {bt(rec['name'])} IF EXISTS").consume()

            for name, n in p["nodes"].items():
                label, key = n["label"], n["key"]
                if len(key) == 1:
                    q = (f"CREATE CONSTRAINT {bt('uq_' + label)} IF NOT EXISTS FOR (n:{bt(label)}) "
                         f"REQUIRE n.{bt(key[0])} IS UNIQUE")
                else:
                    q = (f"CREATE INDEX {bt('idx_' + label)} IF NOT EXISTS FOR (n:{bt(label)}) "
                         f"ON ({', '.join('n.' + bt(k) for k in key)})")
                s.run(q).consume()
                cypher_log.append(q + ";")
                rows = [{k: to_neo(v) for k, v in r.items() if v is not None} for r in data[name]]
                q = f"UNWIND $rows AS row CREATE (n:{bt(label)}) SET n = row"
                s.run(q, rows=rows).consume()
                cypher_log.append(q + ";")
                counts["nodos"][label] = len(rows)
                log(f"   nodos :{label}: {len(rows)}")

            for rel in p["rels"]:
                if rel["kind"] == "fk":
                    fk, child = rel["fk"], rel["source"]
                    parent = fk.ref_table
                    rows = [{"c": {k: to_neo(r[k]) for k in p["nodes"][child]["key"]},
                             "p": {rc: to_neo(r[c]) for c, rc in zip(fk.columns, fk.ref_columns)}}
                            for r in data[child] if all(r[c] is not None for c in fk.columns)]
                    q = (f"UNWIND $rows AS row MATCH {_match('a', p['nodes'][child]['label'], p['nodes'][child]['key'], 'row.c')} "
                         f"MATCH {_match('b', p['nodes'][parent]['label'], fk.ref_columns, 'row.p')} "
                         f"CREATE (a)-[r:{bt(rel['type'])} {{fk: $fk, origen: 'FOREIGN KEY'}}]->(b)")
                    s.run(q, rows=rows, fk=f"{child}({', '.join(fk.columns)})").consume()
                else:
                    a, b = rel["from_fk"], rel["to_fk"]
                    rows = [{"a": {rc: to_neo(r[c]) for c, rc in zip(a.columns, a.ref_columns)},
                             "b": {rc: to_neo(r[c]) for c, rc in zip(b.columns, b.ref_columns)},
                             "props": {k: to_neo(r[k]) for k in rel["attrs"] if r.get(k) is not None}}
                            for r in data[rel["source"]]]
                    q = (f"UNWIND $rows AS row MATCH {_match('a', p['nodes'][a.ref_table]['label'], a.ref_columns, 'row.a')} "
                         f"MATCH {_match('b', p['nodes'][b.ref_table]['label'], b.ref_columns, 'row.b')} "
                         f"CREATE (a)-[r:{bt(rel['type'])}]->(b) SET r = row.props")
                    s.run(q, rows=rows).consume()
                cypher_log.append(q + ";")
                src_label = p["nodes"][rel["source"] if rel["kind"] == "fk"
                                       else rel["from_fk"].ref_table]["label"]
                total = s.run(f"MATCH (:{bt(src_label)})-[r:{bt(rel['type'])}]->() "
                              "RETURN count(r) AS c").single()["c"]
                rel_name = f"(:{src_label})-[:{rel['type']}]"
                counts["relaciones"][rel_name] = total
                log(f"   relaciones {rel_name}: {total}")
    finally:
        driver.close()

    cypher_log.append("\n// Visualizar el grafo completo en Neo4j Browser (http://localhost:7474):\n"
                      "MATCH (n)-[r]->(m) RETURN n, r, m LIMIT 300;")
    (OUTPUT_DIR / "neo4j_modelo.cypher").write_text("\n".join(cypher_log), encoding="utf-8")
    return {**counts, "justification": "\n".join(p["reasons"])}

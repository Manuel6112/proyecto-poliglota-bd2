"""Agente 4: migración documental a MongoDB (embebido vs. referencia)."""
import datetime as dt
import json
import uuid
from collections import defaultdict
from decimal import Decimal

from app.agents.nosql_common import load_relational_data
from app.agents.schema_model import Schema
from app.config import OUTPUT_DIR, settings
from app.db.nosql import mongo_client


def plan(schema: Schema) -> dict:
    """Decide qué entidades se embeben y cuáles se referencian.

    Se EMBEBE una tabla hija C dentro de su padre P cuando la relación 1:N es fuerte:
      - C tiene exactamente una FK, y es obligatoria (NOT NULL) → C no existe sin P.
      - Nadie referencia a C → no necesita identidad propia como colección.
      - C no es tabla puente ni autorreferencia.
    Si la FK es además UNIQUE la relación es 1:1 y se embebe como subdocumento único.
    Las tablas puente (N:M) se representan como arreglos de REFERENCIAS (ids) en el
    primer extremo; el resto de entidades son colecciones independientes que guardan
    las FK como referencias por identificador.
    """
    embedded, junctions, collections, reasons = {}, {}, [], []
    for name, t in schema.tables.items():
        if schema.is_junction(name):
            a, b = t.fks[0], t.fks[1]
            junctions[name] = (a, b)
            attrs = [c.name for c in t.columns if c.name not in t.fk_columns]
            reasons.append(
                f"• {name}: tabla puente N:M entre {a.ref_table} y {b.ref_table}. Se REFERENCIA: "
                f"cada documento de '{a.ref_table}' guarda el arreglo '{name}' con los ids de "
                f"'{b.ref_table}' ({', '.join(b.columns)})"
                + (f" y los atributos de la relación {attrs}." if attrs else ".")
                + " Embeber el documento completo duplicaría entidades compartidas.")
            continue
        strong = (len(t.fks) == 1 and t.fks[0].ref_table != name
                  and not schema.referenced_by(name)
                  and all(not t.col(c).nullable for c in t.fks[0].columns))
        if strong:
            fk = t.fks[0]
            one = schema.fk_is_unique(name, fk)
            embedded[name] = (fk, one)
            reasons.append(
                f"• {name}: relación {'1:1' if one else '1:N'} fuerte con {fk.ref_table} "
                f"(FK {', '.join(fk.columns)} NOT NULL, nadie la referencia). Se EMBEBE como "
                f"{'subdocumento' if one else 'arreglo de subdocumentos'} '{name}' dentro de "
                f"'{fk.ref_table}': se lee siempre junto a su padre y no tiene vida propia.")
        else:
            collections.append(name)
            why = []
            if not t.fks:
                why.append("entidad independiente (sin FK)")
            if schema.referenced_by(name):
                why.append("otras tablas la referencian")
            if len(t.fks) > 1:
                why.append(f"depende de varias entidades ({', '.join(fk.ref_table for fk in t.fks)})")
            if any(fk.ref_table == name for fk in t.fks):
                why.append("relación recursiva")
            if t.fks and len(t.fks) == 1 and any(t.col(c).nullable for c in t.fks[0].columns):
                why.append("FK opcional (relación débil)")
            refs = "; ".join(f"{', '.join(fk.columns)}→{fk.ref_table}._id" for fk in t.fks)
            reasons.append(f"• {name}: COLECCIÓN propia ({', '.join(why) or 'entidad principal'})."
                           + (f" Referencias por id: {refs}." if refs else ""))
    return {"embedded": embedded, "junctions": junctions, "collections": collections,
            "reasons": reasons}


def to_bson(v):
    from bson.decimal128 import Decimal128
    if isinstance(v, Decimal):
        return Decimal128(v)
    if isinstance(v, dt.datetime):
        return v
    if isinstance(v, dt.date):
        return dt.datetime(v.year, v.month, v.day)
    if isinstance(v, (dt.time, dt.timedelta, uuid.UUID)):
        return str(v)
    if isinstance(v, (list, tuple)):
        return [to_bson(x) for x in v]
    if isinstance(v, dict):
        return {k: to_bson(x) for k, x in v.items()}
    return v


def _doc_id(table, row):
    if len(table.pk) == 1:
        return to_bson(row[table.pk[0]])
    if table.pk:
        return {c: to_bson(row[c]) for c in table.pk}
    return None


def migrate(dialect: str, schema: Schema, log=lambda m: None) -> dict:
    p = plan(schema)
    data = load_relational_data(dialect, schema)

    def key(row, cols):
        return tuple(row[c] for c in cols)

    # Índices: hijos embebidos y puentes agrupados por la clave del padre
    embedded_by_parent = defaultdict(list)    # padre -> [(hijo, fk, one)]
    for child, (fk, one) in p["embedded"].items():
        embedded_by_parent[fk.ref_table].append((child, fk, one))
    junction_by_parent = defaultdict(list)
    for j, (a, b) in p["junctions"].items():
        junction_by_parent[a.ref_table].append((j, a, b))

    def build_doc(tname, row):
        t = schema.tables[tname]
        doc = {}
        _id = _doc_id(t, row)
        if _id is not None:
            doc["_id"] = _id
        for c, v in row.items():
            if len(t.pk) == 1 and c == t.pk[0]:
                continue  # el PK simple pasa a ser _id
            doc[c] = to_bson(v)
        # (un hijo embebido nunca tiene a su vez hijos: por regla, nadie lo referencia)
        for child, fk, one in embedded_by_parent.get(tname, []):
            pkey = key(row, fk.ref_columns)
            subs = [{c: to_bson(v) for c, v in r.items() if c not in fk.columns}
                    for r in data[child] if key(r, fk.columns) == pkey]
            doc[child] = (subs[0] if subs else None) if one else subs
        for j, a, b in junction_by_parent.get(tname, []):
            pkey = key(row, a.ref_columns)
            doc[j] = [{c: to_bson(v) for c, v in r.items() if c not in a.columns}
                      for r in data[j] if key(r, a.columns) == pkey]
        return doc

    client = mongo_client()
    try:
        client.drop_database(settings.mongo_db)
        db = client[settings.mongo_db]
        summary = {}
        samples = {}
        for coll in p["collections"]:
            docs = [build_doc(coll, r) for r in data[coll]]
            if docs:
                db[coll].insert_many(docs)
            for fk in schema.tables[coll].fks:
                db[coll].create_index([(c, 1) for c in fk.columns])
            summary[coll] = db[coll].count_documents({})
            samples[coll] = db[coll].find_one()
            log(f"   colección {coll}: {summary[coll]} documentos")
        _save_samples(samples)
    finally:
        client.close()

    return {
        "collections": summary,
        "embedded": {c: f"{fk.ref_table}.{c}" + (" (1:1)" if one else " [1:N]")
                     for c, (fk, one) in p["embedded"].items()},
        "references": {j: f"{a.ref_table}.{j}[] → {b.ref_table}" for j, (a, b) in p["junctions"].items()},
        "justification": "\n".join(p["reasons"]),
    }


def _save_samples(samples: dict):
    try:
        from bson import json_util
        (OUTPUT_DIR / "mongo_documentos_ejemplo.json").write_text(
            json_util.dumps(samples, indent=2, ensure_ascii=False), encoding="utf-8")
    except Exception:
        (OUTPUT_DIR / "mongo_documentos_ejemplo.json").write_text(
            json.dumps(samples, indent=2, default=str, ensure_ascii=False), encoding="utf-8")

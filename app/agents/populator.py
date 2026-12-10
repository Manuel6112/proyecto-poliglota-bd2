"""Agente 3: poblado sintético con integridad referencial.

- Inserta exactamente N registros por tabla en orden topológico (padres → hijos).
- Respeta PK/UNIQUE de forma proactiva, toma las FK de valores reales ya insertados
  y deduce rangos/valores válidos a partir de las restricciones CHECK.
- Si el motor rechaza una fila (NOT NULL, UNIQUE, CHECK, FK, longitud, rango) el agente
  clasifica el error, ajusta su estrategia y reintenta; como último recurso pide a Gemini
  valores válidos para las columnas involucradas en los CHECK.
"""
import datetime as dt
import json
import math
import random
import re
import string
import uuid
from collections import defaultdict
from decimal import Decimal

from faker import Faker

from app.agents import llm
from app.agents.schema_model import Column, Schema, Table
from app.db.relational import MYSQL, POSTGRES, quote_ident, sandbox_connection

try:
    fake = Faker("es_CO")
except AttributeError:  # pragma: no cover
    fake = Faker("es_ES")

INT_TYPES = {"int", "integer", "int2", "int4", "int8", "bigint", "smallint", "tinyint",
             "mediumint", "serial", "bigserial", "smallserial"}
DEC_TYPES = {"numeric", "decimal", "money"}
FLOAT_TYPES = {"float", "double", "real", "double precision", "float4", "float8"}
TEXT_TYPES = {"varchar", "character varying", "char", "character", "text", "tinytext",
              "mediumtext", "longtext", "bpchar", "citext", "name", "string"}
DATE_TYPES = {"date"}
TS_TYPES = {"timestamp", "datetime", "timestamp without time zone", "timestamp with time zone",
            "timestamptz"}
TIME_TYPES = {"time", "time without time zone", "time with time zone", "timetz"}
BOOL_TYPES = {"boolean", "bool"}
BIN_TYPES = {"bytea", "blob", "tinyblob", "mediumblob", "longblob", "binary", "varbinary", "bit"}

INT_LIMITS = {"tinyint": 127, "smallint": 32767, "int2": 32767, "mediumint": 8388607}

PERSON_TABLES = ("cliente", "usuario", "empleado", "autor", "estudiante", "alumno", "persona",
                 "socio", "paciente", "medico", "doctor", "profesor", "docente", "customer",
                 "user", "employee", "author", "student", "person", "vendedor", "conductor",
                 "propietario", "lector", "miembro", "member", "contacto", "tecnico")


class Populator:
    def __init__(self, dialect: str, schema: Schema, rows_per_table: int, log=lambda m: None):
        self.dialect = dialect
        self.schema = schema
        self.n = rows_per_table
        self.log = log
        self.cache: dict[str, list[dict]] = {}          # filas reales por tabla
        self.counters = defaultdict(int)                # secuencias para PK/únicos no autogenerados
        self.check_rules: dict = {}                     # tabla -> reglas deducidas de CHECK
        self.llm_hints: dict = defaultdict(dict)        # tabla -> {col: [valores]}
        self.shrink: set = set()                        # (tabla, col) con textos cortos
        self.small_nums: set = set()                    # (tabla, col) con números pequeños
        self.stats: dict = {}

    # =================================================================== API
    def run(self) -> dict:
        order = self.schema.topological_order()
        self.log("Orden topológico de inserción: " + " → ".join(order))
        with sandbox_connection(self.dialect) as conn:
            self.conn = conn
            for tname in order:
                self._populate_table(self.schema.tables[tname])
        return self.stats

    # ============================================================ por tabla
    def _populate_table(self, table: Table):
        self.check_rules[table.name] = parse_checks(table)
        used = {tuple(k): set() for k in self._unique_keys(table)}
        self._refresh_cache(table.name)
        for row in self.cache[table.name]:
            self._mark_used(used, row)

        inserted, attempts, max_attempts = 0, 0, self.n * 40
        corrections = defaultdict(int)
        check_failures = 0
        while inserted < self.n and attempts < max_attempts:
            attempts += 1
            row = self._generate_row(table, used)
            if row is None:
                corrections["sin valores de FK disponibles"] += 1
                continue
            if self._violates_unique(used, row):
                corrections["UNIQUE (prevención)"] += 1
                continue
            try:
                self._insert(table, row)
            except Exception as exc:  # error del motor → clasificar y corregir
                kind, col = classify_error(self.dialect, exc)
                corrections[kind] += 1
                if kind == "CHECK":
                    check_failures += 1
                    if check_failures in (3, 15) and not self.llm_hints.get(table.name):
                        self._ask_llm_for_check_values(table, str(exc))
                elif kind == "LONGITUD":
                    self._mark(self.shrink, table, col, TEXT_TYPES)
                elif kind == "RANGO":
                    self._mark(self.small_nums, table, col, INT_TYPES | DEC_TYPES | FLOAT_TYPES)
                elif kind == "FOREIGN KEY":
                    for fk in table.fks:
                        self._refresh_cache(fk.ref_table)
                if attempts % 25 == 0:
                    self.log(f"   {table.name}: último error [{kind}] {str(exc).splitlines()[0][:160]}")
                continue
            inserted += 1
            self._mark_used(used, row)
            if any(fk.ref_table == table.name for fk in table.fks):
                self._refresh_cache(table.name)

        self._refresh_cache(table.name)
        self.stats[table.name] = {"solicitados": self.n, "insertados": inserted,
                                  "intentos": attempts, "correcciones": dict(corrections)}
        fixes = ", ".join(f"{k}×{v}" for k, v in corrections.items()) or "ninguna"
        status = "✔" if inserted == self.n else "⚠"
        self.log(f"{status} {table.name}: {inserted}/{self.n} filas (correcciones: {fixes})")

    def _mark(self, bucket: set, table: Table, col, types):
        if col:
            bucket.add((table.name, col))
        else:
            for c in table.columns:
                if c.data_type in types:
                    bucket.add((table.name, c.name))

    # ======================================================== uniqueness
    @staticmethod
    def _unique_keys(table: Table) -> list:
        keys = []
        if table.pk:
            keys.append(table.pk)
        keys.extend(table.uniques)
        return keys

    @staticmethod
    def _violates_unique(used: dict, row: dict) -> bool:
        for key, seen in used.items():
            if all(c in row for c in key):
                tup = tuple(_norm(row[c]) for c in key)
                if None not in tup and tup in seen:
                    return True
        return False

    @staticmethod
    def _mark_used(used: dict, row: dict):
        for key, seen in used.items():
            if all(c in row for c in key):
                tup = tuple(_norm(row[c]) for c in key)
                if None not in tup:
                    seen.add(tup)

    # =========================================================== generación
    def _generate_row(self, table: Table, used: dict) -> dict | None:
        row: dict = {}
        fk_cols = table.fk_columns
        for col in table.columns:
            if col.auto or col.name in fk_cols:
                continue
            val = self._value_for(table, col)
            if val is not _SKIP:
                row[col.name] = val

        for fk in table.fks:
            parent_rows = self.cache.get(fk.ref_table, [])
            nullable = all(table.col(c).nullable for c in fk.columns)
            if fk.ref_table == table.name and not parent_rows:
                if nullable:
                    row.update({c: None for c in fk.columns})
                    continue
                # Autorreferencia obligatoria en la primera fila: se apunta a sí misma
                if all(rc in row for rc in fk.ref_columns):
                    row.update({c: row[rc] for c, rc in zip(fk.columns, fk.ref_columns)})
                    continue
                return None
            if not parent_rows:
                if nullable:
                    row.update({c: None for c in fk.columns})
                    continue
                return None
            candidates = [tuple(r[rc] for rc in fk.ref_columns) for r in parent_rows]
            candidates = [c for c in candidates if None not in c]
            key = next((tuple(k) for k in used if set(k) == set(fk.columns)), None)
            if key is not None:  # FK única (1:1) → elegir un padre todavía no usado
                order = [fk.columns.index(k) for k in key]
                candidates = [c for c in candidates
                              if tuple(_norm(c[i]) for i in order) not in used[key]]
            if not candidates:
                return None
            if fk.ref_table == table.name and nullable and random.random() < 0.3:
                row.update({c: None for c in fk.columns})
                continue
            choice = random.choice(candidates)
            row.update(dict(zip(fk.columns, choice)))

        self._apply_column_comparisons(table, row)
        return row

    def _value_for(self, table: Table, col: Column):
        key = (table.name, col.name)
        hints = self.llm_hints.get(table.name, {}).get(col.name)
        if hints:
            return random.choice(hints)
        rules = self.check_rules.get(table.name, {}).get(col.name, {})
        if rules.get("choices"):
            return _coerce_choice(random.choice(rules["choices"]), col)
        if col.enum_values:
            return random.choice(col.enum_values)

        t = col.data_type
        name = col.name.lower()
        is_unique_alone = [col.name] == table.pk or [col.name] in table.uniques

        if t in INT_TYPES or t == "year":
            if col.column_type.lower().startswith("tinyint(1)"):
                return random.randint(0, 1)
            if is_unique_alone or col.name in table.pk:
                self.counters[key] += 1
                return self.counters[key]
            lo, hi = _int_range(name, t, col)
            if key in self.small_nums:
                lo, hi = 0, 9
            lo, hi = _apply_bounds(lo, hi, rules, integer=True)
            return random.randint(lo, hi)

        if t in DEC_TYPES:
            scale = col.scale if col.scale is not None else 2
            max_int = 10 ** ((col.precision or 10) - scale) - 1 if col.precision else 100000
            lo, hi = (1, 9) if key in self.small_nums else _dec_range(name)
            hi = min(hi, max_int)
            lo, hi = _apply_bounds(lo, hi, rules)
            if is_unique_alone:
                self.counters[key] += 1
                return Decimal(self.counters[key])
            return Decimal(str(round(random.uniform(lo, hi), scale)))

        if t in FLOAT_TYPES:
            lo, hi = _apply_bounds(*_dec_range(name), rules)
            return round(random.uniform(lo, hi), 2)

        if t in BOOL_TYPES:
            return random.choice([True, False])
        if t in DATE_TYPES:
            return _date_for(name)
        if t in TS_TYPES:
            return fake.date_time_between(start_date="-3y", end_date="now").replace(microsecond=0)
        if t in TIME_TYPES:
            return fake.time_object()
        if t == "uuid":
            return str(uuid.uuid4())
        if t in ("json", "jsonb"):
            return json.dumps({"origen": "sintetico", "valor": random.randint(1, 100)})
        if t in BIN_TYPES:
            if t == "bit":
                return random.randint(0, 1) if (col.precision or 1) == 1 else _SKIP
            return bytes(random.getrandbits(8) for _ in range(8))
        if t == "inet":
            return fake.ipv4()
        if t == "cidr":
            return "10.0.0.0/24"
        if t == "macaddr":
            return fake.mac_address()
        if t == "interval":
            return f"{random.randint(1, 30)} days"
        if t.startswith("_"):  # arreglos PostgreSQL
            base = t[1:]
            if base in INT_TYPES:
                return [random.randint(1, 100) for _ in range(3)]
            return [fake.word() for _ in range(3)]
        if t in TEXT_TYPES or t in ("set",):
            return self._text_for(table, col, is_unique_alone or _in_composite_unique(table, col))
        # Tipo desconocido: si admite NULL o tiene DEFAULT se deja al motor
        if col.nullable or col.default is not None:
            return _SKIP
        return "x"

    def _text_for(self, table: Table, col: Column, unique: bool) -> str:
        name, tname = col.name.lower(), table.name.lower()
        seq = self.counters[(table.name, col.name)] = self.counters[(table.name, col.name)] + 1
        maxlen = col.max_length or 255
        if (table.name, col.name) in self.shrink:
            maxlen = min(maxlen, 5)

        if "email" in name or "correo" in name or "mail" in name:
            v = f"{fake.user_name()}{seq}@{fake.free_email_domain()}"
        elif "apellido" in name or "last" in name or "surname" in name:
            v = fake.last_name()
        elif "nombre" in name or "name" in name:
            if any(p in tname for p in PERSON_TABLES) or "complet" in name or "first" in name:
                v = fake.name() if "complet" in name or "full" in name else fake.first_name()
            elif "usuario" in name or "user" in name:
                v = fake.user_name()
            else:
                v = f"{fake.word().capitalize()} {fake.word()}"
        elif any(k in name for k in ("telefono", "phone", "celular", "movil", "tel")):
            v = fake.numerify("3#########")
        elif any(k in name for k in ("direccion", "address", "domicilio")):
            v = fake.street_address()
        elif "ciudad" in name or "city" in name or "municipio" in name:
            v = fake.city()
        elif "pais" in name or "country" in name:
            v = fake.country()
        elif any(k in name for k in ("descripcion", "description", "comentario", "observ",
                                     "nota", "resumen", "detalle", "contenido", "texto", "bio")):
            v = fake.sentence(nb_words=8)
        elif "titulo" in name or "title" in name or "asunto" in name:
            v = fake.sentence(nb_words=4).rstrip(".")
        elif "url" in name or "web" in name or "sitio" in name:
            v = fake.url()
        elif "isbn" in name:
            v = fake.isbn13()
        elif any(k in name for k in ("documento", "cedula", "dni", "nit", "identificacion", "rut")):
            v = fake.numerify("##########")
        elif any(k in name for k in ("codigo", "code", "sku", "referencia", "placa")):
            v = f"C{seq:04d}{random.choice(string.ascii_uppercase)}"
        elif "estado" in name or "status" in name:
            v = random.choice(["activo", "inactivo", "pendiente"])
        elif "genero" in name or "sexo" in name or "gender" in name:
            v = random.choice(["M", "F"])
        elif "password" in name or "clave" in name or "contras" in name or "hash" in name:
            v = uuid.uuid4().hex
        elif "empresa" in name or "company" in name or "editorial" in name or "marca" in name:
            v = fake.company()
        elif "color" in name:
            v = fake.color_name()
        elif "categoria" in name or "tipo" in name or "category" in name:
            v = fake.word().capitalize()
        elif "moneda" in name or "currency" in name:
            v = random.choice(["COP", "USD", "EUR"])
        else:
            v = fake.word() if maxlen < 20 else fake.sentence(nb_words=3).rstrip(".")

        rules = self.check_rules.get(table.name, {}).get(col.name, {})
        min_len = rules.get("min_len", 0)
        if len(v) < min_len:
            v = v + "x" * (min_len - len(v))
        if unique and "@" not in v:
            suffix = str(seq)
            v = (v[: max(0, maxlen - len(suffix) - 1)] + "_" + suffix) if maxlen > len(suffix) + 1 \
                else suffix[-maxlen:]
        return v[:maxlen]

    def _apply_column_comparisons(self, table: Table, row: dict):
        """Corrige CHECKs entre columnas, p. ej. fecha_fin >= fecha_inicio."""
        for a, op, b in self.check_rules.get(table.name, {}).get("__pairs__", []):
            va, vb = row.get(a), row.get(b)
            if va is None or vb is None:
                continue
            try:
                ok = {">": va > vb, ">=": va >= vb, "<": va < vb, "<=": va <= vb}[op]
            except TypeError:
                continue
            if not ok:
                row[a], row[b] = vb, va
                if op in (">", "<") and row[a] == row[b]:
                    row[a] = _bump(row[a], 1 if op == ">" else -1)

    # ============================================================= LLM ayuda
    def _ask_llm_for_check_values(self, table: Table, error: str):
        cols = [c.name for c in table.columns
                if any(c.name.lower() in ch.lower() for ch in table.checks)]
        if not cols:
            return
        prompt = (
            "Necesito valores de ejemplo que cumplan las restricciones CHECK de esta tabla "
            f"({'MySQL' if self.dialect == MYSQL else 'PostgreSQL'}).\n"
            f"Tabla:\n{self.schema.describe()}\n\nTabla objetivo: {table.name}\n"
            f"CHECKs: {table.checks}\nÚltimo error: {error[:400]}\n"
            f"Devuelve SOLO un JSON {{columna: [10 valores válidos]}} para las columnas {cols}."
        )
        try:
            data = llm.generate_json(prompt)
            hints = {k: v for k, v in data.items() if k in cols and isinstance(v, list) and v}
            for k, vals in hints.items():
                c = table.col(k)
                hints[k] = [_coerce_choice(v, c) for v in vals]
            self.llm_hints[table.name] = hints
            self.log(f"   Gemini sugirió valores válidos para {list(hints)} en {table.name}")
        except Exception as exc:
            self.log(f"   (No se pudo consultar Gemini para CHECK: {exc})")

    # ================================================================= BD
    def _insert(self, table: Table, row: dict):
        q = lambda n: quote_ident(self.dialect, n)
        cols = list(row)
        if cols:
            sql = (f"INSERT INTO {q(table.name)} ({', '.join(q(c) for c in cols)}) "
                   f"VALUES ({', '.join(['%s'] * len(cols))})")
        else:
            sql = (f"INSERT INTO {q(table.name)} DEFAULT VALUES" if self.dialect == POSTGRES
                   else f"INSERT INTO {q(table.name)} () VALUES ()")
        with self.conn.cursor() as cur:
            cur.execute(sql, [row[c] for c in cols])

    def _refresh_cache(self, tname: str):
        with self.conn.cursor() as cur:
            cur.execute(f"SELECT * FROM {quote_ident(self.dialect, tname)}")
            names = [d[0] for d in cur.description]
            self.cache[tname] = [dict(zip(names, r)) for r in cur.fetchall()]


# ============================================================== utilidades
class _SkipType:
    pass


_SKIP = _SkipType()


def _norm(v):
    if isinstance(v, str):
        return v.lower().strip()  # colaciones case-insensitive de MySQL
    if isinstance(v, (Decimal, float)):
        return float(v)
    return v


def _in_composite_unique(table: Table, col: Column) -> bool:
    return any(col.name in u for u in table.uniques)


def _bump(v, delta):
    if isinstance(v, (dt.date, dt.datetime)):
        return v + dt.timedelta(days=delta)
    if isinstance(v, (int, float, Decimal)):
        return v + delta
    return v


def _int_range(name: str, t: str, col: Column):
    if "edad" in name or "age" in name:
        lo, hi = 18, 80
    elif any(k in name for k in ("cantidad", "stock", "qty", "unidades", "existencia")):
        lo, hi = 1, 100
    elif "anio" in name or "año" in name or "year" in name or t == "year":
        lo, hi = 1990, 2025
    elif any(k in name for k in ("precio", "price", "valor", "monto", "total", "salario", "costo")):
        lo, hi = 1000, 500000
    elif any(k in name for k in ("calific", "nota", "puntu", "rating", "estrellas")):
        lo, hi = 1, 5
    else:
        lo, hi = 1, 1000
    limit = INT_LIMITS.get(t)
    if limit:
        if "unsigned" in col.column_type.lower():
            limit = limit * 2 + 1
        hi = min(hi, limit)
    return lo, hi


def _dec_range(name: str):
    if any(k in name for k in ("precio", "price", "valor", "monto", "total", "salario", "costo", "saldo")):
        return 10.0, 5000.0
    if any(k in name for k in ("porcentaje", "descuento", "tasa", "percent")):
        return 0.0, 50.0
    if any(k in name for k in ("calific", "nota", "puntu", "rating", "promedio")):
        return 1.0, 5.0
    if any(k in name for k in ("peso", "altura", "estatura", "weight")):
        return 1.0, 100.0
    return 1.0, 1000.0


def _apply_bounds(lo, hi, rules: dict, integer=False):
    """Intersecta el rango heurístico con el rango deducido de los CHECK."""
    step = 1 if integer else 0.01
    rmin = rules["min"] + (step if rules.get("min_excl") else 0) if "min" in rules else None
    rmax = rules["max"] - (step if rules.get("max_excl") else 0) if "max" in rules else None
    if rmin is not None:
        lo = max(lo, rmin)
    if rmax is not None:
        hi = min(hi, rmax)
    if lo > hi:  # el rango heurístico no intersecta: manda el CHECK
        lo = rmin if rmin is not None else hi - 1000
        hi = rmax if rmax is not None else lo + 1000
    if integer:
        return math.ceil(lo), math.floor(hi)
    return float(lo), float(hi)


def _date_for(name: str) -> dt.date:
    if "nacimiento" in name or "birth" in name:
        return fake.date_between(start_date="-70y", end_date="-18y")
    if any(k in name for k in ("fin", "end", "vencimiento", "entrega", "devolucion", "salida")):
        return fake.date_between(start_date="today", end_date="+1y")
    return fake.date_between(start_date="-3y", end_date="today")


def _coerce_choice(v, col: Column):
    t = col.data_type
    try:
        if t in INT_TYPES:
            return int(v)
        if t in DEC_TYPES:
            return Decimal(str(v))
        if t in FLOAT_TYPES:
            return float(v)
    except (ValueError, TypeError, ArithmeticError):
        pass
    return v


# =================================================== CHECK → reglas de valores
def _clean_clause(clause: str) -> str:
    c = re.sub(r"::[\w ]+?(\[\])?(?=[\s),\]])", "", clause)       # casts de PostgreSQL
    c = re.sub(r"_utf8mb4|_latin1|_utf8", "", c)                   # introducers de MySQL
    c = c.replace("`", "").replace('"', "")
    c = re.sub(r"\\'", "'", c)
    return c


def parse_checks(table: Table) -> dict:
    """Deduce de los CHECK reglas simples por columna: min/max, lista de valores,
    longitud mínima y comparaciones entre columnas."""
    rules: dict = defaultdict(dict)
    colnames = {c.name.lower(): c.name for c in table.columns}
    pairs = []
    for raw in table.checks:
        c = _clean_clause(raw)
        for col, vals in re.findall(r"\(?(\w+)\)?\s+IN\s*\(([^)]*)\)", c, re.I):
            if col.lower() in colnames:
                rules[colnames[col.lower()]]["choices"] = _literal_list(vals)
        for col, vals in re.findall(r"\(?(\w+)\)?\s*=\s*ANY\s*\(+\s*ARRAY\s*\[([^\]]*)\]", c, re.I):
            if col.lower() in colnames:
                rules[colnames[col.lower()]]["choices"] = _literal_list(vals)
        for col, lo, hi in re.findall(r"\(?(\w+)\)?\s+BETWEEN\s+\(?(-?[\d.]+)\)?\s+AND\s+\(?(-?[\d.]+)", c, re.I):
            if col.lower() in colnames:
                r = rules[colnames[col.lower()]]
                r["min"], r["max"] = float(lo), float(hi)
        for col, op, num in re.findall(r"(\w+)\)?\s*(>=|<=|>|<)\s*\(*\s*(-?\d+(?:\.\d+)?)", c):
            if col.lower() not in colnames:
                continue
            r = rules[colnames[col.lower()]]
            if op.startswith(">"):
                r["min"], r["min_excl"] = float(num), op == ">"
            else:
                r["max"], r["max_excl"] = float(num), op == "<"
        for fn, col, op, num in re.findall(r"(char_length|length)\s*\(\s*(\w+)\s*\)\s*(>=|>)\s*\(?(\d+)", c, re.I):
            if col.lower() in colnames:
                rules[colnames[col.lower()]]["min_len"] = int(num) + (1 if op == ">" else 0)
        for a, op, b in re.findall(r"\(?(\w+)\)?\s*(>=|<=|>|<)\s*\(?([A-Za-z_]\w*)\)?", c):
            if a.lower() in colnames and b.lower() in colnames and a.lower() != b.lower():
                pairs.append((colnames[a.lower()], op, colnames[b.lower()]))
    rules["__pairs__"] = pairs
    return dict(rules)


def _literal_list(vals: str) -> list:
    quoted = re.findall(r"'((?:[^']|'')*)'", vals)
    if quoted:
        return [q.replace("''", "'") for q in quoted]
    return [float(x) if "." in x else int(x) for x in re.findall(r"-?\d+(?:\.\d+)?", vals)]


def classify_error(dialect: str, exc: Exception) -> tuple[str, str | None]:
    msg = str(exc)
    if dialect == POSTGRES:
        code = getattr(exc, "pgcode", None)
        diag = getattr(exc, "diag", None)
        col = getattr(diag, "column_name", None) if diag else None
        mapping = {"23502": "NOT NULL", "23505": "UNIQUE", "23514": "CHECK", "23503": "FOREIGN KEY",
                   "22001": "LONGITUD", "22003": "RANGO", "22P02": "TIPO", "22007": "TIPO",
                   "22008": "RANGO"}
        return mapping.get(code, "OTRO"), col
    errno = exc.args[0] if exc.args and isinstance(exc.args[0], int) else None
    m = re.search(r"column '([^']+)'", msg)
    col = m.group(1) if m else None
    mapping = {1048: "NOT NULL", 1062: "UNIQUE", 3819: "CHECK", 1452: "FOREIGN KEY",
               1406: "LONGITUD", 1264: "RANGO", 1366: "TIPO", 1292: "TIPO", 1265: "LONGITUD"}
    return mapping.get(errno, "OTRO"), col

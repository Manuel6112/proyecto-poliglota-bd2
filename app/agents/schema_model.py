"""Modelo en memoria del esquema relacional leído desde information_schema,
y análisis de relaciones compartido por los agentes NoSQL."""
from dataclasses import dataclass, field


@dataclass
class Column:
    name: str
    data_type: str          # tipo normalizado en minúsculas (int, varchar, numeric, ...)
    column_type: str        # tipo completo (p. ej. enum('a','b'), tinyint(1), udt)
    nullable: bool
    default: str | None
    max_length: int | None
    precision: int | None
    scale: int | None
    auto: bool              # serial / identity / auto_increment
    enum_values: list = field(default_factory=list)


@dataclass
class ForeignKey:
    name: str
    columns: list
    ref_table: str
    ref_columns: list


@dataclass
class Table:
    name: str
    columns: list = field(default_factory=list)
    pk: list = field(default_factory=list)
    fks: list = field(default_factory=list)
    uniques: list = field(default_factory=list)
    checks: list = field(default_factory=list)

    def col(self, name: str) -> Column:
        return next(c for c in self.columns if c.name == name)

    @property
    def fk_columns(self) -> set:
        return {c for fk in self.fks for c in fk.columns}


@dataclass
class Schema:
    dialect: str
    tables: dict = field(default_factory=dict)   # nombre -> Table

    # ----------------------------------------------------------- relaciones
    def referenced_by(self, table: str) -> list:
        """Lista de (tabla_hija, fk) que apuntan a `table`."""
        return [(t.name, fk) for t in self.tables.values() for fk in t.fks
                if fk.ref_table == table and t.name != table]

    def is_junction(self, table: str) -> bool:
        """Tabla puente N:M: ≥2 FKs hacia tablas distintas, nadie la referencia,
        y sus columnas propias (no FK, no PK autogenerada) son pocas (atributos de la relación)."""
        t = self.tables[table]
        targets = {fk.ref_table for fk in t.fks if fk.ref_table != table}
        if len(t.fks) != 2 or len(targets) != 2 or self.referenced_by(table):
            return False
        fk_cols = t.fk_columns
        pk_all_fk = bool(t.pk) and set(t.pk) <= fk_cols
        own = [c for c in t.columns if c.name not in fk_cols and not (c.name in t.pk and c.auto)]
        return pk_all_fk or len(own) <= 3

    def fk_is_unique(self, table: str, fk: ForeignKey) -> bool:
        t = self.tables[table]
        cols = set(fk.columns)
        return set(t.pk) == cols or any(set(u) == cols for u in t.uniques)

    def topological_order(self) -> list:
        """Tablas padre antes que hijas (se ignoran autorreferencias y se rompen ciclos)."""
        deps = {n: {fk.ref_table for fk in t.fks if fk.ref_table != n and fk.ref_table in self.tables}
                for n, t in self.tables.items()}
        order, done = [], set()
        while len(order) < len(deps):
            ready = sorted(n for n, d in deps.items() if n not in done and d <= done)
            if not ready:  # ciclo: se elige la tabla con menos dependencias pendientes
                pending = [n for n in deps if n not in done]
                ready = [min(pending, key=lambda n: len(deps[n] - done))]
            for n in ready:
                order.append(n)
                done.add(n)
        return order

    def summary_rows(self) -> list:
        rows = []
        for t in self.tables.values():
            fks = "; ".join(f"({', '.join(fk.columns)}) → {fk.ref_table}({', '.join(fk.ref_columns)})"
                            for fk in t.fks)
            rows.append((t.name, len(t.columns), ", ".join(t.pk) or "—", fks or "—"))
        return rows

    def describe(self) -> str:
        out = []
        for t in self.tables.values():
            out.append(f"TABLA {t.name}  PK=({', '.join(t.pk)})")
            for c in t.columns:
                flags = []
                if c.name in t.pk:
                    flags.append("PK")
                if c.auto:
                    flags.append("AUTO")
                if not c.nullable:
                    flags.append("NOT NULL")
                if c.enum_values:
                    flags.append(f"ENUM{c.enum_values}")
                out.append(f"   - {c.name}: {c.column_type} {' '.join(flags)}")
            for fk in t.fks:
                out.append(f"   FK {fk.name}: ({', '.join(fk.columns)}) → "
                           f"{fk.ref_table}({', '.join(fk.ref_columns)})")
            for u in t.uniques:
                out.append(f"   UNIQUE ({', '.join(u)})")
            for ch in t.checks:
                out.append(f"   CHECK {ch}")
        return "\n".join(out)

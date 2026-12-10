"""Orquestador del flujo multi-agente. No conoce la interfaz: comunica el progreso
mediante un callback `emit(evento, **datos)` que la capa de presentación consume."""
import traceback
from dataclasses import dataclass, field

from app.agents import cassandra_agent, inspector, mongo_agent, neo4j_agent
from app.agents.corrector import correct_until_valid
from app.agents.detector import detect_dialect
from app.agents.populator import Populator
from app.config import MAX_ROWS, MIN_ROWS, OUTPUT_DIR

PHASES = [
    ("Agente Detector/Corrector SQL", "Detección de dialecto y corrección"),
    ("Agente Inspector", "Materialización e information_schema"),
    ("Agente Poblador", "Poblado sintético"),
    ("Agente MongoDB", "Migración documental"),
    ("Agente Cassandra", "Migración columnar"),
    ("Agente Neo4j", "Migración a grafos"),
]


@dataclass
class PipelineState:
    sql: str = ""
    rows: int = 10
    dialect: str | None = None
    corrected_sql: str | None = None
    schema: object = None
    results: dict = field(default_factory=dict)


class Orchestrator:
    def __init__(self, emit):
        self.emit = emit
        self.state = PipelineState()

    def _log(self, agent):
        return lambda msg: self.emit("log", agent=agent, message=msg)

    def run(self, sql: str, rows: int, start: int = 0, end: int = len(PHASES) - 1):
        if not (MIN_ROWS <= rows <= MAX_ROWS):
            raise ValueError(f"La cantidad de registros debe estar entre {MIN_ROWS} y {MAX_ROWS}.")
        if start == 0 or sql != self.state.sql:
            self.state = PipelineState(sql=sql, rows=rows)
            start = 0
        self.state.rows = rows
        steps = [self._phase1, self._phase2, self._phase3, self._phase4, self._phase5, self._phase6]
        for i in range(start, end + 1):
            agent, title = PHASES[i]
            self.emit("phase", index=i, status="running", agent=agent, title=title)
            try:
                steps[i](self._log(agent))
            except Exception as exc:
                self._log(agent)(f"ERROR: {exc}\n{traceback.format_exc(limit=3)}")
                self.emit("phase", index=i, status="error", agent=agent, title=title)
                self.emit("done", ok=False, error=f"{agent}: {exc}")
                return
            self.emit("phase", index=i, status="ok", agent=agent, title=title)
        self.emit("done", ok=True, error=None)

    def requires(self, phase: int) -> str | None:
        """Mensaje si una fase no puede ejecutarse aislada por falta de las anteriores."""
        s = self.state
        if phase >= 1 and not s.corrected_sql:
            return "Primero ejecuta la fase 1 (detección y corrección)."
        if phase >= 2 and s.schema is None:
            return "Primero ejecuta la fase 2 (materialización)."
        return None

    # ---------------------------------------------------------------- fases
    def _phase1(self, log):
        s = self.state
        det = detect_dialect(s.sql)
        s.dialect = det.dialect
        log(f"Dialecto detectado: {det.dialect.upper()} (puntajes {det.scores}, confianza {det.confidence})")
        self.emit("result", key="detection", data=det)
        res = correct_until_valid(s.sql, det.dialect, log)
        s.corrected_sql = res.corrected
        out = OUTPUT_DIR / f"script_corregido_{det.dialect}.sql"
        out.write_text(res.corrected, encoding="utf-8")
        self.emit("result", key="correction", data={"result": res, "path": str(out)})
        if not res.valid:
            raise RuntimeError("No se logró validar el script tras el máximo de reintentos.")
        log(f"Script corregido guardado en {out}")

    def _phase2(self, log):
        s = self.state
        n = inspector.materialize(s.corrected_sql, s.dialect, log)
        s.schema = inspector.inspect_schema(s.dialect)
        if not s.schema.tables:
            raise RuntimeError("El script no creó ninguna tabla en el sandbox.")
        log(f"{n} sentencias DDL aplicadas; {len(s.schema.tables)} tablas leídas de information_schema:")
        log(s.schema.describe())
        self.emit("result", key="schema", data=s.schema)

    def _phase3(self, log):
        s = self.state
        # Se re-materializa para garantizar tablas vacías y la cantidad EXACTA solicitada
        inspector.materialize(s.corrected_sql, s.dialect, lambda m: None)
        stats = Populator(s.dialect, s.schema, s.rows, log).run()
        counts = inspector.row_counts(s.dialect, s.schema)
        exact = all(c == s.rows for c in counts.values())
        log(("✔ Cantidad exacta verificada con COUNT(*): " if exact else "⚠ Conteos: ") + str(counts))
        self.emit("result", key="population", data={"stats": stats, "counts": counts,
                                                     "requested": s.rows})

    def _phase4(self, log):
        r = mongo_agent.migrate(self.state.dialect, self.state.schema, log)
        self.state.results["mongo"] = r
        self.emit("result", key="mongo", data=r)

    def _phase5(self, log):
        r = cassandra_agent.migrate(self.state.dialect, self.state.schema, log)
        self.state.results["cassandra"] = r
        self.emit("result", key="cassandra", data=r)

    def _phase6(self, log):
        r = neo4j_agent.migrate(self.state.dialect, self.state.schema, log)
        self.state.results["neo4j"] = r
        self.emit("result", key="neo4j", data=r)


def check_services() -> dict:
    """Comprueba la conectividad con los cinco contenedores."""
    from app.db import nosql, relational
    status = {}
    checks = {
        "PostgreSQL": lambda: relational.ping(relational.POSTGRES),
        "MySQL": lambda: relational.ping(relational.MYSQL),
        "MongoDB": lambda: nosql.mongo_client().admin.command("ping"),
        "Neo4j": lambda: nosql.neo4j_driver().close(),
        "Cassandra": nosql.cassandra_ping,
    }
    for name, fn in checks.items():
        try:
            fn()
            status[name] = "OK"
        except Exception as exc:
            status[name] = f"FALLA: {str(exc).splitlines()[0][:120]}"
    return status

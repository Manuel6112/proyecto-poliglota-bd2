"""Agente 1b: validación estática (sqlglot) + validación real con ROLLBACK en Docker,
y corrección iterativa con Gemini hasta lograr validación completa."""
import logging
import re
from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp
from sqlglot.errors import ErrorLevel

from app.agents import llm
from app.agents.sql_utils import executable_statements
from app.config import settings
from app.db.relational import MYSQL, validate_with_rollback

SQLGLOT_DIALECT = {MYSQL: "mysql", "postgresql": "postgres"}
ENGINE_NAME = {MYSQL: "MySQL 8", "postgresql": "PostgreSQL 16"}


@dataclass
class ValidationReport:
    static_errors: list = field(default_factory=list)
    runtime_errors: list = field(default_factory=list)

    @property
    def ok(self) -> bool:
        # El motor real es la autoridad final; sqlglot es un filtro previo.
        return not self.runtime_errors and not self.static_errors

    def as_text(self) -> str:
        lines = []
        for e in self.static_errors:
            lines.append(f"[sqlglot] sentencia #{e['index']}: {e['error']}")
        for e in self.runtime_errors:
            lines.append(f"[motor] sentencia #{e['index']}: {e['error']}\n    SQL: {e['statement'][:300]}")
        return "\n".join(lines) or "Sin errores"


@dataclass
class CorrectionResult:
    original: str
    corrected: str
    valid: bool
    iterations: list = field(default_factory=list)  # [{intento, errores}]


logging.getLogger("sqlglot").setLevel(logging.ERROR)


def static_validate(sql: str, dialect: str) -> list[dict]:
    errors = []
    read = SQLGLOT_DIALECT[dialect]
    for i, stmt in enumerate(executable_statements(sql), 1):
        try:
            parsed = sqlglot.parse(stmt, read=read, error_level=ErrorLevel.RAISE)
            if not parsed or parsed[0] is None:
                errors.append({"index": i, "error": "Sentencia vacía o no reconocida"})
            elif (isinstance(parsed[0], exp.Command)
                  and re.match(r"\s*CREATE\s+(TABLE|INDEX|VIEW)\b", stmt, re.I)):
                # sqlglot degrada a Command lo que no logra analizar: en DDL es sospechoso
                errors.append({"index": i, "error": "sqlglot no pudo analizar la sentencia "
                                                    "(sintaxis no reconocida)"})
        except Exception as exc:  # ParseError / TokenError
            errors.append({"index": i, "error": str(exc).splitlines()[0][:300]})
    return errors


def validate(sql: str, dialect: str) -> ValidationReport:
    report = ValidationReport(static_errors=static_validate(sql, dialect))
    report.runtime_errors = validate_with_rollback(dialect, executable_statements(sql))
    if not report.runtime_errors and report.static_errors:
        # El motor real aceptó el script: los avisos de sqlglot son falsos positivos
        # (sqlglot no cubre el 100% de la gramática de cada motor).
        report.static_errors = []
    return report


PROMPT = """Eres un DBA experto en {engine}. El siguiente script SQL tiene errores.
Corrígelo para que se ejecute sin errores en {engine}, cumpliendo estas reglas:
- Mantén el mismo dialecto ({engine}); no lo conviertas a otro motor.
- Conserva TODAS las tablas, columnas, llaves primarias, llaves foráneas y restricciones
  que el autor pretendía (corrige nombres mal escritos, tipos inválidos, comas o
  paréntesis faltantes, referencias a columnas/tablas inexistentes, orden de creación).
- Si una tabla hija se crea antes que su tabla padre, reordena las sentencias.
- Los tipos de una FK deben coincidir con los de la PK referenciada.
- No incluyas CREATE DATABASE, USE, CREATE SCHEMA ni prefijos de esquema.
- Puedes conservar los INSERT existentes solo si son válidos con el esquema corregido.
- Responde ÚNICAMENTE con el script completo corregido dentro de un bloque ```sql```.

Errores reportados por el validador estático (sqlglot) y por el motor real en Docker:
{errors}

Script:
```sql
{script}
```
"""


def correct_until_valid(sql: str, dialect: str, log=lambda m: None) -> CorrectionResult:
    current = sql
    result = CorrectionResult(original=sql, corrected=sql, valid=False)
    max_retries = max(1, settings.max_correction_retries)

    for attempt in range(0, max_retries + 1):
        log(f"Validación #{attempt + 1}: sqlglot + ejecución real con ROLLBACK en Docker…")
        report = validate(current, dialect)
        result.iterations.append({"intento": attempt + 1, "errores": report.as_text()})
        if report.ok:
            log("✔ Script válido (estático y en motor real).")
            result.corrected, result.valid = current, True
            return result
        n_err = len(report.runtime_errors) + len(report.static_errors)
        log(f"✘ {n_err} error(es) encontrados:\n{report.as_text()}")
        if attempt == max_retries:
            break
        log(f"Solicitando corrección a Gemini ({settings.gemini_model}), intento {attempt + 1}/{max_retries}…")
        try:
            answer = llm.generate(PROMPT.format(engine=ENGINE_NAME[dialect],
                                                errors=report.as_text(), script=current))
        except llm.LLMUnavailable:
            raise
        except Exception as exc:
            log(f"Error llamando a Gemini: {exc}")
            continue
        fixed = llm.extract_code_block(answer, "sql")
        if fixed.strip():
            current = fixed
    result.corrected = current
    return result

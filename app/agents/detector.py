"""Agente 1a: detección estricta de dialecto (MySQL vs PostgreSQL) por patrones ponderados."""
import logging
import re
from dataclasses import dataclass, field

import sqlglot
from sqlglot.errors import ErrorLevel

from app.agents.sql_utils import split_statements, strip_comments_and_literals
from app.db.relational import MYSQL, POSTGRES

# (descripción, regex, peso). Se evalúan SOBRE EL TEXTO LIMPIO (sin comentarios ni literales).
MYSQL_PATTERNS = [
    ("AUTO_INCREMENT", r"\bAUTO_INCREMENT\b", 5),
    ("Identificadores con backticks `x`", r"`[^`]+`", 4),
    ("ENGINE=...", r"\bENGINE\s*=", 5),
    ("DEFAULT CHARSET / CHARACTER SET=", r"\b(DEFAULT\s+)?(CHARSET|CHARACTER\s+SET)\s*=", 3),
    ("COLLATE=...", r"\bCOLLATE\s*=", 2),
    ("UNSIGNED", r"\bUNSIGNED\b", 3),
    ("TINYINT / MEDIUMINT", r"\b(TINYINT|MEDIUMINT)\b", 2),
    ("TINYTEXT / MEDIUMTEXT / LONGTEXT / LONGBLOB", r"\b(TINY|MEDIUM|LONG)(TEXT|BLOB)\b", 3),
    ("DATETIME", r"\bDATETIME\b", 1),
    ("INT(n) con ancho de visualización", r"\b(INT|INTEGER|BIGINT|SMALLINT)\s*\(\s*\d+\s*\)", 2),
    ("ENUM(...) en columna", r"\bENUM\s*\(", 2),
    ("ON UPDATE CURRENT_TIMESTAMP", r"\bON\s+UPDATE\s+CURRENT_TIMESTAMP\b", 3),
    ("YEAR(n) / tipo YEAR", r"\bYEAR\b(?!\s*\()", 1),
    ("IFNULL()", r"\bIFNULL\s*\(", 2),
    ("SET FOREIGN_KEY_CHECKS", r"\bFOREIGN_KEY_CHECKS\b", 4),
    ("KEY idx (col) inline", r",\s*(UNIQUE\s+)?KEY\s+\w+\s*\(", 2),
]

POSTGRES_PATTERNS = [
    ("SERIAL / BIGSERIAL / SMALLSERIAL", r"\b(BIG|SMALL)?SERIAL\b", 5),
    ("GENERATED ... AS IDENTITY", r"\bGENERATED\s+(ALWAYS|BY\s+DEFAULT)\s+AS\s+IDENTITY\b", 5),
    ("Cast con ::", r"::\s*\w+", 4),
    ("TIMESTAMPTZ / WITH TIME ZONE", r"\b(TIMESTAMPTZ|WITH\s+TIME\s+ZONE)\b", 3),
    ("JSONB", r"\bJSONB\b", 4),
    ("BYTEA", r"\bBYTEA\b", 4),
    ("CREATE TYPE ... AS ENUM", r"\bCREATE\s+TYPE\s+\w+\s+AS\s+ENUM\b", 5),
    ("CREATE SEQUENCE / nextval()", r"\b(CREATE\s+SEQUENCE|NEXTVAL\s*\()", 4),
    ("CREATE EXTENSION", r"\bCREATE\s+EXTENSION\b", 5),
    ("Arreglos tipo[]", r"\b\w+\s*\[\s*\]", 3),
    ("RETURNING", r"\bRETURNING\b", 2),
    ("ILIKE", r"\bILIKE\b", 3),
    ("Bloques $$ (PL/pgSQL)", r"\$\$", 3),
    ("UUID / gen_random_uuid()", r"\b(GEN_RANDOM_UUID|UUID_GENERATE_V4)\s*\(", 3),
    ("DOUBLE PRECISION", r"\bDOUBLE\s+PRECISION\b", 1),
    ("Tipos de red INET / CIDR", r"\b(INET|CIDR|MACADDR)\b", 3),
    ("COMMENT ON", r"\bCOMMENT\s+ON\b", 3),
    ("Identificadores con comillas dobles", r"\"[A-Za-z_][\w]*\"\s*(\(|\.|\s+[A-Z])", 1),
]


@dataclass
class DetectionResult:
    dialect: str
    scores: dict
    matches: dict = field(default_factory=dict)   # dialecto -> [(patrón, ocurrencias, puntos)]
    confidence: str = "alta"
    tie_breaker: str = ""


def _evaluate(text: str, patterns) -> tuple[int, list]:
    total, found = 0, []
    for desc, rx, weight in patterns:
        hits = len(re.findall(rx, text, flags=re.IGNORECASE))
        if hits:
            pts = weight * min(hits, 3)  # saturación para que un patrón no domine solo
            total += pts
            found.append((desc, hits, pts))
    return total, found


logging.getLogger("sqlglot").setLevel(logging.ERROR)


def _sqlglot_errors(sql: str, read: str) -> int:
    errors = 0
    for stmt in split_statements(sql):
        try:
            sqlglot.parse(stmt, read=read, error_level=ErrorLevel.RAISE)
        except Exception:
            errors += 1
    return errors


def detect_dialect(sql: str) -> DetectionResult:
    clean = strip_comments_and_literals(sql)
    my_score, my_found = _evaluate(clean, MYSQL_PATTERNS)
    pg_score, pg_found = _evaluate(clean, POSTGRES_PATTERNS)
    scores = {MYSQL: my_score, POSTGRES: pg_score}
    matches = {MYSQL: my_found, POSTGRES: pg_found}

    if my_score != pg_score:
        dialect = MYSQL if my_score > pg_score else POSTGRES
        diff = abs(my_score - pg_score)
        confidence = "alta" if diff >= 5 else "media"
        return DetectionResult(dialect, scores, matches, confidence)

    # Empate: desempate por análisis estático con sqlglot (menos errores de parseo gana)
    my_err = _sqlglot_errors(sql, "mysql")
    pg_err = _sqlglot_errors(sql, "postgres")
    dialect = MYSQL if my_err < pg_err else POSTGRES
    return DetectionResult(
        dialect, scores, matches, "baja",
        tie_breaker=f"Empate de puntaje; sqlglot: errores MySQL={my_err}, PostgreSQL={pg_err}",
    )

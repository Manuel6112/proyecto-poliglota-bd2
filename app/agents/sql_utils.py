"""Utilidades léxicas para scripts SQL: limpieza, separación y clasificación."""
import re

_DOLLAR_TAG = re.compile(r"\$[A-Za-z_]*\$")


def strip_comments_and_literals(sql: str) -> str:
    """Elimina comentarios (--, #, /* */) y reemplaza literales '...' por ''.

    Se usa antes de buscar patrones de dialecto para que un comentario o un texto
    como 'AUTO_INCREMENT' dentro de un INSERT no altere la detección.
    """
    out = []
    i, n = 0, len(sql)
    while i < n:
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ""
        if ch == "-" and nxt == "-":
            j = sql.find("\n", i)
            i = n if j == -1 else j
        elif ch == "#" and (i == 0 or sql[i - 1] in " \t\n\r;"):
            j = sql.find("\n", i)
            i = n if j == -1 else j
        elif ch == "/" and nxt == "*":
            j = sql.find("*/", i + 2)
            i = n if j == -1 else j + 2
            out.append(" ")
        elif ch == "'":
            j = i + 1
            while j < n:
                if sql[j] == "\\" and j + 1 < n:
                    j += 2
                    continue
                if sql[j] == "'":
                    if j + 1 < n and sql[j + 1] == "'":
                        j += 2
                        continue
                    break
                j += 1
            out.append("''")
            i = j + 1
        elif ch == "$":
            m = _DOLLAR_TAG.match(sql, i)
            if m:
                tag = m.group(0)
                j = sql.find(tag, m.end())
                out.append("$$ $$")
                i = n if j == -1 else j + len(tag)
            else:
                out.append(ch)
                i += 1
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def split_statements(sql: str) -> list[str]:
    """Divide un script en sentencias respetando comillas, comentarios,
    bloques $$ de PostgreSQL y la directiva DELIMITER de MySQL."""
    statements: list[str] = []
    buf: list[str] = []
    delimiter = ";"
    i, n = 0, len(sql)

    def flush():
        stmt = "".join(buf).strip()
        buf.clear()
        if stmt and strip_comments_and_literals(stmt).strip():
            statements.append(stmt)

    while i < n:
        # Directiva DELIMITER (cliente mysql) al inicio de línea
        if (i == 0 or sql[i - 1] == "\n") and sql[i:i + 9].upper() == "DELIMITER":
            j = sql.find("\n", i)
            line = sql[i:n if j == -1 else j]
            parts = line.split()
            if len(parts) >= 2:
                flush()
                delimiter = parts[1]
                i = n if j == -1 else j + 1
                continue
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ""
        if ch == "-" and nxt == "-":
            j = sql.find("\n", i)
            j = n if j == -1 else j
            buf.append(sql[i:j])
            i = j
        elif ch == "/" and nxt == "*":
            j = sql.find("*/", i + 2)
            j = n if j == -1 else j + 2
            buf.append(sql[i:j])
            i = j
        elif ch in ("'", '"', "`"):
            j = i + 1
            while j < n:
                if sql[j] == "\\" and ch != "`" and j + 1 < n:
                    j += 2
                    continue
                if sql[j] == ch:
                    if j + 1 < n and sql[j + 1] == ch:
                        j += 2
                        continue
                    break
                j += 1
            buf.append(sql[i:j + 1])
            i = j + 1
        elif ch == "$" and _DOLLAR_TAG.match(sql, i):
            tag = _DOLLAR_TAG.match(sql, i).group(0)
            j = sql.find(tag, i + len(tag))
            j = n if j == -1 else j + len(tag)
            buf.append(sql[i:j])
            i = j
        elif sql.startswith(delimiter, i):
            flush()
            i += len(delimiter)
        else:
            buf.append(ch)
            i += 1
    flush()
    return statements


_FIRST_WORDS = re.compile(r"^\s*([A-Za-z\\]+)(?:\s+([A-Za-z]+))?(?:\s+([A-Za-z]+))?")


def _head(stmt: str) -> list[str]:
    clean = strip_comments_and_literals(stmt).strip()
    m = _FIRST_WORDS.match(clean)
    return [w.upper() for w in m.groups() if w] if m else []


def is_environment_statement(stmt: str) -> bool:
    """Sentencias que cambian de base de datos y romperían el aislamiento del sandbox."""
    h = _head(stmt)
    if not h:
        return False
    if h[0] in ("USE", "\\C", "\\CONNECT"):
        return True
    if h[0] in ("CREATE", "DROP") and len(h) > 1:
        if h[1] == "DATABASE":
            return True
        if h[1] == "SCHEMA" or (len(h) > 2 and h[1] == "OR" and h[2] == "SCHEMA"):
            return True
    return False


def is_dml(stmt: str) -> bool:
    h = _head(stmt)
    return bool(h) and h[0] in ("INSERT", "UPDATE", "DELETE", "REPLACE", "SELECT", "COPY",
                                "TRUNCATE", "WITH")


def is_transaction_control(stmt: str) -> bool:
    h = _head(stmt)
    return bool(h) and h[0] in ("BEGIN", "COMMIT", "ROLLBACK", "START", "SAVEPOINT")


def executable_statements(sql: str) -> list[str]:
    """Sentencias a validar: sin cambios de BD ni control transaccional propio."""
    return [s for s in split_statements(sql)
            if not is_environment_statement(s) and not is_transaction_control(s)]


def ddl_statements(sql: str) -> list[str]:
    """Solo DDL: se materializa el esquema vacío para poblarlo con la cantidad exacta."""
    return [s for s in executable_statements(sql) if not is_dml(s)]

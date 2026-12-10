"""Conexiones a PostgreSQL y MySQL (sandbox de validación y materialización)."""
import uuid
from contextlib import contextmanager

import psycopg2
import pymysql

from app.config import settings

POSTGRES = "postgresql"
MYSQL = "mysql"


def quote_ident(dialect: str, name: str) -> str:
    if dialect == MYSQL:
        return "`" + name.replace("`", "``") + "`"
    return '"' + name.replace('"', '""') + '"'


# ----------------------------------------------------------------- PostgreSQL
def pg_connect(autocommit: bool = False):
    try:
        conn = psycopg2.connect(
            host=settings.pg_host, port=settings.pg_port, user=settings.pg_user,
            password=settings.pg_password, dbname=settings.pg_db, connect_timeout=10,
            options="-c lc_messages=C",
        )
    except UnicodeDecodeError as exc:
        # libpq en Windows devuelve mensajes en el idioma local (latin-1): suele ser un
        # fallo de autenticación contra OTRO PostgreSQL instalado en el mismo puerto.
        raise ConnectionError(
            f"No se pudo conectar a PostgreSQL en {settings.pg_host}:{settings.pg_port} "
            "(¿hay un PostgreSQL local usando ese puerto? Cambia POSTGRES_PORT en .env)") from exc
    conn.autocommit = autocommit
    return conn


# ---------------------------------------------------------------------- MySQL
def my_connect(database: str | None = None, autocommit: bool = False):
    return pymysql.connect(
        host=settings.my_host, port=settings.my_port, user=settings.my_user,
        password=settings.my_password, database=database, autocommit=autocommit,
        charset="utf8mb4", connect_timeout=10,
    )


# ------------------------------------------------------------ Validación real
def validate_with_rollback(dialect: str, statements: list[str]) -> list[dict]:
    """Ejecuta el script en el motor real dentro de una transacción y hace ROLLBACK.

    Devuelve la lista de errores ({index, statement, error}); vacía si todo pasó.
    - PostgreSQL: el DDL es transaccional, así que BEGIN ... ROLLBACK deshace todo.
      Se usa un esquema temporal para aislar la prueba.
    - MySQL: el DDL provoca COMMIT implícito, por lo que además de START TRANSACTION
      / ROLLBACK la prueba se hace en una base de datos desechable que se elimina.
    """
    errors: list[dict] = []
    if dialect == POSTGRES:
        schema = "val_" + uuid.uuid4().hex[:10]
        conn = pg_connect(autocommit=False)
        try:
            cur = conn.cursor()
            cur.execute(f'CREATE SCHEMA "{schema}"')
            cur.execute(f'SET LOCAL search_path TO "{schema}"')
            for i, stmt in enumerate(statements, 1):
                cur.execute("SAVEPOINT sp")
                try:
                    cur.execute(stmt)
                    cur.execute("RELEASE SAVEPOINT sp")
                except psycopg2.Error as exc:
                    cur.execute("ROLLBACK TO SAVEPOINT sp")
                    errors.append({"index": i, "statement": stmt,
                                   "error": (exc.pgerror or str(exc)).strip()})
        finally:
            conn.rollback()  # ROLLBACK de toda la prueba
            conn.close()
    else:
        dbname = "val_" + uuid.uuid4().hex[:10]
        admin = my_connect(autocommit=True)
        try:
            with admin.cursor() as c:
                c.execute(f"CREATE DATABASE `{dbname}`")
            conn = my_connect(database=dbname, autocommit=False)
            try:
                with conn.cursor() as cur:
                    cur.execute("START TRANSACTION")
                    for i, stmt in enumerate(statements, 1):
                        try:
                            cur.execute(stmt)
                        except pymysql.MySQLError as exc:
                            errors.append({"index": i, "statement": stmt, "error": str(exc)})
                conn.rollback()
            finally:
                conn.close()
        finally:
            with admin.cursor() as c:
                c.execute(f"DROP DATABASE IF EXISTS `{dbname}`")
            admin.close()
    return errors


# ------------------------------------------------------------ Sandbox (real)
@contextmanager
def sandbox_connection(dialect: str):
    """Conexión autocommit apuntando al sandbox donde vive el esquema materializado."""
    if dialect == POSTGRES:
        conn = pg_connect(autocommit=True)
        with conn.cursor() as cur:
            cur.execute(f'SET search_path TO "{settings.pg_sandbox_schema}"')
    else:
        conn = my_connect(database=settings.my_sandbox_db, autocommit=True)
    try:
        yield conn
    finally:
        conn.close()


def reset_sandbox(dialect: str) -> None:
    if dialect == POSTGRES:
        conn = pg_connect(autocommit=True)
        with conn.cursor() as cur:
            cur.execute(f'DROP SCHEMA IF EXISTS "{settings.pg_sandbox_schema}" CASCADE')
            cur.execute(f'CREATE SCHEMA "{settings.pg_sandbox_schema}"')
        conn.close()
    else:
        conn = my_connect(autocommit=True)
        with conn.cursor() as cur:
            cur.execute(f"DROP DATABASE IF EXISTS `{settings.my_sandbox_db}`")
            cur.execute(f"CREATE DATABASE `{settings.my_sandbox_db}` "
                        "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci")
        conn.close()


def sandbox_schema_name(dialect: str) -> str:
    return settings.pg_sandbox_schema if dialect == POSTGRES else settings.my_sandbox_db


def is_db_error(exc: Exception) -> bool:
    return isinstance(exc, (psycopg2.Error, pymysql.MySQLError))


def ping(dialect: str) -> None:
    conn = pg_connect(autocommit=True) if dialect == POSTGRES else my_connect(autocommit=True)
    conn.close()

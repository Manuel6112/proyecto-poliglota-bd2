"""Conexiones a MongoDB, Apache Cassandra y Neo4j."""
import subprocess

from app.config import settings


# -------------------------------------------------------------------- MongoDB
def mongo_client():
    from pymongo import MongoClient
    return MongoClient(
        host=settings.mongo_host, port=settings.mongo_port,
        username=settings.mongo_user, password=settings.mongo_password,
        serverSelectionTimeoutMS=8000,
    )


# ------------------------------------------------------------------ Cassandra
def cassandra_session():
    """Devuelve (cluster, session) usando el driver oficial.

    En Python 3.12+ el reactor asyncore ya no existe, por eso se fuerza el
    reactor asyncio si está disponible.
    """
    from cassandra.cluster import Cluster

    kwargs = {"contact_points": [settings.cassandra_host], "port": settings.cassandra_port,
              "connect_timeout": 15}
    try:
        from cassandra.io.asyncioreactor import AsyncioConnection
        kwargs["connection_class"] = AsyncioConnection
    except Exception:  # pragma: no cover - depende de la versión del driver
        pass
    cluster = Cluster(**kwargs)
    session = cluster.connect()
    session.default_timeout = 60
    return cluster, session


def cassandra_ping() -> str:
    """Comprueba Cassandra con el driver; si no está instalado, con cqlsh en el contenedor."""
    try:
        cluster, _ = cassandra_session()
        cluster.shutdown()
        return "driver"
    except ImportError:
        cqlsh_execute("DESCRIBE KEYSPACES;")
        return "cqlsh"


def cqlsh_execute(cql_script: str) -> str:
    """Alternativa: ejecutar un script CQL con cqlsh dentro del contenedor Docker."""
    proc = subprocess.run(
        ["docker", "exec", "-i", settings.cassandra_container, "cqlsh",
         "--request-timeout=180", "--connect-timeout=30"],
        input=cql_script, capture_output=True, text=True, encoding="utf-8", timeout=600,
    )
    if proc.returncode != 0 or "Error" in proc.stderr:
        raise RuntimeError(f"cqlsh falló: {proc.stderr.strip()[:2000]}")
    return proc.stdout


# ---------------------------------------------------------------------- Neo4j
def neo4j_driver():
    from neo4j import GraphDatabase
    driver = GraphDatabase.driver(settings.neo4j_uri,
                                  auth=(settings.neo4j_user, settings.neo4j_password))
    driver.verify_connectivity()
    return driver

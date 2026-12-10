"""Configuración centralizada. Todo se lee de variables de entorno / archivo .env."""
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

OUTPUT_DIR = BASE_DIR / "salidas"
OUTPUT_DIR.mkdir(exist_ok=True)


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


@dataclass(frozen=True)
class Settings:
    gemini_api_key: str = _env("GEMINI_API_KEY")
    gemini_model: str = _env("GEMINI_MODEL", "gemini-3.5-flash")
    max_correction_retries: int = int(_env("MAX_CORRECTION_RETRIES", "5"))

    pg_host: str = _env("POSTGRES_HOST", "localhost")
    pg_port: int = int(_env("POSTGRES_PORT", "5432"))
    pg_user: str = _env("POSTGRES_USER", "poliglota")
    pg_password: str = _env("POSTGRES_PASSWORD")
    pg_db: str = _env("POSTGRES_DB", "poliglota")
    pg_sandbox_schema: str = "sandbox"

    my_host: str = _env("MYSQL_HOST", "localhost")
    my_port: int = int(_env("MYSQL_PORT", "3306"))
    my_user: str = _env("MYSQL_USER", "root")
    my_password: str = _env("MYSQL_PASSWORD")
    my_sandbox_db: str = "sandbox"

    mongo_host: str = _env("MONGO_HOST", "localhost")
    mongo_port: int = int(_env("MONGO_PORT", "27017"))
    mongo_user: str = _env("MONGO_USER", "poliglota")
    mongo_password: str = _env("MONGO_PASSWORD")
    mongo_db: str = _env("MONGO_DATABASE", "poliglota")

    cassandra_host: str = _env("CASSANDRA_HOST", "localhost")
    cassandra_port: int = int(_env("CASSANDRA_PORT", "9042"))
    cassandra_keyspace: str = _env("CASSANDRA_KEYSPACE", "poliglota")
    cassandra_container: str = _env("CASSANDRA_CONTAINER", "poliglota_cassandra")

    neo4j_uri: str = _env("NEO4J_URI", "bolt://localhost:7687")
    neo4j_user: str = _env("NEO4J_USER", "neo4j")
    neo4j_password: str = _env("NEO4J_PASSWORD")


settings = Settings()

MIN_ROWS, MAX_ROWS = 1, 50

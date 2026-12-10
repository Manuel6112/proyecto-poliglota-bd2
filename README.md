# Persistencia Políglota con Agentes de IA

Aplicación de escritorio (**Tkinter**) que orquesta un flujo multi-agente sobre contenedores Docker:
recibe un script SQL (MySQL o PostgreSQL), detecta el dialecto, valida y corrige errores con
**Gemini**, materializa el esquema, lo puebla con datos sintéticos y lo migra a **MongoDB**,
**Apache Cassandra** y **Neo4j**.

Proyecto final de Bases de Datos II, Politécnico Colombiano Jaime Isaza Cadavid.

---

## 1. Arquitectura

```
proyecto_poliglota/
├── app/
│   ├── main.py                 # Punto de entrada (python -m app.main)
│   ├── config.py               # Configuración desde .env (sin credenciales en el código)
│   ├── gui/                    # CAPA DE PRESENTACIÓN (Tkinter)
│   │   └── main_window.py      #   ventana, pestañas, hilo de fondo + cola de eventos
│   ├── agents/                 # CAPA DE LÓGICA (agentes)
│   │   ├── orchestrator.py     #   encadena las 6 fases y emite eventos a la GUI
│   │   ├── detector.py         #   Fase 1a: patrones ponderados MySQL vs PostgreSQL
│   │   ├── corrector.py        #   Fase 1b: sqlglot + ROLLBACK en Docker + ciclo con Gemini
│   │   ├── llm.py              #   cliente Gemini (API key solo por variable de entorno)
│   │   ├── inspector.py        #   Fase 2: materialización + information_schema
│   │   ├── schema_model.py     #   modelo del esquema, N:M, orden topológico
│   │   ├── populator.py        #   Fase 3: poblado sintético con autocorrección
│   │   ├── mongo_agent.py      #   Fase 4: embebido vs. referencia
│   │   ├── cassandra_agent.py  #   Fase 5: modelo query-driven (partición/clustering)
│   │   └── neo4j_agent.py      #   Fase 6: nodos y relaciones dirigidas
│   └── db/                     # CAPA DE ACCESO A DATOS
│       ├── relational.py       #   PostgreSQL / MySQL (validación con ROLLBACK, sandbox)
│       └── nosql.py            #   MongoDB / Cassandra (driver o cqlsh) / Neo4j
├── ejemplos_sql/               # Scripts de prueba con errores intencionales
├── tests/                      # Pruebas unitarias offline
├── docs/INFORME_TECNICO.md     # Plantilla del informe de evidencias
├── salidas/                    # (generada) script corregido, .cql, .cypher, JSON de Mongo
├── docker-compose.yml          # 5 motores
├── requirements.txt
└── .env.example
```

La GUI no importa ningún driver de base de datos: solo habla con el `Orchestrator`, que corre en un
`threading.Thread` y publica eventos (`log`, `phase`, `result`, `done`) en una `queue.Queue` que la
ventana consume con `after()`. Así la interfaz no se congela mientras trabajan los agentes.

## 2. Requisitos

| Herramienta | Versión recomendada |
|---|---|
| Python | **3.12** o 3.13 (en 3.14+ funciona, pero Cassandra se carga con `cqlsh`, ver nota) |
| Docker Desktop | 4.x con Docker Compose v2 |
| RAM libre para Docker | ~4 GB (Cassandra y Neo4j son los más pesados) |
| API Key de Google Gemini | https://aistudio.google.com/apikey |

> **Nota sobre Cassandra:** `cassandra-driver` no publica wheels para Python 3.14+ y compilarlo en
> Windows exige Visual Studio. Por eso `requirements.txt` lo instala solo en Python < 3.14. Si el
> driver no está disponible, el agente Cassandra genera el script CQL y lo ejecuta con
> `docker exec -i poliglota_cassandra cqlsh` (opción que también permite la guía del proyecto).

## 3. Instalación paso a paso

```powershell
# 1. Clonar el repositorio
git clone https://github.com/Manuel6112/proyecto-poliglota-bd2.git
cd proyecto-poliglota-bd2

# 2. Crear y activar el entorno virtual
python -m venv venv
.\venv\Scripts\Activate.ps1        # Windows PowerShell
# source venv/bin/activate          # Linux / macOS

# 3. Instalar dependencias
pip install -r requirements.txt
```

## 4. Configurar credenciales y la API Key

```powershell
copy .env.example .env      # Linux/macOS: cp .env.example .env
```

Edita `.env` y define:

- `GEMINI_API_KEY`: tu clave de Google AI Studio.
- Las contraseñas de PostgreSQL, MySQL, MongoDB y Neo4j (la de Neo4j necesita **mínimo 8 caracteres**).

`.env` está en `.gitignore`: **nunca se sube al repositorio**. El código lee la clave solo con
`os.getenv` (ver [app/config.py](app/config.py)).

## 5. Levantar los contenedores

```powershell
docker compose up -d
docker compose ps        # espera a que los 5 servicios estén "healthy" (Cassandra tarda 1-2 min)
```

| Servicio | Puerto | Herramienta de verificación |
|---|---|---|
| PostgreSQL 16 | 5432 | DBeaver / `docker exec -it poliglota_postgres psql -U <usuario> poliglota` |
| MySQL 8.4 | 3306 | DBeaver / `docker exec -it poliglota_mysql mysql -uroot -p` |
| MongoDB 7 | 27017 | MongoDB Compass / `docker exec -it poliglota_mongodb mongosh -u <usuario> -p` |
| Cassandra 4.1 | 9042 | `docker exec -it poliglota_cassandra cqlsh` |
| Neo4j 5 | 7474 / 7687 | Neo4j Browser en http://localhost:7474 |

## 6. Ejecutar la interfaz

```powershell
python -m app.main
```

1. **🩺 Verificar contenedores**: confirma que los 5 motores responden.
2. **📂 Cargar script .sql**: elige un archivo (por ejemplo de `ejemplos_sql/`). El contenido se ve en la pestaña *Script original*.
3. **Registros por tabla**: un valor entre 1 y 50 (validado).
4. **▶ Ejecutar flujo completo**, o **Ejecutar por fase ▾** para correr una fase sola.
5. Revisa las pestañas: *Consola de agentes*, *Detección de dialecto*, *SQL corregido* (lado a lado, diff, iteraciones y botón de descarga), *Esquema y poblado*, *MongoDB*, *Cassandra* y *Neo4j*.

Pruebas offline (no necesitan Docker ni Gemini):

```powershell
python -m unittest discover tests -v
```

## 7. Las seis fases

| # | Agente | Qué hace |
|---|---|---|
| 1 | Detector / Corrector | Quita comentarios y literales, suma patrones ponderados por motor (p. ej. `AUTO_INCREMENT`, `ENGINE=`, backticks frente a `SERIAL`, `::`, `JSONB`) y desempata con sqlglot. Valida con sqlglot y **ejecuta el script en el contenedor dentro de una transacción con ROLLBACK**. Si hay errores, envía script y errores a Gemini y repite hasta validar (máximo `MAX_CORRECTION_RETRIES`). |
| 2 | Inspector | Reinicia el sandbox (`sandbox`), aplica **solo el DDL** corregido y lee `information_schema.tables/columns/table_constraints/key_column_usage/referential_constraints/check_constraints`. |
| 3 | Poblador | Inserta **exactamente N filas por tabla** en orden topológico. Evita duplicados de PK/UNIQUE, toma las FK de filas reales, deduce rangos de los `CHECK` y, si el motor rechaza una fila, clasifica el error (NOT NULL, UNIQUE, CHECK, FK, longitud, rango), ajusta y reintenta; como último recurso pide valores a Gemini. Al final verifica con `COUNT(*)`. |
| 4 | MongoDB | **Embebe** las hijas 1:N fuertes (una sola FK NOT NULL y nadie las referencia); 1:1 se embebe como subdocumento. **Referencia** por id las N:M (arreglo en el primer extremo) y las entidades independientes o compartidas. |
| 5 | Cassandra | Modelo *query-driven*: `<t>_por_id` (partición = PK), `<hijo>_por_<padre>` (partición = FK, clustering = PK del hijo, con columnas del padre desnormalizadas) y `<b>_por_<a>` / `<a>_por_<b>` para cada N:M. |
| 6 | Neo4j | Una etiqueta por entidad, constraint de unicidad sobre la PK, relaciones `(:Hijo)-[:TIENE_<COL>]->(:Padre)` por cada FK y relaciones directas con propiedades para cada tabla puente. |

### Nota sobre ROLLBACK en MySQL
En MySQL el DDL hace *commit implícito*, así que un `ROLLBACK` no deshace un `CREATE TABLE`. Por eso
el validador de MySQL ejecuta el script dentro de `START TRANSACTION … ROLLBACK` **en una base de
datos desechable** (`val_xxxx`) que se elimina al terminar. En PostgreSQL el DDL sí es transaccional:
se usa `BEGIN` → esquema temporal → `ROLLBACK`.

## 8. Archivos generados (`salidas/`)

- `script_corregido_<dialecto>.sql`: script validado.
- `mongo_documentos_ejemplo.json`: un documento de ejemplo por colección.
- `cassandra_modelo.cql`: keyspace, tablas e INSERTs.
- `neo4j_modelo.cypher`: constraints, carga y consulta de visualización.

## 9. Solución de problemas

| Síntoma | Causa probable |
|---|---|
| `GEMINI_API_KEY no está configurada` | Falta `.env` o la clave sigue con el valor de ejemplo. |
| Cassandra `FALLA` al verificar | Aún está iniciando; espera a que `docker compose ps` la muestre *healthy*. |
| Neo4j no arranca | La contraseña tiene menos de 8 caracteres. |
| `ports are not available ... 3306` o fallo de autenticación en PostgreSQL | Tienes MySQL/PostgreSQL instalados localmente en el mismo puerto. Cambia `MYSQL_PORT` (p. ej. 3307) o `POSTGRES_PORT` (p. ej. 5433) en `.env` y ejecuta `docker compose up -d`. |
| Cambié contraseñas y los motores no aceptan la nueva | Los volúmenes guardan la clave antigua: `docker compose down -v` y vuelve a levantar. |

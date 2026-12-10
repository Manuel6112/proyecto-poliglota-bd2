# Informe técnico de evidencias
**Proyecto:** Persistencia Políglota con Agentes de IA, Bases de Datos II
**Institución:** Politécnico Colombiano Jaime Isaza Cadavid
**Integrantes:** Mercy Yurley Machado Córdoba y Juan Manuel Sierra Marín
**Repositorio:** https://github.com/Manuel6112/proyecto-poliglota-bd2
**Video demostrativo:** _(completar con el enlace)_

---

## 1. Resumen

Se construyó una aplicación de escritorio en **Tkinter** que orquesta seis agentes sobre cinco motores en Docker. La aplicación recibe un script SQL con errores, detecta el dialecto (MySQL o PostgreSQL), lo valida con `sqlglot` y con ejecución real dentro de una transacción con `ROLLBACK`, lo corrige con **Google Gemini** y lo materializa. Luego lo puebla con la cantidad exacta de registros que indica el usuario y lo migra a **MongoDB**, **Apache Cassandra** y **Neo4j**.

Se probaron los dos scripts de `ejemplos_sql/` con **10 registros por tabla**:

| Script | Dialecto detectado | Errores en el intento 1 | Intentos hasta validar | Tablas | Filas por tabla |
|---|---|---|---|---|---|
| `mysql_tienda_con_errores.sql` | MySQL (73 frente a 0 puntos) | 3 de sqlglot + 5 del motor | 2 | 6 | 10/10 |
| `postgres_biblioteca_con_errores.sql` | PostgreSQL (38 frente a 2 puntos) | 1 de sqlglot + 5 del motor | 2 | 7 | 10/10 |

---

## 2. Infraestructura

Los cinco motores se levantan con un único `docker-compose.yml`. Las credenciales se leen del archivo `.env`, que está excluido del repositorio; el repositorio solo incluye `.env.example`.

![docker compose](capturas/01_docker_compose.png)

La interfaz comprueba la conectividad con los cinco contenedores (botón **Verificar contenedores**):

![Verificar contenedores](capturas/02_app_verificar_contenedores.png)

> **Nota de entorno:** el equipo de pruebas tiene MySQL y PostgreSQL instalados de forma nativa. Por eso los contenedores se publicaron en los puertos **3307** y **5433**, configurables desde `.env`.

---

## 3. Caso 1: script MySQL (tienda en línea)

### 3.1 Detección del dialecto
Antes de evaluar los patrones se eliminan los comentarios y los literales de texto. Así, el literal `'Equipos SERIAL y RETURNING :: demo'` incluido a propósito en el script **no suma puntos a PostgreSQL**. Patrones decisivos: `AUTO_INCREMENT`, backticks, `ENGINE=`, `UNSIGNED` y `ON UPDATE CURRENT_TIMESTAMP`.

![Detección MySQL](capturas/10_mysql_deteccion.png)

### 3.2 Validación y corrección automática
Primera validación: **sqlglot** de forma estática, y después ejecución real en una base de datos desechable de MySQL dentro de `START TRANSACTION … ROLLBACK`. En MySQL el DDL hace commit implícito, por eso la base temporal se elimina al terminar.

![Iteraciones MySQL 1](capturas/16_mysql_iteraciones_1.png)
![Iteraciones MySQL 2](capturas/17_mysql_iteraciones_2.png)

| # | Error intencional | Mensaje del motor | Corrección de Gemini |
|---|---|---|---|
| 1 | `VARCHR(60)` | `1064 … near 'VARCHR(60) NOT NULL UNIQUE'` | `VARCHAR(60)` |
| 2 | Falta una coma después de `nombre` en `productos` | `1064 … near '`precio` DECIMAL(10,2)'` | Se agregó la coma |
| 3 | `pedidos` se crea antes que `clientes` | `1824 Failed to open the referenced table 'clientes'` | Se reordenó: `clientes` antes que `pedidos` |
| 4 | FK hacia `clientes(id)`, columna inexistente | (oculto por el error 3) | `REFERENCES clientes(id_cliente)` |
| 5 | Paréntesis sin cerrar en la PK de `detalle_pedido` | `1064 … near 'CONSTRAINT fk_det_ped'` | `PRIMARY KEY (id_pedido, id_producto)` |
| — | `CREATE DATABASE` y `USE` | — | Se eliminaron para no salir del sandbox |
| — | `INSERT` hacia `categorias` inexistente | `1146 Table … doesn't exist` | Error derivado; se resolvió con el error 1 |

**Intento 2: sin errores.**

![Lado a lado MySQL](capturas/11_mysql_sql_lado_a_lado_1.png)
![Diff MySQL 1](capturas/13_mysql_diff_1.png)
![Diff MySQL 2](capturas/14_mysql_diff_2.png)
![Diff MySQL 3](capturas/15_mysql_diff_3.png)

### 3.3 Materialización, inspección y poblado
Se aplica solo el DDL corregido sobre la base `sandbox`, se lee `information_schema` (tablas, columnas, PK, FK, UNIQUE y CHECK) y se insertan los registros en orden topológico: `categorias → clientes → direcciones → pedidos → productos → detalle_pedido`.

![Esquema y poblado MySQL](capturas/19_mysql_esquema_poblado.png)
![Consola de agentes MySQL](capturas/18_mysql_consola_agentes.png)

Verificación externa en **DBeaver** (`localhost:3307`, base `sandbox`):

![Conteos MySQL en DBeaver](capturas/20_mysql_dbeaver_conteos.png)

### 3.4 MongoDB
| Entidad | Decisión | Motivo |
|---|---|---|
| `direcciones` | **Embebida** como arreglo en `clientes` | Relación 1:N fuerte: una sola FK `NOT NULL` y ninguna tabla la referencia |
| `detalle_pedido` | **Referencia** (arreglo en `pedidos` con `id_producto`, `cantidad` y `precio_unitario`) | Tabla puente N:M; embeber productos completos los duplicaría |
| `categorias`, `clientes`, `pedidos`, `productos` | Colecciones propias | Otras tablas las referencian; las FK quedan como referencias por `_id` |

![Agente MongoDB](capturas/21_mysql_app_mongo.png)

Documento real en `mongosh`: cliente con `direcciones` embebidas:

![mongosh embebido](capturas/22_mysql_mongosh_embebido.png)

### 3.5 Cassandra
Modelo *query-driven*: una tabla por consulta, sin JOIN ni FK. Cada tabla se identifica por su clave de partición y su clave de agrupamiento (clustering).

| Tabla | PRIMARY KEY | Consulta que resuelve |
|---|---|---|
| `<entidad>_por_id` (5 tablas) | `((pk))` | Obtener una entidad por su id |
| `direcciones_por_clientes` | `((id_cliente), id_direccion)` | Direcciones de un cliente |
| `pedidos_por_clientes` | `((id_cliente), id_pedido)` | Pedidos de un cliente (con nombre, apellido y email del cliente desnormalizados) |
| `productos_por_categorias` | `((id_categoria), id_producto)` | Productos de una categoría |
| `productos_por_pedidos` | `((id_pedido), id_producto)` | Productos de un pedido (N:M) |
| `pedidos_por_productos` | `((id_producto), id_pedido)` | Pedidos que incluyen un producto (N:M, sentido inverso) |

![Agente Cassandra](capturas/23_mysql_app_cassandra.png)

Verificación con `cqlsh`: las filas de `pedidos_por_clientes` quedan agrupadas por `id_cliente`.

![cqlsh](capturas/24_mysql_cqlsh.png)

### 3.6 Neo4j
- **Nodos:** `:Categorias`, `:Clientes`, `:Direcciones`, `:Pedidos` y `:Productos`, con una restricción de unicidad sobre la PK.
- **FK a relaciones dirigidas:** `(:Pedidos)-[:TIENE_CLIENTE]->(:Clientes)`, `(:Direcciones)-[:TIENE_CLIENTE]->(:Clientes)` y `(:Productos)-[:TIENE_CATEGORIA]->(:Categorias)`.
- **Tabla puente:** `(:Pedidos)-[:DETALLE_PEDIDO {cantidad, precio_unitario}]->(:Productos)`. La tabla desaparece como nodo y sus atributos pasan a la relación.

![Agente Neo4j](capturas/25_mysql_app_neo4j.png)
![Neo4j Browser](capturas/26_mysql_neo4j_browser.png)

> La consulta `MATCH (n)-[r]->(m)` solo muestra nodos con relaciones. Las categorías sin productos o los clientes sin pedidos no aparecen en esa vista, pero sí existen: la integridad referencial va del hijo al padre, y un padre puede no tener hijos.

---

## 4. Caso 2: script PostgreSQL (biblioteca)

### 4.1 Detección del dialecto
Patrones decisivos: `SERIAL/BIGSERIAL`, `JSONB`, cast `::`, `TIMESTAMPTZ`, `CREATE TYPE … AS ENUM` y `COMMENT ON`.

![Detección PostgreSQL](capturas/30_pg_deteccion.png)

### 4.2 Validación y corrección automática
En PostgreSQL el DDL es transaccional: la validación ocurre en `BEGIN` → esquema temporal → `ROLLBACK`.

![Iteraciones PG 1](capturas/35_pg_iteraciones_1.png)
![Iteraciones PG 2](capturas/36_pg_iteraciones_2.png)

| # | Error intencional | Mensaje del motor | Corrección de Gemini |
|---|---|---|---|
| 1 | `INTEGR` | (detectado junto con el error 4 en la misma sentencia) | `INTEGER` |
| 2 | Coma sobrante antes de `)` en `autores` | `syntax error at or near ")"` | Se quitó la coma |
| 3 | FK hacia `socios(id)` inexistente | `column "id" referenced in foreign key constraint does not exist` | `REFERENCES socios(id_socio)` |
| 4 | `REFERENCIAS` en lugar de `REFERENCES` | `syntax error at or near "REFERENCIAS"` | `REFERENCES` |
| 5 | FK `VARCHAR(10)` frente a PK `INTEGER` en `libro_autor` | (oculto: `libros` no existía) | `id_autor INTEGER` |
| — | Tablas que dependen de `libros` y `COMMENT ON prestamos` | `relation … does not exist` | Errores derivados, resueltos con 1 a 5 |

**Intento 2: sin errores.**

![Lado a lado PG 1](capturas/31_pg_sql_lado_a_lado_1.png)
![Lado a lado PG 2](capturas/32_pg_sql_lado_a_lado_2.png)
![Diff PG 1](capturas/33_pg_diff_1.png)
![Diff PG 2](capturas/34_pg_diff_2.png)

### 4.3 Materialización, inspección y poblado
La inspección también lee los valores del tipo `ENUM` (`estado_prestamo`) y la restricción `CHECK (fecha_devolucion IS NULL OR fecha_devolucion >= fecha_prestamo)`. El agente poblador las usa para generar valores válidos.

![Esquema y poblado PG](capturas/37_pg_esquema_poblado.png)

Verificación en **DBeaver** (`localhost:5433`, esquema `sandbox`): diagrama ER con PK y FK, y conteos exactos.

![ER PostgreSQL](capturas/38_pg_dbeaver_er.png)
![Conteos PG](capturas/39_pg_dbeaver_conteos.png)

### 4.4 MongoDB
| Entidad | Decisión | Motivo |
|---|---|---|
| `libro_autor` | Referencia N:M en `autores` (ids de `libros` + `rol`) | Tabla puente con PK compuesta formada por sus dos FK |
| `prestamos` | Referencia N:M en `ejemplares` (ids de `socios` + fechas y estado) | Dos FK y pocos atributos propios: se modela como la relación socio–ejemplar |
| `ejemplares` | Colección propia (no se embebe en `libros`) | Aunque es 1:N fuerte, `prestamos` la referencia y necesita identidad propia |
| `autores`, `editoriales`, `libros`, `socios` | Colecciones propias | Entidades referenciadas |

![Agente MongoDB PG](capturas/40_pg_app_mongo.png)

### 4.5 Cassandra
Por cada relación N:M se crean dos tablas, una en cada sentido: `libros_por_autores` / `autores_por_libros` y `socios_por_ejemplares` / `ejemplares_por_socios`. En las tablas de préstamos el clustering incluye `id_prestamo`, porque un mismo socio puede prestar varias veces el mismo ejemplar y la clave debe ser única.

![Agente Cassandra PG](capturas/41_pg_app_cassandra.png)

### 4.6 Neo4j
- **Nodos:** `:Autores`, `:Editoriales`, `:Ejemplares`, `:Libros` y `:Socios`, 10 de cada uno.
- **Relaciones:** `TIENE_LIBRO`, `TIENE_EDITORIAL`, `LIBRO_AUTOR {rol}` y `PRESTAMOS {id_prestamo, fecha_prestamo, fecha_devolucion, estado}`.

![Agente Neo4j PG](capturas/42_pg_app_neo4j.png)
![Neo4j Browser PG](capturas/43_pg_neo4j_browser.png)

---

## 5. Arquitectura y seguridad
- **Capas separadas:** `app/gui` (presentación), `app/agents` (lógica de los agentes) y `app/db` (acceso a datos). La interfaz no importa ningún driver.
- **Interfaz sin bloqueos:** el orquestador corre en un `threading.Thread` y comunica eventos por una `queue.Queue` que la ventana consume con `after()`.
- **Credenciales:** `GEMINI_API_KEY` y las contraseñas solo se leen de variables de entorno o `.env`. El `.gitignore` excluye `.env`, `venv/`, `__pycache__/` y `salidas/`.
- **Pruebas:** `python -m unittest discover tests` (11 pruebas offline de detección, separación de sentencias, CHECK y planes de modelado).

## 6. Conclusiones
- **Relacional (MySQL/PostgreSQL):** garantiza integridad referencial y transacciones ACID. Es la fuente de verdad para validar y poblar.
- **MongoDB:** conviene cuando una entidad se lee siempre junto a su padre (dirección dentro del cliente). Las relaciones N:M y las entidades compartidas se manejan mejor por referencia, para no duplicar datos.
- **Cassandra:** obliga a diseñar a partir de las consultas. Cada patrón de acceso es una tabla, y la desnormalización (nombre del cliente en `pedidos_por_clientes`) reemplaza al JOIN a cambio de duplicar datos.
- **Neo4j:** las tablas puente se vuelven relaciones con propiedades, lo que hace natural recorrer conexiones (autores → libros → editoriales) que en SQL requieren varios JOIN.
- **Gemini:** corrigió los dos scripts en un solo ciclo. La validación contra el motor real es la que garantiza que la corrección es correcta, no la respuesta del modelo.

# Informe técnico de evidencias
**Proyecto:** Persistencia Políglota con Agentes de IA, Bases de Datos II
**Integrantes:** _(completar)_
**Repositorio:** https://github.com/Manuel6112/proyecto-poliglota-bd2
**Video demostrativo:** _(URL, 3 a 5 minutos)_

> Instrucciones: reemplaza cada `![...](capturas/...)` con tu captura real (guárdalas en `docs/capturas/`).

---

## 1. Infraestructura

`docker compose ps` con los cinco servicios en estado *healthy*:

![docker compose ps](capturas/01_docker_ps.png)

## 2. Interfaz en ejecución

### 2.1 Carga del script y selección de registros
![Carga del script](capturas/02_carga_script.png)

### 2.2 Consola de agentes en tiempo real
![Consola](capturas/03_consola.png)

### 2.3 Detección de dialecto (patrones y puntaje)
![Detección](capturas/04_deteccion.png)

| Script | Dialecto detectado | Puntaje MySQL | Puntaje PostgreSQL |
|---|---|---|---|
| mysql_tienda_con_errores.sql | MySQL | | |
| postgres_biblioteca_con_errores.sql | PostgreSQL | | |

### 2.4 Corrección automática (original frente a corregido)
![Diff](capturas/05_sql_corregido.png)

Errores intencionales y cómo los corrigió el agente:

| Error introducido | Mensaje del motor | Corrección de Gemini | Intento |
|---|---|---|---|
| `VARCHR(60)` | | | |
| Coma faltante | | | |
| FK a tabla creada después | | | |
| ... | | | |

## 3. Verificación relacional (DBeaver)

Tablas, PK y FK en el sandbox (`sandbox`), y conteo exacto de registros:

```sql
-- MySQL
SELECT table_name, table_rows FROM information_schema.tables WHERE table_schema = 'sandbox';
-- PostgreSQL
SELECT relname, n_live_tup FROM pg_stat_user_tables WHERE schemaname = 'sandbox';
```
![DBeaver](capturas/06_dbeaver.png)

## 4. MongoDB (Compass / mongosh)

```javascript
use poliglota
show collections
db.clientes.findOne()          // muestra 'direcciones' embebido
db.pedidos.findOne()           // muestra 'detalle_pedido' con referencias a productos
```
![MongoDB](capturas/07_mongo.png)

**Justificación:** _(copiar la pestaña MongoDB de la aplicación y explicar embebido frente a referencia)_

## 5. Cassandra (cqlsh)

```sql
DESCRIBE KEYSPACE poliglota;
SELECT * FROM poliglota.pedidos_por_clientes WHERE id_cliente = 1;
```
![Cassandra](capturas/08_cassandra.png)

**Justificación:** _(claves de partición y clustering elegidas y la consulta que resuelve cada tabla)_

## 6. Neo4j Browser

```cypher
MATCH (n)-[r]->(m) RETURN n, r, m LIMIT 300;
CALL db.schema.visualization();
```
![Neo4j](capturas/09_neo4j.png)

**Justificación:** _(etiquetas, relaciones y por qué las tablas puente se convirtieron en relaciones)_

## 7. Conclusiones
_(ventajas y desventajas de cada modelo para el caso de uso probado)_

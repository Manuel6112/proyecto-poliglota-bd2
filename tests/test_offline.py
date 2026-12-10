"""Pruebas que no requieren Docker ni Gemini:  python -m unittest discover tests"""
import unittest
from pathlib import Path

from app.agents import cassandra_agent, mongo_agent, neo4j_agent
from app.agents.detector import detect_dialect
from app.agents.populator import parse_checks
from app.agents.schema_model import Column, ForeignKey, Schema, Table
from app.agents.sql_utils import ddl_statements, split_statements, strip_comments_and_literals

EXAMPLES = Path(__file__).resolve().parent.parent / "ejemplos_sql"


def col(name, t="int", nullable=False, auto=False, **kw):
    return Column(name, t, kw.get("ctype", t), nullable, None, kw.get("maxlen"), None, None, auto,
                  kw.get("enum", []))


def tienda_schema() -> Schema:
    s = Schema("mysql")
    s.tables["clientes"] = Table("clientes", [col("id_cliente", auto=True), col("nombre", "varchar", maxlen=80)],
                                 ["id_cliente"])
    s.tables["direcciones"] = Table("direcciones", [col("id_direccion", auto=True), col("id_cliente"),
                                                    col("ciudad", "varchar", maxlen=60)], ["id_direccion"],
                                    [ForeignKey("fk1", ["id_cliente"], "clientes", ["id_cliente"])])
    s.tables["pedidos"] = Table("pedidos", [col("id_pedido", auto=True), col("id_cliente"),
                                            col("fecha", "datetime")], ["id_pedido"],
                                [ForeignKey("fk2", ["id_cliente"], "clientes", ["id_cliente"])])
    s.tables["productos"] = Table("productos", [col("id_producto", auto=True), col("nombre", "varchar")],
                                  ["id_producto"])
    s.tables["detalle_pedido"] = Table(
        "detalle_pedido", [col("id_pedido"), col("id_producto"), col("cantidad")],
        ["id_pedido", "id_producto"],
        [ForeignKey("fk3", ["id_pedido"], "pedidos", ["id_pedido"]),
         ForeignKey("fk4", ["id_producto"], "productos", ["id_producto"])])
    return s


class DetectionTests(unittest.TestCase):
    def test_mysql_example(self):
        det = detect_dialect((EXAMPLES / "mysql_tienda_con_errores.sql").read_text(encoding="utf-8"))
        self.assertEqual(det.dialect, "mysql")
        self.assertGreater(det.scores["mysql"], det.scores["postgresql"])

    def test_postgres_example(self):
        det = detect_dialect((EXAMPLES / "postgres_biblioteca_con_errores.sql").read_text(encoding="utf-8"))
        self.assertEqual(det.dialect, "postgresql")

    def test_literals_and_comments_ignored(self):
        sql = "-- AUTO_INCREMENT ENGINE=InnoDB\nCREATE TABLE t (id SERIAL PRIMARY KEY, x TEXT DEFAULT 'AUTO_INCREMENT');"
        self.assertNotIn("AUTO_INCREMENT", strip_comments_and_literals(sql))
        self.assertEqual(detect_dialect(sql).dialect, "postgresql")


class SplitTests(unittest.TestCase):
    def test_split_respects_quotes_and_dollar(self):
        sql = "CREATE TABLE a(x text default 'a;b');\nCREATE FUNCTION f() RETURNS int AS $$ SELECT 1; $$ LANGUAGE sql;\nSELECT 1;"
        self.assertEqual(len(split_statements(sql)), 3)

    def test_ddl_filters_environment_and_dml(self):
        sql = "CREATE DATABASE x; USE x; CREATE TABLE t(id int); INSERT INTO t VALUES (1);"
        self.assertEqual(ddl_statements(sql), ["CREATE TABLE t(id int)"])


class CheckParsingTests(unittest.TestCase):
    def test_pg_normalized_checks(self):
        t = Table("t", [col("precio", "numeric"), col("rol", "varchar"), col("a", "date"), col("b", "date")],
                  checks=["((precio >= (0)::numeric))",
                          "((rol)::text = ANY ((ARRAY['principal'::character varying, 'coautor'::character varying])::text[]))",
                          "((b IS NULL) OR (b >= a))"])
        r = parse_checks(t)
        self.assertEqual(r["precio"]["min"], 0)
        self.assertEqual(r["rol"]["choices"], ["principal", "coautor"])
        self.assertIn(("b", ">=", "a"), r["__pairs__"])

    def test_mysql_checks(self):
        t = Table("t", [col("cantidad"), col("estado", "varchar")],
                  checks=["(`cantidad` between 1 and 20)", "(`estado` in (_utf8mb4'a',_utf8mb4'b'))"])
        r = parse_checks(t)
        self.assertEqual((r["cantidad"]["min"], r["cantidad"]["max"]), (1, 20))
        self.assertEqual(r["estado"]["choices"], ["a", "b"])


class ModelingTests(unittest.TestCase):
    def setUp(self):
        self.s = tienda_schema()

    def test_relations(self):
        self.assertTrue(self.s.is_junction("detalle_pedido"))
        self.assertFalse(self.s.is_junction("pedidos"))
        order = self.s.topological_order()
        self.assertLess(order.index("clientes"), order.index("pedidos"))
        self.assertLess(order.index("pedidos"), order.index("detalle_pedido"))

    def test_mongo_plan(self):
        p = mongo_agent.plan(self.s)
        self.assertIn("direcciones", p["embedded"])        # 1:N fuerte, hoja
        self.assertIn("pedidos", p["collections"])          # referenciada por detalle
        self.assertIn("detalle_pedido", p["junctions"])     # N:M por referencia

    def test_cassandra_plan(self):
        names = {t["name"]: t for t in cassandra_agent.plan(self.s)}
        self.assertIn("pedidos_por_clientes", names)
        self.assertEqual(names["pedidos_por_clientes"]["partition"], ["id_cliente"])
        self.assertEqual(names["pedidos_por_clientes"]["clustering"], ["id_pedido"])
        self.assertIn("productos_por_pedidos", names)
        self.assertIn("pedidos_por_productos", names)

    def test_neo4j_plan(self):
        p = neo4j_agent.plan(self.s)
        self.assertNotIn("detalle_pedido", p["nodes"])
        types = {r["type"] for r in p["rels"]}
        self.assertIn("DETALLE_PEDIDO", types)
        self.assertIn("TIENE_CLIENTE", types)


if __name__ == "__main__":
    unittest.main()

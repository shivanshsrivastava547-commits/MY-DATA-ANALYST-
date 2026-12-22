"""Self-eval tests for multi-table ingestion and relationship inference.

Run from backend/:
    .venv\\Scripts\\python.exe -m unittest discover -s tests -v
"""

import asyncio
import io
import os
import shutil
import tempfile
import unittest
import zipfile
from datetime import datetime
from pathlib import Path

# Keep tests offline: disable LangSmith before app modules configure tracing.
os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"

import httpx
import pandas as pd
from fastapi import FastAPI

from app.core import job_manager_file as jm
from app.core.multi_table import (
    build_job_data,
    build_schema,
    expand_uploads,
    infer_relationships,
    logical_table_name,
    unique_table_names,
)
from app.core.security import TokenData, get_current_user
from app.routers import status as status_router
from app.routers import upload as upload_router

BENCHMARK_DIR = Path(__file__).resolve().parents[2] / "benchmark_harbor_hearth" / "data"


def _rel_set(relationships):
    return {
        (r["from_table"], r["from_column"], r["to_table"], r["to_column"])
        for r in relationships
    }


def _make_zip(members: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in members.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def _sample_files() -> dict[str, bytes]:
    return {
        "orders.csv": (
            b"order_id,customer_id,order_date,status\n"
            b"ORD-1,CUST-1,2024-01-01,completed\n"
            b"ORD-2,CUST-2,2024-01-02,completed\n"
        ),
        "order_items.csv": (
            b"order_id,product_id,quantity\n"
            b"ORD-1,P-1,1\n"
            b"ORD-1,P-2,2\n"
            b"ORD-2,P-1,3\n"
        ),
        "products.csv": (
            b"product_id,product_name,price\n"
            b"P-1,Mug,10.0\n"
            b"P-2,Candle,20.0\n"
        ),
        "customers.csv": (
            b"customer_id,email\n"
            b"CUST-1,a@example.com\n"
            b"CUST-2,b@example.com\n"
        ),
    }


class TableNameAndArchiveTests(unittest.TestCase):
    def test_logical_table_names(self):
        self.assertEqual(logical_table_name("Orders.CSV"), "orders")
        self.assertEqual(logical_table_name("folder/Sales Orders (Q1).csv"), "sales_orders_q1")
        self.assertEqual(logical_table_name("2024_sales.csv"), "t_2024_sales")
        self.assertEqual(logical_table_name("---.csv"), "table")

        names = unique_table_names(["orders.csv", "Orders.csv", "order_items.csv"])
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(names[0], "orders")
        self.assertEqual(names[2], "order_items")

    def test_expand_uploads_zip_and_limits(self):
        bundle = _make_zip({
            "dataset/orders.csv": b"order_id\n1\n",
            "dataset/nested/order_items.csv": b"order_id,product_id\n1,P1\n",
            "dataset/README.txt": b"ignore me",
            "__MACOSX/._orders.csv": b"junk",
        })
        items = expand_uploads([("bundle.zip", bundle)], 1024 * 1024)
        self.assertEqual([name for name, _ in items], ["orders.csv", "order_items.csv"])
        self.assertEqual(items[0][1], b"order_id\n1\n")

        with self.assertRaises(ValueError):
            expand_uploads([("bundle.zip", bundle)], 10)
        with self.assertRaises(ValueError):
            expand_uploads([("notes.txt", b"hello")], 1024)
        with self.assertRaises(ValueError):
            expand_uploads([("broken.zip", b"not a zip")], 1024)
        with self.assertRaises(ValueError):
            expand_uploads(
                [("empty.zip", _make_zip({"readme.txt": b"nothing to load"}))],
                1024,
            )


class RelationshipInferenceTests(unittest.TestCase):
    def test_synthetic_relationships_and_orphans(self):
        tables = {
            "customers": pd.DataFrame({
                "customer_id": ["C1", "C2", "C3"],
                "email": ["a@x.com", "b@x.com", "c@x.com"],
            }),
            "orders": pd.DataFrame({
                "order_id": ["O1", "O2", "O3"],
                "customer_id": ["C1", "C2", "C-ORPHAN"],
                "amount": [10.0, 20.0, 30.0],
            }),
            "products": pd.DataFrame({"product_id": ["P1", "P2"], "product_name": ["Mug", "Candle"]}),
            "order_items": pd.DataFrame({
                "order_id": ["O1", "O1", "O2"],
                "product_id": ["P1", "P2", "P1"],
                "quantity": [1, 2, 3],
            }),
            "marketing_spend": pd.DataFrame({
                "month": ["2024-01", "2024-02"],
                "channel": ["Web", "Web"],
                "spend_usd": [100.0, 200.0],
            }),
        }
        relationships = infer_relationships(tables)
        self.assertEqual(_rel_set(relationships), {
            ("orders", "customer_id", "customers", "customer_id"),
            ("order_items", "order_id", "orders", "order_id"),
            ("order_items", "product_id", "products", "product_id"),
        })
        for rel in relationships:
            self.assertIsNone(rel["confirmed"])
            self.assertGreaterEqual(rel["confidence"], 0.5)
            self.assertLessEqual(rel["confidence"], 1.0)
        confidences = [rel["confidence"] for rel in relationships]
        self.assertEqual(confidences, sorted(confidences, reverse=True))

    def test_singular_table_name_matching(self):
        tables = {
            "users": pd.DataFrame({"id": [1, 2, 3], "name": ["a", "b", "c"]}),
            "events": pd.DataFrame({"user_id": [1, 2, 2, 3], "event": ["x", "y", "z", "w"]}),
        }
        self.assertEqual(
            _rel_set(infer_relationships(tables)),
            {("events", "user_id", "users", "id")},
        )

    def test_low_value_overlap_is_rejected(self):
        tables = {
            "users": pd.DataFrame({"id": ["U1", "U2"]}),
            "events": pd.DataFrame({"user_id": ["X1", "X2"]}),
        }
        self.assertEqual(infer_relationships(tables), [])

    def test_build_job_data_registry_and_primary(self):
        tables = {
            "customers": pd.DataFrame({"customer_id": ["C1", "C2"]}),
            "orders": pd.DataFrame({"order_id": ["O1", "O2"], "customer_id": ["C1", "C2"]}),
            "order_items": pd.DataFrame({
                "order_id": ["O1", "O1", "O2"],
                "product_id": ["P1", "P2", "P1"],
            }),
        }
        loaded = [
            (f"{name}.csv", f"{name}:bytes".encode(), df)
            for name, df in tables.items()
        ]
        payload = build_job_data(loaded)

        self.assertEqual(payload["primary_table"], "order_items")
        self.assertEqual(payload["rows"], 3)
        self.assertEqual(set(payload["tables"]), {"customers", "orders", "order_items"})
        self.assertTrue(payload["tables"]["order_items"]["primary"])
        self.assertNotIn("data", payload["tables"]["order_items"])
        self.assertIn("data", payload["tables"]["orders"])
        self.assertEqual(payload["tables"]["orders"]["data"]["order_id"], ["O1", "O2"])
        self.assertEqual(len(payload["relationships"]), 2)

        schema = build_schema(payload)
        self.assertEqual(len(schema["tables"]), 3)
        self.assertTrue(any(t["name"] == "order_items" and t["primary"] for t in schema["tables"]))
        self.assertEqual(_rel_set(schema["relationships"]), _rel_set(payload["relationships"]))


class _SyncAsgiClient:
    """Drive the ASGI app without starlette's TestClient (httpx>=0.28 incompatible)."""

    def __init__(self, app):
        self._app = app

    def request(self, method: str, url: str, **kwargs):
        async def run():
            transport = httpx.ASGITransport(app=self._app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                return await client.request(method, url, **kwargs)

        return asyncio.run(run())

    def get(self, url: str, **kwargs):
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs):
        return self.request("POST", url, **kwargs)

    def put(self, url: str, **kwargs):
        return self.request("PUT", url, **kwargs)

    def close(self):
        pass


class MultiUploadApiTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="mta_jobs_")
        self._orig_jobs_dir = jm.JOBS_DIR
        jm.JOBS_DIR = Path(self._tmp)
        self.app = FastAPI()
        self.app.include_router(upload_router.router, prefix="/upload")
        self.app.include_router(status_router.router, prefix="/status")
        self.app.dependency_overrides[get_current_user] = lambda: TokenData(
            user_id="u1", email="u1@x.com", exp=datetime(2030, 1, 1)
        )
        self.client = _SyncAsgiClient(self.app)

    def tearDown(self):
        self.client.close()
        jm.JOBS_DIR = self._orig_jobs_dir
        shutil.rmtree(self._tmp, ignore_errors=True)

    def _post_multi(self, files: dict[str, bytes]):
        multipart = [("files", (name, content, "text/csv")) for name, content in files.items()]
        return self.client.post("/upload/multi", files=multipart)

    def test_multi_upload_schema_and_confirmation(self):
        response = self._post_multi(_sample_files())
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        job_id = body["job_id"]

        self.assertEqual(
            {table["name"] for table in body["tables"]},
            {"orders", "order_items", "products", "customers"},
        )
        self.assertEqual(_rel_set(body["relationships"]), {
            ("orders", "customer_id", "customers", "customer_id"),
            ("order_items", "order_id", "orders", "order_id"),
            ("order_items", "product_id", "products", "product_id"),
        })

        job = jm.get_job(job_id)
        self.assertEqual(job["status"], "completed")
        payload = job["data"]
        self.assertEqual(payload["primary_table"], "order_items")
        self.assertEqual(payload["rows"], 3)
        self.assertNotIn("data", payload["tables"]["order_items"])
        self.assertEqual(payload["tables"]["orders"]["data"]["order_id"], ["ORD-1", "ORD-2"])

        schema = self.client.get(f"/upload/jobs/{job_id}/schema").json()
        self.assertEqual(len(schema["tables"]), 4)
        self.assertEqual(_rel_set(schema["relationships"]), _rel_set(body["relationships"]))

        decisions = [
            {
                "from_table": rel["from_table"],
                "from_column": rel["from_column"],
                "to_table": rel["to_table"],
                "to_column": rel["to_column"],
                "confirmed": not (rel["from_table"] == "order_items" and rel["to_column"] == "product_id"),
            }
            for rel in body["relationships"]
        ]
        # User-added relationship (columns exist, not inferred).
        decisions.append({
            "from_table": "order_items",
            "from_column": "order_id",
            "to_table": "customers",
            "to_column": "customer_id",
            "confirmed": True,
        })
        updated = self.client.put(
            f"/upload/jobs/{job_id}/relationships",
            json={"relationships": decisions},
        )
        self.assertEqual(updated.status_code, 200, updated.text)
        relationships = updated.json()["relationships"]
        self.assertEqual(len(relationships), 4)
        by_key = {
            (r["from_table"], r["from_column"], r["to_table"], r["to_column"]): r
            for r in relationships
        }
        self.assertFalse(by_key[("order_items", "product_id", "products", "product_id")]["confirmed"])
        self.assertTrue(by_key[("orders", "customer_id", "customers", "customer_id")]["confirmed"])
        manual = by_key[("order_items", "order_id", "customers", "customer_id")]
        self.assertEqual(manual["reason"], "Added by user")
        self.assertEqual(manual["confidence"], 1.0)

        persisted = jm.get_job(job_id)["data"]["relationships"]
        self.assertEqual(len(persisted), 4)
        self.assertFalse(
            next(
                r for r in persisted
                if r["from_table"] == "order_items" and r["to_column"] == "product_id"
            )["confirmed"]
        )

        bad_column = self.client.put(
            f"/upload/jobs/{job_id}/relationships",
            json={"relationships": [{
                "from_table": "orders",
                "from_column": "does_not_exist",
                "to_table": "customers",
                "to_column": "customer_id",
                "confirmed": True,
            }]},
        )
        self.assertEqual(bad_column.status_code, 400)

        self_reference = self.client.put(
            f"/upload/jobs/{job_id}/relationships",
            json={"relationships": [{
                "from_table": "orders",
                "from_column": "order_id",
                "to_table": "orders",
                "to_column": "order_id",
                "confirmed": True,
            }]},
        )
        self.assertEqual(self_reference.status_code, 400)

    def test_zip_upload(self):
        files = _sample_files()
        bundle = _make_zip({
            "harbor/orders.csv": files["orders.csv"],
            "harbor/order_items.csv": files["order_items.csv"],
            "harbor/products.csv": files["products.csv"],
            "harbor/README.md": b"# notes",
            "__MACOSX/._orders.csv": b"junk",
        })
        response = self.client.post(
            "/upload/multi",
            files=[("files", ("dataset.zip", bundle, "application/zip"))],
        )
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual({t["name"] for t in body["tables"]}, {"orders", "order_items", "products"})
        self.assertEqual(_rel_set(body["relationships"]), {
            ("order_items", "order_id", "orders", "order_id"),
            ("order_items", "product_id", "products", "product_id"),
        })

    def test_duplicate_table_names_are_suffixed(self):
        first = b"order_id,amount\nO1,10\nO2,20\n"
        second = b"order_id,amount\nO3,30\n"
        response = self.client.post(
            "/upload/multi",
            files=[
                ("files", ("orders.csv", first, "text/csv")),
                ("files", ("orders.csv", second, "text/csv")),
            ],
        )
        self.assertEqual(response.status_code, 200, response.text)
        tables = response.json()["tables"]
        self.assertEqual([t["name"] for t in tables], ["orders", "orders_2"])
        self.assertEqual(tables[0]["rows"], 2)
        self.assertEqual(tables[1]["rows"], 1)

    def test_invalid_uploads_return_400(self):
        unsupported = self._post_multi({"notes.txt": b"hello"})
        self.assertEqual(unsupported.status_code, 400)

        empty = self.client.post(
            "/upload/multi",
            files=[("files", ("empty.csv", b"order_id\n", "text/csv"))],
        )
        self.assertEqual(empty.status_code, 400)

        bad_excel = self.client.post(
            "/upload/multi",
            files=[("files", ("bad.xlsx", b"not really excel", "application/octet-stream"))],
        )
        self.assertEqual(bad_excel.status_code, 400)

    def test_single_file_endpoint_is_unchanged(self):
        files = _sample_files()
        response = self.client.post(
            "/upload",
            files={"file": ("orders.csv", files["orders.csv"], "text/csv")},
        )
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(set(body), {"job_id", "message"})
        job_id = body["job_id"]

        job = jm.get_job(job_id)
        self.assertEqual(job["status"], "completed")
        payload = job["data"]
        self.assertNotIn("tables", payload)
        self.assertNotIn("relationships", payload)
        self.assertEqual(payload["columns"], ["order_id", "customer_id", "order_date", "status"])
        self.assertEqual(payload["rows"], 2)

        # Legacy payload gets a synthesised single-table schema.
        schema = self.client.get(f"/upload/jobs/{job_id}/schema").json()
        self.assertEqual(len(schema["tables"]), 1)
        self.assertEqual(schema["tables"][0]["name"], "orders")
        self.assertTrue(schema["tables"][0]["primary"])
        self.assertEqual(schema["relationships"], [])

        missing = self.client.get("/upload/jobs/does-not-exist/schema")
        self.assertEqual(missing.status_code, 404)

    def test_progress_save_keeps_registry_and_other_tables(self):
        response = self._post_multi(_sample_files())
        job_id = response.json()["job_id"]
        original = jm.get_job(job_id)["data"]

        # Simulate eda_agent._save_progress writing a cleaned primary table.
        jm.save_job_data(job_id, {
            "filename": "order_items.csv",
            "data": {"order_id": ["ORD-1"], "product_id": ["P-1"]},
            "datetime_columns": [],
        })
        updated = jm.get_job(job_id)["data"]

        self.assertEqual(set(updated["tables"]), set(original["tables"]))
        self.assertEqual(updated["tables"]["order_items"]["rows"], 1)
        self.assertEqual(updated["tables"]["order_items"]["columns"], ["order_id", "product_id"])
        self.assertEqual(updated["tables"]["orders"]["rows"], 2)
        self.assertEqual(updated["tables"]["orders"]["data"]["order_id"], ["ORD-1", "ORD-2"])
        self.assertEqual(updated["relationships"], original["relationships"])
        self.assertEqual(updated["primary_table"], "order_items")


@unittest.skipUnless(BENCHMARK_DIR.is_dir(), "benchmark dataset not present")
class BenchmarkInferenceTests(unittest.TestCase):
    def test_harbor_hearth_relationships(self):
        from app.agents.file_processor import read_table

        loaded = []
        for csv_path in sorted(BENCHMARK_DIR.glob("*.csv")):
            content = csv_path.read_bytes()
            loaded.append((csv_path.name, content, read_table(content, csv_path.name)))
        payload = build_job_data(loaded)

        self.assertEqual(set(payload["tables"]), {
            "customers", "fx_rates", "marketing_spend", "order_items",
            "orders", "products", "support_tickets",
        })
        self.assertEqual(payload["primary_table"], "order_items")
        self.assertEqual(_rel_set(payload["relationships"]), {
            ("orders", "customer_id", "customers", "customer_id"),
            ("order_items", "order_id", "orders", "order_id"),
            ("order_items", "product_id", "products", "product_id"),
            ("support_tickets", "customer_id", "customers", "customer_id"),
            ("support_tickets", "order_id", "orders", "order_id"),
        })


if __name__ == "__main__":
    unittest.main(verbosity=2)

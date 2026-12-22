"""Self-eval tests for the isolated code-execution sandbox.

Run from backend/:
    .venv\\Scripts\\python.exe -m unittest discover -s tests -v
"""

import asyncio
import json
import os
import shutil
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"

import httpx
import pandas as pd
from fastapi import FastAPI

from app.core import job_manager_file as jm
from app.core.sandbox_runner import run_code
from app.routers import analyze as analyze_router
from app.core.security import TokenData, get_current_user

BENCHMARK_DIR = Path(__file__).resolve().parents[2] / "benchmark_harbor_hearth" / "data"


class _SyncAsgiClient:
    def __init__(self, app):
        self._app = app

    def request(self, method: str, url: str, **kwargs):
        async def run():
            transport = httpx.ASGITransport(app=self._app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                return await client.request(method, url, **kwargs)

        return asyncio.run(run())

    def post(self, url: str, **kwargs):
        return self.request("POST", url, **kwargs)

    def close(self):
        pass


def _synthetic_tables():
    orders = pd.DataFrame({
        "order_id": ["O1", "O2", "O3", "O4", "O5"],
        "amount": [1.0, 2.0, 3.0, 4.0, 5.0],
        "status": ["completed", "completed", "returned", "completed", "cancelled"],
    })
    customers = pd.DataFrame({"customer_id": ["C1", "C2"], "email": ["a@x.com", "b@x.com"]})
    return {"orders": orders, "customers": customers}


class SandboxRunnerTests(unittest.TestCase):
    def setUp(self):
        self.tables = _synthetic_tables()

    def _run(self, code, **kwargs):
        kwargs.setdefault("primary", "orders")
        return run_code(code, self.tables, **kwargs)

    def test_result_types_capture_metadata_and_serialization(self):
        number = self._run("result = float(df['amount'].sum())")
        self.assertEqual(number["type"], "number")
        self.assertEqual(number["value"], 15.0)
        meta = number["meta"]
        self.assertEqual(meta["runner"], "subprocess")
        self.assertEqual(meta["network"], "blocked")
        self.assertEqual(meta["imports"], "restricted")
        self.assertEqual(meta["timeout_s"], 10.0)
        self.assertEqual(meta["memory_mb"], 512)
        self.assertEqual(len(meta["code_sha256"]), 16)
        self.assertEqual(meta["tables"]["orders"]["rows"], 5)
        self.assertEqual(meta["tables"]["orders"]["columns"], ["order_id", "amount", "status"])
        self.assertEqual(meta["tables"]["customers"]["rows"], 2)
        self.assertEqual(len(meta["tables"]["orders"]["sha256"]), 16)
        self.assertGreaterEqual(meta["duration_ms"], 0)

        big = self._run("result = pd.DataFrame({'n': range(60)})")
        self.assertEqual(big["type"], "table")
        self.assertEqual(big["columns"], ["n"])
        self.assertEqual(len(big["rows"]), 50)
        self.assertEqual(big["total_rows"], 60)
        self.assertTrue(big["truncated"])
        self.assertEqual(big["rows"][0], [0])
        self.assertEqual(big["rows"][-1], [49])

        series = self._run("result = df.groupby('status')['amount'].sum()")
        self.assertEqual(series["type"], "table")
        self.assertEqual(series["columns"], ["amount"])
        self.assertEqual(len(series["rows"]), 3)

        text = self._run("result = 'rows=' + str(len(df))")
        self.assertEqual(text["type"], "text")
        self.assertEqual(text["value"], "rows=5")

        none = self._run("x = len(df)")
        self.assertEqual(none["type"], "none")
        self.assertIn("no `result` variable", none["value"])

        multi = self._run(
            "result = (len(df), len(tables['customers']), df is tables['orders'])"
        )
        self.assertEqual(multi["value"], "(5, 2, True)")

        serialized = self._run(
            "import datetime, io\n"
            "result = pd.DataFrame({"
            "'when': [pd.Timestamp('2024-01-01'), pd.NaT],"
            "'val': [1.5, float('nan')],"
            "'day': [datetime.date(2024, 2, 3), None]})\n"
        )
        self.assertEqual(serialized["type"], "table")
        self.assertEqual(
            serialized["rows"],
            [["2024-01-01T00:00:00", 1.5, "2024-02-03"], [None, None, None]],
        )
        json.dumps(serialized)  # must be strict-JSON serializable

        nan = self._run("result = float('nan')")
        self.assertEqual(nan, {"type": "text", "value": "nan", "meta": nan["meta"]})

        safe_stdlib = self._run(
            "from statistics import mean\n"
            "from datetime import date\n"
            "result = (mean(df['amount']), date(2024, 1, 1).year)"
        )
        self.assertEqual(safe_stdlib["value"], "(3.0, 2024)")

        stream = self._run(
            "import io\n"
            "import pandas as p\n"
            "result = p.read_csv(io.StringIO('x,y\\n1,2\\n3,4\\n'))"
        )
        self.assertEqual(stream["type"], "table")
        self.assertEqual(stream["rows"], [[1, 2], [3, 4]])

        capped = self._run("result = 'x' * 500", max_output_bytes=100)
        self.assertEqual(capped["type"], "error")
        self.assertIn("Result too large", capped["value"])

        # The parent process never execs model code itself.
        with patch("builtins.exec", side_effect=AssertionError("in-process exec")):
            no_parent_exec = self._run("result = len(df)")
        self.assertEqual(no_parent_exec["value"], 5.0)

    def test_read_only_snapshot_and_parent_isolation(self):
        original = self.tables["orders"]["amount"].tolist()

        mutated_cell = self._run("df.loc[0, 'amount'] = 999\nresult = len(df)")
        self.assertEqual(mutated_cell["type"], "error")
        self.assertIn("read-only", mutated_cell["value"])

        immutable_tables = self._run("tables['extra'] = df\nresult = len(df)")
        self.assertEqual(immutable_tables["type"], "error")
        self.assertIn("mappingproxy", immutable_tables["value"])

        # Even code that replaces a column only mutates the child's copy.
        replaced = self._run("df['amount'] = 0\nresult = int(df['amount'].sum())")
        self.assertEqual(replaced["value"], 0.0)
        self.assertEqual(self.tables["orders"]["amount"].tolist(), original)

    def test_restricted_imports_network_and_filesystem(self):
        blocked_imports = [
            ("import os\nresult = os.getcwd()", "Import of 'os'"),
            ("import subprocess\nresult = 1", "Import of 'subprocess'"),
            ("import socket\nresult = 1", "Import of 'socket'"),
            ("from urllib.request import urlopen\nresult = 1", "Import of 'urllib"),
            ("result = __import__('os').getcwd()", "Import of 'os'"),
            ("result = open('x.txt').read()", "open"),
        ]
        for code, expected in blocked_imports:
            result = self._run(code)
            self.assertEqual(result["type"], "error", code)
            self.assertIn(expected, result["value"], code)

        network = self._run(
            "import pandas as p\nresult = p.read_csv('http://example.com/data.csv')"
        )
        self.assertEqual(network["type"], "error")
        self.assertRegex(network["value"], "Import of 'urllib|Network access is disabled")

        tmp = tempfile.mkdtemp(prefix="sandbox_fs_")
        try:
            secret = Path(tmp) / "secret.txt"
            secret.write_text("TOP-SECRET", encoding="utf-8")
            read = self._run(
                f"import pandas as p\nresult = p.read_csv({str(secret)!r})"
            )
            self.assertEqual(read["type"], "error")
            self.assertIn("Filesystem access is disabled", read["value"])
            self.assertNotIn("TOP-SECRET", json.dumps(read))

            target = Path(tmp) / "written.csv"
            write = self._run(
                f"result = df.to_csv({str(target)!r})"
            )
            self.assertEqual(write["type"], "error")
            self.assertIn("Filesystem access is disabled", write["value"])
            self.assertFalse(target.exists())
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_timeout_and_memory_caps(self):
        started = time.perf_counter()
        timed_out = self._run("while True:\n    pass", timeout_s=0.5)
        self.assertEqual(timed_out["type"], "error")
        self.assertIn("timed out after 0.5s", timed_out["value"])
        self.assertLess(time.perf_counter() - started, 5.0)

        started = time.perf_counter()
        memory = self._run(
            "import numpy as np\n"
            "result = np.zeros((8192, 8192, 8), dtype=np.float64).sum()",
            memory_mb=256,
            timeout_s=8,
        )
        self.assertEqual(memory["type"], "error")
        self.assertIn("memory limit of 256 MB", memory["value"])
        self.assertLess(time.perf_counter() - started, 8.0)

        still_works = self._run("result = len(df)")
        self.assertEqual(still_works["value"], 5.0)

    def test_legacy_dataframe_and_empty_tables(self):
        frame = self.tables["orders"]
        result = run_code("result = int(len(df))", frame)
        self.assertEqual(result["value"], 5.0)
        empty = run_code("result = 1", {})
        self.assertEqual(empty["type"], "error")
        self.assertIn("No table loaded", empty["value"])


class AnalyzeSandboxIntegrationTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="sandbox_analysis_")
        self._orig_jobs_dir = jm.JOBS_DIR
        jm.JOBS_DIR = Path(self._tmp)
        self.app = FastAPI()
        self.app.include_router(analyze_router.router, prefix="/analyze")
        self.app.dependency_overrides[get_current_user] = lambda: TokenData(
            user_id="u1", email="u1@x.com", exp=datetime(2030, 1, 1)
        )
        self.client = _SyncAsgiClient(self.app)
        self.reply = (
            "Here is the count.\n"
            "```python\n"
            "result = tables['orders']['status'].value_counts().reset_index()\n"
            "```\n"
            "Done."
        )

    def tearDown(self):
        self.client.close()
        jm.JOBS_DIR = self._orig_jobs_dir
        shutil.rmtree(self._tmp, ignore_errors=True)

    def _store(self, analysis_id: str, job_id: str, primary: str, tables: dict):
        payload = {
            "filename": f"{primary}.csv",
            "primary_table": primary,
            "data": tables[primary].to_dict(orient="list"),
            "tables": {
                name: {
                    "primary": name == primary,
                    "data": None if name == primary else frame.to_dict(orient="list"),
                    "rows": len(frame),
                    "columns": list(frame.columns),
                }
                for name, frame in tables.items()
            },
            "columns": list(tables[primary].columns),
            "rows": len(tables[primary]),
        }
        jm.create_job(job_id)
        jm.save_job_data(job_id, payload)
        jm.create_analysis(analysis_id, job_id, user_id="auth_u1")
        return payload

    def _chat(self, analysis_id: str):
        reply = self.reply

        class FakeMessages:
            def create(self, **kwargs):
                return SimpleNamespace(content=[SimpleNamespace(text=reply)])

        fake_client = SimpleNamespace(messages=FakeMessages())
        with (
            patch.object(analyze_router, "is_llm_configured", return_value=True),
            patch.object(analyze_router, "get_llm_client", return_value=fake_client),
            patch.object(analyze_router, "get_llm_model", return_value="fake-model"),
        ):
            return self.client.post(
                f"/analyze/{analysis_id}/chat",
                json={"message": "show order status counts", "history": []},
            )

    def test_chat_executes_multi_table_code_in_subprocess_without_mutating_data(self):
        tables = _synthetic_tables()
        payload = self._store("analysis-multi", "job-multi", "orders", tables)
        before = json.dumps(payload, sort_keys=True)

        response = self._chat("analysis-multi")
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertIn("Here is the count.", body["reply"])
        self.assertEqual(len(body["code_results"]), 1)
        result = body["code_results"][0]
        self.assertEqual(result["type"], "table")
        self.assertEqual(result["columns"], ["status", "count"])
        self.assertEqual(
            dict(result["rows"]),
            {"completed": 3, "returned": 1, "cancelled": 1},
        )
        self.assertEqual(result["meta"]["runner"], "subprocess")
        self.assertEqual(result["meta"]["tables"]["customers"]["rows"], 2)
        self.assertEqual(result["meta"]["timeout_s"], analyze_router.settings.SANDBOX_TIMEOUT_SECONDS)
        self.assertEqual(result["meta"]["memory_mb"], analyze_router.settings.SANDBOX_MEMORY_MB)

        stored = jm.get_job_data("job-multi")
        self.assertEqual(json.dumps(stored, sort_keys=True), before)
        self.assertEqual(jm.get_job("job-multi").get("status"), "completed")

    def test_legacy_single_table_job_exposes_df_and_timeout_override(self):
        tables = _synthetic_tables()
        self._store("analysis-legacy", "job-legacy", "orders", tables)
        self.reply = "```python\nresult = int(df['amount'].sum())\n```"
        response = self._chat("analysis-legacy")
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()["code_results"][0]
        self.assertEqual(result["type"], "number")
        self.assertEqual(result["value"], 15.0)

        tables_loaded, primary = analyze_router._load_analysis_tables(
            jm.get_analysis("analysis-legacy")
        )
        self.assertEqual(primary, "orders")
        self.assertEqual(set(tables_loaded), {"orders", "customers"})
        timed_out = analyze_router._execute_code(
            "while True:\n    pass", tables_loaded, primary=primary, timeout_s=0.5
        )
        self.assertEqual(timed_out["type"], "error")
        self.assertIn("timed out", timed_out["value"])


@unittest.skipUnless(BENCHMARK_DIR.is_dir(), "benchmark dataset not present")
class BenchmarkSandboxTests(unittest.TestCase):
    def test_benchmark_tables_run_in_sandbox_under_default_limits(self):
        frames = {}
        for path in sorted(BENCHMARK_DIR.glob("*.csv")):
            frames[path.stem] = pd.read_csv(path)
        self.assertEqual(len(frames), 7)
        started = time.perf_counter()
        code = (
            "completed = int((tables['orders']['status'].astype(str).str.strip()"
            ".str.lower() == 'completed').sum())\n"
            "rows = [[name, len(tables[name])] for name in tables]\n"
            "rows.append(['completed_orders', completed])\n"
            "result = pd.DataFrame(rows, columns=['table', 'rows'])\n"
        )
        result = run_code(code, frames, primary="orders")
        elapsed = time.perf_counter() - started
        self.assertEqual(result["type"], "table", result)
        self.assertFalse(result["truncated"])
        values = dict(result["rows"])
        for name, frame in frames.items():
            self.assertEqual(values[name], len(frame))
        self.assertEqual(values["completed_orders"], 36954)
        self.assertEqual(result["meta"]["tables"]["order_items"]["rows"], 83694)
        self.assertEqual(result["meta"]["runner"], "subprocess")
        self.assertEqual(result["meta"]["timeout_s"], 10.0)
        self.assertEqual(result["meta"]["memory_mb"], 512)
        self.assertLess(elapsed, 10.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)

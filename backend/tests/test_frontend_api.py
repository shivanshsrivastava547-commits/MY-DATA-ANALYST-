"""Self-eval tests for frontend-supporting APIs (DQ decisions, rules save, evals)."""

import asyncio
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"

import httpx
from fastapi import FastAPI

from app.core import eval_results
from app.core import job_manager_file as jm
from app.core import metric_engine
from app.core.multi_table import build_job_data
from app.core.security import TokenData, get_current_user
from app.routers import dq as dq_router
from app.routers import evals as evals_router
from app.routers import metrics as metrics_router

try:
    from test_metrics_engine import _synthetic_tables
except ImportError:  # running as tests.test_frontend_api
    from tests.test_metrics_engine import _synthetic_tables


class _SyncAsgiClient:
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


class FrontendApiTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="frontend_api_")
        self._orig_jobs_dir = jm.JOBS_DIR
        jm.JOBS_DIR = Path(self._tmp) / "jobs"
        jm.JOBS_DIR.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        jm.JOBS_DIR = self._orig_jobs_dir
        shutil.rmtree(self._tmp, ignore_errors=True)

    def test_dq_findings_accept_reject_decisions_persist(self):
        payload = build_job_data([
            (f"{name}.csv", b"", frame) for name, frame in _synthetic_tables().items()
        ])
        job_id = "dq-frontend"
        jm.create_job(job_id)
        jm.save_job_data(job_id, payload)

        app = FastAPI()
        app.include_router(dq_router.router, prefix="/dq")
        app.dependency_overrides[get_current_user] = lambda: TokenData(
            user_id="u1", email="u1@x.com", exp=datetime(2030, 1, 1)
        )
        client = _SyncAsgiClient(app)
        try:
            first = client.get(f"/dq/jobs/{job_id}")
            self.assertEqual(first.status_code, 200, first.text)
            body = first.json()
            self.assertGreater(len(body["report"]["issues"]), 2)
            self.assertEqual(body["decisions"], {})

            put = client.put(
                f"/dq/jobs/{job_id}/decisions",
                json={"decisions": {"0": "accepted", "1": "rejected", "2": "pending"}},
            )
            self.assertEqual(put.status_code, 200, put.text)
            self.assertEqual(put.json()["decisions"], {
                "0": "accepted", "1": "rejected", "2": "pending",
            })
            refreshed = client.get(f"/dq/jobs/{job_id}").json()
            self.assertEqual(refreshed["decisions"], {
                "0": "accepted", "1": "rejected", "2": "pending",
            })
            # Decisions are stored additively outside the deterministic report.
            stored = jm.get_job(job_id)
            self.assertEqual(stored["dq_decisions"]["0"], "accepted")
            self.assertNotIn("decisions", stored["dq"])

            invalid_value = client.put(
                f"/dq/jobs/{job_id}/decisions",
                json={"decisions": {"0": "maybe"}},
            )
            self.assertEqual(invalid_value.status_code, 422)
            invalid_index = client.put(
                f"/dq/jobs/{job_id}/decisions",
                json={"decisions": {"9999": "accepted"}},
            )
            self.assertEqual(invalid_index.status_code, 422)
            self.assertEqual(
                client.put("/dq/jobs/missing-job/decisions", json={"decisions": {}}).status_code,
                404,
            )
        finally:
            client.close()

    def test_rules_editor_get_list_put_validates_and_saves(self):
        real_rules, _ = metric_engine.load_ruleset("harbor_hearth")
        rules = json.loads(json.dumps(real_rules))
        real_rules_hash = metric_engine.hashlib.sha256(
            json.dumps(real_rules, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()
        rules_dir = Path(self._tmp) / "rules"
        rules_dir.mkdir()
        app = FastAPI()
        app.include_router(metrics_router.router, prefix="/metrics")
        app.dependency_overrides[get_current_user] = lambda: TokenData(
            user_id="u1", email="u1@x.com", exp=datetime(2030, 1, 1)
        )
        client = _SyncAsgiClient(app)
        try:
            with patch.object(metric_engine, "RULES_DIR", rules_dir):
                self.assertEqual(client.get("/metrics/rulesets").json()["rulesets"], [])
                created = client.put("/metrics/rulesets/custom_rules", json={"rules": rules})
                self.assertEqual(created.status_code, 200, created.text)
                body = created.json()
                self.assertEqual(body["name"], "harbor_hearth")
                self.assertEqual(body["rules_file"], "custom_rules.yaml")
                self.assertTrue((rules_dir / "custom_rules.yaml").is_file())
                listed = client.get("/metrics/rulesets").json()["rulesets"]
                self.assertEqual([item["name"] for item in listed], ["harbor_hearth"])

                detail = client.get("/metrics/rulesets/custom_rules")
                self.assertEqual(detail.status_code, 200)
                self.assertEqual(detail.json()["rules"]["revenue"]["bulk_threshold"], 20)

                rules["revenue"]["bulk_threshold"] = 25
                updated = client.put("/metrics/rulesets/custom_rules", json={"rules": rules})
                self.assertEqual(updated.status_code, 200, updated.text)
                self.assertEqual(updated.json()["rules"]["revenue"]["bulk_threshold"], 25)
                reloaded, _ = metric_engine.load_ruleset("custom_rules")
                self.assertEqual(reloaded["revenue"]["bulk_threshold"], 25)

                invalid = json.loads(json.dumps(rules))
                del invalid["forecast"]
                bad = client.put("/metrics/rulesets/custom_rules", json={"rules": invalid})
                self.assertEqual(bad.status_code, 422)
                self.assertIn("missing section", bad.json()["detail"].lower())
                self.assertEqual(
                    client.put("/metrics/rulesets/bad..name", json={"rules": rules}).status_code,
                    422,
                )
        finally:
            client.close()
        # Repository ruleset was never modified.
        after_rules, _ = metric_engine.load_ruleset("harbor_hearth")
        after_hash = metric_engine.hashlib.sha256(
            json.dumps(after_rules, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()
        self.assertEqual(after_hash, real_rules_hash)

    def test_evals_results_listing_detail_and_errors(self):
        results_dir = Path(self._tmp) / "results"
        results_dir.mkdir()
        run_a = {
            "run_id": "20260101T000000Z-base",
            "tag": "base",
            "created_at": "2026-01-01T00:00:00+00:00",
            "versions": {"model": "model-a", "ruleset": "harbor_hearth@1.0.0"},
            "summary": {
                "overall": {"score": 0.8, "passed": 8, "total": 10},
                "by_section": {"revenue": {"score": 1.0, "passed": 5, "total": 5}},
                "by_kind": {"numeric_exact": {"score": 0.8, "passed": 4, "total": 5}},
            },
            "results": [{"id": "x", "passed": True}],
        }
        run_b = {
            "run_id": "20260102T000000Z-candidate",
            "tag": "candidate",
            "created_at": "2026-01-02T00:00:00+00:00",
            "versions": {"model": "model-b", "ruleset": "harbor_hearth@1.0.0"},
            "summary": {
                "overall": {"score": 0.9813, "passed": 576, "total": 587},
                "by_section": {
                    "revenue": {"score": 1.0, "passed": 143, "total": 143},
                    "dq": {"score": 0.756, "passed": 34, "total": 45},
                },
                "by_kind": {"tolerance": {"score": 0.756, "passed": 34, "total": 45}},
            },
            "comparison": {
                "baseline": {"run_id": run_a["run_id"]},
                "overall": {"delta": 0.1813},
                "improved": [{"id": "a"}, {"id": "b"}],
                "regressed": [],
            },
            "results": [{"id": "task-1", "passed": True}],
        }
        (results_dir / f"{run_a['run_id']}.json").write_text(json.dumps(run_a), encoding="utf-8")
        (results_dir / f"{run_b['run_id']}.json").write_text(json.dumps(run_b), encoding="utf-8")
        older = time.time() - 100
        os.utime(results_dir / f"{run_a['run_id']}.json", (older, older))
        (results_dir / "broken.json").write_text("not json", encoding="utf-8")
        (results_dir / "no_summary.json").write_text("{}", encoding="utf-8")

        app = FastAPI()
        app.include_router(evals_router.router, prefix="/evals")
        app.dependency_overrides[get_current_user] = lambda: TokenData(
            user_id="u1", email="u1@x.com", exp=datetime(2030, 1, 1)
        )
        client = _SyncAsgiClient(app)
        try:
            with patch.object(eval_results, "RESULTS_DIR", results_dir):
                listed = client.get("/evals/runs?limit=10")
                self.assertEqual(listed.status_code, 200, listed.text)
                body = listed.json()
                self.assertEqual(body["results_dir"], str(results_dir))
                self.assertEqual([run["run_id"] for run in body["runs"]], [
                    run_b["run_id"], run_a["run_id"],
                ])
                newest = body["runs"][0]
                self.assertEqual(newest["overall"]["score"], 0.9813)
                self.assertEqual(newest["by_section"]["dq"]["passed"], 34)
                self.assertEqual(newest["by_section"]["revenue"]["total"], 143)
                self.assertEqual(newest["comparison"]["delta"], 0.1813)
                self.assertEqual(newest["comparison"]["improvements"], 2)
                self.assertEqual(newest["comparison"]["regressions"], 0)
                self.assertEqual(newest["versions"]["model"], "model-b")

                detail = client.get(f"/evals/runs/{run_b['run_id']}")
                self.assertEqual(detail.status_code, 200, detail.text)
                self.assertEqual(detail.json()["results"], run_b["results"])
                self.assertEqual(client.get("/evals/runs/missing-run").status_code, 404)
                self.assertEqual(client.get("/evals/runs/bad%20run").status_code, 422)
        finally:
            client.close()
        with patch.object(eval_results, "RESULTS_DIR", results_dir):
            self.assertEqual(len(eval_results.list_eval_results(limit=1)), 1)
            self.assertEqual(eval_results.list_eval_results(limit=1)[0]["run_id"], run_b["run_id"])
            with self.assertRaises(ValueError):
                eval_results.get_eval_result("../secret")
            with self.assertRaises(FileNotFoundError):
                eval_results.get_eval_result("missing")
        with patch.object(eval_results, "RESULTS_DIR", Path(self._tmp) / "none"):
            self.assertEqual(eval_results.list_eval_results(), [])
            self.assertEqual(
                evals_router.list_eval_runs(5, TokenData(
                    user_id="u1", email="u1@x.com", exp=datetime(2030, 1, 1)
                ))["runs"],
                [],
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)
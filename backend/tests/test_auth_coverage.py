"""Auth coverage self-evals: every route requires auth and records are user-scoped."""

import asyncio
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"

import httpx
from fastapi import FastAPI
from fastapi.routing import APIRoute

from app.core import job_manager_file as jm
from app.core.security import TokenData, create_access_token, get_current_user
from app.main import app as main_app
from app.routers import (
    analyze as analyze_router,
    anomalies as anomalies_router,
    charts as charts_router,
    connect as connect_router,
    dashboard as dashboard_router,
    dq as dq_router,
    evals as evals_router,
    export as export_router,
    forecast as forecast_router,
    insights as insights_router,
    metrics as metrics_router,
    observability as observability_router,
    pipeline as pipeline_router,
    reports as reports_router,
    status as status_router,
    storage as storage_router,
    upload as upload_router,
)

PUBLIC_PATHS = {
    "/auth/signup",
    "/auth/login",
    "/health",
    "/openapi.json",
    "/docs",
    "/docs/oauth2-redirect",
    "/redoc",
}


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


def _depends_on_auth(dependant) -> bool:
    for dependency in dependant.dependencies:
        if dependency.call is get_current_user:
            return True
        if _depends_on_auth(dependency):
            return True
    return False


class AuthCoverageTests(unittest.TestCase):
    def test_every_non_public_route_requires_get_current_user(self):
        unprotected = []
        checked = 0
        for route in main_app.routes:
            if not isinstance(route, APIRoute):
                continue
            checked += 1
            if route.path in PUBLIC_PATHS:
                continue
            if not _depends_on_auth(route.dependant):
                unprotected.append(f"{sorted(route.methods)} {route.path}")
        self.assertGreater(checked, 30)
        self.assertEqual(unprotected, [], f"Routes missing auth dependency: {unprotected}")

    def test_cross_user_ownership_enforced_for_jobs_and_analyses(self):
        tmp = tempfile.mkdtemp(prefix="authz_jobs_")
        orig_jobs_dir = jm.JOBS_DIR
        jm.JOBS_DIR = Path(tmp)
        try:
            app = FastAPI()
            app.include_router(upload_router.router, prefix="/upload")
            app.include_router(analyze_router.router, prefix="/analyze")
            app.include_router(charts_router.router, prefix="/charts")
            app.include_router(dashboard_router.router, prefix="/dashboard")
            app.include_router(export_router.router, prefix="/export")
            app.include_router(insights_router.router, prefix="/insights")
            app.include_router(connect_router.router, prefix="/connect-db")
            app.include_router(dq_router.router, prefix="/dq")
            app.include_router(metrics_router.router, prefix="/metrics")
            app.include_router(reports_router.router, prefix="/reports")
            app.include_router(forecast_router.router, prefix="/forecast")
            app.include_router(anomalies_router.router, prefix="/anomalies")
            app.include_router(pipeline_router.router, prefix="/pipeline")
            app.include_router(status_router.router, prefix="/status")
            app.include_router(observability_router.router, prefix="/observability")
            app.include_router(storage_router.router, prefix="/storage")
            app.include_router(evals_router.router, prefix="/evals")
            client = _SyncAsgiClient(app)
            headers_a = {"Authorization": f"Bearer {create_access_token('user-a', 'a@x.com')}"}
            headers_b = {"Authorization": f"Bearer {create_access_token('user-b', 'b@x.com')}"}
            try:
                csv_bytes = b"order_id,customer_id,order_date,status,amount\nO1,C1,2024-01-01,completed,10\nO2,C2,2024-02-01,completed,20\n"
                uploaded = client.post(
                    "/upload/multi",
                    files=[("files", ("orders.csv", csv_bytes, "text/csv"))],
                    headers=headers_a,
                )
                self.assertEqual(uploaded.status_code, 200, uploaded.text)
                job_id = uploaded.json()["job_id"]
                self.assertEqual(jm.get_job_meta(job_id)["user_id"], "auth_user-a")

                # Missing token -> 401.
                self.assertEqual(client.get(f"/upload/jobs/{job_id}/schema").status_code, 401)
                self.assertEqual(client.get(f"/metrics/jobs/{job_id}").status_code, 401)
                self.assertEqual(client.get("/observability/summary").status_code, 401)
                self.assertEqual(client.get("/storage/stats").status_code, 401)
                self.assertEqual(client.get("/evals/runs").status_code, 401)
                self.assertEqual(client.get("/metrics/rulesets").status_code, 401)
                self.assertEqual(client.post("/connect-db", json={"connection_string": "sqlite:///x", "db_type": "sqlite"}).status_code, 401)

                # Owner can access the job.
                self.assertEqual(client.get(f"/upload/jobs/{job_id}/schema", headers=headers_a).status_code, 200)
                self.assertEqual(client.get(f"/status/job/{job_id}", headers=headers_a).status_code, 200)

                # Another user gets 403 on every job-scoped endpoint.
                b_job_requests = [
                    ("get", f"/upload/jobs/{job_id}/schema", {}),
                    ("put", f"/upload/jobs/{job_id}/relationships", {"json": {"relationships": []}}),
                    ("get", f"/dq/jobs/{job_id}", {}),
                    ("put", f"/dq/jobs/{job_id}/decisions", {"json": {"decisions": {}}}),
                    ("get", f"/metrics/jobs/{job_id}", {}),
                    ("post", f"/metrics/jobs/{job_id}/run", {}),
                    ("get", f"/forecast/jobs/{job_id}", {}),
                    ("get", f"/anomalies/jobs/{job_id}", {}),
                    ("get", f"/reports/jobs/{job_id}", {}),
                    ("get", f"/reports/jobs/{job_id}/markdown", {}),
                    ("get", f"/pipeline/jobs/{job_id}", {}),
                    ("post", f"/pipeline/jobs/{job_id}/run", {"json": {}}),
                    ("get", f"/status/job/{job_id}", {}),
                ]
                for method, url, kwargs in b_job_requests:
                    response = getattr(client, method)(url, headers=headers_b, **kwargs)
                    self.assertEqual(response.status_code, 403, f"{method} {url}: {response.status_code} {response.text}")

                # Analysis ownership: create one for A, B denied everywhere, A allowed.
                jm.create_analysis("analysis-a", job_id, user_id="auth_user-a")
                b_analysis_requests = [
                    ("get", "/analyze/analysis-a", {}),
                    ("post", "/analyze/analysis-a/approve-cleaning", {"json": {"steps": []}}),
                    ("post", "/analyze/analysis-a/chat", {"json": {"message": "hi", "history": []}}),
                    ("get", "/charts/analysis-a", {}),
                    ("post", "/charts", {"json": {"analysis_id": "analysis-a"}}),
                    ("get", "/dashboard/analysis-a", {}),
                    ("post", "/dashboard", {"json": {"analysis_id": "analysis-a"}}),
                    ("get", "/export/analysis/analysis-a", {}),
                    ("get", "/export/python/analysis-a", {}),
                    ("get", "/export/preview/analysis-a", {}),
                    ("get", "/insights/analysis-a", {}),
                    ("post", "/insights", {"json": {"analysis_id": "analysis-a"}}),
                    ("get", "/status/analysis/analysis-a", {}),
                ]
                for method, url, kwargs in b_analysis_requests:
                    response = getattr(client, method)(url, headers=headers_b, **kwargs)
                    self.assertEqual(response.status_code, 403, f"{method} {url}: {response.status_code} {response.text}")
                self.assertEqual(client.get("/analyze/analysis-a", headers=headers_a).status_code, 200)
                self.assertEqual(client.get("/export/analysis/analysis-a", headers=headers_a).status_code, 200)
                self.assertEqual(client.get("/status/analysis/analysis-a", headers=headers_a).status_code, 200)

                # Shared authenticated endpoints work for A after auth.
                self.assertEqual(client.get("/metrics/rulesets", headers=headers_a).status_code, 200)
                self.assertEqual(client.get("/observability/summary", headers=headers_a).status_code, 200)
                self.assertEqual(client.get("/storage/stats", headers=headers_a).status_code, 200)
                self.assertEqual(client.get("/evals/runs", headers=headers_a).status_code, 200)

                # Analysis list only returns the authenticated user's records.
                jm.create_analysis("analysis-b", job_id, user_id="auth_user-b")
                listed_a = client.get("/status/analyses", headers=headers_a).json()["analyses"]
                listed_b = client.get("/status/analyses", headers=headers_b).json()["analyses"]
                self.assertEqual([item["id"] for item in listed_a], ["analysis-a"])
                self.assertEqual([item["id"] for item in listed_b], ["analysis-b"])

                # Spoofing request.user_id cannot assign an analysis to another user.
                with patch.object(analyze_router, "run_eda", return_value={"status": "completed"}):
                    spoof = client.post(
                        "/analyze",
                        json={"job_id": job_id, "user_id": "auth_user-b"},
                        headers=headers_a,
                    )
                self.assertEqual(spoof.status_code, 200, spoof.text)
                analysis_id = spoof.json()["analysis_id"]
                self.assertEqual(jm.get_analysis(analysis_id)["user_id"], "auth_user-a")
            finally:
                client.close()
        finally:
            jm.JOBS_DIR = orig_jobs_dir
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
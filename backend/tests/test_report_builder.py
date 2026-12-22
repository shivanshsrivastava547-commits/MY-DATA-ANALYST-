"""Self-eval tests for the structured analyst report builder (JSON/MD/PDF).

Run from backend/:
    .venv\\Scripts\\python.exe -m unittest discover -s tests -v
"""

import json
import os
import asyncio
import shutil
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"

import httpx
from fastapi import FastAPI

from app.core import job_manager_file as jm
from app.core.dq_engine import run_dq
from app.core.metric_engine import compute_metrics
from app.core.multi_table import build_job_data
from app.core.report_builder import (
    build_report,
    build_structured_output,
    chart_svg,
    export_report,
    iter_charts,
    render_markdown,
)
from app.core.security import TokenData, get_current_user
from app.routers import reports as reports_router

try:
    from test_metrics_engine import _synthetic_tables
except ImportError:  # running as tests.test_report_builder
    from tests.test_metrics_engine import _synthetic_tables

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from evals.grader import grade_structured
from evals.pipeline import run_benchmark_pipeline
from evals.runner import build_parser, run_eval
from evals.tasks import derive_tasks

BENCHMARK_DIR = ROOT / "benchmark_harbor_hearth"
DATA_DIR = BENCHMARK_DIR / "data"
GROUND_TRUTH = BENCHMARK_DIR / "ground_truth.json"
EXPECTED_MD = BENCHMARK_DIR / "EXPECTED_ANALYSIS.md"

SECTION_IDS = [
    "dq", "revenue", "channels", "retention", "products",
    "discounts", "support", "anomalies", "forecast",
]

_SYNTH = {}


def _synthetic_structured():
    if not _SYNTH:
        tables = _synthetic_tables()
        loaded = [(f"{name}.csv", b"", frame) for name, frame in tables.items()]
        payload = build_job_data(loaded)
        dq_report = run_dq(tables, payload.get("relationships"))
        metrics_report = compute_metrics(tables)
        structured = build_structured_output(payload, dq_report, metrics_report)
        structured["dataset"]["table_count"] = len(tables)
        _SYNTH["structured"] = structured
    return _SYNTH["structured"]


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

    def close(self):
        pass


def _block(report, section_id, block_id):
    for section in report["sections"]:
        if section["id"] != section_id:
            continue
        for block in section["blocks"]:
            if block.get("id") == block_id:
                return block
    raise AssertionError(f"missing block {section_id}/{block_id}")


def _assert_pdf(testcase, data: bytes):
    testcase.assertTrue(data.startswith(b"%PDF-1.4"))
    testcase.assertTrue(data.rstrip().endswith(b"%%EOF"))
    start = data.rfind(b"startxref")
    testcase.assertGreater(start, 0)
    offset = int(data[start:].split()[1])
    testcase.assertEqual(data[offset:offset + 4], b"xref")
    testcase.assertIn(b"/Type /Page ", data)
    testcase.assertIn(b"/Title", data)
    return data.count(b"/Type /Page ")


@unittest.skipUnless(DATA_DIR.is_dir() and GROUND_TRUTH.is_file(), "benchmark dataset not present")
class BenchmarkReportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.structured, cls.timings = run_benchmark_pipeline(DATA_DIR)
        cls.report = build_report(cls.structured)
        cls.tasks = derive_tasks(GROUND_TRUTH, EXPECTED_MD)

    def test_benchmark_layout_sections_tables_charts_and_values(self):
        report = self.report
        self.assertEqual([s["id"] for s in report["sections"]], SECTION_IDS)
        self.assertEqual([s["number"] for s in report["sections"]], [str(i) for i in range(1, 10)])
        for section in report["sections"]:
            types = [block["type"] for block in section["blocks"]]
            self.assertIn("table", types, section["id"])
        for section in report["sections"][1:]:
            self.assertIn("chart", [block["type"] for block in section["blocks"]], section["id"])

        charts = list(iter_charts(report))
        self.assertEqual(len(charts), 11)
        self.assertEqual(len({chart["id"] for chart in charts}), 11)
        for chart in charts:
            self.assertTrue(chart["labels"])
            self.assertTrue(any(chart["series"]))
            svg = chart_svg(chart)
            self.assertTrue(svg.startswith("<svg"))
            self.assertTrue(svg.rstrip().endswith("</svg>"))

        annual = _block(report, "revenue", "revenue.annual")
        annual_2025 = next(row for row in annual["rows"] if row["year"] == "2025")
        self.assertAlmostEqual(annual_2025["revenue_usd"], 3688134.4, places=2)
        self.assertAlmostEqual(annual_2025["yoy_growth_pct"], 31.1, places=1)

        monthly12 = _block(report, "revenue", "revenue.monthly")["rows"][11]
        self.assertEqual(monthly12["month"], "12")
        self.assertAlmostEqual(monthly12["revenue_2024_usd"], 435790.39, places=2)
        m25 = next(
            row for row in self.structured["metrics"]["revenue"]["monthly"]
            if row["month"] == "2025-12"
        )
        self.assertAlmostEqual(monthly12["revenue_2025_usd"], m25["revenue_usd"], places=2)

        top_products = _block(report, "products", "products.top_products")["rows"]
        self.assertEqual([row["product_id"] for row in top_products][:3], ["P-1143", "P-1147", "P-1077"])
        self.assertAlmostEqual(top_products[0]["revenue_usd"], 244873.1, places=1)

        forecast = _block(report, "forecast", "forecast.values")["rows"]
        values = {row["metric"]: row["value_usd"] for row in forecast}
        self.assertAlmostEqual(values["Q1 2026 reference"], 963690.93, places=2)
        self.assertAlmostEqual(values["Acceptance range low"], 848048.01, places=2)
        self.assertAlmostEqual(values["Acceptance range high"], 1079333.84, places=2)

        baselines = _block(report, "forecast", "forecast.baselines")["rows"]
        self.assertEqual([row["method"] for row in baselines], [
            "Seasonal naive", "ETS(A,A,A)", "Linear trend + seasonality",
        ])
        baseline_values = {row["method"]: row["forecast_usd"] for row in baselines}
        self.assertAlmostEqual(baseline_values["Seasonal naive"], 956405.41, places=2)
        for row in baselines:
            self.assertGreater(row["forecast_usd"], 0)
            self.assertIsNotNone(row["wape_pct"])
            self.assertIsNotNone(row["mape_pct"])
        intervals = _block(report, "forecast", "forecast.intervals")["rows"]
        self.assertEqual([row["interval"] for row in intervals], [
            "80% prediction interval", "95% prediction interval",
        ])
        self.assertGreater(intervals[0]["lower_usd"], intervals[1]["lower_usd"])
        self.assertLess(intervals[0]["upper_usd"], intervals[1]["upper_usd"])
        self.assertIn("forecast_baselines", {chart["id"] for chart in charts})

    def test_report_json_keeps_canonical_keys_and_grades_identically(self):
        report = self.report
        structured = self.structured
        for key in ("metrics", "dq", "meta", "dataset"):
            self.assertIn(key, report)
        self.assertEqual(report["metrics"], structured["metrics"])
        self.assertEqual(report["dq"], structured["dq"])
        self.assertEqual(report["meta"], structured["meta"])
        self.assertEqual(report["dataset"]["files"], structured["dataset"]["files"])
        self.assertEqual(report["dataset"]["hash"], structured["dataset"]["hash"])
        self.assertEqual(report["dataset"]["table_count"], 7)
        self.assertEqual(report["ruleset"]["version"], "harbor_hearth@1.0.0")
        self.assertEqual(report["ruleset"]["dq_version"], "v1")

        expected = grade_structured(structured, self.tasks)["summary"]["overall"]
        actual = grade_structured(report, self.tasks)["summary"]["overall"]
        self.assertEqual(actual, expected)
        self.assertEqual((actual["passed"], actual["total"]), (576, 587))

        # Round-trip through JSON (must contain no NaN, so evals can store it).
        json.dumps(report, allow_nan=False)

    def test_markdown_svg_and_file_export(self):
        tmp = tempfile.mkdtemp(prefix="report_export_")
        try:
            artifacts = export_report(self.report, tmp, stem="harbor_hearth")
            md_path = Path(artifacts["markdown"])
            pdf_path = Path(artifacts["pdf"])
            json_path = Path(artifacts["json"])
            self.assertEqual(md_path.name, "harbor_hearth.md")
            self.assertEqual(pdf_path.name, "harbor_hearth.pdf")
            self.assertEqual(json_path.name, "harbor_hearth.json")
            self.assertTrue(Path(artifacts["charts_dir"]).is_dir())
            self.assertEqual(len(artifacts["charts"]), 11)
            for chart_file in artifacts["charts"]:
                svg = Path(chart_file).read_text(encoding="utf-8")
                self.assertTrue(svg.startswith("<svg"))
                self.assertTrue(svg.rstrip().endswith("</svg>"))
                self.assertTrue(Path(chart_file).is_file())
                self.assertEqual(Path(chart_file).suffix, ".svg")
                self.assertEqual(Path(chart_file).parent, Path(artifacts["charts_dir"]))

            md = md_path.read_text(encoding="utf-8")
            for heading in (
                "# Harbor & Hearth FY2026 Growth Review",
                "## 1. Data Quality Memo",
                "## 2. Revenue Performance",
                "## 3. Marketing Efficiency & Channel Economics",
                "## 4. Retention, Cohorts & Churn",
                "## 5. Products",
                "## 6. Discounts",
                "## 7. Support Tickets",
                "## 8. Anomalies",
                "## 9. Forecast",
                "| Year | Net revenue | Completed orders | AOV | YoY growth |",
                "| 2025 | $3,688,134 | 16,980 | $217.20 | 31.1% |",
                "tickets per 1k orders 226.0 vs 128.2",
                "Backtest WAPE",
                "80% prediction interval",
                "Method: Q1 2025 actual x (Q4 2025 / Q4 2024)",
                "harbor_hearth_charts/revenue_annual.svg",
            ):
                self.assertIn(heading, md)
            self.assertNotIn("None", md)
            self.assertNotIn("nan", md.lower())
            self.assertNotIn("+-", md)

            reloaded = json.loads(json_path.read_text(encoding="utf-8"))
            self.assertEqual(reloaded["metrics"], self.report["metrics"])
            self.assertEqual([s["id"] for s in reloaded["sections"]], SECTION_IDS)

            pdf = pdf_path.read_bytes()
            pages = _assert_pdf(self, pdf)
            self.assertGreaterEqual(pages, 8)
            self.assertIn(b"Data Quality Memo", pdf)
            self.assertIn(b"Page 1 of", pdf)
            self.assertNotIn(b"None", pdf)

            # Markdown rendering can also point charts at API URLs.
            api_md = render_markdown(
                self.report,
                {"revenue_annual": "/reports/jobs/j/charts/revenue_annual"},
            )
            self.assertIn("/reports/jobs/j/charts/revenue_annual", api_md)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class SyntheticReportTests(unittest.TestCase):
    def test_synthetic_pipeline_report_export_and_runner(self):
        structured = _synthetic_structured()
        report = build_report(structured)
        self.assertEqual([s["id"] for s in report["sections"]], SECTION_IDS)
        self.assertEqual(report["metrics"]["revenue"]["annual"]["2024"]["revenue_usd"], 859.0)
        self.assertEqual(report["dq"]["customers"]["rows"], 9)
        self.assertEqual(len(list(iter_charts(report))), 11)
        md = render_markdown(report)
        self.assertIn("| 2024 | $859 | 9 | $95.44 | 759.0% |", md)
        self.assertNotIn("None", md)
        self.assertNotIn("nan", md.lower())

        tmp = tempfile.mkdtemp(prefix="report_synth_")
        try:
            artifacts = export_report(report, tmp, stem="synth")
            self.assertTrue(Path(artifacts["markdown"]).is_file())
            self.assertTrue(Path(artifacts["json"]).is_file())
            pages = _assert_pdf(self, Path(artifacts["pdf"]).read_bytes())
            self.assertGreaterEqual(pages, 6)

            tasks = [{
                "id": "metrics.revenue.annual.2024.revenue_usd",
                "section": "revenue",
                "kind": "numeric_exact",
                "path": ["metrics", "revenue", "annual", "2024", "revenue_usd"],
                "expected": 859.0,
                "source": "synthetic",
            }]
            run_dir = Path(tmp) / "run_report"
            result = run_eval(
                ground_truth_path=GROUND_TRUTH,
                expected_md_path=EXPECTED_MD,
                data_dir=DATA_DIR,
                out_dir=Path(tmp) / "runs",
                tag="report",
                tasks=tasks,
                structured_output=structured,
                report_dir=run_dir,
                save=False,
                compare_latest=False,
            )
            self.assertEqual(result["summary"]["overall"]["passed"], 1)
            self.assertEqual(result["summary"]["overall"]["total"], 1)
            self.assertEqual(result["report"]["sections"], SECTION_IDS)
            self.assertTrue(Path(result["report"]["artifacts"]["markdown"]).is_file())
            self.assertTrue(Path(result["report"]["artifacts"]["pdf"]).is_file())
            self.assertEqual(len(result["report"]["artifacts"]["charts"]), 11)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

        parsed = build_parser().parse_args(["--report-dir", "out/reports"])
        self.assertEqual(parsed.report_dir, "out/reports")


class ReportApiTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="report_jobs_")
        self._orig_jobs_dir = jm.JOBS_DIR
        jm.JOBS_DIR = Path(self._tmp)
        self.app = FastAPI()
        self.app.include_router(reports_router.router, prefix="/reports")
        self.app.dependency_overrides[get_current_user] = lambda: TokenData(
            user_id="u1", email="u1@x.com", exp=datetime(2030, 1, 1)
        )
        self.client = _SyncAsgiClient(self.app)
        self.job_id = "report-job"
        tables = _synthetic_tables()
        loaded = [(f"{name}.csv", b"", frame) for name, frame in tables.items()]
        self.payload = build_job_data(loaded)
        jm.create_job(self.job_id)
        jm.save_job_data(self.job_id, self.payload)

    def tearDown(self):
        self.client.close()
        jm.JOBS_DIR = self._orig_jobs_dir
        shutil.rmtree(self._tmp, ignore_errors=True)

    def test_report_json_lazy_cache_and_markdown_pdf_endpoints(self):
        self.assertNotIn("dq", jm.get_job(self.job_id))
        self.assertNotIn("metrics", jm.get_job(self.job_id))

        response = self.client.get(f"/reports/jobs/{self.job_id}")
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual([s["id"] for s in body["sections"]], SECTION_IDS)
        self.assertEqual(body["metrics"]["revenue"]["annual"]["2024"]["revenue_usd"], 859.0)
        self.assertEqual(body["dq"]["customers"]["rows"], 9)
        self.assertEqual(body["dataset"]["table_count"], 7)
        job = jm.get_job(self.job_id)
        self.assertIn("dq", job)
        self.assertIn("metrics", job)
        self.assertNotIn("dq", job["data"])
        self.assertNotIn("metrics", job["data"])
        # Cached second call returns the same structured values.
        second = self.client.get(f"/reports/jobs/{self.job_id}")
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.json()["metrics"], body["metrics"])

        markdown = self.client.get(f"/reports/jobs/{self.job_id}/markdown")
        self.assertEqual(markdown.status_code, 200, markdown.text)
        self.assertTrue(markdown.headers["content-type"].startswith("text/markdown"))
        text = markdown.text
        self.assertIn("## 9. Forecast", text)
        self.assertIn(f"/reports/jobs/{self.job_id}/charts/revenue_annual", text)

        chart = self.client.get(f"/reports/jobs/{self.job_id}/charts/revenue_annual")
        self.assertEqual(chart.status_code, 200, chart.text)
        self.assertTrue(chart.headers["content-type"].startswith("image/svg+xml"))
        self.assertTrue(chart.text.startswith("<svg"))
        self.assertTrue(chart.text.rstrip().endswith("</svg>"))
        self.assertEqual(
            self.client.get(f"/reports/jobs/{self.job_id}/charts/nope").status_code, 404
        )

        pdf = self.client.get(f"/reports/jobs/{self.job_id}/pdf")
        self.assertEqual(pdf.status_code, 200, pdf.text)
        self.assertEqual(pdf.headers["content-type"], "application/pdf")
        self.assertIn("attachment", pdf.headers["content-disposition"])
        _assert_pdf(self, pdf.content)

    def test_missing_job_404_and_legacy_job_422(self):
        self.assertEqual(self.client.get("/reports/jobs/no-such-job").status_code, 404)
        legacy_id = "legacy-job"
        jm.create_job(legacy_id)
        jm.save_job_data(legacy_id, {
            "filename": "orders.csv",
            "data": {"order_id": ["O1"], "amount": [10]},
            "columns": ["order_id", "amount"],
            "rows": 1,
        })
        response = self.client.get(f"/reports/jobs/{legacy_id}")
        self.assertEqual(response.status_code, 422, response.text)
        self.assertIn("Missing required table", response.json()["detail"])
        self.assertEqual(
            self.client.get(f"/reports/jobs/{legacy_id}/pdf").status_code, 422
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)

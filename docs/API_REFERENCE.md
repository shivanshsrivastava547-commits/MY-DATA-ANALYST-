# API Reference (quick index)

Base URL for local development: `http://localhost:8000`

Public endpoints: `GET /health`, `POST /auth/signup`, `POST /auth/login`, and the OpenAPI docs (`/docs`, `/redoc`, `/openapi.json`).

Every other endpoint requires a valid JWT in the header:

```http
Authorization: Bearer <access_token>
```

Records (jobs and analyses) are user-scoped; accessing another user's record returns `403`.

## Auth
- `POST /auth/signup` - create an account and return an access token.
- `POST /auth/login` - exchange credentials for an access token.
- `GET /auth/me` - return the authenticated user's profile.

## Upload
- `POST /upload` - upload a single file and create a job.
- `POST /upload/multi` - upload multiple related files and infer relationships.
- `GET /upload/jobs/{job_id}/schema` - inspect tables/columns for a job.
- `PUT /upload/jobs/{job_id}/relationships` - save the table relationship mapping.

## Analysis
- `POST /analyze` - start an analysis for a job.
- `POST /analyze/{analysis_id}/approve-cleaning` - approve cleaning decisions and continue.
- `GET /analyze/{analysis_id}` - fetch analysis results.
- `POST /analyze/{analysis_id}/chat` - ask follow-up questions about an analysis.

## Charts, insights, dashboard, export
- `POST /charts`, `GET /charts/{analysis_id}` - generate/fetch charts.
- `POST /insights`, `GET /insights/{analysis_id}` - generate/fetch insights.
- `POST /dashboard`, `GET /dashboard/{analysis_id}` - generate/fetch dashboard data.
- `GET /export/analysis/{analysis_id}` - export analysis results.
- `GET /export/python/{analysis_id}` - export reproducible Python code.
- `GET /export/preview/{analysis_id}` - preview export content.

## Data quality
- `GET /dq/jobs/{job_id}` - deterministic DQ report and saved decisions.
- `PUT /dq/jobs/{job_id}/decisions` - accept/reject DQ findings.
- `POST /dq/jobs/{job_id}/explain` - LLM explanation of DQ findings.

## Metrics and rulesets
- `GET /metrics/rulesets` - list available rulesets.
- `GET /metrics/rulesets/{name}` - load a ruleset definition.
- `PUT /metrics/rulesets/{name}` - validate and save a ruleset.
- `POST /metrics/jobs/{job_id}/run` - compute metrics for a job.
- `GET /metrics/jobs/{job_id}` - fetch computed metrics.

## Reports, forecast, anomalies
- `GET /reports/jobs/{job_id}` - structured report JSON.
- `GET /reports/jobs/{job_id}/markdown` - Markdown report.
- `GET /reports/jobs/{job_id}/pdf` - PDF report.
- `GET /reports/jobs/{job_id}/charts/{chart_id}` - authenticated report chart image.
- `GET /forecast/jobs/{job_id}` - forecast section for a job.
- `GET /anomalies/jobs/{job_id}` - anomaly detector report for a job.

## Pipeline
- `POST /pipeline/jobs/{job_id}/run` - run the full pipeline DAG.
- `POST /pipeline/jobs/{job_id}/resume` - resume from cached stages.
- `GET /pipeline/jobs/{job_id}` - pipeline state and stage results.

## Observability and storage
- `GET /observability/summary` - pipeline stage and LLM reliability summary.
- `GET /observability/dashboard` - dependency-free HTML dashboard.
- `GET /storage/stats` - storage backend statistics.
- `POST /storage/cleanup` - cleanup expired jobs (supports dry run).

## Evals
- `GET /evals/runs` - list stored benchmark eval runs.
- `GET /evals/runs/{run_id}` - details for one eval run.

## Status and connections
- `GET /status/job/{job_id}` - job status.
- `GET /status/analysis/{analysis_id}` - analysis status.
- `GET /status/analyses` - list the current user's analyses.
- `POST /connect-db` - connect to an external database.
- `POST /connect-db/load-table` - load a table from a configured connection.

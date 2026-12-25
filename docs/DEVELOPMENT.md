# Development Guide

## Prerequisites

- Python 3.11
- Node.js 20.x
- npm (lockfile: `data-weaver-ai/package-lock.json`)

## Backend

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
```

Fill in `backend/.env` (LLM provider key, `JWT_SECRET`, `DATABASE_URL`, and optional LangSmith settings). Key settings:

| Variable | Purpose |
| --- | --- |
| `LLM_PROVIDER` | `gemini`, `anthropic` or `bedrock` |
| `GEMINI_API_KEY` / `ANTHROPIC_API_KEY` | Provider credentials |
| `JWT_SECRET` | Token signing secret |
| `DATABASE_URL` | User database (default SQLite) |
| `JOBS_DATA_DIR` | Job artifacts directory (default `./jobs_data`) |
| `JOBS_STORAGE_BACKEND` | `duckdb` (default) or `postgres` |
| `JOBS_RETENTION_DAYS` | Retention window for cleanup |

Run the API:

```powershell
uvicorn app.main:app --reload --port 8000
```

Health check: `GET http://localhost:8000/health`. Interactive docs: `http://localhost:8000/docs`.

## Frontend

```powershell
cd data-weaver-ai
npm install
npm run dev
```

`data-weaver-ai/.env` should contain:

```env
VITE_API_URL=http://localhost:8000
VITE_BACKEND_URL=http://localhost:8000
VITE_FASTAPI_URL=http://localhost:8000
```

The frontend authenticates against the backend JWT endpoints, so Supabase variables are not required.

## Tests and checks

From the repository root:

```powershell
.\backend\.venv\Scripts\python.exe -m pytest
```

Other useful commands:

```powershell
# Headless benchmark eval with a minimum score gate
.\backend\.venv\Scripts\python.exe -m evals --tag local --no-save --no-compare --min-score 0.95

# Frontend type check and production build
cd data-weaver-ai
npx tsc --noEmit -p tsconfig.app.json
npm run build
```

## CI

- `.github/workflows/ci.yml` runs pytest plus frontend typecheck/build on pushes and pull requests.
- `.github/workflows/nightly-eval.yml` runs the end-to-end Harbor & Hearth eval nightly with `--min-score 0.95` and uploads result artifacts.

## Notes

- Runtime files (`backend/jobs_data/`, `data.db`, `.env`, build output) should not be committed.
- Restart the backend after changing environment variables.
- Keep `WORK_LOG.md` updated for functional changes using the Why / What / How format.

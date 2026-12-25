
# Data Analytics Agent

AI-powered data analysis platform with FastAPI backend and React frontend.

## What This Project Does

- Upload CSV/Excel data and run automated EDA
- Generate charts and data insights
- Store analysis jobs in backend job storage
- Support user auth flow (JWT-based backend endpoints)

## Typical Workflow

- Upload a dataset from the frontend
- Review the generated analysis plan
- Approve the analysis steps
- Explore charts and insights from the completed job

## Tech Stack

- Backend: FastAPI, Pandas, NumPy, SQLAlchemy
- Frontend: React, TypeScript, Vite, Tailwind CSS
- AI/LLM: Anthropic Claude, AWS Bedrock, or Google AI Studio / Gemini API (switchable via `LLM_PROVIDER`)

## Project Structure

```text
Data-Analytics-Agent/
|- backend/
|  |- app/
|  |  |- agents/
|  |  |- core/
|  |  |- models/
|  |  |- routers/
|  |  `- main.py
|  |- requirements.txt
|  `- .env.example
|- data-weaver-ai/
|  |- src/
|  `- package.json
`- README.md
```

## Local Setup

### 1. Clone

```bash
git clone https://github.com/shivanshsrivastava547-commits/MY-DATA-ANALYST-.git
cd MY-DATA-ANALYST-
```

### 2. Backend

```bash
cd backend
python -m venv .venv
# Windows
.venv\Scripts\activate
# Install dependencies
pip install -r requirements.txt
```

Create backend environment file:

```bash
copy .env.example .env
```

Choose an LLM provider in `backend/.env`:

**Google AI Studio / Gemini API (has a free tier):**

```env
LLM_PROVIDER=gemini
GEMINI_API_KEY=your_ai_studio_key
GEMINI_MODEL=gemini-3.5-flash-lite
```

Get a free key at https://aistudio.google.com/apikey. `LLM_PROVIDER=google` is accepted as an alias, and `GOOGLE_API_KEY` as an alias for `GEMINI_API_KEY`. Free-tier limits apply per project and reset daily (Pacific time) — at the time of writing `gemini-3.5-flash-lite` / `gemini-3.1-flash-lite` allow roughly 15 requests/min and 500 requests/day, while `gemini-3.6-flash`, `gemini-3.8-flash` and `gemini-helium` allow roughly 5 requests/min and 20 requests/day. A full analysis makes about 7 LLM calls, so Flash-Lite is the practical free-tier default; check AI Studio for current limits.

**Anthropic direct (Claude):**

```env
LLM_PROVIDER=anthropic
ANTHROPIC_API_KEY=your_key_here
ANTHROPIC_MODEL=claude-haiku-4-5-20251001
```

**AWS Bedrock:**

```env
LLM_PROVIDER=bedrock
AWS_ACCESS_KEY_ID=your_access_key
AWS_SECRET_ACCESS_KEY=your_secret_key
AWS_REGION=us-east-1
```

Also set the core settings:

```env
JWT_SECRET=your_strong_secret_here
JWT_ALGORITHM=HS256
JWT_EXPIRATION_HOURS=24
DATABASE_URL=sqlite:///./data.db
```

If you already had a backend virtualenv before Gemini support was added, install the new dependency with `pip install -r requirements.txt` (or `pip install google-genai==1.40.0`).

Run backend:

```bash
uvicorn app.main:app --reload
```

Backend URL: http://localhost:8000
API docs: http://localhost:8000/docs

### Optional: LangSmith tracing

The backend calls LLM providers through their SDKs directly (not LangChain/LangGraph): Claude via the Anthropic SDK and Gemini via the `google-genai` SDK. LangSmith tracing is wired through `wrap_anthropic` / `wrap_gemini` in `app/core/tracing.py` (used by `app/core/llm.py`) and the `@traced` spans across the pipeline.

Add to `backend/.env`:

```env
LANGSMITH_TRACING=true
LANGSMITH_API_KEY=lsv2_your_key_here
LANGSMITH_PROJECT=data-analytics-agent
LANGSMITH_ENDPOINT=https://api.smith.langchain.com
```

Use the endpoint matching your LangSmith region: `https://api.smith.langchain.com` (US, default), `https://eu.api.smith.langchain.com` (EU), `https://apac.api.smith.langchain.com` (APAC) or `https://aws.api.smith.langchain.com` (AWS data plane). A wrong region returns `403 Forbidden` even with a valid key.

Restart the backend and check `GET /health` returns `"langsmith_tracing": true` (it also reports `llm_provider`, `llm_model` and `llm_configured`). Traces cover upload, EDA (including every cleaning-review round), charts, insights and chat, with each Claude or Gemini call nested underneath its parent span.

### 3. Frontend

```bash
cd ..\data-weaver-ai
npm install
npm run dev
```

Frontend URL: http://localhost:5173

## Notes

- Keep `.env` out of git.
- For production, use PostgreSQL/MySQL instead of SQLite.
- Use a strong JWT secret in production.
- Restart the backend after changing environment variables.
- Use the API docs page to inspect and test backend endpoints.

## License

MIT


## Testing & CI

- Deterministic pytest suite (canonical rules, DQ, metrics, forecast, anomalies, report, storage, pipeline, auth, evals): run pytest from the repository root.
- Headless benchmark eval with score gate: python -m evals --tag nightly --min-score 0.95 --report-dir evals/reports.
- GitHub Actions: .github/workflows/ci.yml runs pytest + frontend typecheck/build on push/PR; .github/workflows/nightly-eval.yml runs the end-to-end Harbor & Hearth eval nightly and uploads results/report artifacts.


## Local Development Notes

- Frontend authentication is handled by the backend JWT endpoints (/auth/signup, /auth/login); no Supabase environment variables are required.
- Default local URLs: frontend http://localhost:5173, backend http://localhost:8000 (API docs at /docs).
- Set VITE_API_URL, VITE_BACKEND_URL and VITE_FASTAPI_URL in data-weaver-ai/.env to point the frontend at your backend.

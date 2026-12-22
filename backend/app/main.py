from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

# Configure LangSmith tracing before any agent / LLM code is imported
from app.core import tracing  # noqa: F401
from app.core.llm import get_llm_model, get_llm_provider, is_llm_configured
from app.routers import upload, analyze, charts, insights, dashboard, export, status, connect, auth, dq, metrics, reports, forecast, anomalies, pipeline, observability, storage, evals
from app.core.database import init_db

app = FastAPI(title="DataViz AI API", version="1.0.0")


init_db()

from app.core.config import settings

_local_origins = {
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:4173",
    "http://127.0.0.1:4173",
}
allowed_origins = list(dict.fromkeys(
    [settings.FRONTEND_URL.rstrip("/"), *sorted(_local_origins)]
))

app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth.router)
app.include_router(upload.router, prefix="/upload", tags=["Upload"])
app.include_router(analyze.router, prefix="/analyze", tags=["Analysis"])
app.include_router(charts.router, prefix="/charts", tags=["Charts"])
app.include_router(insights.router, prefix="/insights", tags=["Insights"])
app.include_router(dashboard.router, prefix="/dashboard", tags=["Dashboard"])
app.include_router(export.router, prefix="/export", tags=["Export"])
app.include_router(connect.router, prefix="/connect-db", tags=["Database"])
app.include_router(status.router, prefix="/status", tags=["Status"])
app.include_router(dq.router, prefix="/dq", tags=["Data Quality"])
app.include_router(metrics.router, prefix="/metrics", tags=["Metrics"])
app.include_router(reports.router, prefix="/reports", tags=["Reports"])
app.include_router(forecast.router, prefix="/forecast", tags=["Forecast"])
app.include_router(anomalies.router, prefix="/anomalies", tags=["Anomalies"])
app.include_router(pipeline.router, prefix="/pipeline", tags=["Pipeline"])
app.include_router(observability.router, prefix="/observability", tags=["Observability"])
app.include_router(storage.router, prefix="/storage", tags=["Storage"])
app.include_router(evals.router, prefix="/evals", tags=["Evals"])

@app.get("/health")
def health_check():
    return {
        "status": "healthy",
        "langsmith_tracing": tracing.is_langsmith_enabled(),
        "llm_provider": get_llm_provider(),
        "llm_model": get_llm_model(),
        "llm_configured": is_llm_configured(),
    }

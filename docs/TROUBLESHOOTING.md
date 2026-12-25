# Troubleshooting

## Frontend shows a blank page or crashes on load

- Check the browser console for module errors.
- Confirm `data-weaver-ai/.env` sets `VITE_API_URL`, `VITE_BACKEND_URL` and `VITE_FASTAPI_URL` and restart `npm run dev` after editing it.
- The app uses backend JWT auth (`authService` / `useAuth`). The legacy `src/integrations/supabase/client.ts` throws if `VITE_SUPABASE_URL` / `VITE_SUPABASE_PUBLISHABLE_KEY` are missing, so do not import it unless those variables are configured.

## Requests fail with 401 and the page redirects to /auth

- Tokens expire after `JWT_EXPIRATION_HOURS` (default 24h). Sign in again.
- Clear stale keys in browser localStorage if needed: `jwt_access_token`, `jwt_user_email`, `jwt_user_id`.

## Requests fail with 403

- The job or analysis belongs to another user. Records are scoped to the authenticated account.

## CORS errors in the browser

- The backend allows `FRONTEND_URL` plus `http://localhost:5173` and `http://127.0.0.1:5173`.
- If you serve the frontend on another origin/port, set `FRONTEND_URL` in `backend/.env` and restart the API.

## LLM calls fail or health shows `llm_configured: false`

- Verify `LLM_PROVIDER` and the matching API key in `backend/.env`.
- Check `GET /health` for the active provider/model and `GET /observability/summary` for LLM fallback/cache/budget stats.
- If Gemini rate limits are hit, the reliability layer can fall back to Claude when `ANTHROPIC_API_KEY` and `LLM_FALLBACK_ENABLED` are set.

## Port already in use

- Windows: `Get-NetTCPConnection -LocalPort 8000 -State Listen` finds the process; stop it or start uvicorn on another port (`--port 8001`) and update the frontend `.env` URLs.

## Parquet / NumPy issues

- Do not install `pyarrow` in this environment; PyArrow 27 conflicts with NumPy 1.26. Parquet is read/written natively through DuckDB.

## Storage cleanup

- `GET /storage/stats` reports backend usage.
- `POST /storage/cleanup` removes expired jobs using `JOBS_RETENTION_DAYS`; use its dry-run option first if you want to preview removals.

## Tests fail after changing environment variables

- CI and local tests expect tracing disabled. Set `LANGSMITH_TRACING=false` and `LANGCHAIN_TRACING_V2=false` if you do not want test runs to emit traces.

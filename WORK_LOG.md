# Work Log - Data Analytics Agent

> This file documents every change made to the codebase.  
> For each task: **What** was done, **Why** it was done, and **How** it was done (5-6 points each).

---

## 1. Protect Frontend Routes with ProtectedRoute

**Date:** 2026-12-18  
**File Changed:** `data-weaver-ai/src/App.tsx` (lines 62-66)

### What
- Wrapped 5 routes (`/dashboard`, `/analyses`, `/upload`, `/analysis/:id`, `/profile`) with the existing `<ProtectedRoute>` component.
- Now unauthenticated users are redirected to `/auth` if they try to access these pages.
- Public routes (`/`, `/auth`, `/*` 404) remain accessible without login.

### Why
- The `ProtectedRoute` component already existed in `App.tsx` (lines 21-37) but was **not being used** on any route.
- Without protection, anyone with the URL could access dashboard, upload data, view analyses, and see profile — completely bypassing the login system.
- This is a **security issue** — the JWT auth system exists but was not enforced on the frontend.
- Having a login page that doesn't actually block anything gives a false sense of security.
- This was the #1 priority fix identified during the codebase audit.

### How
1. Identified that `ProtectedRoute` component was already built — it checks `useAuth()` for a logged-in user and redirects to `/auth` if none found.
2. Identified that `AuthRoute` (reverse guard) was correctly applied on `/auth` — redirects logged-in users to `/dashboard`.
3. Wrapped all 5 private routes with `<ProtectedRoute>...</ProtectedRoute>` in the `AppRoutes` function.
4. Left `/` (landing page), `/auth` (login/signup), and `/*` (404) as public routes — these need to be accessible without login.
5. No new files or components were created — purely using existing code that was left unused.
6. This is a **frontend-only** guard. Backend API endpoints should also be protected separately (future task).

---

## 2. Lock Down CORS — Restrict API Access to Frontend Only

**Date:** 2026-12-18  
**File Changed:** `backend/app/main.py` (lines 12-18)

### What
- Replaced `allow_origins=["*"]` with `allow_origins=[settings.FRONTEND_URL]` so only the frontend URL can call the API.
- Changed `allow_credentials=False` to `allow_credentials=True` to properly support JWT tokens in request headers.
- Added `from app.core.config import settings` import to read the `FRONTEND_URL` from environment config.

### Why
- `allow_origins=["*"]` means **any website on the internet** can send requests to your backend API — login, upload data, connect to databases, etc.
- This is a security risk: if a logged-in user visits a malicious website, that site could make API calls to your backend using the user's browser.
- CORS exists specifically to prevent this — it tells the browser "only accept requests from these trusted websites."
- The `FRONTEND_URL` setting already existed in `config.py` (line 22) and `.env.example` (line 23) but was **never being used** — it was set up for this exact purpose but left disconnected.
- `allow_credentials=True` is needed because the app sends JWT tokens in `Authorization` headers — without this, browsers block credentialed requests.

### How
1. Found that `config.py` already has `FRONTEND_URL: str = "http://localhost:5173"` — no need to create a new setting.
2. Found that `.env.example` already documents `FRONTEND_URL` — users already know to configure it.
3. Imported `settings` from `app.core.config` in `main.py`.
4. Replaced the wildcard `"*"` with `settings.FRONTEND_URL` — now only the configured frontend origin is allowed.
5. Set `allow_credentials=True` to support JWT auth headers across origins.
6. For production deployment, the user just needs to set `FRONTEND_URL=https://your-deployed-url.com` in `.env` — no code change needed.

---

## 3. User-Scoped Data — Analyses Filtered by Authenticated User

**Date:** 2026-12-18  
**Files Changed:**
- `backend/app/routers/status.py` (list analyses endpoint)
- `backend/app/routers/analyze.py` (get analysis endpoint)
- `data-weaver-ai/src/api/backend.ts` (axios instance)
- `data-weaver-ai/src/pages/Analyses.tsx` (removed manual user_id)
- `data-weaver-ai/src/pages/Dashboard.tsx` (removed manual user_id)
- `data-weaver-ai/src/pages/Profile.tsx` (removed manual user_id)

### What
- Backend now extracts `user_id` from the JWT token instead of trusting a query parameter sent by the frontend.
- `list_recent_analyses` endpoint now requires authentication — no token = no data.
- `get_analysis_results` endpoint now checks ownership — returns 403 if the analysis doesn't belong to the requesting user.
- Added an axios interceptor in `backend.ts` that automatically attaches the JWT token to every API request.
- Removed manual `user_id` query params from frontend pages (Analyses, Dashboard, Profile) since the backend handles it from the token now.

### Why
- Previously, `user_id` was sent as an **optional query parameter** from the frontend — anyone could omit it and see ALL analyses, or fake another user's ID.
- The backend had filtering logic but it was **trust-based** — it trusted whatever the frontend sent, which is never safe.
- The `get_analysis_results` endpoint had **zero ownership check** — anyone with an analysis ID could view any analysis.
- The axios instance was **not sending the JWT token** at all — `authService.getAuthHeader()` existed but was never connected to the axios instance, so the backend couldn't identify who was making requests.
- Rule of thumb: identity should come from the **server-verified token**, never from client-sent parameters.

### How
1. Added axios request interceptor in `backend.ts` — reads token from `authService.getStoredToken()` and attaches it as `Authorization: Bearer <token>` on every request automatically.
2. In `status.py`, replaced `user_id: str | None = None` query param with `token_data: TokenData = Depends(get_current_user)` — user identity now comes from the JWT token, not the URL.
3. Used `f"auth_{token_data.user_id}"` to match the format the frontend uses when creating analyses (via `getUserId()` in `sessionUtils.ts` which prepends `auth_`).
4. In `analyze.py`, added `Depends(get_current_user)` to `get_analysis_results` and a check: if `analysis.user_id != auth_{token_data.user_id}`, return 403 Access Denied.
5. Removed `getUserId()` import and manual `user_id` params from `Analyses.tsx`, `Dashboard.tsx`, and `Profile.tsx` — no longer needed since backend reads identity from the token.
6. No database changes, no new files — minimal changes across existing files using existing auth infrastructure.

---

## 4. Remove Dead "Recent Dashboards" UI from Dashboard Page

**Date:** 2026-12-18  
**File Changed:** `data-weaver-ai/src/pages/Dashboard.tsx`

### What
- Removed the "Recent Dashboards" card that was always empty and linked to a non-existent `/dashboards` route.
- Removed the `Dashboard` interface and `dashboards` state — dead code, never populated by any API.
- Removed the "Dashboards: 0" stat card from the stats row.
- Changed stats grid from 3-column to 2-column (`md:grid-cols-3` → `md:grid-cols-2`).
- Changed analyses section from half-width to full-width (`lg:grid-cols-2` → `grid-cols-1`) so "Recent Analyses" gets more space.

### Why
- The "Recent Dashboards" section **always showed "No dashboards yet"** because no API or action ever creates a dashboard. The backend `dashboard.py` only reads existing analysis data — it doesn't save or list dashboards.
- The "View All" button linked to `/dashboards` which is a **404 page** — that route doesn't exist.
- The UI message said "Complete an analysis to generate dashboards" — that was **misleading** because completing an analysis does NOT generate a dashboard.
- The "Dashboards: 0" stat card was always zero — it looked like something was broken rather than a feature.
- The user's actual need (seeing history of past work) is **already served by "Recent Analyses"** which lists all past analyses with dates and status.
- Keeping dead UI that promises features that don't exist hurts user trust and makes the app look unfinished.

### How
1. Removed the `Dashboard` interface (was unused — no API returns this shape).
2. Removed `dashboards` state variable (was always an empty array).
3. Removed the "Dashboards" entry from the `stats` array and changed grid to `md:grid-cols-2`.
4. Removed the entire "Recent Dashboards" `<Card>` block (~50 lines of JSX).
5. Changed the analyses grid from `lg:grid-cols-2` to `grid-cols-1` so analyses card takes full width.
6. Kept `LayoutDashboard` import — still used in Quick Actions section. Kept backend `dashboard.py` untouched — removing backend endpoints is riskier and unnecessary.

---

## 5. Add Source Metadata to File Processor (Phase 1: Understand the Source)

**Date:** 2026-12-18  
**File Changed:** `backend/app/agents/file_processor.py`

### What
- Added 3 metadata fields to the saved job data: `file_size` (in bytes), `uploaded_at` (UTC timestamp), and `source` ("file").
- Added `from datetime import datetime` import.

### Why
- The file processor previously saved only `filename`, raw `data`, `columns`, and `rows` — no record of when the file was uploaded or how big it was.
- File size and upload timestamp are useful for tracking and display (e.g., showing "uploaded 2 hours ago" or "2.3 MB dataset" in the UI).
- The `source` field distinguishes file uploads from database connections — the database connector in `connect.py` already saves `"source": "database"`, but file uploads had no equivalent.
- **Important context:** During investigation, we found that the EDA agent (`eda_agent.py`) already computes extensive metadata — column types, missing values, data quality scores, preprocessing stats, etc. So the "understand the source" step was mostly already done. The only gap was these 3 basic file-level properties that the EDA agent doesn't have access to (it works on the DataFrame, not the original file).
- This keeps things consistent — both data sources (file and database) now save source metadata in the same pattern.

### How
1. Investigated the full data flow: `file_processor.py` → `eda_agent.py` → `chart_agent` → `insight_agent`.
2. Found that `eda_agent.py` already computes: row/column count, dtypes, missing values, preprocessing stats, data quality scores — no need to duplicate this.
3. Identified the 3 properties only available at upload time: file size (`len(content)`), upload timestamp (`datetime.utcnow()`), and source type.
4. Added them to the existing `save_job_data()` call — no new functions, no new endpoints.
5. Zero extra computation — `len(content)` and `datetime.utcnow()` are instant operations.
6. The database connector (`connect.py` line 128-133) already saves `"source": "database"` — now file uploads are consistent with that pattern.

---

## 6. Add File Size Limit (50 MB) — Prevent Server Crash from Large Uploads

**Date:** 2026-12-18  
**Files Changed:**
- `backend/app/core/config.py` (new setting)
- `backend/app/routers/upload.py` (backend size check)
- `data-weaver-ai/src/pages/Upload.tsx` (frontend size check)

### What
- Added `MAX_UPLOAD_SIZE_MB: int = 50` setting to `config.py` — configurable via `.env`.
- Added backend check in `upload.py` — after reading the file, if `len(content)` exceeds the limit, returns HTTP 413 ("File too large") with a clear message.
- Added frontend check in `Upload.tsx` — when user selects a file, if `file.size` exceeds 50 MB, shows a toast error immediately without uploading.

### Why
- The upload endpoint (`upload.py` line 14) reads the **entire file into RAM** with `await file.read()`. Then `file_processor.py` loads it into a pandas DataFrame, roughly **doubling** the memory usage.
- A 200 MB file = ~400-600 MB RAM from one upload. Cheap production hosting (Render free, Heroku, Railway) gives 512 MB total. **One large upload crashes the server for everyone.**
- In development this never happens because you test with small files. In production, users will try uploading anything.
- 50 MB is generous — a 50 MB CSV holds roughly 500,000-1,000,000 rows, more than enough for analysis.
- The frontend check gives **instant feedback** — user sees "too large" immediately instead of waiting for a long upload that will fail anyway.
- The backend check is the **real security guard** — someone could bypass the frontend (Postman, curl, modified app) and send a huge file directly.

### How
1. Added `MAX_UPLOAD_SIZE_MB: int = 50` to `Settings` class in `config.py` — uses pydantic-settings, so it's overridable via `MAX_UPLOAD_SIZE_MB=100` in `.env`.
2. In `upload.py`, imported `settings` and added a check after `file.read()`: compares `len(content)` against `settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024`. Returns HTTP 413 if exceeded.
3. Why check after `read()` not before? `UploadFile.size` from FastAPI isn't always reliable (depends on client sending `Content-Length`). `len(content)` is guaranteed accurate.
4. In `Upload.tsx`, added `MAX_FILE_SIZE_MB = 50` constant and a size check inside `isValidFile()` — runs before the type check, shows a descriptive toast with the actual file size.
5. Both limits are set to 50 MB — frontend for UX, backend for security. Neither trusts the other.
6. No existing functionality is affected — any file under 50 MB works exactly as before.

---

## 7. Handle Malformed CSV Files — Encoding & Delimiter Detection

**Date:** 2026-12-18  
**File Changed:** `backend/app/agents/file_processor.py`

### What
- CSV parsing now auto-detects the delimiter (comma, semicolon, tab, etc.) using `sep=None, engine="python"`.
- Added encoding fallback: tries UTF-8 first, retries with `latin-1` if it fails.
- Added empty file check: if the DataFrame has 0 rows or 0 columns, fails early with a clear error.

### Why
- The original `pd.read_csv(io.BytesIO(content))` assumed every CSV is UTF-8 and comma-delimited. In production, users upload files from different tools and countries.
- European CSVs commonly use semicolons (`;`) as delimiters and `latin-1` or `cp1252` encoding — both would crash or produce garbage data.
- An empty file would create an empty DataFrame that silently passes through, then crashes the EDA agent later with a confusing error.
- These are the most common CSV parsing failures in real-world data work.

### How
1. Changed `pd.read_csv()` to use `sep=None, engine="python"` — pandas' built-in CSV sniffer reads the first few lines and auto-detects the delimiter. Zero extra code, uses pandas' own capability.
2. Wrapped in try/except for `UnicodeDecodeError` — if UTF-8 fails, retries with `latin-1` encoding which accepts any byte sequence (never crashes).
3. Added `if df.empty or len(df.columns) == 0` check after parsing — fails fast with a clear message instead of letting bad data flow downstream.
4. Excel parsing (`read_excel`) left unchanged — Excel files carry their own encoding and structure, so this issue doesn't apply.
5. No new dependencies, no new files — just smarter use of pandas' existing parameters.
6. Files that worked before still work — `sep=None` correctly detects commas too, and UTF-8 is tried first.

---

## 8. SKIPPED — Concurrent File I/O Race (`job_manager_file.py`)

**Date:** 2026-12-18  
**Decision:** Skip — not a real problem in current architecture.

### Why Skipped
- Each job and analysis gets a **unique UUID** — two users never write to the same file.
- `_save_job()` already uses **atomic writes** (`os.replace()` from a `.tmp` file) — the safest file-write pattern.
- EDA → charts → insights run **sequentially**, not in parallel — two operations never modify the same analysis file at the same time.
- Adding file locking would add complexity (lock management, deadlock risk) for a problem that doesn't actually occur in the current flow.
- If the app moves to a database later, this becomes irrelevant anyway.

---

## 9. Validate Database Connection Strings — Prevent SSRF & File Access Attacks

**Date:** 2026-12-18  
**File Changed:** `backend/app/routers/connect.py`

### What
- Added `validate_connection_string()` function that checks every connection string before it reaches `create_engine()`.
- Validates: allowed db_type (`postgresql`, `mysql`, `sqlite` only), protocol must match db_type, blocks dangerous SQLite paths (`..`, `/etc/`, `/proc/`), blocks private/internal IPs in production.
- Applied to both `connect_database` and `load_table` endpoints.
- Private IP blocking is relaxed in `development` environment (so `localhost` still works for local dev).

### Why
- The backend was passing user-provided connection strings **directly** to SQLAlchemy's `create_engine()` with zero validation.
- `sqlite:///etc/passwd` or `sqlite:///proc/self/environ` could read system files or leak environment variables (including API keys).
- A connection string pointing to internal IPs (`10.x.x.x`, `192.168.x.x`, `172.16-31.x.x`, `localhost`) could scan internal infrastructure — this is called SSRF (Server Side Request Forgery), a top OWASP vulnerability.
- Someone could send an unsupported database dialect that triggers unexpected SQLAlchemy behavior.
- This was rated **High severity** because it's exploitable by any authenticated user with just one API call.

### How
1. Created `ALLOWED_PROTOCOLS` dict mapping each db_type to its valid URL prefixes — rejects anything else immediately.
2. Created `PRIVATE_IP_PATTERN` regex matching `localhost`, `127.x.x.x`, `10.x.x.x`, `192.168.x.x`, `172.16-31.x.x`, `0.0.0.0`.
3. `validate_connection_string()` runs 4 checks: db_type allowed → protocol matches → SQLite path safe → no private IPs in production.
4. Private IP check is skipped when `settings.ENVIRONMENT == "development"` — local dev needs `localhost` connections.
5. Called `validate_connection_string()` in both `connect_database` and `load_table` before any `create_engine()` call.
6. Validation runs before any connection is attempted — rejects bad input instantly, doesn't waste time trying to connect.

---

## 10. Add Column Limit on Database Tables (Max 200)

**Date:** 2026-12-18  
**File Changed:** `backend/app/routers/connect.py`

### What
- Added a check after loading table data: if the table has more than 200 columns, reject with a clear error message.

### Why
- The `load_table` endpoint had a row limit (10,000) but no column limit.
- A table with 500 columns of long text could produce a gigabyte DataFrame from just 10,000 rows — enough to crash the server.
- 200 columns is generous — most real analytics datasets have 10-50 columns. Tables with 200+ columns are extremely rare.
- Low real-world risk, but the fix is 2 lines and costs nothing.

### How
1. Added `if len(df.columns) > 200` check right after the existing `df.empty` check in `load_table`.
2. Returns HTTP 400 with the actual column count in the error message so the user knows why it failed.
3. Check runs after the data is loaded but before the expensive JSON conversion — saves wasted processing.
4. Only applies to database connections — file uploads are already bounded by the 50 MB file size limit.
5. No config setting for this — 200 is a safe hard limit that covers all reasonable use cases.
6. One `if` statement, zero risk of breaking existing functionality.

---

## 11. Replace Deprecated `applymap` with `map`

**Date:** 2026-12-18  
**File Changed:** `backend/app/routers/connect.py`

### What
- Changed `df.applymap(_to_jsonable)` to `df.map(_to_jsonable)`.

### Why
- `applymap` was deprecated in pandas 2.1 and renamed to `map`. It currently works but throws a `FutureWarning`. In the next major pandas release, it will be **removed entirely** — breaking the database connection feature.
- `map` is the official 1:1 replacement — same behavior, no deprecation warning, future-proof.
- Speed optimization was considered but skipped: with the 10,000 row limit, even the current approach runs in under a second. Rewriting for speed would add 15+ lines to save milliseconds — not worth the complexity.

### How
1. Changed one word: `applymap` → `map`. Identical behavior, no deprecation.
2. No other changes needed — `_to_jsonable` function and surrounding code remain the same.
3. This is a forward-compatibility fix — prevents a guaranteed future breakage when pandas drops `applymap`.

---

## 12. Stop Saving Database Passwords to Disk

**Date:** 2026-12-18  
**File Changed:** `backend/app/routers/connect.py`

### What
- Removed `"connection_string": conn_str` from the saved job payload in `load_table` — passwords no longer written to disk.
- Removed `"connection_string": conn_str` from the `connect_database` API response — passwords no longer sent back to the browser.

### Why
- The full connection string (e.g., `postgresql://admin:MySecretPass123@host/db`) was saved to a JSON file in `jobs_data/` as **plain text**. Anyone with server file access could read every user's database credentials.
- The same connection string was also returned in the API response from `connect_database` — sending the password back to the browser unnecessarily.
- Confirmed by searching the entire codebase: `connection_string` is **never read back** from saved job data. No agent, no endpoint, no frontend code ever uses it after save. It was stored for no reason.
- The useful metadata (`db_type`, `table`, `schema`) is kept — only the credential-containing string is removed.
- This was rated **High severity** because credential leaks are one of the most damaging security issues.

### How
1. Grepped the entire backend `agents/` directory for `connection_string` — zero matches. No agent reads it.
2. Grepped the frontend `src/` — only sends it in requests, never reads it from responses.
3. Removed the `"connection_string": conn_str` line from the `load_table` payload (was line 167).
4. Removed the `"connection_string": conn_str` line from the `connect_database` return value (was line 75).
5. Two lines removed, zero functionality lost — the data was write-only.
6. Existing job files in `jobs_data/` that already contain connection strings are not affected — they'll stay until manually cleaned or overwritten.

---

## 13. Add Connection Timeout (10 seconds) on Database Connections

**Date:** 2026-12-18  
**File Changed:** `backend/app/routers/connect.py`

### What
- Added `connect_args={"connect_timeout": 10}` to both `create_engine()` calls in `connect_database` and `load_table`.

### Why
- Both `create_engine()` calls had no timeout. If a user enters a connection string to a database that is down, unreachable, or slow, the server thread hangs **indefinitely**.
- With a few such requests, all server threads get stuck and the app stops responding to everyone — even users doing file uploads or viewing analyses.
- This is a denial-of-service risk: an attacker (or just an unlucky user with a bad connection string) can freeze the whole app.
- 10 seconds is generous — a healthy database responds in under 1 second. Anything beyond 10 seconds is almost certainly unreachable.

### How
1. Added `connect_args={"connect_timeout": 10}` to both `create_engine()` calls (in `connect_database` and `load_table`).
2. `connect_timeout` is supported by both `psycopg2` (PostgreSQL) and `pymysql` (MySQL) — the two network database drivers the app uses.
3. SQLite doesn't use network connections so the timeout parameter is harmless — it's passed but ignored.
4. After 10 seconds, the connection attempt fails with a `SQLAlchemyError`, which is already caught by the existing try/except blocks and returns a proper error to the user.
5. One parameter added to 2 existing lines — no new code paths, no new error handling needed.
6. Cannot break existing functionality — if a database was reachable before, it still responds well within 10 seconds.

---

## 14. Add Sample Values & Unique Counts to EDA Output (First Look — Step 1)

**Date:** 2026-12-18  
**File Changed:** `backend/app/agents/eda_agent.py`

### What
- Added `eda["unique_counts"]` — number of unique values per column using pandas' `nunique()`.
- Added `eda["sample_values"]` — 3 sample non-null values per column, converted to strings for JSON safety.
- Both fields are computed for every column in the dataset, regardless of type (numeric, categorical, datetime).
- Placed alongside existing column metadata (`dtypes`, `columns`) so all column-level info is grouped together.
- Sample values use `dropna()` to skip NaN entries — only real values are shown.

### Why
- The EDA agent computes stats (mean, median, std, etc.) but never shows the AI **what the data actually looks like**. It knows a column has mean 42.5 but not that the values are `["New York", "London", "Tokyo"]` — the stats alone can't tell the AI what the column represents.
- When a real data analyst opens a dataset, the **first thing they do** is look at a few sample values to understand what each column contains. Our AI insight agent didn't have this ability.
- Unique counts tell whether a column is an ID (unique per row), a category (few unique values), or a flag (2 values) — this shapes what analysis makes sense for it.
- This is **Step 1 of the "First Look" feature** — giving the AI the context it needs to generate a meaningful narrative introduction to the data, instead of just dumping statistics.
- Sample values are converted to strings (`str(v)`) to prevent JSON serialization issues with numpy types, datetimes, etc.

### How
1. Added `eda["unique_counts"] = {col: int(df[col].nunique()) for col in df.columns}` — one dict comprehension, uses pandas' built-in `nunique()`.
2. Added `eda["sample_values"] = {col: [str(v) for v in df[col].dropna().head(3).tolist()] for col in df.columns}` — takes first 3 non-null values per column.
3. Both lines are placed after `eda["dtypes"]` and before `eda["preprocessing"]` — with the other column-level metadata.
4. `dropna()` ensures we get real values, not `NaN` entries. `head(3)` limits to 3 — enough for context, not enough to bloat.
5. `str(v)` wrapping prevents JSON serialization crashes from numpy int64, numpy float64, Timestamp objects, etc.
6. Zero impact on existing functionality — these are new keys added to the EDA dict. Nothing else reads them yet (the insight agent will use them in the next step).

---

## 15. Add "First Look" Narrative to Insight Agent (First Look — Step 2)

**Date:** 2026-12-18  
**File Changed:** `backend/app/agents/insight_agent.py`

### What
- Added a "first look" AI prompt that runs **before** the existing full analysis prompt.
- The first look prompt receives only column metadata (names, types, sample values, unique counts, missing %) — not the full EDA dump.
- Claude generates a brief 3-4 paragraph narrative: what the data appears to be, what columns represent, issues spotted, and suggested investigation questions.
- The result is saved as `first_look` on the analysis JSON object — a new field alongside `insights`, `eda`, `charts`.
- The prompt asks Claude to write conversationally, like briefing a colleague — not a formal report.

### Why
- The existing insight agent sends Claude the **entire EDA JSON** and asks for a 7-section report. The result is comprehensive but generic — it reads the same for any dataset.
- A real data analyst's first step isn't generating a full report — it's **looking at the data** and forming initial impressions. "This looks like sales data, the region column has 4 categories, there's a lot of missing discount data..."
- The first look prompt is intentionally focused: it only gets column-level info (not full stats) so Claude reasons about **what the data is** rather than computing over numbers.
- `max_tokens=1000` keeps the response short — this is a brief intro, not a report. Saves tokens and keeps the narrative concise.
- Separate from the existing prompt so the full insights continue working unchanged — zero risk of degrading existing behavior.

### How
1. Built a column summary loop that extracts: column name, dtype, unique count, missing %, and sample values from the EDA data.
2. Created a focused prompt asking Claude to write like a data analyst briefing a colleague — conversational, specific, referencing actual column names and values.
3. Used the same `Anthropic` client setup and `settings.ANTHROPIC_MODEL` — no new config needed.
4. Capped at `max_tokens=1000` (vs full insights which use `settings.ANTHROPIC_MAX_TOKENS`) — keeps cost and response size small.
5. Saved directly to the analysis JSON using `_load_job`/`_save_job` — the `save_insights` function only handles the `insights` key, so we save `first_look` separately.
6. Wrapped in try/except — if first look fails, the full analysis continues unaffected. Progress bar adjusted from 10→30→50 to account for the extra step.

---

## 16. Display "First Look" Narrative on Frontend (First Look — Step 3)

**Date:** 2026-12-18  
**Files Changed:**
- `backend/app/routers/analyze.py` (add `first_look` to API response)
- `data-weaver-ai/src/pages/AnalysisWorkspace.tsx` (state + UI card)

### What
- Added `"first_look": analysis.get("first_look")` to the `get_analysis_results` API response — exposes the narrative to the frontend.
- Added `firstLook` state variable in `AnalysisWorkspace.tsx` — stores the narrative string, `null` when unavailable.
- Updated `fetchResults` to read `first_look` from the API response and store it in state.
- Added a "First Look" card at the **top** of the Overview tab — appears above the stat cards, so it's the first thing users see.
- Card only renders when `firstLook` is not null — older analyses without it show no empty space.

### Why
- The backend was generating and saving `first_look` (Step 2), but the API wasn't returning it and the frontend wasn't reading it — the data existed but was invisible.
- Placing it at the top of the Overview tab makes the user experience feel like a data analyst is guiding them: "Here's what I see in your data" before diving into numbers.
- The card uses a subtle blue border/background to distinguish it from the stat cards — it's a narrative, not a metric.
- `whitespace-pre-line` preserves paragraph breaks from the AI's response without needing any markdown parser.
- Returns `null` for older analyses — the frontend handles this gracefully with conditional rendering, so no backwards compatibility issues.

### How
1. Added one line to `analyze.py` return dict: `"first_look": analysis.get("first_look")` — returns `null` if not generated yet, so older analyses still work.
2. Added `const [firstLook, setFirstLook] = useState<string | null>(null)` — simple string state, null when unavailable.
3. Added `if (result?.first_look) setFirstLook(result.first_look)` inside `fetchResults` — reads the field when analysis data is loaded.
4. Added a `Card` component before the stat grid in the Overview tab — only renders when `firstLook` is not null (conditional rendering).
5. Used the existing `Brain` icon (already imported from lucide-react) for the card header.
6. No new files, no new components, no new dependencies — uses existing UI primitives (`Card`, `CardContent`, `Brain` icon).

---

## 17. Intelligent Data Cleaning — Claude Decides Per-Column Strategy

**Date:** 2026-12-19  
**File Changed:** `backend/app/agents/eda_agent.py`

### What
- Replaced hardcoded `df.drop_duplicates()` + `df.dropna(how="any")` with Claude-driven per-column cleaning decisions.
- Claude receives a compact column summary (name, type, missing %, unique count, sample values, median) and returns a JSON array of cleaning steps.
- Each step is executed sequentially — each modifies the DataFrame, and the next step works on the updated data.
- Every cleaning decision is logged with what was done, why, and how many values/rows were affected.
- Falls back to original behavior if no API key or if the Claude call fails — existing functionality preserved.

### Why
- The old cleaning was a "nuclear option" — `dropna(how="any")` removes every row with ANY missing value in ANY column. A dataset with 20 columns where one column has 30% missing would lose ~30% of ALL data, even if the other 19 columns were perfectly clean.
- Real data scientists don't apply the same cleaning to every dataset. They look at each column and decide: fill with median? mode? a specific value? drop the column? drop the rows? It depends on what the column represents and how much data is missing.
- Example: a `discount` column with 40% missing might mean "no discount was applied" → fill with 0. But an `age` column with 5% missing → fill with median. A `free_text_notes` column with 85% missing → drop the whole column. These are judgment calls that only make sense with context.
- Reference stats (median, mean, mode) are computed from the RAW data before any cleaning — so if Claude says "fill age with median", the median comes from the original distribution, not one warped by other fills.
- Token-efficient: only sends one line per column (~500 tokens total), gets back a compact JSON plan (~300 tokens). The AI makes the decision, pandas executes it.

### How
1. Compute reference stats (median, mean, mode per column) from raw data before any modification — stored in `ref_stats` dict.
2. Build a one-line-per-column summary with dtype, missing %, unique count, sample values, and median — compact enough for Claude's context.
3. Send to Claude with `temperature=0.1` (consistent decisions) and `max_tokens=1000` (enough for cleaning plan, not wasteful).
4. Prompt explicitly lists available actions with exact JSON format and rules — Claude can only use the actions we support.
5. Execute steps one by one with safety checks: column must exist, type must match (numeric for median/mean), unknown actions are skipped.
6. All existing `preprocessing_info` keys preserved (original_rows, duplicates_removed, etc.) + new `cleaning_steps` array with per-step reasoning and impact. Frontend displays won't break.

---

## 18. Display Cleaning Decisions in Frontend

**Date:** 2026-12-19  
**File Changed:** `data-weaver-ai/src/pages/AnalysisWorkspace.tsx`

### What
- Added `cleaning_steps` to the TypeScript `preprocessing` interface — array of `{action, column?, reason, affected?}`.
- Added a "Cleaning Decisions" section inside the existing "Data Preprocessing Summary" card, below the quality metrics.
- Each step shows: action as a badge, column name in monospace, reason in muted text, and affected count below.
- Section header includes the `Brain` icon to indicate these are AI-driven decisions.
- Section uses a border-top separator to visually group it under the preprocessing card.

### Why
- The backend now generates per-column cleaning decisions with reasoning, but the user couldn't see them — the data existed in the API response but was invisible.
- Transparency is critical — if the AI fills missing values or drops columns, the user needs to know what was done and why. Otherwise they can't trust the results.
- Placed inside the existing preprocessing card (not a new card) because it's part of the same story: "here's what your data looked like, here's what we did to clean it, and here's why."
- Users who understand the reasoning can verify if the AI made a good call — this builds trust and helps them learn data cleaning concepts.
- Showing the "affected" count (e.g., "150 values filled with 34.00") lets users gauge the impact of each step.

### How
1. Added `cleaning_steps` as optional array in the TypeScript `preprocessing` interface — older analyses without it still work.
2. Conditional render: only shows if `cleaning_steps` exists and has items — no empty section for old analyses or fallback cleaning.
3. Used existing `Badge` component for action labels (already imported), `Brain` icon (already imported).
4. Each step is a flex row: badge → column name + reason → affected count. Responsive, compact.
5. `step.action.replace(/_/g, ' ')` converts `fill_median` to `fill median` for readability.
6. ~20 lines of JSX. No new components, no new imports, no new state.

---

## 19. Outlier Detection with AI Assessment

**Date:** 2026-12-19  
**Files Changed:**
- `backend/app/agents/eda_agent.py` (detection + Claude assessment)
- `data-weaver-ai/src/pages/AnalysisWorkspace.tsx` (interface + display card)

### What
- After computing numeric stats, detect outliers per column using IQR method (Q1 - 1.5×IQR, Q3 + 1.5×IQR).
- For columns with outliers, collect: bounds, counts, 3 example values per side (low/high), percentage of data affected.
- Send only columns with outliers to Claude — it returns a one-sentence assessment per column (data error? legitimate extreme? placeholder?).
- Display an "Outlier Analysis" card in the frontend with column name, range, examples, count, and Claude's assessment.
- **Does NOT auto-remove** — detection and reporting only. The user decides what to do.

### Why
- Missing values and duplicates are now handled intelligently (Step 17), but outliers were ignored. A value of 999 in an `age` column or -50 in a `price` column would silently distort means, correlations, and charts.
- Outliers are more contextual than missing values — a ₹50L salary is an error in an average-employees dataset but valid if CEOs are included. Auto-removing would destroy valid data.
- Without flagging, users have no idea outliers exist in their data — they'd see skewed means and charts without understanding why.
- Claude's assessment gives context: "These 999 values are likely placeholders" vs "These high values appear to be legitimate bulk orders." The user reads this and decides.
- The IQR method is the standard statistical approach for outlier detection — well-understood, works for any distribution shape, and doesn't assume the data is normally distributed.

### How
1. **Reuses existing computation** — `q25` and `q75` are already computed in `numeric_stats`. IQR = q75 - q25. Zero extra pandas calls for the bounds.
2. Skips columns where IQR = 0 (all values same) and columns with no outliers — no noise in the results.
3. Collects 3 example values per side using `head(3)` — enough for Claude to assess, not wasteful.
4. Claude prompt sends ONLY columns with outliers, capped at `max_tokens=500`. If zero outliers exist, no API call at all.
5. Claude returns JSON `{"column": "assessment"}` — parsed and attached to each column's outlier info.
6. Frontend uses conditional rendering — card only appears if `outlier_analysis` has entries. Uses existing `AlertTriangle` icon and `Badge` component. ~35 lines of JSX.

---

## 20. Add Live Progress Messages During Analysis

**Date:** 2026-12-19  
**Files Changed:**
- `backend/app/core/job_manager_file.py` (add `message` to status updates and status API)
- `backend/app/agents/eda_agent.py` (descriptive messages at each step)
- `backend/app/agents/chart_agent.py` (descriptive messages at each step)
- `backend/app/agents/insight_agent.py` (descriptive messages at each step)

### What
- Added optional `message` parameter to `update_analysis_status` — saves alongside `status` and `progress`.
- Added `message` to `get_status` return dict — now the API sends the message to the frontend.
- Added descriptive messages to every `update_analysis_status` call across all 3 agents (EDA, charts, insights).
- Messages describe what's happening: "AI is deciding how to clean each column...", "Detecting outliers...", "Claude is writing your first look...", "Generating distribution charts...", etc.
- The frontend already displays `processingStatus.message || 'Processing...'` — zero frontend changes needed.

### Why
- The user previously saw only a progress bar and "Processing..." during the entire analysis — no idea what was happening behind the scenes.
- All the intelligent features we built (AI cleaning, outlier detection, first look narrative) were invisible during execution — the user only saw results after completion.
- Descriptive messages make the app feel alive — the user sees "AI is deciding how to clean each column..." and knows the app is doing something smart, not just loading.
- The frontend was already built to display messages (`processingStatus.message || 'Processing...'` on line 457) — it just never received one because the backend never sent one.
- This builds user trust — seeing each step in real-time helps users understand and appreciate the analysis process.

### How
1. Added `message: str = None` parameter to `update_analysis_status` — optional so all existing calls without a message still work unchanged.
2. Only saves `message` to the JSON when it's not `None` — avoids cluttering the data for calls that don't pass a message.
3. Added `"message": data.get("message")` to `get_status` return dict — the API now includes the message in the polling response.
4. Added descriptive messages to 7 progress points in `eda_agent.py`: loading, cleaning, stats, outliers, distributions, categories, saving.
5. Added descriptive messages to 6 progress points in `chart_agent.py`: loading, distributions, correlations, tables, saving.
6. Added descriptive messages to 5 progress points in `insight_agent.py`: preparing, first look, full report, Claude analyzing, saving.

---

## 21. Interactive Cleaning Approval — Backend (Propose → Approve → Execute)

**Date:** 2026-12-19  
**Files Changed:**  
- `backend/app/agents/eda_agent.py` (Phase 1 proposal logic + skip Claude when re-entering)
- `backend/app/routers/analyze.py` (new approve-cleaning endpoint + cleaning_review response)

### What
- Split `run_eda` into two phases: **propose** (Claude suggests cleaning steps, function returns early) and **execute** (user-approved steps are applied).
- When Claude proposes cleaning steps and the user hasn't approved yet, the function enriches each step with real column stats (missing_count, missing_pct, total_rows, duplicate_count) and saves it as `cleaning_proposal`.
- Added `POST /analyze/{id}/approve-cleaning` endpoint that accepts user-approved steps and calls `run_eda` with those steps to continue the analysis.
- Modified `POST /analyze` to detect when `run_eda` returns with "cleaning_review" status and return the proposal to the frontend instead of a completed analysis.
- Added `cleaning_proposal` to the `GET /analyze/{id}` response so the frontend can fetch it when polling.
- When `approved_steps` are provided, the Claude cleaning call is skipped entirely — no wasted API call.

### Why
- Previously, Claude decided how to clean the data and executed immediately — the user had zero control over what happened to their data.
- Data cleaning decisions are subjective — a data scientist might disagree with Claude's choice (e.g., fill with median vs. mean, or keep outlier rows that Claude would drop).
- Enriching each step with real stats (e.g., "423 missing values, 12.3%") gives the user enough information to make an informed decision — not just a reason string from Claude.
- The propose-then-approve pattern is standard in professional data tools — users expect to review destructive operations before they run.
- Skipping the Claude call on Phase 2 saves money and time — when the user sends approved steps, there's no need to ask Claude again.

### How
1. `run_eda` now accepts `approved_steps=None` parameter — `None` means "first run, propose", a list means "user approved these, execute them".
2. After Claude returns cleaning steps, if `approved_steps is None`, each step is enriched with column-level stats from the DataFrame, saved to `analysis["cleaning_proposal"]`, status set to "cleaning_review", and function returns early.
3. When `approved_steps` is provided, the code skips the Claude cleaning call entirely — `cleaning_steps` is set directly from the approved list.
4. `POST /analyze` checks the return value from `run_eda` — if status is "cleaning_review", returns the proposal to the client instead of a completed analysis.
5. New `POST /analyze/{id}/approve-cleaning` endpoint accepts `ApproveCleaningRequest(steps: list[dict])`, calls `run_eda(analysis_id, approved_steps=steps)`, then returns the completed preprocessing info.
6. `GET /analyze/{id}` now includes `cleaning_proposal` in the response — the frontend can fetch this when it detects a "cleaning_review" status.

---

## 22. Interactive Cleaning Approval — Frontend (Review & Submit UI)

**Date:** 2026-12-19  
**Files Changed:**  
- `data-weaver-ai/src/api/analyze.ts` (CleaningStep type + approveCleaning function)
- `data-weaver-ai/src/pages/AnalysisWorkspace.tsx` (cleaning review state, polling handler, review card UI)

### What
- Defined `CleaningStep` interface in the API layer with all fields the backend sends (action, column, reason, stats).
- Added `approveCleaning(analysisId, steps)` API function that calls `POST /analyze/{id}/approve-cleaning`.
- Added `cleaningProposal` state, `checkedSteps` toggle set (all steps checked by default), and `submittingCleaning` loading flag.
- Polling loop now handles `"cleaning_review"` status — stops polling, fetches the proposal from the GET endpoint, and shows the review card.
- Review card shows each step as a clickable row: green with checkmark when approved, dimmed with X when skipped. Displays action, column, reason, and enriched stats.
- Submit button sends only checked steps to the backend, then resumes normal analysis flow (fetch results, charts, insights).

### Why
- The backend now pauses at "cleaning_review" — without frontend handling, the user would see an infinite spinner since the polling loop only looked for "completed".
- All steps are checked by default because Claude's suggestions are usually good — the user reviews and unchecks exceptions, not the other way around. This minimizes clicks for the common case.
- Showing real stats (e.g., "423 missing values, 12.3%") alongside Claude's reason gives the user enough context to make an informed decision — they don't need to look at the raw data separately.
- The clickable row pattern (instead of a separate checkbox) is easier on mobile and requires less precision — the entire row is the target.
- No new components or files created — all changes fit within existing files.

### How
1. `CleaningStep` interface in `analyze.ts` matches the enriched backend shape — action, column, reason, value, missing_count, missing_pct, total_rows, duplicate_count.
2. `approveCleaning` sends a POST to `/analyze/{id}/approve-cleaning` with the filtered steps array.
3. `JobStatus` type in the workspace updated to include `'cleaning_review'` as a valid status string.
4. Both the initial fetch and the polling interval now check for `status === 'cleaning_review'` — stop polling, fetch proposal via GET, initialize all steps as checked.
5. `handleApproveCleaning` filters `cleaningProposal` by `checkedSteps`, calls `approveCleaning`, then continues the normal flow (fetchResults, ensureCharts, ensureInsights, fetchPreview).
6. Review card renders between the processing status bar and the main tabs — only visible when `cleaningProposal` exists and analysis isn't completed.

---

## 23. Outlier Treatment — Claude Recommends, User Approves

**Date:** 2026-12-19  
**Files Changed:**  
- `backend/app/agents/eda_agent.py` (outlier prompt returns action, second pause point, cap/remove executor)
- `data-weaver-ai/src/api/analyze.ts` (outlier fields in CleaningStep)
- `data-weaver-ai/src/pages/AnalysisWorkspace.tsx` (outlier-specific review card styling)

### What
- Modified the outlier assessment prompt so Claude returns an action (keep/cap/remove) alongside the assessment, with a reason for each.
- Added `cap_outliers` and `remove_outliers` actions to the step executor — cap clips values to IQR bounds, remove drops rows outside bounds.
- After outlier detection, if Claude recommends cap or remove for any column, the function saves the cleaned data, builds an outlier proposal, and pauses for user approval (second "cleaning_review" round).
- Added loop prevention: if `approved_steps` already contains outlier actions, skip the outlier proposal to prevent infinite re-detection.
- Frontend review card adapts: orange border + AlertTriangle icon for outlier proposals, blue border + Brain icon for cleaning proposals. Shows outlier count, percentage, and bounds.
- Same approve/skip UI — user unchecks outlier treatments they disagree with.

### Why
- We already detected outliers and showed Claude's assessment, but the user couldn't act on them — it was display-only. Now Claude recommends a specific action and the user decides.
- Cap vs. remove is a judgment call that depends on context — a $500K salary might be a real executive salary (keep) or a data entry error (cap). Only the user knows.
- Running outlier detection on cleaned data (after missing values are handled) gives accurate results — that's why it's a second pause, not part of the first proposal.
- Reusing the same review card UI means zero new components — the `category: "outlier"` field drives the visual difference.
- The loop prevention check is essential — after capping outliers, re-detection would find fewer outliers and potentially suggest more actions indefinitely.

### How
1. Outlier prompt now asks Claude for a JSON object per column with `assessment`, `action` (keep/cap/remove), and `reason` — same compact summary, one extra field per column.
2. Response parsing handles both new format (dict with assessment+action) and old format (plain string) for backwards compatibility.
3. After assessment, columns with action "cap" or "remove" are collected into an outlier proposal with enriched stats (outlier_count, pct, bounds), tagged with `category: "outlier"`.
4. Before pausing, cleaned data is saved to the job and partial EDA is saved — so the next call loads clean data and applies outlier actions.
5. `cap_outliers` uses `df[col].clip(lower=lb, upper=ub)` — Pandas built-in, single line, no manual loops. `remove_outliers` filters rows where column value is within bounds.
6. Frontend checks `cleaningProposal[0]?.category === 'outlier'` to switch card header, description, border color, and icon — minimal conditional, no new state.

---

## 24. Data Type Fixing — Detect Mistyped Numeric Columns

**Date:** 2026-12-19  
**Files Changed:**  
- `backend/app/agents/eda_agent.py` (type detection, Claude prompt, conversion executor, first pause point)
- `data-weaver-ai/src/api/analyze.ts` (type_fix fields in CleaningStep)
- `data-weaver-ai/src/pages/AnalysisWorkspace.tsx` (purple card styling + type fix stats display)

### What
- Added automatic detection of text columns that might be numeric — Python tries stripping common characters (`$`, `,`, `%`, spaces) and parsing as float on a sample of 100 values.
- If any candidates found (>= 50% convertible with character stripping), Claude decides per column: `convert_numeric` (safe) or `keep_as_text` (unsafe, mixed content).
- Type fix proposal pauses for user approval before cleaning — same review card, purple border, shows success rate, samples, and how many values will become missing.
- After user approves, `convert_numeric` strips specified characters and uses `pd.to_numeric(errors="coerce")` — unconvertible values become NaN, which the cleaning step then handles.
- After type fixes execute, `approved_steps` resets to `None` so the cleaning prompt sees the corrected dtypes and can suggest `fill_median` for newly-numeric columns.

### Why
- Columns like `price: "$1,200"` are stored as text — all numeric analysis (stats, correlations, charts) silently skips them. The user loses valuable data without knowing.
- Must run before cleaning: if `price` is text, Claude's cleaning can only suggest `fill_mode`. After conversion to float, it correctly suggests `fill_median`. Wrong order = wrong cleaning decisions.
- Python does the detection (instant, free), Claude only decides the action (small prompt) — only suspicious columns are sent, not the full dataset.
- The 50% threshold with character stripping catches currency and percentage columns while ignoring truly mixed columns like addresses.
- Resetting `approved_steps = None` after type fix is critical — it lets the function continue into the cleaning proposal as a fresh first pass on the now-correctly-typed data.

### How
1. For each `object` column, sample 100 non-null values, try stripping each of `["", "$,", "%", "$, ", "$ "]` and parsing as float — track best success rate and which characters worked.
2. Columns with >= 50% success rate AND non-empty strip_chars become candidates — pure-text columns (0% rate or no stripping needed) are ignored.
3. Claude prompt sends one line per candidate: column name, samples, success rate, strip characters — compact context, ~5 lines max.
4. Claude returns `convert_numeric` or `keep_as_text` per column — proposal only pauses if at least one `convert_numeric` exists.
5. Executor uses `df[col].astype(str).str.strip()` → strip each character → `pd.to_numeric(errors="coerce")` — Pandas built-in, failures become NaN silently.
6. Frontend adds purple border + Brain icon for `category === 'type_fix'`, shows "95% convertible (strip '$,') — 12 of 5000 values will become missing" and sample values.

---

## 25. Inconsistent Categories — Claude Finds Duplicates, User Approves Merges

**Date:** 2026-12-19  
**Files Changed:**  
- `backend/app/agents/eda_agent.py` (category detection, Claude merge prompt, merge executor)
- `data-weaver-ai/src/api/analyze.ts` (merge fields in CleaningStep)
- `data-weaver-ai/src/pages/AnalysisWorkspace.tsx` (emerald card styling + merge group display)

### What
- For each categorical column with 2-100 unique values, sends the unique values list to Claude to detect inconsistencies (casing, abbreviations, synonyms like "USA"/"us"/"United States").
- Claude returns merge mappings per column — variant values mapped to the correct standard form.
- Proposal pauses for user approval with emerald-green card, showing each merge group: "USA ← us, U.S., United States".
- After approval, `df[col].replace(mappings)` standardizes all values in one Pandas call.
- Runs after type fixing, before cleaning — so cleaning sees the correct (reduced) unique counts.

### Why
- Inconsistent categories break groupby, value_counts, and charts — "USA" and "us" show as separate bars when they should be one. The user gets misleading analysis.
- The 2-100 unique range filters out non-categorical columns (IDs, emails, free text) — sending 5000 unique values to Claude wastes tokens and doesn't help.
- Claude is essential here — no regex or rule can know that "US", "USA", "U.S.", and "United States" are the same. This is judgment, not pattern matching.
- Running before cleaning means Claude's cleaning prompt sees the real unique count (30, not 50) — this affects decisions like "too many categories, consider dropping."
- `merge_groups` (reversed mapping) gives the user a natural view: "USA ← us, U.S., United States" instead of a flat mapping dict.

### How
1. Python collects unique values per categorical column with 2-100 uniques — no computation, just `df[col].unique()`.
2. Claude prompt sends one line per column: name + count + full unique list. Compact — 5 columns with 20 values each is ~10 lines.
3. Claude returns a JSON object per column with `mappings` (wrong → correct) and `reason`. Only columns with actual inconsistencies are included.
4. Proposal builds `merge_groups` by reversing the mappings dict — groups variants under their standard form for display.
5. Executor uses `df[col].replace(mappings)` — one Pandas call, handles all substitutions. After execution, `approved_steps = None` so cleaning starts fresh.
6. Frontend checks `category === 'category_fix'` for emerald border + icon color. Merge groups render as "Target ← variant1, variant2" lines per column.

---

## 26. Date Parsing — Detect and Convert Date Columns

**Date:** 2026-12-19  
**Files Changed:**  
- `backend/app/agents/eda_agent.py` (date detection, Claude prompt, conversion executor)
- `data-weaver-ai/src/api/analyze.ts` (dayfirst field in CleaningStep)
- `data-weaver-ai/src/pages/AnalysisWorkspace.tsx` (cyan card styling for date_fix)

### What
- For each text column, Python tries `pd.to_datetime(sample, format="mixed")` on 20 values. If >= 60% parse as dates, it's a candidate.
- Claude reviews the candidates and decides: `convert_datetime` (safe) or `keep_as_text` (not actually dates). Also decides `dayfirst` to resolve ambiguity (01/02/2024 = Jan 2 or Feb 1?).
- Proposal pauses for user approval with cyan card, reusing the existing success_rate / samples display.
- After approval, `pd.to_datetime(df[col], format="mixed", dayfirst=dayfirst, errors="coerce")` converts the column. Unparseable values become NaT.
- Runs after type fixing but before category detection — so date columns become datetime and are excluded from category merging checks.

### Why
- Date columns stored as text are invisible to time-based analysis — no trends, no "by month" charts, no seasonal patterns. Converting them unlocks temporal analysis.
- The 60% threshold catches date columns with some missing/invalid values while ignoring columns that coincidentally have a few date-like strings.
- Claude resolves the day/month ambiguity that `pd.to_datetime` can't — if samples show `15/01/2024` (day > 12), Claude knows it's dayfirst. If all values have day <= 12, Claude uses multiple samples to infer.
- `format="mixed"` handles columns with multiple date formats in the same column (e.g., "2024-01-15" and "Jan 15, 2024") — no need to detect one specific format.
- Running before category detection means date columns (now dtype=datetime64) are excluded from `select_dtypes(include=["object"])` — fewer columns to check, no wasted work.

### How
1. For each `object` column, `pd.to_datetime(sample.head(20), format="mixed")` tries parsing — `format="mixed"` handles ISO, US, European, and text month formats automatically.
2. Success rate computed from `parsed.notna().mean()` — only candidates with >= 60% rate proceed.
3. Claude prompt sends one line per candidate: column name, samples, success rate. Asks for action + dayfirst flag.
4. Executor calls `pd.to_datetime(df[col], format="mixed", dayfirst=dayfirst, errors="coerce")` — Pandas built-in, one line, failures become NaT silently.
5. After execution, `approved_steps = None` so category detection starts fresh on remaining text columns.
6. Frontend reuses the same stats display (success_rate, will_become_null, samples) with cyan border + Brain icon for `category === 'date_fix'`.

---

## 27. Analysis Chat — Ask Questions About Your Data

**Date:** 2026-12-19  
**Files Changed:**  
- `backend/app/routers/analyze.py` (chat endpoint + context builder)
- `data-weaver-ai/src/api/analyze.ts` (ChatMessage type + chatWithAnalysis function)
- `data-weaver-ai/src/pages/AnalysisWorkspace.tsx` (Chat tab with message UI)

### What
- Added `POST /analyze/{id}/chat` endpoint that accepts a message + conversation history, builds compact context from analysis data, sends to Claude, returns the reply.
- Context builder `_build_chat_context` extracts: column stats, cleaning steps executed, outlier assessments, first look narrative, and insights summary — all in ~500 tokens.
- Added `chatWithAnalysis` API function and `ChatMessage` type on the frontend.
- New "Chat" tab in AnalysisWorkspace with: message list, input box, suggested starter questions, typing indicator.
- Messages display as chat bubbles — user messages right-aligned (primary color), assistant left-aligned (muted).
- Conversation history is sent with each request so Claude maintains multi-turn context.

### Why
- The app generated a fixed report — users could only read, not ask follow-up questions. A real data analyst answers questions, and so should this tool.
- Building context from the analysis JSON (not the raw data) keeps token cost low — ~500 tokens of summary vs. potentially millions of tokens of raw data.
- Conversation history on the frontend (not stored on backend) is simpler — no new storage, and if the user refreshes, chat resets cleanly.
- Suggested starter questions lower the barrier — users who don't know what to ask get three relevant options.
- The chat endpoint is auth-protected (`get_current_user`) and checks `user_id` ownership — users can only chat about their own analyses.

### How
1. `_build_chat_context` reads the analysis JSON and builds sections: dataset shape + per-column stats, cleaning steps with reasons and effects, outlier assessments, first look text, and insights (capped at 800 chars).
2. System prompt tells Claude its role, gives the context, and sets rules: be specific with numbers, say when it can't answer, suggest follow-ups.
3. Frontend sends `{ message, history }` — history is the full conversation so far. Backend prepends the system prompt and appends the new message.
4. Chat tab uses a fixed 600px height card with ScrollArea for messages — keeps the layout stable as messages accumulate.
5. Input handles Enter key to send, disabled during loading, Send button with icon.
6. Starter questions are clickable — they populate the input field so the user can send or edit before submitting.

---

## 28. Chat Level 2 — Code Execution on Cleaned Data

**Date:** 2026-12-19  
**Files Changed:**  
- `backend/app/routers/analyze.py` (code extraction, sandboxed execution, DataFrame loading)
- `data-weaver-ai/src/api/analyze.ts` (CodeResult type, updated return type)
- `data-weaver-ai/src/pages/AnalysisWorkspace.tsx` (render tables/numbers/errors in chat)

### What
- Claude can now write pandas code in ```python blocks when the user asks a computation question (e.g., "top 5 products by revenue").
- Backend extracts code blocks from Claude's response, executes each in a restricted namespace with only `pd`, `np`, and `df` available.
- Code must set a `result` variable — returned as table (DataFrame/Series, capped at 50 rows), number, text, or error.
- Frontend strips code blocks from Claude's text and renders the execution results inline: tables with headers, bold numbers, or red error messages.
- `code_results` are stored on messages locally but stripped before sending history to the API — backend only needs role + content.

### Why
- Level 1 chat could only discuss existing stats. If the user asks "average salary by department" or "customers who bought more than 3 times", Level 1 can't compute it. Level 2 can — it runs actual pandas on the actual cleaned data.
- Restricted `__builtins__` (no `import`, `open`, `os`, `subprocess`) prevents code from accessing the filesystem or network — Claude literally cannot escape the sandbox.
- `df.copy()` ensures code can't mutate the stored DataFrame — each execution is isolated.
- Capping tables at 50 rows and text at 2000 chars prevents massive responses from blowing up the frontend.
- Stripping code blocks from display text avoids showing raw Python to non-technical users — they see the explanation + the result table.

### How
1. `_load_analysis_df` reads the cleaned data from the job store (same data the EDA ran on) and returns a DataFrame.
2. `_extract_code_blocks` uses regex to find ```python...``` blocks in Claude's response.
3. `_execute_code` runs each block with `exec()` in a namespace containing only `pd`, `np`, `df`, and safe builtins (len, range, int, float, etc.). Checks `namespace["result"]` after execution.
4. Result type detection: DataFrame → table with columns + rows, Series → single-column table, int/float → number, else → string. Errors caught and returned as `{type: "error"}`.
5. Frontend `msg.content.replace(/```python...```/g, '')` strips code from display. Each `code_result` renders below the text: tables as `<table>`, numbers as bold primary text, errors as red text.
6. System prompt updated to instruct Claude: use ```python blocks, store result in `result`, keep DataFrames small, explain findings after the code.

---

## 29. Ambiguity Handling — Clarification Loop with Clickable Options

**Date:** 2026-12-19  
**Files Changed:**  
- `backend/app/routers/analyze.py` (system prompt: clarification rules + option format)
- `data-weaver-ai/src/pages/AnalysisWorkspace.tsx` (option detection, button rendering, sendChatMessage refactor)

### What
- System prompt now tells Claude: when a question is ambiguous, ask a clarifying question with exactly 4 options in `[1]...[4]` format, based on actual columns/data available.
- Frontend detects `[1] text` patterns in Claude's response, strips them from the main text, and renders them as clickable buttons.
- Buttons are only interactive on the latest assistant message — older messages show options as plain text to avoid re-triggering old clarifications.
- Clicking an option sends it directly as the next message via `sendChatMessage(text)` — no state race conditions.
- Maximum 5 clarification rounds before Claude must attempt an answer, preventing infinite loops.

### Why
- "Top performing product" could mean highest revenue, most sold, best rated, or highest margin. Guessing gives wrong answers — asking gives right answers.
- Clickable buttons are faster than typing "option 1" — one click vs. reading + typing + possible typos.
- Only the last message has active buttons because clicking an old clarification would break the conversation flow — the context has moved forward.
- `sendChatMessage` refactor separates the message text from the input field — buttons send directly without touching `chatInput` state, avoiding async state bugs.
- The 5-round cap prevents loops where Claude keeps asking without ever answering — after 5 rounds it must do its best with what it has.

### How
1. System prompt adds "Ambiguity handling" section: detect ambiguity, provide 4 options in `[N] text` format, base options on actual data columns.
2. Frontend regex `cleaned.match(/\[(\d)\]\s+(.+)/g)` extracts options from Claude's text.
3. `textWithoutOptions` strips option lines from display — user sees the question text above and buttons below.
4. `isLastAssistant` check (`msg.role === 'assistant' && i === chatMessages.length - 1`) makes only the latest message's options clickable.
5. `sendChatMessage(text)` accepts a string directly — called by both `handleChatSend()` (from input) and option buttons (from click). Clears input, adds to history, calls API.
6. Older messages' options render as small muted text — the user can still see what was offered but can't re-click.

---

## Change 30 — Dual LLM Provider: Bedrock + Anthropic API

**What:**
1. Created `backend/app/core/llm.py` — centralized factory with `get_claude_client()` and `is_llm_configured()`
2. Added `LLM_PROVIDER`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_REGION` settings to `config.py`
3. Replaced all 8 `Anthropic(api_key=...)` calls across 3 files with `get_claude_client()`
4. Replaced all 7 `settings.ANTHROPIC_API_KEY` guard checks with `is_llm_configured()` — prevents Bedrock users from silently skipping Claude calls
5. Added `anthropic[bedrock]` to requirements.txt (pulls in boto3 for AWS auth)
6. Updated `.env.example` with Bedrock configuration options

**Why:**
1. App was locked to direct Anthropic API — users with AWS Bedrock access couldn't use the platform at all
2. Bedrock can be cheaper or already covered by existing AWS spend — no separate Anthropic subscription needed
3. Both `Anthropic` and `AnthropicBedrock` share the same `.messages.create()` API — zero changes needed in business logic
4. 8 separate `Anthropic()` constructions across 3 files was a maintenance risk — one factory function centralizes this
5. Guard checks (`settings.ANTHROPIC_API_KEY`) would silently fail for Bedrock users — `is_llm_configured()` checks the right credentials per provider
6. Default is `LLM_PROVIDER=anthropic` — existing users experience zero change

**How:**
1. `llm.py` has two functions: `is_llm_configured()` checks credentials per provider, `get_claude_client()` returns the right client
2. `AnthropicBedrock` import is lazy (inside the if block) — boto3 isn't loaded unless provider is "bedrock"
3. `eda_agent.py`: import swapped, 5 client creations → `get_claude_client()`, 5 guards → `is_llm_configured()`
4. `insight_agent.py`: same pattern, 2 clients + 2 guards replaced
5. `analyze.py`: same pattern, 1 client + 1 guard replaced
6. Total: 19 lines added (llm.py + config), 0 lines of business logic changed — all existing `.messages.create()` calls untouched

---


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

## Change 31 — LangSmith Observability (Tracing)

**What:**
1. Created `backend/app/core/tracing.py` — `configure_langsmith()`, `traced`, `wrap_llm_client`, `trace_stage`, `add_trace_metadata`, `add_trace_tags`, `is_langsmith_enabled()`
2. Added `LANGSMITH_*` (and legacy `LANGCHAIN_*`) settings to `config.py` and `.env.example` / `.env` (disabled by default)
3. Added `langsmith==0.18.0` to `requirements.txt`
4. Wrapped the Claude client in `app/core/llm.py` with `wrap_anthropic` so every `messages.create()` becomes an LLM run
5. Added `@traced` spans to upload, analyze, approve-cleaning, chat (+ code execution), charts, insights and connect-db endpoints, and to the Celery tasks (`process_file`, `run_eda`, `generate_charts`, `generate_insights`)
6. Named each Claude call via `langsmith_extra={"name": ...}`
7. Added `langsmith_tracing` to `GET /health`; removed the debug print that logged DB connection strings in `connect.py`

**Why:**
1. Tracing was requested, but the project does not actually use LangChain/LangGraph — it calls the Anthropic SDK directly. LangSmith is framework-agnostic, so wrapping the SDK + adding spans gives full traces without rewriting the pipeline
2. One trace per story: API request → agent task → each Claude decision → cleaning-review pauses → final outputs
3. Privacy: file uploads traced as metadata only (no bytes), DB connection strings excluded from trace inputs, chat/code payloads summarized
4. Safe by default: tracing only activates when `LANGSMITH_TRACING=true` AND an API key is set; missing package = no-op; never breaks requests

**How:**
1. `tracing.py` reads settings / `LANGCHAIN_*` fallbacks and exports env vars once at import (`app/main.py` imports it first)
2. `wrap_llm_client()` calls `langsmith.wrappers.wrap_anthropic(client)` (falls back to a proxy that strips `langsmith_extra` if langsmith is absent)
3. `traced` wraps functions with `traceable`, restores the exact `inspect.signature` so FastAPI route validation is unchanged, and passes `process_inputs`/`process_outputs` redaction hooks where payloads can be large/sensitive
4. `add_trace_metadata` / `add_trace_tags` write ids, stages, row/column counts and proposed actions onto the active run
5. To enable: set `LANGSMITH_TRACING=true` and `LANGSMITH_API_KEY=lsv2_...` in `backend/.env`, restart, and check `/health`
6. Regional endpoints: LangSmith accounts live on regional data planes (US default `api.smith.langchain.com`, plus `eu`, `apac`, and `aws`); a valid key on the wrong region returns `403 Forbidden` on `/sessions` and `/runs/multipart`. This account's workspace is on the AWS data plane (`https://aws.api.smith.langchain.com`) and traces to the existing `my-data-analyst-local` project
7. SDK compatibility: removed the 7 `temperature=` kwargs from `messages.create()` calls (5 in `eda_agent.py`, 2 in `insight_agent.py`) because the installed `anthropic==2.17.0` no longer accepts `temperature` and raised `TypeError` before the request was sent (Claude calls now reach the API with default sampling)

---

## Change 32 — Google AI Studio / Gemini API provider support

**What:**
1. Added the `google-genai==1.40.0` dependency (installed in `backend/.venv`; no pydantic upgrade required)
2. Created `backend/app/core/gemini_adapter.py`: exposes the same `client.messages.create(model, max_tokens, system, messages, langsmith_extra=...)` surface used by every agent and translates it to `google-genai`'s `client.models.generate_content(...)`, returning an Anthropic-shaped response with `content[0].text` and `usage`
3. Extended `app/core/llm.py`: provider-aware `get_llm_provider()`, `is_llm_configured()`, `get_llm_model()`, `get_llm_display_name()`, `llm_run_name()` and `get_llm_client()` (`get_claude_client` kept as alias). `LLM_PROVIDER=gemini` (or `google`) uses the Google AI Studio key; `anthropic` and `bedrock` continue to work unchanged
4. Extended `app/core/tracing.py`: `wrap_llm_client(client, provider=...)` now uses `langsmith.wrappers.wrap_gemini` for Google Gen AI clients and `wrap_anthropic` for Claude; LangSmith traces Gemini calls (model, prompt, response, token usage) exactly like Claude calls
5. Added settings `GEMINI_API_KEY` (alias `GOOGLE_API_KEY`) and `GEMINI_MODEL` (default `gemini-3.5-flash-lite`, free-tier friendly). Documented in `.env.example` and `README.md`
6. Replaced `get_claude_client()` / `settings.ANTHROPIC_MODEL` / `"Claude: ..."` trace names at all 8 LLM call sites (`eda_agent.py` ×5, `insight_agent.py` ×2, `routers/analyze.py` ×1) with provider-neutral helpers
7. Added `_parse_llm_json()` in `eda_agent.py` so fenced or prose-wrapped JSON replies still parse (Gemini is more likely than Claude to add a sentence around JSON)
8. Chat endpoint now returns HTTP 429 with a friendly message on Gemini/Anthropic rate-limit/quota errors (free tier: ~15 requests/min and 500/day for Flash-Lite) and HTTP 502 on other provider failures instead of a raw 500
9. `GET /health` now also reports `llm_provider`, `llm_model` and `llm_configured`
10. Replaced hardcoded "Claude" UI wording in `AnalysisWorkspace.tsx` and insight status messages with provider-neutral / dynamic labels

**Why:**
1. Anthropic credits are unavailable; Google AI Studio has a free tier, so the app should run on Gemini without touching business logic
2. Keeping the Anthropic-style `.messages.create()` surface means all prompts, cleaning logic, tracing spans and frontend flows stay identical across providers
3. `wrap_gemini` keeps LangSmith observability intact after switching providers

**How:**
1. Set in `backend/.env`:
   ```env
   LLM_PROVIDER=gemini
   GEMINI_API_KEY=your_ai_studio_key
   GEMINI_MODEL=gemini-3.5-flash-lite
   ```
2. Get a free key at https://aistudio.google.com/apikey; restart `uvicorn app.main:app --reload`
3. Verify `GET /health` shows `"llm_provider": "gemini"`, `"llm_configured": true` and `"langsmith_tracing": true`
4. Free-tier notes: limits are per project and reset at midnight Pacific time; `gemini-3.5-flash-lite` / `gemini-3.1-flash-lite` ≈ 15 RPM / 500 RPD, while `gemini-3.6-flash`, `gemini-3.8-flash`, `gemini-helium` ≈ 5 RPM / 20 RPD. A full analysis makes ~7 LLM calls. Check AI Studio for current limits
5. Gemini counts thinking tokens toward `max_output_tokens`, so the adapter adds 512 tokens of headroom to avoid truncated/empty JSON replies; `thought` parts are skipped when extracting text

---

## Change 33 — End-to-end fixes on the ecommerce dataset (401 toast, Windows file race, multi-round cleaning)

**Symptoms:**
1. UI toast "Error loading analysis — Request failed with status code 401"
2. LangSmith trace showed `PermissionError(13, 'Access is denied')` from `os.replace()` in `job_manager_file._save_job`, leaving an analysis stuck at "running" 8%
3. Approving the first cleaning plan did not handle a second cleaning-review pause (outlier treatment) returned by the backend

**What:**
1. `backend/app/core/job_manager_file.py`: added a re-entrant lock around all read-modify-write operations, unique per-writer temp filenames, retry of `os.replace` on Windows sharing violations (WinError 5/32/33) with backoff, in-place fallback, and short read retries. Fixes the race between status polling and agent writes (also on OneDrive-synced folders)
2. `backend/app/routers/analyze.py`: `POST /analyze/{id}/approve-cleaning` now returns `status: "cleaning_review"` + `cleaning_proposal` when the pipeline pauses again (e.g. outlier review) instead of always returning `"completed"`
3. `backend/app/agents/eda_agent.py`: when resuming from an outlier-review pause, the original preprocessing summary (original rows, duplicates removed, missing cells, earlier cleaning steps, quality score) is preserved instead of being overwritten by the outlier round
4. `data-weaver-ai/src/pages/AnalysisWorkspace.tsx`: `handleApproveCleaning` now shows the next cleaning-review round when one is returned; results are re-fetched after insights so the "first look" narrative appears without reloading; polling tolerates transient failures (5 retries); toast/chat errors show the real API `detail` (e.g. the 429 rate-limit message)
5. `data-weaver-ai/src/hooks/useAuth.tsx` + `src/api/backend.ts`: expired JWT (24h) is detected on load and cleared; a 401 from any API call clears the stale session and redirects to `/auth` instead of showing "Error loading analysis — 401"
6. `backend/app/main.py`: CORS allows `http://localhost:5173` and `http://127.0.0.1:5173` (plus preview ports) in addition to `FRONTEND_URL`

**Verified:**
- Full live API run on `ecommerce_customer_analytics.csv`: signup → upload → analyze → cleaning review → approve → EDA (805 → 800 rows, 5 duplicates removed, 6 numeric columns median-imputed) → 24 charts → first look + full report → preview → chat with code execution ("800 rows"). All HTTP 200
- LangSmith trace `01a29549` contains 18 runs, all success: upload/analyze/approve/charts/insights/chat chains, 7 Gemini LLM runs (cleaning plan, category merge check, outlier assessment, first look, full report, chat reply), ~20k tokens total, no errors
- Offline tests: concurrent job-file read/write stress (no errors, no leftover `.tmp` files), outlier review pause → resume flow with a fake LLM (preprocessing preserved), `tsc --noEmit` passes

---

## Change 34 — One LangSmith trace per uploaded dataset (analysis flow root)

**Symptoms:**
1. Every HTTP request created its own LangSmith trace, so a single dataset produced ~6 unrelated traces (upload, analyze, approve-cleaning, charts, insights, chat)
2. Impossible to see the whole analysis as one tree, or to measure end-to-end latency / total tokens per dataset

**What:**
1. `backend/app/core/tracing.py`: added `start_flow_trace` (creates the root run `analysis flow — <filename>`, tags `["analysis-flow"]`), `finish_flow_trace` (single-shot finalisation, returns `False` if already finalised), `flow_context` (binds a stored root as parent via `langsmith.tracing_context`) and `_reconstruct_flow_root` (rebuilds a `RunTree` from a stored trace reference)
2. `backend/app/core/flow.py` (new): thin helpers `start_job_flow`, `for_job`, `for_analysis`, `add_metadata`, `note`, `bind`, `finalize`; every helper is a no-op when LangSmith tracing is disabled or the flow reference is missing
3. `backend/app/core/job_manager_file.py`: added `get_job`, `save_job_trace`, `save_analysis_trace`; `create_analysis` accepts an optional `trace` reference
4. `backend/app/routers/upload.py`: creates the flow root right after the job is created, runs the traced upload inside `flow_trace.bind(flow)`, and finalises the root only if the upload fails
5. `backend/app/routers/analyze.py`, `charts.py`, `insights.py`: each request re-binds the stored root (`for_job` / `for_analysis`) so all `@traced` spans and wrapped LLM calls inherit it. `analyze` stores the trace on the analysis and lazily creates a job flow for legacy analyses; non-final stages only record metadata via `note()`; fatal EDA errors finalise; `insights` (the last automatic stage) finalises with a full snapshot and persists the `finalized` flag; chat attaches as a child span without updating the root
6. **LangSmith constraint discovered:** a run accepts exactly ONE update payload — a second `PATCH /runs/{id}` returns HTTP 409 "Duplicate run update requests". Hence the root stays open for the whole pipeline and is patched once, at insights ready (or a fatal error). Chat spans created afterwards still land in the same trace

**Verified:**
- Offline SDK test (mocked `RunTree.post`/`patch`): root stored on the job; endpoint and nested `eda.run_eda` share the root's trace id and parent chain; finalisation preserves name/start_time/tags and merges metadata; duplicate finalise is skipped; re-binding from the analysis JSON reuses the same trace; a legacy analysis without a stored trace lazily gets a root; disabled tracing is a no-op
- Live E2E on `ecommerce_customer_analytics.csv` (analysis `de1cb3b3`, job `fcf2de7e`): all HTTP 200, 805 → 800 rows, 24 charts, 4735 insight chars, chat answered "800 rows"
- LangSmith: one root `analysis flow — ecommerce_customer_analytics.csv` (`01a29568-d143-7fec-b389-4b5e6dcf300d`), status `success`, 24.86 s, **19 runs in a single trace, 0 errors**, no flow step outside it. Root children: `api.upload`, `api.analyze`, `api.approve_cleaning`, `api.charts`, `api.insights`, `api.chat`. Root metadata/outputs include `analysis_id`, `job_id`, `user_id`, `rows=800`, `cleaned_rows=800`, `charts_count=24`, `insights_chars=4735`, `stage=insights_ready`. Chat spans created after the root ended are still part of the same trace
- `python -m compileall -q app` passes; `offline_test.py` (job-file stress, outlier pause/resume, preprocessing preserved) passes. Status polling and export preview remain untraced by design

**Notes:**
- Old analyses keep their separate traces (nothing is rewritten); they get a root lazily on their next request
- No frontend changes were required

---

## Change 35 — EDA sub-stage spans with automatic durations

**Why:**
1. `eda.run_eda` was one opaque ~40 s span; impossible to tell whether time went to the cleaning-plan LLM, the outlier LLM, cleaning, or stats
2. Stage-level metadata makes each decision and failure visible without changing EDA behaviour

**What:**
1. `backend/app/core/tracing.py`: `trace_stage` rewritten as a `@contextmanager` built on LangSmith `trace(...)`; it automatically adds `duration_ms` on exit and yields `None` with no I/O when tracing is disabled
2. `backend/app/agents/eda_agent.py`: wrapped each phase in a named span — `eda.load_and_normalize`, `eda.type_scan`, `eda.apply_type_fixes`, `eda.date_scan`, `eda.apply_date_fixes`, `eda.category_scan`, `eda.apply_category_merges`, `eda.cleaning_plan_build`, `eda.apply_cleaning`, `eda.compute_stats`, `eda.outlier_scan`, `eda.compute_relationships`, `eda.save_results`
3. Compact stage metadata: rows/columns in and out, type/date/category candidates, converted/merged columns, cleaning prompt chars, proposed vs executed steps and action counts, duplicates/rows removed, outlier column counts, numeric/categorical column counts, cleaned rows saved; parent `eda.run_eda` keeps the final summary

**How:**
1. Each wrap is just a `with trace_stage(...):` around the existing block; EDA logic unchanged (`safe_float` hoisted so every stage can use it, `ref_stats` stays in scope)
2. Metadata is attached with `add_trace_metadata(...)`, which drops `None` values

**Verified:**
- `python -m compileall -q app` and offline pause/resume tests pass
- Live trace: 13 `eda.*` child spans under `eda.run_eda`, each with `duration_ms`; e.g. `eda.apply_cleaning` (`actions: {drop_duplicates: 1, drop_all_missing_rows: 1}`, `duplicates_removed: 5`), `eda.compute_stats` (`rows: 785`, `columns: 19`), `eda.save_results` (`cleaned_rows: 785`)

---

## Change 36 — LLM call metadata, tags, and error classification

**Why:**
1. LLM spans only had names; hard to filter by provider/stage or compare prompt sizes
2. Failed LLM calls ended silently with no indication on the parent span of which stage/provider failed or why

**What:**
1. `backend/app/core/llm.py`: `llm_trace_extra(stage, prompt_chars=None, history_turns=None, **metadata)` returns the name plus `metadata: {provider, model, stage, attempt: 1, ...}` and `tags: ["llm", provider, model, "stage:<slug>"]`
2. `llm.py`: `classify_llm_error(exc)` returns `429_rate_limit`, `503_unavailable`, `timeout`, `401_auth`, `400_bad_request` or the exception class name; `llm_error_metadata(stage, exc)` returns `error_class`, `error_stage`, `error_message` (truncated to 300 chars)
3. All LLM call sites (`eda_agent.py` ×5, `insight_agent.py` ×2, `analyze.py` chat ×1) pass `langsmith_extra=llm_trace_extra(...)`; each `except` attaches `llm_error_metadata(...)` to the surrounding parent span

**How:**
1. Provider/model come from the existing `get_llm_provider()` / `get_llm_model()` helpers; `llm_run_name()` is reused inside `llm_trace_extra` so existing span names (`Gemini: cleaning plan`, etc.) stay the same
2. No retry/backoff or prompt/response behaviour changed; API keys are never included

**Verified:**
- Direct helper check returned the expected metadata/tags and classifications (`503_unavailable`, `429_rate_limit`, `timeout`)
- Live trace: all 6 LLM runs carried provider/model/stage/attempt/prompt_chars (+ `history_turns` on chat) and tags `["llm", "gemini", "gemini-3.5-flash-lite", "stage:<slug>"]`
- The live run hit two real Gemini 503s; the parent `eda.run_eda` and `insights.generate_insights` spans recorded `error_class: "503_unavailable"`, `error_stage`, `error_message` while existing fallbacks still completed the pipeline

---

## Change 37 — Charts: trimmed outputs and per-family spans

**Why:**
1. `charts.generate_charts` output embedded the full Plotly JSON of all 24 charts, producing a very large trace payload
2. Four seconds of chart generation was a single span, hiding which chart family was slow

**What:**
1. `backend/app/agents/chart_agent.py`: `_trace_chart_agent_outputs` replaces traced outputs with `{analysis_id, charts_count, chart_types}` via `process_outputs`
2. Per-family stages: `charts.tables`, `charts.histograms`, `charts.correlation_heatmap`, `charts.boxplots`, `charts.category_bars`, `charts.save`; each attaches a `count` of charts produced
3. Parent `charts.generate_charts` metadata: `rows`, `columns`, `charts_generated`

**How:**
1. Only wrapped the existing chart-generation blocks; plotting code unchanged
2. The HTTP response still returns the full `charts` list (only trace outputs are trimmed)

**Verified:**
- Live trace: `charts.generate_charts` output is now counts/types only; stage counts were tables 2 + 1, histograms 13, heatmap 1, boxplots 1, category_bars 6, save 24, with durations; the API response still contained all 24 charts

---

## Change 38 — Job file I/O metrics without extra spans

**Why:**
1. Job-file contention on Windows/OneDrive (lock wait, replace retries, direct-write fallback, write volume) was invisible, though it was the source of an earlier stall
2. Status polling is high-frequency, so it must never create traces or spans

**What:**
1. `backend/app/core/tracing.py`: added `add_trace_metric(name, value, op="sum"|"max"|"last")`, which accumulates a numeric metric on the currently active run and is a no-op outside a traced run
2. `backend/app/core/job_manager_file.py`: `_record_load` / `_record_save` instrument `job_io_loads`, `job_io_load_ms`, `job_io_load_retries`, `job_io_writes`, `job_io_save_ms`, `job_io_write_bytes`, `job_io_max_write_bytes` (max), `job_io_lock_wait_ms`, `job_io_replace_retries`, `job_io_direct_writes`
3. Metrics attach to whichever traced run is active (an `eda.*` stage, `charts.generate_charts`, a route span); polling calls outside traces remain untraced no-ops

**How:**
1. Timings use `perf_counter` / `elapsed_ms`; write bytes are the UTF-8 length of the serialized JSON payload
2. No new spans, no file format, locking, or concurrency behaviour change

**Verified:**
- Live trace metrics: `upload.process_file` (4 writes, 478 KB, 215 ms), `charts.generate_charts` (6 writes, 900 KB, 24.9 ms, max write 786 KB), `eda.save_results` (8 writes, 282 KB, 30 ms); lock wait 0 ms, 0 replace retries, 0 direct writes

---

## Change 39 — Chat context stage and prompt/code metadata

**Why:**
1. `api.chat` hid context-building cost and prompt size; trace outputs lacked the number of code blocks produced
2. Needed chat latency/prompt-size breakdown without changing the chat behaviour

**What:**
1. `backend/app/routers/analyze.py`: `chat.build_context` span records `schema_cols`, `context_chars`, `history_turns`
2. Parent `api.chat`: metadata `prompt_chars`, `system_prompt_chars`, `context_chars`, `history_turns`, `model`, plus `code_blocks` and `code_results` after execution; traced output adds `code_blocks`
3. Chat LLM call uses `llm_trace_extra("chat reply", prompt_chars=..., history_turns=...)` and failure metadata (Change 36)

**How:**
1. Wrapped the existing `_build_chat_context(analysis)` call in `trace_stage` and moved metadata collection around the unchanged chat path

**Verified:**
- Live trace: `chat.build_context` (`schema_cols: 19`, `context_chars: 5783`, `duration_ms: 0.6`); `api.chat` (`prompt_chars: 7429`, `code_blocks: 0`, `code_results: 0`); chat returned 200 with the correct row count

---

## Change 40 — Insights prompt/save stages, metadata, and accurate source

**Why:**
1. First-look and full-report prompt construction plus two JSON saves were hidden inside one span; a ~21 KB report prompt wasn't visible
2. `insights_source` reported `"llm"` whenever an LLM was configured, even after a failed call fell back to synthetic text

**What:**
1. `backend/app/agents/insight_agent.py`: `insights.build_prompts` spans (`prompt: "first_look"|"report"`, `prompt_chars`, `columns` / `eda_sections`) and `insights.save` spans (`field: "first_look"|"insights"`, `chars`)
2. Parent metadata: `first_look_prompt_chars`, `report_prompt_chars`, `eda_sections`, `first_look_chars`, `report_chars`, `insights_chars`, `insights_source`
3. `insights_source` now tracks whether the LLM report actually succeeded (`llm`) or synthetic fallback was used (`synthetic`)

**How:**
1. Only wrapped prompt construction and save blocks; prompts, parsing, and persistence unchanged
2. Source is set per run and flipped to `synthetic` in the fallback branch

**Verified:**
- Live trace: `insights.build_prompts` ×2 (`first_look` 2201 chars, `report` 20972 chars, `eda_sections: 16`) and `insights.save` ×2 (1703 and 1032 chars)
- The live 503 fallback exposed the old mislabel; after the fix `compileall` and offline tests pass

---

## Change 41 — Export analysis/python traced and flow-bound

**Why:**
1. `GET /export/analysis` and `GET /export/python` were invisible in traces despite producing large artifacts inside the dataset flow
2. Export preview should remain untraced (noisy, cached-style GET)

**What:**
1. `backend/app/routers/export.py`: added traced `api.export_analysis` and `api.export_python` chain spans with trimmed inputs (ids/flags) and outputs (section names / line+char counts)
2. Both routes bind the stored flow root before invoking the traced helpers; metadata includes `file_bytes` and, for Python, `lines_generated`
3. Preview route left untouched and untraced

**How:**
1. Python code generation moved into `_build_python_export`; the route still returns the same `text/x-python` response body and headers

**Verified:**
- Live trace: `api.export_analysis` (`file_bytes: 782009`) and `api.export_python` (`lines_generated: 86`, `file_bytes: 2484`) attached under the flow root; both HTTP 200 with matching byte sizes

---

## Change 42 — GET /insights fallback parity

**Why:**
1. GET `/insights/{id}` generated missing insights via raw `generate_insights` instead of the traced API helper, so it lacked an `api.insights` wrapper span (and could miss the flow parent)

**What:**
1. `backend/app/routers/insights.py`: GET fallback now calls `_create_insights_traced(analysis_id)` inside `flow_trace.bind(flow)`, records the `insights` stage duration, finalizes the flow on response error/exception, and returns `response["insights"]`

**How:**
1. Reuses the exact same traced helper and finalize path as `POST /insights`

**Verified:**
- Live: `GET /insights/0a2a398c-735d-4ee3-b333-f4b376000bab` returned 200 with a report; trace shows `api.insights → insights.generate_insights → insights.build_prompts / insights.save` under the flow root, with `stage_durations.insights = 6534.8 ms`

---

## Change 43 — Root finalize metadata and persisted flow notes/stage durations

**Why:**
1. The flow root lacked stage timings, analysis version, and provider/model
2. `flow_trace.note()` in `analyze.py` only updated the in-memory flow, so notes were lost when later requests reloaded the stored trace from JSON

**What:**
1. `backend/app/core/flow.py`: `note_stage_duration(flow, stage, duration_ms)` accumulates `stage_durations` in flow metadata
2. `upload.py`, `analyze.py` (analyze and approve-cleaning), `charts.py`, `insights.py`: measure request handling with `perf_counter` / `elapsed_ms`, record `upload`, `analyze`, `approve`, `charts`, `insights` durations, and persist the flow via `save_job_trace` / `save_analysis_trace` after notes/updates (including error paths)
3. `insights.py` root metadata adds `analysis_version: "1.0"`, `llm_provider`, `llm_model`, `llm_configured`; existing fields unchanged and the single finalize call is preserved (LangSmith allows only one run update)

**How:**
1. All values are merged into the in-memory flow metadata before the single `finalize` call, and callers persist after finalizing so the `finalized` flag survives reloads

**Verified:**
- Live trace: root status `success`, 52.86 s; metadata keys include `stage_durations = {analyze: 41645.2, charts: 4107.4, insights: 6534.8, upload: 353.7}`, `analysis_version: "1.0"`, `llm_provider: "gemini"`, `llm_model: "gemini-3.5-flash-lite"`, `llm_configured: true`, plus the original fields
- Root children: `api.upload`, `api.analyze`, `api.charts`, `api.insights`, `api.export_analysis`, `api.export_python`, `api.dashboard`, `api.chat` — one trace of 44 runs (no `approve` in this live run because the EDA pipeline did not pause for cleaning review; the offline multi-round pause/resume test still passes and the duration is recorded whenever approve-cleaning is called)

---

## Change 44 — Low-noise request spans: sanitized auth and dashboard POST

**Why:**
1. Auth requests and `POST /dashboard` had no visibility, yet both are cheap to trace if privacy and payload size are controlled
2. Deliberately kept noisy paths untraced: status polling, cached GETs, export preview, `/health`, CORS, low-level helpers

**What:**
1. `backend/app/routers/auth.py`: `auth.signup`, `auth.login`, `auth.me` traced chain spans with `process_inputs` returning `{}` and `process_outputs` returning `{"ok": True}` — emails, passwords, and JWTs are never recorded
2. `backend/app/routers/dashboard.py`: `POST /dashboard` binds the stored flow root and calls traced `api.dashboard` with trimmed inputs/outputs and `analysis_id` / `job_id` metadata
3. Intentionally skipped: LangSmith feedback capture (there is no thumbs/feedback UI to submit scores) and Gemini 503/429 retry-with-backoff (a behaviour change, not observability; can be a follow-up)

**How:**
1. Decorators wrap the existing route handlers; `traced(...)` preserves original signatures and response shapes are unchanged

**Verified:**
- Live LangSmith query: `auth.signup`, `auth.login`, `auth.me` runs all show `inputs: {}`, `outputs: {"ok": true}`, status `success`
- Live flow trace: `api.dashboard` is a child of the flow root; dashboard returned 200; the flow trace has 44 runs in one trace with two provider-503 LLM errors gracefully handled (root still `success`)
- `python -m compileall -q app`, `flow_trace_test.py`, and `offline_test.py` pass after all changes

---

## Change 45 — Persist applied fixes across multi-round cleaning reviews

**Why:**
1. Every review round reloaded the raw job dataframe, so type/date/category fixes approved in earlier rounds were lost as soon as a later review round resumed (the live messy-dataset run lost all 4 type conversions at the date-fix round)
2. The pipeline can pause up to five times (type → date → category → cleaning plan → outliers), so later rounds must resume from the partially cleaned state instead of starting over
3. Datetime columns also lose their dtype across JSON job-file round-trips (`Timestamp` → ISO string, `NaT` → `"NaT"`), so resumed runs need to re-parse them or date columns silently become text

**What:**
1. `backend/app/agents/eda_agent.py`: `_run_eda` now defines `_save_progress()`, which persists the in-progress dataframe to the job payload via `save_job_data` together with a `datetime_columns` list computed from the current dtypes
2. `_save_progress()` is called before each review pause where state changed (`date_fix_review`, `category_fix_review`, cleaning-plan `cleaning_review`, `outlier_review`); the existing outlier save and the final save now share the top-level `save_job_data` import
3. `eda.load_and_normalize` re-parses columns listed in `datetime_columns` with `pd.to_datetime(..., format="mixed", errors="coerce")` and records `restored_datetime_columns` in trace metadata

**How:**
1. Reuses the existing job payload shape (`filename`, `data`) already read by charts, preview, export, and chat, adding only the optional `datetime_columns` key — no new files, job manager functions, or parallel state store
2. Date columns are derived from the dataframe dtypes at save time, so a column dropped by a cleaning step is never restored
3. The first pause (type-fix proposal) writes nothing because no step has been applied yet; all other pauses persist once and the next round reads that same payload

**Verified:**
- Offline 5-round test on `messy_retail_orders.csv` with a fake LLM: pauses in order type_fix → date_fix → category_fix → cleaning plan → outlier; final 320 rows, 4 text columns numeric, all 3 date columns `datetime64[ns]`, categories merged to canonical values, 9 duplicates removed, outliers capped
- Live run on `messy_retail_orders.csv` (analysis `cf5c3e48-4e25-4692-ba0f-7925f07aa117`): 5 review rounds approved in order (type 4, date 3, category 6, cleaning 17, outlier 3) and completed with 293 rows (9 duplicates + 23 rows with missing dates removed by the approved plan, 4 outlier rows removed); all 4 converted columns numeric, date columns restored to `datetime64[ns]` on rounds 4-5 (`restored_datetime_columns` in trace), categories canonicalized, 26 charts + insights + export + dashboard + chat all returned 200
- Existing `flow_trace_test.py` and `offline_test.py` pass; `python -m compileall -q app` passes

---

## Change 46 — Gemini 429/503 retry with backoff and non-destructive cleaning fallback

**Why:**
1. A single Gemini 503 on the cleaning-plan call sent the pipeline into the old fallback, which dropped every row containing any missing value — the messy test dataset collapsed from 329 rows to 7
2. The Gemini adapter had no retry for transient provider errors (the Anthropic SDK retries by default), so short 429/503 windows failed calls immediately and skipped review stages
3. Even when no cleaning plan is available, missing cells are analyzable by the stats/charts stages, so dropping whole rows is data loss, not cleaning

**What:**
1. `backend/app/core/gemini_adapter.py`: `_generate_with_retry` retries `generate_content` up to 3 attempts total only for `429_rate_limit` and `503_unavailable` (reusing `classify_llm_error`), waiting 1.5s then 3.0s; all other errors raise on the first attempt
2. Each retry passes a copied `langsmith_extra` with `metadata.attempt` set to the current attempt, leaving the caller's dict untouched and making failed/successful attempts distinguishable in traces
3. `backend/app/agents/eda_agent.py`: the fallback now only removes exact duplicates and logs a `keep_missing_rows` step instead of running `dropna(how="any")`; an explicit empty approval (`approved_steps=[]`) skips the cleaning loop instead of triggering the fallback

**How:**
1. Retry lives inside the Gemini adapter because all agents (EDA decisions, insights, chat) share `GeminiMessagesClient`, so no agent call sites or provider APIs changed
2. Backoff is `1.5 * 2**(attempt-1)` seconds and wraps only the provider call; response parsing and empty-response errors are not retried
3. The fallback branch is guarded by `not cleaning_from_user`; `rows_with_missing_removed` stays 0, `duplicates_removed` is the count before dropping, and all existing `preprocessing_info` keys are unchanged

**Verified:**
- Offline fallback test on `messy_retail_orders.csv` with the cleaning-plan call forced to 503 after type/date/category approvals: completed with 320 rows (9 duplicates removed, 0 missing rows removed), 4 text columns numeric, 3 date columns `datetime64[ns]`, fallback steps `drop_duplicates` + `keep_missing_rows`; no-LLM run behaves the same
- Adapter retry test: 503 → 503 → success uses 3 attempts with delays 1.5s, 3.0s; 429 → success is retried; 400 fails once; exhausted 503 raises after 3 attempts; wrapped `generate_content` sees `attempt` 1 then 2
- Live run (analysis `cf5c3e48-4e25-4692-ba0f-7925f07aa117`): transient 503s were absorbed visibly in the trace — `type-fix decision` attempt 1 error → attempt 2 success, `category merge decision` attempts 1-2 error → attempt 3 success, `outlier assessment` attempt 1 error → attempt 2 success; the cleaning plan succeeded on attempt 1, so the fallback path was not needed
- `multiround_test.py`, `flow_trace_test.py`, and `offline_test.py` pass; `python -m compileall -q app` passes

---

## Change 47 — Run part-A renderer (render_expected_a.py)

**Why:**
1. The benchmark answer key was not delivered; only `ground_truth.json` existed, so the analyst-facing `EXPECTED_ANALYSIS.md` was missing the DQ, revenue, channel, and retention sections
2. `ground_truth.json` stores nested dicts/lists that do not map to readable tables without formatting helpers
3. Part A needed to follow the established answer-key style (same money/pct/table helpers and section numbering) so the final document reads consistently

**What:**
1. `tools/render_expected_a.py`: renders sections 0-4 (canonical rules, DQ audit table, annual revenue view, monthly revenue, marketing efficiency, channel cohorts, retention/churn) from `ground_truth.json` into `tools/_state/expected_a.md`
2. Output is UTF-8, 167 lines, and verified to contain all expected section headers
3. No CSV re-parsing and no new state; the renderer reads only `ground_truth.json`

**How:**
1. Reuses the same `money`/`money2`/`pct`/`table` helpers used elsewhere in the workspace renderers
2. Writes via `OUT.write_text(..., encoding="utf-8")` and prints line/char counts
3. Section numbering continues the established 0..4 scheme so part B can append 5..9

**Verified:**
- `tools/render_expected_a.py` ran and produced `tools/_state/expected_a.md` (167 lines, 10,793 chars)
- Output contains sections: `## 0. Canonical rules used for every number below`, `## 1. Data quality audit (expected findings)`, `## 2. Revenue performance`, `## 3. Marketing efficiency & channel economics`, `## 4. Retention, cohorts and churn`
- File is valid UTF-8 (16 em-dashes; no replacement chars)

---

## Change 48 — Create part-B document expected_b.md (sections 5-9)

**Why:**
1. `ground_truth.json` also contains product, discount, support, anomaly, and forecast data that the answer key had no section for
2. Those sections were lost when the dataset was reduced to per-part JSON intermediates (gt_part1/2/3) plus `ground_truth.json`
3. The final `EXPECTED_ANALYSIS.md` must cover all benchmark questions in one document

**What:**
1. `tools/_state/expected_b.md`: sections 5-9 (products, discounts, support tickets, anomalies, forecast) with tables for top products, category performance, discount buckets, issue mix, priority mix, return/refund by year, marketing efficiency, and forecast values
2. All values are taken directly from `ground_truth.json`; no recomputation
3. The document is UTF-8 markdown at `tools/_state/expected_b.md`

**How:**
1. `tools/render_expected_b.py` generates the document from `ground_truth.json` using the same `table`/formatting helpers as part A
2. Sections are numbered to continue part A's numbering (5..9) and end with the forecast method note
3. The renderer was run and produced 137 lines, 4,748 chars; output verified against ground truth (no double-percent artifacts)

**Verified:**
- `tools/_state/expected_b.md` exists with sections `## 5. Products`, `## 6. Discounts`, `## 7. Support tickets`, `## 8. Anomalies`, `## 9. Forecast`
- `tools/render_expected_b.py` was created and run; it regenerated `tools/_state/expected_b.md` (137 lines, 4,748 chars)
- Spot-checked values match ground truth (e.g., top product P-1143 revenue $244,873, units 924, margin 45.1%; TikTok Nov 2025 spend $173,440.71; forecast Q1 2026 reference $963,690.93)

---

## Change 49 — Merge parts into EXPECTED_ANALYSIS.md

**Why:**
1. The answer key was split across two part files, so a single deliverable was needed
2. The merge must preserve part A's content and append part B without duplicating or losing sections
3. A single file makes the deliverable consumable by the analyst without managing two part files

**What:**
1. `EXPECTED_ANALYSIS.md` (project root) now contains part A (sections 0-4) followed by part B (sections 5-9), 305 lines
2. All 10 section headers present: 0,1,2,3,4,5,6,7,8,9
3. No content was reformatted or changed

**How:**
1. Concatenated part A (rstripped) with a blank line after its trailing `---` separator and part B
2. No content was reformatted or changed (only concatenation)
3. Re-ran after the part-B renderer fix so the merged file reflects the corrected part B

**Verified:**
- `EXPECTED_ANALYSIS.md` has 305 lines and section headers `## 0 ...` through `## 9 ...`

---

## Change 50 — Write BRIEF.md

**Why:**
1. The expected answer key references `BRIEF.md` as the analyst-facing task definition, but it did not exist
2. The canonical rules and deliverables must be stated so the numbers in `EXPECTED_ANALYSIS.md` can be checked
3. The dataset inventory (file, rows, known issues) helps the analyst validate the answer key before computing

**What:**
1. `BRIEF.md` (project root) documents the dataset inventory and the 10 canonical rules, plus the required deliverables
2. It mirrors the canonical rules from section 0 of `EXPECTED_ANALYSIS.md`
3. It covers the seven CSVs, their row counts, and the required deliverables (DQ memo, revenue, channel economics, retention, products, discounts, support, anomalies, forecast)

**How:**
1. Written as a concise markdown brief; rules mirror those in section 0 of `EXPECTED_ANALYSIS.md`
2. No code was needed — this is a documentation deliverable
3. `BRIEF.md` exists at the project root and covers dataset, canonical rules, and deliverables

**Verified:**
- `BRIEF.md` exists at the project root and covers dataset, canonical rules, and deliverables

---

## Change 51 — Multi-table ingestion, table registry and relationship inference

**Why:**
1. Benchmark-level data is several related tables (Harbor & Hearth has 7 CSVs); a single-file POST /upload and one-table job["data"] could not ingest it
2. Existing EDA, charts and export read the single-table payload, so multi-table support had to be additive and keep POST /upload behavior identical
3. PK/FK links between tables must be inferred deterministically and confirmed by the user, not guessed by an LLM

**What:**
1. `backend/app/core/multi_table.py`: logical table names with collision suffixes, in-memory `.zip` expansion (skips `__MACOSX`/non-table files, enforces size and member caps), key detection, PK/FK inference from name match + sampled value overlap, registry payload builder, and `build_schema` (synthesizes a one-table schema for legacy jobs)
2. `backend/app/agents/file_processor.py` + `backend/app/routers/upload.py`: shared `read_table`, new `process_files` task, `POST /upload/multi` (multiple files/folder/zip), `GET /upload/jobs/{job_id}/schema`, `PUT /upload/jobs/{job_id}/relationships` (confirm/reject/add links with column validation); legacy `POST /upload` untouched
3. `backend/app/core/job_manager_file.py` + frontend (`src/api/upload.ts`, `src/pages/Upload.tsx`) + `backend/tests/test_multi_table.py`: registry carry-over on progress saves, multi-file/folder/zip UI with relationship confirmation panel, and self-eval tests

**How:**
1. Additive job payload: `job["data"]` still holds the primary table (largest table, ties keep upload order) for existing readers; `tables` registry stores metadata for all tables plus `data` for non-primary tables; `relationships` stores inferred links with `confirmed: null` until reviewed
2. Inference: columns named like keys (`id`, `*_id/_key/_code/_sku/_email`) with at least 95% non-null and at most 5% duplicates are PK candidates (dirty dimension duplicates allowed); FK candidates need a name match (exact, singular or table-prefixed) plus at least 50% containment of up to 2,000 sampled values; ambiguous bidirectional pairs pick higher containment, then the anchored-key direction, then larger source table; confidence is `0.5 + 0.5 * overlap`
3. Robustness/tests: zip members are read with a hard byte cap; `save_job_data` keeps the registry and relationships when EDA saves progress and refreshes the primary table's rows/columns; frontend uses legacy `/upload` for one plain table and `/upload/multi` only for multiple/zip/folder uploads; tests disable LangSmith and use a temp jobs directory

**Verified:**
- `backend/.venv/Scripts/python.exe -m unittest discover -s tests -v`: 13 tests OK (synthetic inference, orphans/reverse-edge ambiguity, zip limits, API upload/zip/duplicate names/invalid files/confirmation, legacy endpoint, progress-save preservation, benchmark 7-CSV relationships)
- Benchmark e2e via ASGI client: 7 CSVs uploaded in 3.29s -> 7 tables, primary `order_items`, expected 5 relationships (order_items -> orders/products, orders/support_tickets -> customers, support_tickets -> orders), job JSON 21.06 MB, status load 238 ms; zipped 7-CSV bundle in 2.85s
- Frontend: `tsc --noEmit -p tsconfig.app.json` exit 0 and `npm run build` succeeded; single-file upload response/payload unchanged

---

## Change 52 — Deterministic DQ engine, cached report and LLM explanation endpoint

**Why:**
1. Data-quality counts must be exact and reproducible (benchmark grading allows only ±5% on counts), while an LLM each run can drift or hallucinate numbers
2. Orphan-key checks need the confirmed table relationships from Change 51, so the profiler has to run against all tables in the registry
3. Existing single-file flows and job payloads must stay unchanged, so the report lives outside `job["data"]` and the LLM only explains stored findings

**What:**
1. `backend/app/core/dq_engine.py`: deterministic per-table profiler (exact duplicate rows, duplicate keys on near-unique key columns, missing values, dates invalid/mixed-format, non-positive/missing quantities and prices, negative amounts, percent range, age sentinels, label case/whitespace variants, constant columns, boolean false flags, orphan foreign keys) plus `load_job_tables` and `build_dq_report`
2. `backend/app/agents/file_processor.py` + `backend/app/core/job_manager_file.py`: DQ runs right after parsing for both single and multi uploads, is saved on the job as top-level `job["dq"]` (not inside `job["data"]`), survives EDA progress saves, and is traced via `dq.run` span + metadata
3. `backend/app/core/dq_explain.py` + `backend/app/routers/dq.py` + `backend/app/main.py`: prompt builder that passes compact counts to the LLM and forbids recounting, `GET /dq/jobs/{job_id}` (cached, lazily computed for legacy jobs), `POST /dq/jobs/{job_id}/explain` (persists `dq_explanation`, handles 503/429/502 consistently with chat), plus `backend/tests/test_dq_engine.py`

**How:**
1. Every finding is a structured row (`issue`, `category`, `table`, `column`, `count`, `pct_of_rows`, `severity`, `details`, `samples`, `suggested_fix`) with modalities summarised in `summary`; rejected relationships (`confirmed=False`) are excluded from orphan checks and FK source columns are not flagged as duplicate keys
2. Checks reuse key heuristics from `multi_table.py`; duplicate-key detection requires ≥95% populated and ≥95% unique values (so `promo_code` repeats are not keys); date checks count missing + unparseable values and classify formats (ISO, `YYYY/MM/DD`, `DD Mon YYYY`, `Mon DD, YYYY`, `YYYY-MM`); category checks compare raw vs trimmed/lowercased cardinality
3. The LLM layer receives at most 70 compact findings (counts frozen) and returns JSON (`summary`, `table_notes`, `priority_fixes`, `caveats`) with a plain-text fallback; `GET /dq` serves the cached report and never calls the LLM; no frontend or existing EDA/cleaning behavior was changed

**Verified:**
- `backend/.venv/Scripts/python.exe -m unittest discover -s tests -v`: 20 tests OK (7 new DQ engine/API tests + 13 existing multi-table tests)
- Synthetic self-eval verified exact counts for duplicates, duplicate keys, FK source repeat not flagged, invalid/mixed dates, missing/sentinels, quantity/price invalidity, percent range, labels, orphan references, rejected links, legacy lazy computation, and mocked LLM explanation persistence
- Benchmark Harbor & Hearth (7 CSVs): DQ runs in ~2.6s; 40 findings; matches expected audit counts (`customers` email duplicates 826, signup invalid dates 45, country raw 15, channel raw 26, tier 6→3, age missing 1214, sentinel 999=96 and 0=44; `orders` exact duplicates 150, invalid dates 36≈35, orphan customer 529≈528, blank currency 5, blank shipping 19; `order_items` qty invalid 22, price invalid 15, unknown product 6, blank discount 10; `support_tickets` invalid created_at 6, missing resolution 417, csat 2709; `products` inactive 26); e2e upload with DQ 6.46s, job JSON 21.08 MB, `/dq` cached load 212 ms

---

## Change 53 - Declarative business-rules and traceable metric layer

**Why:**
1. Benchmark answers depend on canonical business rules (status meanings, order-month FX, net revenue formula, bulk threshold, promo tokens, cohorts/churn, CAC/LTV12/payback) that were previously prompt text and therefore not reproducible or client-reusable
2. Every reported number must be traceable to the exact rule, query and ruleset version that produced it, while staying deterministic and fast enough to run on upload-sized multi-table data
3. The metric layer had to be additive: existing single-file upload, multi-table registry, DQ reports and EDA payloads must keep working, and `job["data"]` must stay free of derived reports

**What:**
1. `backend/app/rules/harbor_hearth.yaml`: declarative ruleset holding period, table-role and column mappings, label aliases, cleaning rules (customer email dedupe keeping earliest valid signup date then lowest id, order exact dedupe/invalid-date drop, item validation with blank discount = 0), status semantics, currency default USD with FX joined on `(order_month, currency)`, safe revenue/COGS/shipping formulas, bulk threshold 20, promo normalization, 2024 cohort/LTV12/payback/churn definitions, channel and paid lists, product/discount/support/anomaly/forecast parameters
2. `backend/app/core/metric_engine.py`: YAML/JSON ruleset loader and section validator, restricted-AST arithmetic evaluator (no `eval`, rejects calls/imports), deterministic pandas engine computing revenue, channels, retention, products, discounts, support, anomalies and forecast, plus `unwrap_metrics`, `run_job_metrics`, rules hash and `harbor_hearth@1.0.0` version stamping; every numeric leaf is `{value, rule, query, version}` and a plain-value `values` view is included
3. `backend/app/routers/metrics.py`, `backend/app/core/job_manager_file.py`, `backend/app/main.py`, `backend/requirements.txt`, `backend/tests/test_metrics_engine.py`: `GET /metrics/rulesets`, `GET /metrics/rulesets/{name}`, `POST /metrics/jobs/{job_id}/run` (optional `{"ruleset": ...}`), `GET /metrics/jobs/{job_id}?ruleset=...` (cached/lazy), top-level `job["metrics"]` persistence, 404/422 handling, tracing span/tags/metadata, PyYAML pin, and 9 self-eval tests

**How:**
1. Rules are interpreted, not hardcoded: tables/columns are resolved through the ruleset mapping with explicit missing-table/column errors; labels are trimmed and case-folded before alias mapping; customers are collapsed by normalized email (keep earliest valid signup date, tie lowest id) and duplicate raw ids on orders map to the kept customer; orders drop exact duplicates and unparseable dates; returned/refunded earn zero revenue but stay in the return scope; item formulas are evaluated over pandas series with the order-month rate
2. Metrics mirror the benchmark sections: 36 monthly revenue rows, annual revenue/AOV/YoY, halves and Q4 share, return/refund counts/rate, bulk counts/revenue/AOV; channel annual spend/new customers/CAC, blended and paid CAC; 2024 cohort LTV12 within 365 days, LTV/CAC and cumulative repeat-revenue payback month up to month 12; quarterly/overall retention, repeat rate, churn on/after cutoff; product/category margins/returns/tickets per 1k orders, launch share and focus-category comparison; discount buckets, promo vs non-promo AOV/margin excluding bulk, top promo codes; support SLA breach using priority SLA, 72h resolution and open-age limits; configured TikTok spend-spike excess/adjusted spend/CAC/efficiency; forecast reference, simple YoY, acceptance range
3. Traceability and optimization: each metric call carries the ruleset rule key and the exact pandas query; ruleset name, version and SHA-256 rules hash are stored on the report; hot paths were optimized with a vectorized MultiIndex FX reindex (replacing a per-row lookup) and vectorized order-category/ticket aggregation, cutting benchmark computation from ~5.4s to ~2.3s; results are cached in `job["metrics"]` outside `job["data"]` so upload/EDA saves preserve them, and the LLM is not involved in computing or explaining them

**Verified:**
- `backend/.venv/Scripts/python.exe -m unittest discover -s tests`: 29 tests OK (9 new metric tests: synthetic 7-table dataset verifies dedupe/id mapping, statuses, order-month FX, formulas, bulk threshold, promo tokens, cohorts/retention/LTV12/payback/churn/CAC, discount buckets, support SLA, anomalies, forecast, trace fields; JSON variant ruleset bulk threshold + safe-formula rejection + missing FX/table/column errors; API rulesets/run/cache/404/422/top-level persistence; benchmark parity)
- Benchmark Harbor & Hearth (7 CSVs): 489 non-DQ numeric leaves match `ground_truth.json` with 0 differences (2025 net revenue $3,688,134.4, churn 81.5% on 6,511 customers, Q1 2026 reference $963,690.93 +/-12%), every numeric leaf traced with version `harbor_hearth@1.0.0`, report JSON 0.11 MB, compute 2.32-2.42s across 3 runs
- E2E ASGI upload of 7 CSVs: upload 6.07s with DQ still 40 issues and metrics absent from `job["data"]`; lazy `GET /metrics/jobs/{id}` 3.82s -> cached GET 0.24s on the 22.28 MB job JSON; `GET /metrics/rulesets` lists Harbor & Hearth 1.0.0; `job["metrics"]` is persisted top-level (survival through a progress save is covered by the API test)

---

## Change 54 - Sandboxed code execution in isolated subprocess

**Why:**
1. Chat-generated pandas code was still executed with in-process `exec()` behind a restricted `__builtins__`; a sandbox escape via Python object introspection could reach the host filesystem, network, environment or job data
2. There was no hard execution time limit or memory cap, so generated code with an infinite loop or runaway allocation could hang or exhaust the API worker
3. Code execution also needed to be a correctness feature: reproducible per-call snapshots of loaded tables, captured input/output metadata, and no way for code to mutate stored job data

**What:**
1. `backend/app/core/sandbox_runner.py`: one-shot isolated runner that streams pickled read-only table snapshots and code to a fresh `python -I -X utf8` subprocess; child applies an OS memory cap before importing pandas (Windows Job Object `PROCESS_MEMORY|JOB_MEMORY`, POSIX `RLIMIT_AS`), installs a `sys.addaudithook` blocking non-allowlisted imports, network, process spawning, filesystem reads/writes and filesystem mutations, restricts builtins, marks DataFrame blocks non-writeable and exposes `tables` via `MappingProxyType`; parent enforces a wall-clock timeout, kills on expiry, parses one JSON result with strict JSON serialization, caps table rows/text/output bytes, and returns execution metadata (runner, duration, limits, code hash, input table fingerprints)
2. `backend/app/routers/analyze.py`: replaced in-process `exec()` in `_execute_code` with `sandbox_runner.run_code`, loaded all job tables through `load_job_tables` so `df` (primary) and `tables` (all tables) are available, kept legacy single-table compatibility, added sandbox status/error metadata to chat tracing, and updated the chat system prompt for read-only `df`/`tables`, allowed imports and no network/filesystem access
3. `backend/app/core/config.py`, `backend/.env.example`, `backend/tests/test_sandbox.py`: added `SANDBOX_TIMEOUT_SECONDS` (default 10) and `SANDBOX_MEMORY_MB` (default 512), documented them, and added 8 self-eval tests covering result types/metadata, read-only isolation, import/network/filesystem blocking, timeout/memory caps, legacy/multi-table chat integration and the benchmark dataset

**How:**
1. `run_code` computes a table fingerprint (rows, columns, SHA-256 of `hash_pandas_object`), pickles frames + code + limits, starts the child with a minimal environment and a random result marker, enforces the timeout via `communicate(timeout=...)` and returns structured `{type, value/columns/rows, meta}` results; the parent never executes user code
2. The child sets its memory limit first, imports pandas/numpy, unpickles the snapshot, flags DataFrame block arrays read-only, pre-imports safe stdlib modules, then installs the audit hook and executes compiled code with safe builtins; read-only library paths are allowed only for read-only lazy imports, all other opens/listings, socket/network events, process/ctypes events and filesystem mutations raise; exceptions (including `BaseException` and `MemoryError`) become error results and oversized outputs are rejected
3. The chat path loads the job's primary table and all registered tables from `job["data"]` without writing back, executes each fenced Python block in its own subprocess, logs code errors and sandbox metadata to tracing, and preserves the existing `code_results` response shape (`table`/`number`/`text`/`none`/`error`) with additive `total_rows`, `truncated` and `meta` fields

**Verified:**
- `backend/.venv/Scripts/python.exe -m unittest discover -s tests -v`: 37 tests OK (8 new sandbox tests; all 20 DQ/multi-table + 9 metric tests still pass)
- Synthetic sandbox eval: number/table/series/text/none and NaN/Timestamp JSON serialization verified; >50-row tables capped with `total_rows`/`truncated`; cell mutation returns `ValueError: assignment destination is read-only`; `tables` assignment raises `mappingproxy` error; parent frame unchanged after child mutation; `import os`, `import socket`, `import subprocess`, `import urllib.request`, `__import__('os')` and `open()` return errors; reading a temp secret file and writing a CSV return `PermissionError: Filesystem access is disabled`; HTTP pandas read blocked; infinite loop timed out at 0.5s; 256 MB cap produced `MemoryError: memory limit of 256 MB exceeded`; a parent `builtins.exec` patch confirms no in-process exec
- API/chat eval: mocked LLM reply with code executed through `POST /analyze/{analysis_id}/chat` on a multi-table job returns expected status counts via subprocess, preserves stored job data byte-for-byte, and exposes sandbox metadata; legacy single-table job still exposes `df`; timeout override returns structured timeout error
- Benchmark eval: all 7 Harbor & Hearth tables (orders 44,176; order_items 83,694; customers 24,270; support_tickets 5,905; products 160; fx_rates 144; marketing_spend 216) executed under default 10s/512MB with completed orders 36,954 in 1.39-1.47s per call including subprocess startup, and captured SHA-256 fingerprints for every input table
- Regression check: metric ground-truth comparison still reports no non-DQ differences/missing keys after the sandbox change

---

## Change 55 - Benchmark eval harness (task derivation, structured grader, run comparison, LangSmith wiring)

**Why:**
1. There was no repeatable way to measure the agent against Harbor & Hearth: the answer key was only checked by ad-hoc scripts and prose renderers, with no pass/fail score or regression signal when prompts, models, rules or code changed
2. `EXPECTED_ANALYSIS.md` holds grading semantics the JSON key does not (DQ counts within +/-5%, top-N sizes, forecast acceptance range), so tasks must derive from both sources while grading only structured JSON and never rendered markdown
3. Eval runs needed to be comparable across prompt/model/code versions and visible in the existing LangSmith workspace without making tracing or an API key a hard dependency

**What:**
1. `evals/tasks.py` + `evals/pipeline.py`: derives 587 tasks from `ground_truth.json` + `EXPECTED_ANALYSIS.md` (129 numeric exact, 45 DQ tolerance +/-5%, 10 set, 4 top-N, 399 table-cell) and exposes `normalize_dq`, which maps the 40 deterministic DQ findings onto the answer-key DQ field names (canonical/currency/status mixes stay absent rather than fabricated)
2. `evals/grader.py` + `evals/compare.py`: structured-output grader with exact/tolerance/set/top-N/table-cell semantics, per-kind and per-section summaries, and partial top-N scoring; run comparison reports score deltas, version changes, improvements, regressions and added/removed tasks
3. `evals/runner.py` + `evals/__main__.py` + `evals/langsmith_sync.py`: headless `python -m evals` CLI/API that runs parse -> multi-table -> DQ -> metrics -> grade -> store JSON -> auto-compare latest, grades existing structured JSON via `--structured`, records prompt/model/code/rules/DQ/dataset versions, and optionally syncs 587 examples into a LangSmith dataset and runs an experiment

**How:**
1. Task derivation walks the raw GT JSON (skipping prose strings) and parses the markdown for the DQ tolerance sentence, forecast acceptance line, Top-3 months sentence and section 5.1/5.2/5.4/6.3 table row counts; each list row becomes a keyed set/top-N task plus one cell task per scalar field, with cell ids using the structured output path (`metrics.revenue.monthly[2024-12].revenue_usd`)
2. The pipeline adapter calls the existing `read_table`, `build_job_data`, `run_dq` and `compute_metrics` unchanged; structured output combines `metrics_report["values"]` with the normalized DQ view, dataset file hashes and ruleset metadata; the grader resolves any JSON by path/lookup so pipeline JSON or an LLM agent's JSON can be graded identically; exact checks use `1e-6` absolute + `1e-9` relative tolerance and tolerance checks use `abs(expected) * pct` with an epsilon (105 vs 100 passes, 105.01 fails)
3. Runs are stored as timestamped `evals/results/<run_id>.json` (schema_version 1: versions, expectations, timings, summary, results, output, optional comparison); LangSmith sync only deletes/recreates the dataset when example spec hashes change (idempotent otherwise), and sync/experiment errors are caught so the local result is always written; no API key returns `status: "skipped"`

**Verified:**
- `backend/.venv/Scripts/python.exe -m unittest discover -s tests -v`: 51 tests OK (37 existing + 14 new evals tests: real and synthetic task derivation, grader kinds/boundaries/partial top-N/unhashable values, DQ normalization, benchmark pipeline scoring, run storage/comparison/regression detection, external JSON grading, CLI flags, LangSmith dataset sync idempotency/recreate, mocked experiment target/evaluator and error fallback)
- Live headless benchmark run `python -m evals --tag after-fix`: 576/587 passed (score 0.9813), with revenue/channels/retention/products/discounts/support/anomalies/forecast all 1.000 and DQ 34/45; the only 11 failures are intentionally unpopulated DQ fields (`canonical_countries`, `canonical_channels`, `orders.currency_mix.USD/GBP/EUR/CAD`, `orders.status_mix.completed/returned/cancelled/refunded/pending`); result JSON 185 KB; direct comparison of the 489 non-DQ numeric leaves against `ground_truth.json` has 0 differences
- Run comparison verified across changed `model`/`prompt_version`/`code_version` labels (delta 0.0000, version flags true); a mutated output regressed annual 2025 revenue and the P-1153 top-product cells and was listed under `regressed`; multi-table 13, DQ/API 7, metrics 9 and sandbox 8 tests remain green

---

## Change 56 - Structured analyst report builder with Markdown and PDF export

**Why:**
1. The benchmark defines an analyst deliverable layout (DQ memo, revenue, channels, retention, products, discounts, support, anomalies, forecast) with specific tables and charts; previously only raw DQ/metric JSON existed, so the agent could be graded but could not submit a real analyst report
2. "What evals read" should be the same structured document the report renders from, so scoring and the delivered artifact cannot drift; rendered Markdown must never be the only source of truth
3. The backend venv has no matplotlib/reportlab/weasyprint/kaleido, so `.md`/`.pdf` export had to work with the existing dependency set and no raster/browser toolchain

**What:**
1. `backend/app/core/report_builder.py`: canonical `normalize_dq` + `build_structured_output` (moved from `evals/pipeline.py`, which now imports them), `build_report` producing all 9 sections (paragraphs, bullets, 18 tables, 10 chart specs), benchmark-compatible formatting and findings, top-level gradeable `metrics`/`dq`/`meta`/`dataset` keys, self-contained SVG chart renderer, Markdown renderer and `export_report` writing `<stem>.json/.md/.pdf` + `<stem>_charts/*.svg`
2. `backend/app/core/report_pdf.py`: dependency-free PDF 1.4 writer/renderer using built-in Helvetica fonts, page breaks, wrapped paragraphs/bullets, zebra-striped tables and vector bar/line charts with legends and ticks
3. `backend/app/routers/reports.py` + `backend/app/main.py` + `evals/runner.py` + `backend/tests/test_report_builder.py`: `GET /reports/jobs/{job_id}` (cached/lazy structured report JSON), `/markdown`, `/pdf`, `/charts/{chart_id}`; `python -m evals --report-dir <dir>` writes the report next to eval results; 6 self-eval tests covering benchmark/synthetic exports, JSON grading parity, PDF structure, API and runner integration

**How:**
1. `build_report(structured)` consumes `{dataset, dq, metrics, meta}` and builds typed section blocks (paragraph/bullets/table/chart) with defensive `.get()` handling for sparse synthetic data; all table formatting is centralized in `format_cell` (int/num/pct/usd/ratio/payback/hours, mixed DQ percent rows via `_fmt`), and report JSON keeps `metrics`/`dq` at root so `grade_structured(report, tasks)` returns identical scores to grading the source structured output
2. Charts are stored as data specs (`labels`, `series`, `unit`, `chart_type`) and rendered twice: SVG strings for Markdown/API/file assets and PDF vector primitives (bars as filled rectangles, lines as strokes, 5 y-ticks, Unicode normalized to ASCII so built-in Type1 fonts never break); PDF uses classic xref/trailer layout and a `Page X of Y` footer
3. API endpoints reuse the job cache (`job["dq"]`, `job["metrics"]`) and persist lazily computed reports, returning 404 for missing jobs and 422 for legacy single-table jobs; Markdown chart links point at `/reports/jobs/{id}/charts/{chart_id}`; eval runner builds/exports the report only when `--report-dir` is passed so default run output is unchanged, and stores artifact paths + section ids under `result["report"]`

**Verified:**
- `backend/.venv/Scripts/python.exe -m unittest discover -s tests -v`: 57 tests OK (51 existing + 6 new report tests: benchmark 9-section layout, 10 chart specs/SVGs, table values against ground truth, grade parity 576/587 with identical summary, file export and PDF validity, synthetic pipeline export, report API lazy cache/markdown/chart/PDF/404/422, eval runner `--report-dir` and CLI flag)
- Live headless run `python -m evals --tag item6-report --report-dir <temp> --no-compare`: 576/587 (0.9813), all non-DQ sections 1.000, DQ 34/45 (same 11 known gaps), stored run JSON 190,858 bytes with `report.sections`, artifacts `<run_id>.json` 82,998 bytes + `.md` 12.2 KB + `.pdf` 128,078 bytes (9 pages) + 10 SVGs
- Report JSON re-graded through `python -m evals --structured <report>.json`: same 0.9813 (576/587); synthetic sparse 7-table fixture exports a 7-page PDF and gradeable JSON; benchmark PDF validated (`%PDF-1.4`, xref offset, `/Type /Page`, title/page text, `%%EOF`)
---

## Change 57 - Forecasting module with time-series baselines, backtesting and prediction intervals

**Why:**
1. The forecast section only had a single rules-based reference (Q1 2025 x Q4 ratio) and simple YoY, with no actual time-series models, error estimates or uncertainty bounds for a real analyst deliverable
2. Forecast claims need to be defensible: multiple baselines, rolling-origin backtests (WAPE/MAPE) and prediction intervals make model choice and uncertainty explicit instead of hand-waving a point estimate
3. The forecasting layer had to be additive: existing benchmark forecast values (`q1_2026_reference_usd`, `simple_yoy`, acceptance range) and all prior tests/eval scores must stay unchanged while new outputs flow into metrics, report section 9 and the API

**What:**
1. `backend/app/core/forecast.py`: pure NumPy/stdlib `build_forecast_section` implementing seasonal naive, ETS(A,A,A) additive Holt-Winters (deterministic smoothing grid), and OLS linear trend + month-of-year seasonality; rolling-origin one-step backtesting with WAPE/MAPE/MAE/RMSE; 80%/95% normal-approximation prediction intervals from backtest residual std scaled by sqrt(horizon); selected method by lowest WAPE
2. `backend/app/core/metric_engine.py`, `backend/app/routers/forecast.py`, `backend/app/main.py`: `forecast()` attaches the module output under `forecast.timeseries` with every numeric leaf wrapped as `{value, rule: forecast.timeseries, query, version}`; `GET /forecast/jobs/{job_id}?ruleset=...` returns the forecast section lazily from the cached metric report (persisting it, 404/422 consistent with other routers)
3. `backend/app/core/report_builder.py`, `backend/tests/test_forecast.py`, `backend/tests/test_report_builder.py`: section 9 adds `forecast.baselines` table (method, Q1 2026 forecast, vs reference, WAPE, MAPE), `forecast.intervals` table (80%/95% low/high/width), a `forecast_baselines` bar chart and narrative bullets while keeping the original reference table/chart; tests updated/new for module, traceability, API, report export and benchmark

**How:**
1. Baselines use monthly history from the existing rules period: seasonal naive copies the same month one year back; ETS initializes level/season from the first 12 months and trend from the first two seasonal means, then selects (alpha,beta,gamma) from a fixed 45-point grid minimizing one-step SSE; linear trend + seasonality fits OLS with intercept, time index and 11 month dummies, falling back to trend-only/mean for very short histories
2. Backtesting uses rolling origins after a 24-month minimum train window (36-month benchmark gives 12 folds), refitting each method per fold and scoring one-step-ahead errors (WAPE = sum|err|/sum|actual|, MAPE = mean|err/actual| over non-zero actuals, plus MAE/RMSE); the best method by WAPE is selected and its backtest residual standard deviation drives intervals `forecast +/- z * sigma * sqrt(h)` with z=1.2816 (80%) and 1.95996 (95%) and monthly + quarterly bounds clamped at zero
3. Outputs are rounded and JSON-safe, empty/zero/short series degrade without crashing (all-zero yields null WAPE/MAPE and flat zero forecast), metric trace converts the nested output into wrapped numeric leaves so `unwrap_metrics` and trace tests keep passing; report blocks are added only when `forecast.timeseries` exists so older structured documents still render unchanged

**Verified:**
- `backend/.venv/Scripts/python.exe -m unittest discover -s tests -v`: 63 tests OK (57 existing + 6 new forecast tests: exact seasonal pattern -> all three baselines 300 vs truth 300 and WAPE/MAPE 0; noisy trend+season series -> non-negative backtest metrics, selected by lowest WAPE, 95% PI wider than 80%, short 6-month and all-zero series safe; metric engine preserves legacy forecast values and traces 561 numeric leaves with 0 bare; /forecast API lazy/cache/404/422; benchmark Q1 2026 baselines + intervals + report section blocks)
- Live headless benchmark `python -m evals --tag item7-forecast --report-dir <temp> --no-compare`: 576/587 (0.9813), forecast 7/7 1.000 and all prior sections unchanged; report export 92,410-byte JSON, 13.6 KB Markdown, 135,887-byte 10-page PDF, 11 SVG charts; new section blocks `forecast.baselines` (3 rows), `forecast.intervals` (2 rows), `forecast_baselines` chart
- Benchmark forecast numbers: seasonal naive $956,405.41, ETS(A,A,A) $824,331.35 (selected, 12-fold WAPE 14.09% / MAPE 14.53%), linear trend + seasonality $1,128,608.97 (WAPE 17.65% / MAPE 19.19%); 80% PI $667,262-$981,401, 95% PI $584,115-$1,064,548; module runtime ~26 ms; non-DQ metric parity vs ground truth remains 0 diffs
---

## Change 58 - Anomaly detection (robust z-score, IQR, STL residual) and reusable bulk-order rule

**Why:**
1. The anomaly section only had the hand-configured TikTok Nov-2025 ratio rule and bulk metrics; there was no general detector that could catch spend spikes or revenue/order outliers without adding a new hard-coded rule each time
2. Bulk-order classification was inline in `metric_engine.prepare`, so the same rule could not be reused by APIs, validation or reports
3. Detection had to remain deterministic, traceable and additive: existing anomaly values (`tiktok_nov_2025_spend_usd`, bulk revenue/AOV, return/refund rates) and eval scores must stay unchanged while detector findings flow into metrics, section 8 and an API

**What:**
1. `backend/app/core/anomaly.py`: three independent detectors (`robust_z_detect` median/MAD z-score, `iqr_detect` Tukey fences, `stl_residual_detect` centered rolling-trend + month-of-year seasonal decomposition with robust residual z and variance floor), `detect_series`, `analyze_spend_series` (per-channel monthly spend), `analyze_series_outliers` (monthly revenue / orders) and `analyze_anomalies` combined report
2. `backend/app/core/metric_engine.py`: bulk classification now calls reusable `apply_bulk_order_rule`; `anomalies()` attaches `detector_report` with every numeric leaf traced under rule `anomalies.detectors` (shared `_trace_numeric_tree` helper also used by forecast)
3. `backend/app/core/report_builder.py`, `backend/app/routers/anomalies.py`, `backend/app/main.py`, `backend/tests/test_anomaly.py`: section 8 adds detector summary bullets and `anomalies.spend_spikes` / `anomalies.series_outliers` tables; `GET /anomalies/jobs/{job_id}?ruleset=...` returns cached/lazy anomaly metrics; 7 new self-eval tests

**How:**
1. Robust z uses median and `1.4826 * MAD` (std fallback for zero MAD); IQR flags outside `[Q1 - 1.5*IQR, Q3 + 1.5*IQR]`; STL residual uses a centered rolling mean trend, per-month mean seasonal component and robust z on residuals with scale floored at half residual std so a 3-cycle seasonal history does not over-flag normal seasonality; a point is reported when any detector fires and carries its per-method scores/bounds
2. Spend records are grouped per channel and reindexed onto a continuous monthly grid; TikTok Nov-2025 is flagged by all three detectors (robust z 27.06, IQR above upper fence, STL residual z 9.42). Revenue and completed-order monthly series run through the same detector stack; synthetic spikes are caught while benchmark monthly series show no extreme outliers
3. Bulk rule computes per-order item quantity totals once and returns aligned `(total_qty, is_bulk)` so the metric engine assignment is byte-identical in behavior; detector output is converted to wrapped numeric leaves for traceability, report blocks are appended only when `detector_report` exists (older structured documents still render), and API caching follows the existing metrics/DQ routers (404 missing job, 422 legacy single-table job)

**Verified:**
- `backend/.venv/Scripts/python.exe -m unittest discover -s tests -p test_anomaly.py -v`: 7 tests OK (robust z/IQR/STL injected spike, spend/revenue/order analysis, bulk rule, synthetic traceability + legacy values, API lazy/cache/404/422, benchmark TikTok flagged by all three detectors, report detector table)
- Benchmark Harbor & Hearth: 7 spend anomalies detected (TikTok 2025-11 $173,440.71 flagged by robust_z + iqr + stl_residual; robust z 27.06, STL residual z 9.42), 0 revenue outliers, 0 order outliers; 6 channels x 36 months checked; existing anomaly metrics unchanged (TikTok ratio 12.0x, 88 bulk orders, bulk revenue $373,327.07)
- Regression checks: `test_metrics_engine.py` 9 tests OK (all 489 non-DQ values + traces intact with 0 bare leaves), `test_report_builder.py` 6 tests OK (11 charts, grade parity 576/587)
---

## Change 59 - LLM reliability layer (Gemini -> Claude fallback, response cache, Pydantic schemas, budget/rate tracking)

**Why:**
1. The trace showed 3x Gemini 503 responses; the adapter retried transient failures but there was no second provider, so a Gemini outage failed user requests instead of continuing on Claude
2. Every call site parsed provider text ad hoc, so malformed/empty model replies could leak into email/chat/EDA logic and repeated identical prompts still paid provider latency and tokens
3. Free-tier usage needs guardrails and visibility into tokens, estimated cost, error rates, fallbacks and cache hits so the app cannot silently exhaust quotas or spend

**What:**
1. `backend/app/core/llm_reliability.py`: `ReliableLLMClient` wrapper with Gemini -> Claude fallback, validated response cache (TTL + bounded LRU), `LLMResponse` envelope, strict Pydantic schemas (`TextReply`, `CleaningPlan`, `ColumnDecisionMap`, `DqExplanation`), `LLMValidationError`/`LLMRateLimitError`/`LLMBudgetExceeded`, thread-safe tracker (`get_llm_stats`, `reset_llm_reliability_state`) and per-stage/by-provider token/cost/error counters
2. `backend/app/core/llm.py`: extracted `_build_provider_client` / `_model_for_provider`; `get_llm_client()` now wraps the configured provider and, when provider is Gemini and `LLM_FALLBACK_ENABLED` plus an Anthropic key exists, attaches an Anthropic Claude fallback client
3. `backend/app/core/config.py`, `backend/.env.example`, `backend/app/core/dq_explain.py`, `backend/app/agents/eda_agent.py`, `backend/tests/test_llm_reliability.py`: new reliability settings; DQ explanation and all 5 EDA structured prompts pass their Pydantic `response_schema`; 5 new self-eval tests

**How:**
1. `ReliableLLMClient.messages.create` computes a cache key from provider/model/system/messages/max_tokens/temperature/schema; cache hits return a `LLMResponse(cached=True)` without touching providers; on a miss it validates rate/budget limits, tries primary then fallbacks with copied kwargs and updated LangSmith metadata (`provider`, `model`, `attempt`, `fallback_used`), validates the reply, caches only valid successes and records usage/cost/latency
2. Every reply is validated: prose uses `TextReply` (non-empty, bounded length); structured calls validate parsed JSON (fences tolerated) against strict Pydantic models before any call site sees it; schema failures trigger provider fallback and, if all providers fail, raise `LLMValidationError` rather than returning invalid text. Token usage comes from provider usage fields with a char/4 estimate fallback; estimated cost uses conservative per-million rates (Gemini $0.10/$0.40, Claude $1/$5 input/output); rate window is 60 seconds and daily budget resets by UTC date
3. HTTP error semantics are preserved (rate limit raises `LLMRateLimitError` with status_code 429; provider errors re-raise the last provider exception so existing 429/502/503 mapping works); config defaults are cache on (3600s/256 entries), fallback on, 60 requests/min, $5/day estimated budget (0 disables budget); `get_llm_client()` still accepts all existing Anthropic-style call sites and `get_claude_client` alias

**Verified:**
- `backend/.venv/Scripts/python.exe -m unittest discover -s tests -p test_llm_reliability.py -v`: 5 tests OK (Gemini 503 -> Claude fallback with provider/model/fallback metadata and stats: requests 1, provider calls 2, fallbacks 1, errors 1, error_rate 0.5, tokens 100/20; cache hit avoids second provider call with cache_hit_rate 0.3333; invalid JSON/missing schema fields fall back then raise LLMValidationError when both invalid, empty prose blocked; rate limit 2/min raises on 3rd call, tiny daily budget raises on 2nd call; `get_llm_client` wiring with/without fallback key/flag)
- Regression checks: `test_dq_engine.py` 7 tests OK (mock LLM explanation still works with schema kwarg and deterministic DQ untouched), `test_sandbox.py` 8 tests OK (chat mock client still works, subprocess isolation unaffected)
- No live provider call was made during tests; `.env` was left untouched and `.env.example` documents the new reliability settings
---

## Change 60 - Resumable pipeline orchestration DAG wired through Celery

**Why:**
1. Long-running job work was scattered across upload/analyze/charts/insights endpoints and Celery tasks with no explicit stage order, dependency handling or way to resume after a failure or avoid recomputing already-finished stages
2. Stage caching needed to be keyed by data + rules + model version so data edits, rules changes or model changes invalidate exactly the right work while reruns of unchanged jobs are idempotent
3. Existing upload/EDA/metrics/report flows had to keep working unchanged, and orchestration had to use the existing `celery_app.py` instead of introducing a new job system

**What:**
1. `backend/app/core/pipeline.py`: explicit `STAGE_ORDER` / `STAGE_DEPENDENCIES` DAG (`upload -> profile -> clean -> validate -> compute`; `compute -> charts -> narrative`; `compute -> forecast`; `charts + narrative + forecast -> report`), stage runners, per-stage state persistence to `<JOBS_DIR>/pipeline_<job_id>.json`, and `run_pipeline(..., force=False)` resume/idempotent execution plus Celery task `app.core.pipeline.run_job_pipeline`
2. `backend/app/celery_app.py`, `backend/app/routers/pipeline.py`, `backend/app/main.py`: included `app.core.pipeline` and routed `app.core.pipeline.*` to the `pipeline` queue; `POST /pipeline/jobs/{job_id}/run` dispatches via Celery (eager mode returns the completed state, broker mode returns `queued` + `task_id`), `POST /pipeline/jobs/{job_id}/resume` aliases run, `GET /pipeline/jobs/{job_id}` returns persisted state or `not_started` with the DAG metadata
3. `backend/app/core/job_manager_file.py` (`save_job_report`) and `backend/tests/test_pipeline.py`: report stage metadata lives top-level on the job; 4 self-eval tests cover full DAG outputs, cache/idempotency/force, model/data key invalidation, failure resume and API/Celery wiring

**How:**
1. Cache key is `sha256(stage | data_fingerprint | rules_hash | model_version)[:24]`; `data_fingerprint` hashes canonical job data JSON, `rules_hash` hashes the loaded ruleset, and `model_version` defaults to the configured provider:model (overridable per run). A stage is reused only when the prior state entry is `completed` with the same cache key; data/rules/model changes recompute, failed/blocked stages rerun, and `force=True` ignores all prior entries
2. State is saved after every stage in a separate small `pipeline_<job_id>.json` (not inside the potentially 22 MB job JSON), so partial runs survive restarts and the job file is only rewritten for real outputs; each completed stage stores status, cache key, duration, attempts, output summary and timestamps; downstream stages are marked `blocked` when an upstream dependency is not completed
3. Stages reuse existing core functions instead of duplicating logic: profile calls `build_dq_report` + `save_job_dq`; clean calls `prepare_engine`; validate calls the post-cleaning gates and blocks compute on failure; compute calls `compute_metrics` + `save_job_metrics`; charts/narrative/forecast read the shared report; report builds structured output, exports `.json/.md/.pdf` + SVG assets to `<JOBS_DIR>/reports/<job_id>` and saves metadata via `save_job_report`. API validates the job and ruleset before dispatch (404 missing job/ruleset, 422 invalid ruleset)

**Verified:**
- `backend/.venv/Scripts/python.exe -m unittest discover -s tests -p test_pipeline.py -v`: 4 tests OK (synthetic 7-table job: 9/9 stages completed with 5/5 validation gates, 11 charts, narrative 9 sections, report artifacts exist; second run all 9 cached with `compute_metrics` patched to fail and identical outputs; `force=True` re-runs all with attempts=2; model change and data change invalidate all keys; simulated forecast failure persisted 7 completed stages + failed forecast + blocked report, resume reused 7 cached stages, retried forecast attempt 2 and completed report; API endpoints + Celery eager/queued wiring and queue route)
- `test_validation.py` 3 tests OK and `test_metrics_engine.py` 9 tests OK after adding the public `prepare_engine` helper (synthetic and benchmark validation gates pass, all 489 non-DQ metric values/traces unchanged)
- Celery task `app.core.pipeline.run_job_pipeline` is registered in `celery_app.tasks` and routed to queue `pipeline`; default eager mode keeps local/dev synchronous behavior while non-eager returns `{"status": "queued", "task_id": ...}`

---

## Change 61 - Post-cleaning validation gates before metric computation

**Why:**
1. Metrics were computed directly from raw tables with cleaning embedded inside the metric engine, so there was no explicit checkpoint asserting that invalid dates were dropped and orphan keys were handled before revenue/cohort math ran
2. A row-count or revenue-component mismatch between cleaned orders/items and monthly aggregates could silently corrupt downstream forecasts/reports; assertions make the contract explicit and fail fast
3. Validation had to run on the canonical prepared frames without breaking existing metric values or accepting dirty data as valid

**What:**
1. `backend/app/core/validation.py`: `run_validation_gates(tables=None, ruleset=..., engine=None)` returning a JSON report with 5 gates (`no_invalid_dates`, `no_orphan_fk_in_customer_metrics`, `revenue_reconciliation`, `unique_order_ids`, `valid_line_items`), plus `assert_validation_gates` raising `ValidationGateError` with the report
2. `backend/app/core/metric_engine.py`: public `prepare_engine(tables, ruleset)` helper returning the cleaned/prepared `_Engine` without running metric sections; `compute_metrics` now uses it so gates and metrics share identical cleaning
3. `backend/app/core/pipeline.py` validate stage runs the gates after `clean` and before `compute` (stores report, blocks compute when failed); `backend/tests/test_validation.py` adds 3 tests including dirty-data failure fixtures

**How:**
1. Gates inspect the prepared engine frames rather than raw CSVs: cleaned orders/items must have zero invalid `order_dt`; every non-orphan `customer_mapped` must be in `valid_customer_ids` and no orphan id may leak into that scope (orphan orders remain in revenue with `is_orphan=True`); completed orders' monthly count sum must equal completed order count and `item_rev_usd + shipping_usd - revenue_usd` max absolute diff must be <= $0.011; order ids must be unique; valid line items must have positive qty/price and 0-100 discount
2. Report shape: version `v1`, ruleset name, timestamps, `passed`, per-gate `{id, passed, details}` with auditable counts, and summary `{total, passed, failed}`; policy string documents that orphan orders stay in revenue but are excluded from customer metrics; `ValidationGateError` carries `.report` so the pipeline persists the failed report on the validate stage
3. On the benchmark prepared frames gates pass: 43,991 cleaned orders / 83,589 items with 0 invalid dates; 528 orphan orders excluded from customer scope (1.2%) with 0 leaked/missing non-orphan customer ids; 36,808 completed orders = 36,808 summed monthly orders, 69,806 completed item lines, $0.00 component diff, revenue $7,897,329.42; 0 duplicate ids; 0 invalid line items

**Verified:**
- `backend/.venv/Scripts/python.exe -m unittest discover -s tests -p test_validation.py -v`: 3 tests OK (synthetic fixture 5/5 gates pass; benchmark 7 CSVs 5/5 gates pass with counts above; dirty fake engine with duplicate ids, invalid dates, leaked/missing orphan customers, mismatched revenue components and invalid items fails all 5 gates with exact detail counts and `ValidationGateError` lists every failed gate)
- Pipeline integration: failed validation blocks compute in the DAG and persists the gate report; passing synthetic run reaches compute/charts/narrative/forecast/report with validate output `{total: 5, passed: 5, failed: 0}`
- Regression: `test_metrics_engine.py` 9 tests OK and `test_pipeline.py` 4 tests OK after extracting `prepare_engine` (no metric value or trace changes)
---

## Change 62 - Observability summary endpoint and dependency-free dashboard

**Why:**
1. Latency/tokens/cost/error signals existed in separate places (LangSmith spans, pipeline state files and the LLM reliability tracker) with no single local summary to inspect during development or operations
2. Operators need per-stage latency and error rates for both pipeline stages and LLM calls, plus token/cost/cache/fallback visibility to spot outages, regressions and budget burn
3. The addition had to stay small and dependency-free, leaving existing LangSmith spans and APIs unchanged while exposing a summary endpoint/dashboard

**What:**
1. `backend/app/core/observability.py`: thread-safe tracker with `record_stage`, `record_pipeline_run`, `reset_observability`, `get_observability_summary` (combines pipeline stage stats with `get_llm_stats`) and `render_dashboard_html` (plain HTML/CSS, no JS or external assets)
2. `backend/app/core/pipeline.py`: records each stage execution, cache hit, blocked skip and pipeline run into observability alongside the existing persisted pipeline state
3. `backend/app/routers/observability.py`, `backend/app/main.py`, `backend/tests/test_observability.py`: `GET /observability/summary` JSON, `GET /observability/dashboard` HTML, and 3 self-eval tests

**How:**
1. Per-stage stats track runs/completed/failed/blocked/cache_hits/total_ms/max_ms/last_ms/last_status; `avg_ms` and `error_rate` are computed on read. Cached skips increment `cache_hits` only (do not inflate latency or run counts); blocked skips record status without duration; recent events are capped at 50 and pipeline runs at 20; summary totals merge stage runs/errors/error rate/total ms with LLM requests/provider calls/errors/error rate/tokens/cost
2. LLM metrics reuse the reliability tracker's `by_stage` entries (requests, provider calls, errors, cache hits, input/output tokens, cost, average latency, error rate) plus provider/error-class breakdowns; the HTML dashboard renders summary cards and three tables (pipeline stages, LLM by stage, recent pipeline runs) with `html.escape` and no external dependencies
3. Pipeline records after every persisted stage entry (completed/failed/blocked/cached) and records a run-level summary with duration, completed/cached stage counts and model version; `reset_observability` isolates tests; endpoints are mounted at `/observability/summary` and `/observability/dashboard`

**Verified:**
- `backend/.venv/Scripts/python.exe -m unittest discover -s tests -p test_observability.py -v`: 3 tests OK (9 synthetic stages runs=1 completed=1 error_rate 0 with avg/max latency; second run cache_hits=1 and runs stay 1; fake LLM calls show requests 2, provider calls 3, errors 1, fallbacks 1, tokens 500, cost > 0 with per-stage dq explanation 1/0/1 and chat reply 1/1/2 error_rate 0.5; failed forecast records failed=1, error_rate 1, blocked report=1 and event error text; summary JSON and dashboard HTML contain stages, LLM stage names, job id and cost/error labels)
- Full backend suite: 85 tests OK (~90s: 63 existing + anomaly 7 + LLM reliability 5 + pipeline 4 + validation 3 + observability 3)
- Live benchmark eval: 576/587 (0.9813) unchanged; report 99,499-byte JSON, 14.5 KB Markdown, 144,599-byte 10-page PDF, 11 SVG charts with anomaly detector table present; full benchmark DAG via Celery task in a temp jobs dir: all 9 stages completed in 12.71s (profile 3.65s, clean 1.56s, validate 0.09s 5/5 gates, compute 4.28s, charts 0.31s, narrative 0.0001s, forecast 0.0001s, report 2.16s), resumed with all stages cached in 0.83s; observability showed runs=1 and cache_hits=1 per stage
---

## Change 63 - DuckDB/Postgres persisted table storage, Parquet intermediates and jobs retention cleanup

**Why:**
1. Every upload saved the full tabular data inside `<JOBS_DIR>/<job_id>.json` (benchmark payload ~10.4 MB JSON), so status/metadata updates rewrote huge files and job storage could not scale
2. Large tables belong in an analytical store (DuckDB locally or Postgres/SQL in production), while pipeline intermediates (cleaned frames) belong in columnar Parquet files
3. `jobs_data` had no lifecycle management, so old job JSON, tables, Parquet intermediates and report artifacts accumulated forever

**What:**
1. `backend/app/core/storage.py`: `DuckDBBackend` (native DuckDB tables + `job_table_index` catalog in `jobs_data/catalog.duckdb`, Parquet fallback for unusual dtypes), `SQLBackend` for Postgres/SQLAlchemy (`JOBS_STORAGE_BACKEND=postgres`, `JOBS_STORAGE_SQL_URL`/`DATABASE_URL`), native DuckDB Parquet writer `_write_parquet`, `persist_job_payload` / `hydrate_job_payload`, `save_intermediates`, `storage_stats`, `cleanup_expired_jobs`
2. `backend/app/core/job_manager_file.py`: `save_job_data` persists tables through storage and writes only small stub JSON markers; public `get_job`/`get_job_data` transparently hydrate the original `job["data"]` shape while metadata/status/trace/DQ/metrics/report writes use raw (`hydrate=False`) loads so large tables are never re-embedded; `JOBS_DIR` now respects `settings.JOBS_DATA_DIR`
3. `backend/app/core/config.py`, `backend/.env.example`, `backend/requirements.txt`, `backend/app/routers/storage.py`, `backend/app/main.py`, `backend/app/core/pipeline.py`, `backend/tests/test_storage.py`: storage/retention settings (`JOBS_STORAGE_BACKEND`, `JOBS_STORAGE_SQL_URL`, `JOBS_RETENTION_DAYS`), DuckDB + pytest pins, `GET /storage/stats`, `POST /storage/cleanup`, clean-stage Parquet intermediates (`intermediates/<job>/clean/{orders,items,tickets}.parquet`), and 7 self-eval tests

**How:**
1. `persist_job_payload` extracts primary/legacy data and non-primary registry tables, writes DataFrames to DuckDB tables named `jobdata_<hash>` (or SQL tables via `DataFrame.to_sql`) keyed by `(job_id, table_key)`, and replaces payload table data with `{"__table_storage__": {key, rows, columns, backend}}`; non-table keys and registry metadata stay in JSON, and hydration loads each marker back into the exact original dict-of-lists structure. JSON backend (`JOBS_STORAGE_BACKEND=json`) remains as a fallback
2. Intermediates are written as Parquet using DuckDB `COPY (SELECT * FROM _frame) TO ... (FORMAT PARQUET)` (no PyArrow dependency; PyArrow 27 was incompatible with pinned NumPy 1.26); `cleanup_expired_jobs` uses job JSON mtime against `JOBS_RETENTION_DAYS` (0 disables), removes expired job JSON, linked analysis JSON, pipeline state, reports/intermediates/datasets dirs, orphan old artifact dirs and backend tables, supports `dry_run`, and returns deleted counts/paths
3. Storage operations should preserve prior APIs: `test_sandbox` byte-for-byte data comparison, DQ/metrics/report hydration, multi-table registry/progress saves and legacy payloads all keep working; storage routers expose stats/cleanup for operations; DuckDB table writes/reads are guard-railed by a process lock and each operation closes its connection

**Verified:**
- `backend/.venv/Scripts/python.exe -m unittest discover -s tests -p test_storage.py -v`: 7 tests OK (DuckDB roundtrip preserves synthetic payload JSON and markers; status/relationship writes keep small JSON; legacy single-table roundtrip and JSON fallback; Parquet intermediates readable through DuckDB with exact rows/columns; SQL/Postgres backend roundtrip + cleanup dropping 7 SQL tables; retention cleanup dry-run/disabled/real with job+analysis+pipeline+report+intermediate removal keeping fresh job/tables; storage API stats/cleanup)
- Benchmark Harbor & Hearth storage smoke: payload JSON 10,390,279 bytes -> job JSON 7,620 bytes (1364x smaller); save 2.07s, hydrate 2.30s, catalog 5.26 MB with 7 persisted tables and hydrated row counts/columns matching
- Regression checks: `test_multi_table.py` 13 tests OK, `test_dq_engine.py` 7 tests OK, `test_sandbox.py` 8 tests OK, `test_pipeline.py` 4 tests OK (Parquet intermediate stage included)
---

## Change 64 - Frontend multi-table relationship builder, DQ review table, rules editor, eval dashboard and report preview

**Why:**
1. The backend now produces relationships, DQ findings, rulesets, eval runs and analyst reports, but the React app only exposed single-flow upload/analysis views and could not review or operate those artifacts
2. Users needed to confirm/reject inferred relationships and add manual links, accept/reject DQ findings, edit validated metric rules, inspect benchmark scores per section, and preview/export the structured report
3. Existing analysis workspace behavior had to stay intact while adding new tabs/pages and API clients, and the frontend build had to remain TypeScript-clean

**What:**
1. Backend support: DQ decisions persisted independently from the deterministic report (`PUT /dq/jobs/{job_id}/decisions`, `GET /dq/jobs/{job_id}` returns `decisions`, `save_job_dq_decisions`), validated ruleset save (`PUT /metrics/rulesets/{name}` via `validate_ruleset_data` + atomic `save_ruleset`), eval results API (`GET /evals/runs`, `GET /evals/runs/{run_id}` in `core/eval_results.py` + `routers/evals.py`), and `job_id` added to `GET /analyze/{analysis_id}`
2. New React API clients (`api/dq.ts`, `api/rules.ts`, `api/evals.ts`, `api/reports.ts`) and UI: `components/dq/DqFindingsPanel.tsx` (findings table with Accept/Reject persistence and AI explanation), `pages/RulesEditor.tsx` (ruleset select, JSON editor, reset/save with validation errors), `pages/EvalsDashboard.tsx` (recent runs, overall progress, per-section/per-kind score bars, comparison delta/improvements/regressions), `pages/ReportPreview.tsx` (job report preview with formatted tables, authenticated chart blobs, Markdown/PDF downloads)
3. Wiring: routes `/rules`, `/evals`, `/reports` in `App.tsx`; navbar links; `Upload.tsx` relationship builder now has Accept/Reject buttons, row reasoning and a custom relationship builder (from/to table+column selects, duplicate/self-link validation); `AnalysisWorkspace.tsx` gains a Data Quality tab and Report Preview link

**How:**
1. DQ decisions are stored top-level as `job["dq_decisions"]` keyed by finding index with values `pending|accepted|rejected`; the endpoint validates every index against `len(report["issues"])` and every value, leaving the cached DQ report untouched; frontend keeps optimistic UI state and reverts/toasts on save failure
2. Rules editor loads `GET /metrics/rulesets/{name}` into a monospace JSON textarea; saving parses JSON client-side, sends `{rules}` to the validated PUT endpoint, which checks all 18 required sections and non-empty name/version, atomically writes YAML/JSON under `app/rules/`, reloads it and returns the saved detail. Eval dashboard reads only summarized run JSON from `evals/results` newest-first, tolerates corrupt files, and never exposes arbitrary paths (safe run-id regex, 404 missing, 422 invalid)
3. Report preview fetches structured report JSON and renders paragraph/bullet/table/chart blocks with backend formatting rules; charts are fetched as authenticated blob SVGs and converted to object URLs (so protected endpoints work with `<img>`), then revoked on cleanup; PDF/Markdown downloads use authenticated blob responses and anchor downloads. Relationship builder keeps inferred relationships editable as before and adds manual rows with confidence 1.0 (`Added manually`) before sending the full decision list to the existing `PUT /upload/jobs/{id}/relationships`

**Verified:**
- Frontend: `npx tsc --noEmit -p tsconfig.app.json` exit 0; `npm run build` succeeded (1859 modules transformed, Vite production bundle generated)
- `backend/.venv/Scripts/python.exe -m unittest discover -s tests -p test_frontend_api.py -v`: 3 tests OK (DQ accept/reject persistence + invalid index/value 422 + 404; rules list/save/reload/bulk_threshold update + missing section 422 + invalid name 422 + built-in rules unchanged; eval runs newest-first listing, per-section scores/comparison summary, detail endpoint, corrupt files ignored, invalid/missing run handling)
- End-to-end UI flow covered by existing report/dq/metrics tests: report JSON/Markdown/PDF/chart endpoints already validated in report builder tests; relation update endpoint validated by multi-table tests
---

## Change 65 - Auth coverage audit: every endpoint requires a user and resources are user-scoped

**Why:**
1. Only `/analyze/{id}` GET/chat, `/auth/me` and `/status/analyses` required `Depends(get_current_user)`; upload, DQ, metrics, reports, forecast, anomalies, pipeline, storage, evals, observability, connect, charts, dashboard, export and insights were callable without a token
2. Job/analysis records had no ownership check on most endpoints, so any caller (or any authenticated user) could read or mutate another user's data, rulesets, reports or artifacts
3. The audit needed to close these gaps without breaking existing flows: uploads/analyses create owner ids, legacy unowned records stay usable by authenticated users, and tests/client requests must continue to work with auth

**What:**
1. `backend/app/core/security.py`: `current_user_key(token_data)` (canonical `auth_<user_id>` owner) and `ensure_record_access(record, token_data)` returning HTTP 403 for other owners while allowing legacy unowned records; `create_job(job_id, user_id=...)` in `job_manager_file.py` stores owner; `get_job_meta` added for fast status/ACL checks without hydrating tables
2. All routers now require `Depends(get_current_user)` on every non-public endpoint: upload (POST `/upload`, `/multi`, schema, relationships), analyze (`POST`, approve-cleaning), charts, dashboard, export, insights, connect, dq, metrics (rulesets + job endpoints), reports, forecast, anomalies, pipeline, observability, storage, evals and status (job/analysis status); upload stores owner, analyze derives owner from token (ignores spoofed `request.user_id`), and job/analysis endpoints call `ensure_record_access` before any work
3. `data-weaver-ai` frontend already sends the Bearer token through its axios interceptor (including report chart/download blobs); tests updated with auth dependency overrides, plus `backend/tests/test_auth_coverage.py` route-audit and ownership tests; `/auth/signup`, `/auth/login` and `/health` remain public

**How:**
1. Auth dependency audit: `test_auth_coverage.py` walks every FastAPI `APIRoute` in `app.main.app` recursively through `dependant.dependencies` and asserts `get_current_user` is required, allowing only `/auth/signup`, `/auth/login`, `/health`, OpenAPI/docs paths (>30 routes checked, 0 unprotected)
2. Ownership model: new jobs created via upload store `user_id = auth_<jwt user id>`; analyses store the token-derived owner regardless of client-supplied `user_id`; `ensure_record_access` accepts owner ids `auth_<id>`, raw `<id>` or `email_<email>` for legacy compatibility and raises 403 otherwise. Upload/relationship/schema/DQ/metrics/report/forecast/anomaly/pipeline/status endpoints fetch the job/analysis and check ownership before doing expensive compute or revealing data
3. Status list endpoint now uses `jm.JOBS_DIR` (instead of hard-coded `./jobs_data`) and filters by `current_user_key`; storage/observability/evals/ruleset endpoints are auth-gated shared operations; tests override `get_current_user` for in-process ASGI clients, while real requests without a token return 401 and cross-user requests return 403

**Verified:**
- `backend/.venv/Scripts/python.exe -m unittest discover -s tests -p test_auth_coverage.py -v`: 2 tests OK (route audit: every non-public route requires auth; full cross-user test: upload creates owned job for A, missing token returns 401 on upload/metrics/observability/storage/evals/rulesets/connect, B receives 403 on 13 job endpoints and 13 analysis endpoints, A receives 200, `/status/analyses` returns only own analyses, spoofed `request.user_id` on `POST /analyze` still stores owner `auth_user-a`)
- Updated existing API tests with auth overrides: `test_dq_engine.py` 7 OK, `test_multi_table.py` 13 OK, `test_metrics_engine.py` 9 OK, `test_frontend_api.py` 3 OK
- Public surface intentionally limited to signup/login, `/health` and API docs; frontend axios interceptor already attaches `Authorization: Bearer` for all API calls including report preview chart/downloads
---

## Change 66 - Pytest/CI suite with deterministic canonical-rule tests and nightly end-to-end eval

**Why:**
1. Benchmark checks lived in unittest modules and ad-hoc scripts, so there was no single `pytest` entrypoint, no canonical-rule test set covering every business rule explicitly, and no CI workflow guarding changes
2. Regressions needed automatic push/PR checks (backend tests plus frontend typecheck/build) and a scheduled nightly end-to-end Harbor & Hearth run that fails when the score drops below a threshold
3. The deterministic rule tests had to run offline without LLM/network credentials and stay fast enough for CI while still checking the real benchmark dataset parity

**What:**
1. `pytest.ini`, `backend/tests/conftest.py`, `backend/tests/test_canonical_rules.py`: root pytest configuration (testpaths, pythonpath), offline session fixtures (`synthetic_tables`, `benchmark_frames`), and 18 deterministic tests covering customer dedupe/earliest valid date/tie id, order dedupe/invalid dates, item validation/blank discount, status/return scope, order-month FX/blank currency/net revenue formula, reusable bulk threshold, new-customer CAC/LTV12/payback, retention/churn cutoff, promotions/discount buckets, products/margins/returns/launches, support SLA/CSAT/ticket rate, anomaly spend spike/adjustments/bulk/return rates/detector, forecast reference/simple YoY/acceptance/timeseries, traceability/rules hash, ruleset/DQ validation, benchmark 489-leaf parity + validation gates, and eval result/min-score behavior
2. `evals/runner.py`: `--min-score` CLI gate that exits non-zero when the overall score is below the threshold (text and `--json` output modes), with pytest coverage for pass/fail/default
3. `.github/workflows/ci.yml`, `.github/workflows/nightly-eval.yml`, `backend/requirements.txt`, `README.md`: CI runs pytest + frontend `tsc` + Vite build on push/PR; nightly workflow (cron `0 2 * * *` + manual dispatch) runs end-to-end eval with report export, score gate `0.95`, and artifact upload; pytest/pytest-asyncio pinned; testing/CI commands documented

**How:**
1. `conftest.py` sets `LANGSMITH_TRACING=false`/`LANGCHAIN_TRACING_V2=false` before app imports, adds repo root/backend/tests to `sys.path`, and exposes reusable fixtures; canonical tests exercise `prepare_engine`, `compute_metrics`, `run_dq`, anomaly/forecast modules and validation gates directly (no server, LLM, or network); the benchmark test compares all 489 non-DQ answer-key leaves with the same tolerance used by the eval harness and asserts validation gates pass 5/5
2. Pytest root config discovers both existing unittest classes and new pytest-style functions (`testpaths=backend/tests`, `pythonpath=. backend backend/tests`), so `pytest` from the repo root runs the entire suite uniformly. The CI workflow has separate `backend-pytest` (Python 3.11, pip cache) and `frontend-build` (Node 20, `npm ci`, `tsc --noEmit`, `npm run build`) jobs
3. Nightly workflow runs `python -m evals --tag nightly --out-dir evals/results --report-dir evals/reports --min-score 0.95 | tee nightly_eval.log`, then uploads results, report artifacts and log with 14-day retention; `--min-score` compares `summary.overall.score` and returns 1 (printing `threshold failed`) below threshold, leaving default behavior unchanged when omitted

**Verified:**
- `python -m pytest` from repo root: **115 passed + 18 subtests** in 188.19s (all existing unittest tests across storage/frontend/auth/pipeline/report/evals/etc plus 18 new canonical-rule tests), only 2 pre-existing Pydantic/SQLAlchemy deprecation warnings
- `python -m pytest backend/tests/test_canonical_rules.py`: 18 passed in 20.5s, including benchmark answer-key parity (0 diffs) and validation gates 5/5
- `python -m evals --tag nightly-gate --no-save --no-compare --min-score 0.95`: 576/587 (0.9813), exit 0; mocked low-score `main()` returns 1; frontend `npx tsc --noEmit` + `npm run build` succeed with the new pages

---

## Change 67 - Fix backend CI: dependency resolution conflict and POSIX sandbox memory cap

**Why:**
1. The ackend-pytest GitHub Actions job failed on every push during "Install backend dependencies" because 
equirements.txt pinned langsmith==0.18.0 together with langchain==0.2.16, and langchain requires langsmith>=0.1.17,<0.2.0 (0.18.0 sorts above 0.2.0), making fresh dependency resolution impossible even though the local venv had been built incrementally
2. After fixing resolution, CI reached pytest and hit one Linux-only failure in 	est_timeout_and_memory_caps: the sandbox applied POSIX RLIMIT_AS before importing pandas/numpy, so the 256 MB virtual address-space cap broke those imports and returned a generic exit-code error instead of the memory-limit message
3. Both CI jobs needed to pass and the sandbox memory protection had to work the same on Windows and Linux without weakening or skipping the test

**What:**
1. ackend/requirements.txt: removed the unused langchain, langchain-community and langchain-anthropic pins (no backend or eval code imports LangChain; tracing uses langsmith directly), keeping langsmith==0.18.0 and all other pins unchanged
2. ackend/app/core/sandbox_runner.py: on POSIX, _apply_memory_limit now adds the process's current virtual size (from /proc/self/statm) to the requested budget and is applied after trusted pandas/numpy/stdlib imports, just before untrusted code runs; Windows Job Object limits still apply before imports; the parent's fallback memory-error detection also recognizes "cannot allocate memory", "unable to allocate", "out of memory" and SIGKILL (
eturncode == -9)
3. WORK_LOG.md: documented the CI diagnosis and fix as Change 67

**How:**
1. Reproduced the resolver conflict locally with pip install --dry-run --ignore-installed -r backend/requirements.txt; removing the three unused LangChain lines made the dry-run resolve cleanly with langsmith==0.18.0
2. Read the failed GitHub Actions job log through the GitHub API (no gh CLI installed): failure 1 was requirements resolution (exit during install), failure 2 was 	est_sandbox.py::test_timeout_and_memory_caps on Ubuntu expecting "memory limit of 256 MB" but receiving "Execution failed in the sandbox (exit code 1)"; fixed the limit placement and parent detection, then verified locally
3. Pushed commits 6909d50 (requirements) and 5cfb830 (sandbox) and monitored the GitHub check runs until both ackend-pytest and rontend-build completed successfully

**Verified:**
- python -m pytest backend/tests/test_sandbox.py: 8 passed
- pip install --dry-run --ignore-installed -r backend/requirements.txt: exit 0 (no resolution conflict)
- GitHub Actions CI on 5cfb830: ackend-pytest success and rontend-build success (all checks green)

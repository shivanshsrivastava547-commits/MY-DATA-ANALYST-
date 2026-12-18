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


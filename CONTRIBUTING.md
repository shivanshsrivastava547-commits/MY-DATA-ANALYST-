# Contributing

Thanks for improving Data Analytics Agent.

## Workflow

1. Create a branch from `main`.
2. Make focused changes that keep existing single-file, multi-table, DQ, metrics, sandbox, eval and report behavior intact.
3. Add or update tests for functional changes.
4. Run the checks below.
5. Log functional changes in `WORK_LOG.md` as a new `## Change N - ...` entry with **Why / What / How** (three points each) and a **Verified:** list.
6. Open a pull request (or push to `main` when working directly on the project).

## Checks

From the repository root:

```powershell
.\backend\.venv\Scripts\python.exe -m pytest
```

For frontend changes:

```powershell
cd data-weaver-ai
npx tsc --noEmit -p tsconfig.app.json
npm run build
```

## Guidelines

- Keep changes minimal and consistent with existing patterns.
- Never commit secrets, `.env` files, local databases (`data.db`) or runtime artifacts (`backend/jobs_data/`).
- Do not commit generated eval outputs or frontend build output.
- Update documentation when behavior, configuration or setup steps change.
- Keep deterministic tests offline: no network, LLM calls or external services.

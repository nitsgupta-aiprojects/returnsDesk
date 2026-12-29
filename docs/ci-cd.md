# CI/CD — GitHub Actions + Render

## Flow

```text
PR → GitHub Actions (smoke → day3 → golden merge gate + web smoke)
   → merge to `main` (branch protection requires green CI)
   → Render deploys `main` when CI checks pass (`autoDeployTrigger: checksPass`)
```

Evals gate **agent** changes. Render only builds and runs `web/app.py`; it does not run the Golden Set.

## GitHub Actions (in repo)

| Workflow | Triggers | Blocks merge? |
|----------|----------|---------------|
| [`.github/workflows/ci.yml`](../.github/workflows/ci.yml) | PR + push to `main` | **Yes** (once branch protection is on) |
| [`.github/workflows/held-out-report.yml`](../.github/workflows/held-out-report.yml) | Weekly Sun + manual | No (artifact only) |

### CI jobs

1. **Smoke** — `python evals/run_smoke.py` (10 cases + 2 timeout/idempotency tests)
2. **Day 3 regression** — `python evals/run_day3_checks.py`
3. **Golden Set + merge gate** — `python evals/run_full_eval.py --baseline evals/results_v1.json`
4. **Web smoke** — `/api/health`, `/`, `/design/evals` (parallel, no job dependency)

When you **intentionally** change agent behaviour and pass rate improves, update `evals/results_v1.json` in the same PR so the merge gate baseline stays honest.

## One-time: GitHub CLI

Use the GitHub account that **owns** `nitsgupta-aiprojects/returnsDesk`:

```powershell
gh auth login
gh auth switch -u <owner-username>
gh auth status
```

## One-time: branch protection on `main`

Requires **admin** on `nitsgupta-aiprojects/returnsDesk`.

**UI:** Settings → Branches → Add rule → branch `main` → enable **Require status checks before merging** and select:

- `Smoke (10 + safety)`
- `Day 3 regression`
- `Golden Set (30) + merge gate`
- `Web health smoke`

Optionally: **Require a pull request before merging**, **Do not allow bypassing**.

After the first CI run on `main`, check names in the PR checks tab — adjust if GitHub displays slightly different labels.

## Render CLI (logs and deploys)

On Windows, install from [render-oss/cli releases](https://github.com/render-oss/cli/releases) (e.g. `cli_*_windows_amd64.zip`) and run `%LOCALAPPDATA%\render-cli\render.exe`. Then:

```powershell
render login
render services
render logs -r <service-id> --tail
```

`render login` opens a browser; the agent cannot complete that step for you.

## Render (deploy after CI)

Connect Render to the same GitHub account and repo. Confirm:

1. **Dashboard** → **returnsdesk** web service → **Settings**
2. **Branch:** `main`
3. **Auto-Deploy:** deploy when **checks pass** on `main` (Blueprint: `autoDeployTrigger: checksPass`)
4. **Plan:** Starter (paid — no free-tier cold start)
5. **Build command:** `pip install -r requirements.txt`
6. **Start command:** `python web/app.py`
7. **Health check path:** `/api/health`

Blueprint [`render.yaml`](../render.yaml) sets `branch: main`, `plan: starter`, and `autoDeployTrigger: checksPass`.

### LLM environment variables (dashboard)

[`render.yaml`](../render.yaml) declares these with `sync: false` so Blueprint creation prompts for values:

- `OPENROUTER_API_KEY`, `GEMINI_API_KEY`
- `RETURNS_DESK_FAST_MODEL`, `RETURNS_DESK_HEAVY_MODEL`
- `GEMINI_FAST_MODEL`, `GEMINI_HEAVY_MODEL`

**Important:** On an **existing** Blueprint, Render **ignores** `sync: false` updates — add or rotate these in the **Render Dashboard → Environment** manually. Removing all six disables live AI (`/api/health` → `mode: deterministic`).

No GitHub Actions secret is required for Render deploy when using Render’s GitHub app. CI and deploy are **linked**: merges to `main` deploy only after the four CI checks pass.

### Cron (mock data reset)

The same blueprint defines **returnsdesk-daily-reset** cron. It calls `POST /api/cron/reset-demo` on the web service over Render’s **private network** (`RESET_BASE_URL` from `fromService` **`hostport`**, not `host`). Ensure cron and web are in the **same region** and the cron job shows successful runs after deploy.

## Access needed for releases

| System | What to configure | Why |
|--------|-------------------|-----|
| **GitHub** | `gh` as repo owner; branch protection on `main` | CI gates |
| **Render** | Auto-deploy on `main` | Live demo |
| **Render env** | Six LLM variables (see above) + OpenRouter spend limit | Live AI chat on https://returnsdesk.onrender.com |
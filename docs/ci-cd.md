# CI/CD — GitHub Actions + Render

## Flow

```text
PR → GitHub Actions (smoke → day3 → golden merge gate + web smoke)
   → merge to `main` (branch protection requires green CI)
   → Render auto-deploys `main` (native GitHub integration)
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

## Render (auto-deploy)

Connect Render to the same GitHub account and repo. Confirm:

1. **Dashboard** → **returnsdesk** web service → **Settings**
2. **Branch:** `main`
3. **Auto-Deploy:** `Yes` (deploy on every push to `main`)
4. **Build command:** `pip install -r requirements.txt`
5. **Start command:** `python web/app.py`
6. **Health check path:** `/api/health`

Blueprint [`render.yaml`](../render.yaml) sets `branch: main` and deploy settings.

No GitHub Actions secret is required for Render deploy when using Render’s GitHub app. CI and deploy are **decoupled**: CI on PR/merge, Render deploys after push to `main`.

### Cron (mock data reset)

The same blueprint defines **returnsdesk-daily-reset** cron. Ensure it is deployed and shows successful runs after the web service URL exists.

## Access needed for releases

| System | What to configure | Why |
|--------|-------------------|-----|
| **GitHub** | `gh` as repo owner; branch protection on `main` | CI gates |
| **Render** | Auto-deploy on `main` | Live demo |
| **Optional** | LLM API keys on Render (when enabled) | Live AI chat |
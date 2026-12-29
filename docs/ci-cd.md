# CI/CD — GitHub Actions + Render

## Flow

```text
PR → GitHub Actions (smoke → day3 → golden merge gate + web smoke)
   → merge to main (branch protection requires green CI)
   → Render auto-deploys main (native GitHub integration)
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

## One-time: GitHub CLI (personal account)

`gh` on this machine may still be **company-github-user**. For repo admin tasks:

```powershell
gh auth login
# GitHub.com → HTTPS → login as nitsgupta-aiprojects (add account, do not remove company if prompted)

gh auth switch -u nitsgupta-aiprojects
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

**CLI** (after `gh auth switch -u nitsgupta-aiprojects`):

```powershell
gh api repos/nitsgupta-aiprojects/returnsDesk/branches/main/protection -X PUT `
  -f required_status_checks[strict]=true `
  -f required_status_checks[checks][]='{"context":"Smoke (10 + safety)","app_id":null}' `
  -f required_status_checks[checks][]='{"context":"Day 3 regression","app_id":null}' `
  -f required_status_checks[checks][]='{"context":"Golden Set (30) + merge gate","app_id":null}' `
  -f required_status_checks[checks][]='{"context":"Web health smoke","app_id":null}' `
  -f enforce_admins=true `
  -f required_pull_request_reviews[dismiss_stale_reviews]=false `
  -f required_pull_request_reviews[require_code_owner_reviews]=false `
  -f restrictions=null
```

After the first CI run on `main`, check names in the PR checks tab — adjust if GitHub displays slightly different labels.

## Render (auto-deploy)

You connected Render to **personal-github-user** GitHub. Confirm:

1. **Dashboard** → **returnsdesk** web service → **Settings**
2. **Branch:** `main`
3. **Auto-Deploy:** `Yes` (deploy on every push to `main`)
4. **Build command:** `pip install -r requirements.txt`
5. **Start command:** `python web/app.py`
6. **Health check path:** `/api/health`

Blueprint [`render.yaml`](../render.yaml) also sets `branch: main` and `autoDeploy: true`.

No GitHub Actions secret is required for Render deploy when using Render’s GitHub app. CI and deploy are **decoupled**: CI on PR/merge, Render deploys after push to `main`.

### Cron (mock data reset)

The same blueprint defines **returnsdesk-daily-reset** cron. Ensure it is deployed and shows successful runs after the web service URL exists.

## Access the agent needs from you

| System | What you do | Why |
|--------|-------------|-----|
| **GitHub** | `gh auth login` as **nitsgupta-aiprojects**; enable branch protection (above) | CI check names + block broken merges |
| **Render** | Confirm auto-deploy on `main` (dashboard) | Deploy only after you merge |
| **Optional** | Share Render deploy URL after first green deploy | README live badge |

The agent can push workflow files via git (personal SSH). It **cannot** enable branch protection without your personal `gh` admin session.
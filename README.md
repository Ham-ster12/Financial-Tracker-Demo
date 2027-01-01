# Meridian

Personal budget, debt, and net-worth tracker. Upload bank statements (PDF, XLSX, CSV) **or** connect your accounts directly via Plaid for on-demand live syncing of checking/savings, credit cards, loans, investments, and transactions. Includes a dedicated **50/30/20 Budget (`/budget`)** calculator and live actual-vs-target analyzer (50% Needs, 30% Wants, 20% Savings).

## Setup & Run

**Windows (Command Prompt):**
```bat
git pull
python -m venv venv
venv\Scripts\pip install -r requirements.txt
venv\Scripts\python app.py
```

**macOS / Linux:**
```bash
git pull
python3 -m venv venv
venv/bin/pip install -r requirements.txt
venv/bin/python app.py
```

Open `http://localhost:5000` (on your PC) or `http://<YOUR-PC-IP>:5000` (from your phone on the same Wi-Fi).

## Account Login & Security
- On first launch you'll be redirected to `/setup` to create a local username and password (min 8 characters).
- All pages and Plaid API endpoints require signing in, and all state-changing requests are CSRF-protected.
- Repeated failed logins are rate-limited (5 attempts per 5 minutes per IP).
- **Encrypted at rest:** every JSON file under `data/` (transactions, balances, budgets, rules, user login, Plaid config, and Plaid access tokens) is encrypted with Fernet (`AES-128-CBC + HMAC-SHA256`). Any legacy plaintext files are automatically encrypted on startup.
- **Key location:** the master key is read from `APP_SECRET_KEY` if set, otherwise stored outside the repo at `%LOCALAPPDATA%\FinancialTracker\secret.key` (Windows) or `~/.config/financial-tracker/secret.key` (macOS/Linux). An older `data/secret.key` is migrated automatically. Back up your key file if you move PCs, and keep `data/` out of git (already in `.gitignore`).
- For phone access on Windows, allow Python on **Private networks** in Windows Defender Firewall. Use only on trusted home Wi-Fi.

## Plaid Live Sync (Optional)
1. Sign up at [dashboard.plaid.com/signup](https://dashboard.plaid.com/signup). New US/CA teams receive a free **Trial plan** (up to **10 real bank logins**, with OAuth banks ready immediately — no security questionnaire until upgrading).
2. Copy your `client_id` and `secret` from **Developers → Keys** into **Account Settings (`/account`)** (or set `PLAID_CLIENT_ID`, `PLAID_SECRET`, and `PLAID_ENV` environment variables).
3. On **Debts (`/debt`)** or **Accounts (`/accounts`)**, click **Connect bank / card** (or **Connect investment-only** for brokerages without transactions).
4. Data refreshes **only when you click Refresh now**.
5. **Tip for Trial plan:** removing/disconnecting a bank does *not* free up one of the 10 Trial slots. When an OAuth bank login expires (typically after 12 months), click **Reconnect** (Update Mode) instead of Disconnect + Connect.
6. **OAuth on PC & phone:** leave Redirect URI blank for standard browsers (Chrome, Safari, Edge) — Plaid opens OAuth banks in a pop-up or tab without requiring local HTTPS. An optional `PLAID_REDIRECT_URI` pointing to `/plaid/oauth` is supported if you run behind HTTPS or inside an embedded webview.

## Development, Testing & Public Demo
- **Branches (this private repo):**
  - `dev` — active development & integration (feature PRs target `dev`).
  - `prod` — release gate for public testing (promoted from `dev` via PR).
  - `main` — stable personal branch.
- **Public companion repo:** merges into `prod` trigger `.github/workflows/sync-public.yml`, which pushes a clean snapshot (no git history, `data/`, or secrets) to `Ham-ster12/Financial-Tracker-Demo`.
  - One-time setup: add a fine-grained PAT (`Contents: Read and write` on `Financial-Tracker-Demo`) as the repo secret `PUBLIC_SYNC_TOKEN` under **Settings → Secrets and variables → Actions**.
- **Run with fake demo data** (isolated in `demo_data/`, never touches `data/`):
  ```bash
  venv/bin/python demo.py        # macOS / Linux
  # or: venv\Scripts\python demo.py   (Windows)
  ```
  Open `http://localhost:5001` and log in with `demo` / `demodemo123`.

## Tests
```bash
venv/bin/python -m unittest discover -s tests -v
```

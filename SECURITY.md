# Security & Privacy

Budget Sorter is designed around a simple principle: **your financial data belongs to you.**

## Core Promises
- **Local-first storage:** In the personal app, transactions, budgets, categories, balances, and account settings stay on your own device — not on our servers.
- **Encrypted at rest:** Every JSON file under `data/` is encrypted on disk using Fernet (`AES-128-CBC + HMAC-SHA256`), with the master key stored outside the repository (or supplied via `APP_SECRET_KEY`).
- **No ads, no trackers, no data selling:** The app does not include advertising SDKs, behavioral analytics, or third-party tracking pixels.
- **No bank login required:** You can upload PDF, XLSX, or CSV statements directly without ever sharing bank credentials or granting ongoing third-party bank access.
- **Optional Plaid live sync:** If you choose to connect Plaid, credentials are encrypted at rest and only refreshed when you explicitly click **Refresh now**. You can use the entire app without Plaid.

## Account & Web Security
- **Password hashing:** Local account passwords are stored as salted cryptographic hashes.
- **CSRF protection:** All state-changing `POST` requests require a valid per-session CSRF token.
- **Rate limiting:** Repeated failed login attempts are rate-limited per IP (5 attempts per 5 minutes).
- **Safe redirects:** Login `next=` redirects are strictly validated to same-site relative paths.
- **Session cookies:** Configured with `HttpOnly`, `SameSite=Lax`, and `Secure` (when served over HTTPS / `SESSION_COOKIE_SECURE=1`).
- **Upload validation:** Profile picture uploads are size-capped (2 MB), validated by file magic bytes (PNG, JPEG, GIF, WEBP), and served with `X-Content-Type-Options: nosniff`.

## Public Demo Isolation
The public demo (`demo.py` / `financial-tracker-demo.cloud.run`) runs in a hard-locked `DEMO_MODE`:
- Uses **100% fake generated data** in an isolated container.
- Plaid routes (`/plaid/*`) return `404` and cannot be enabled in demo mode.
- Password changes and sensitive configuration cards are disabled and hidden.

## Reporting a Vulnerability
If you find a security issue, please **do not** open a public issue with sensitive details. Open a private GitHub Security Advisory on the repository or contact the maintainer directly with reproduction steps.

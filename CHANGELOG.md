# Changelog

All notable changes to Financial Tracker – Budget Sorter are documented here.
Versioning follows [Semantic Versioning](https://semver.org/).

## [0.2.0-beta] - 2026-12-30
### Added
- **Version tracking**: Single-source `VERSION` file shown in the sidebar footer and automatically pre-filled in the demo pre-release survey link (`VERSION_HERE` → current version).
- **Pre-release survey (demo mode only)**: Subtle one-time dismissible banner + floating **Give feedback** pill backed by `SURVEY_URL`.
- **Overview UX overhaul**: Top date/calendar filter with custom date ranges, clickable stat cards (**Spent**, **Budget**, **Income**, **Transfers**), unified tabbed chart card (**By Category**, **Actual vs Budget**, smooth **Over Time** area chart), collapsible **Budgets & comparison** drill-down, **Excluded from totals** section, and **25 rows/page** searchable Transactions list.
- **Combined Overview (`/r/all`)**: Promoted **Overview** to the top of the sidebar and default post-login landing page; moved **Import & Statements** under a new **Data** section with a statement count badge.
- **Mobile-friendly Categories picker**: Touch-friendly card-pill grid with live search, selection counter, **Clear** button, and **Show empty (N)** toggle.

### Security
- Hard-disabled Plaid routes (`404`) and credentials in demo mode.
- Hardened login `next=` redirect against open-redirect vectors (including backslashes and control characters).
- Added magic-byte validation, bounded reads, and `X-Content-Type-Options: nosniff` for avatar uploads.
- Added `SESSION_COOKIE_SECURE` support and persistent sessions (`HttpOnly`, `Secure`, `SameSite=Lax`).
- Removed info-disclosure cards (`Fernet`, `APP_SECRET_KEY`, LAN IP) and password changes from `/account` in demo mode.

## [0.1.0] - 2026-12-29
- Initial release with statement upload (PDF/XLSX/CSV), auto-categorization, Plaid live sync, encrypted-at-rest storage, 50/30/20 budget analyzer, recurring bill detector, debt tracker, and accounts/net-worth overview.

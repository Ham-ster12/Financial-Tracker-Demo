import io
import json
import os
import re
import tempfile
import unittest
from unittest.mock import patch

# Ensure importing app never creates data/secret.key in the repo workspace
os.environ.setdefault("APP_SECRET_KEY", "unit-test-master-secret-key-do-not-use-in-prod")

import app as app_mod
import categories as C
import plaid_client as P
import security


def _csrf(html_bytes: bytes) -> str:
    m = re.search(rb'name=["\']?csrf_token["\']?\s+value=["\']([^"\']+)["\']', html_bytes)
    assert m, "csrf_token hidden input not found in HTML"
    return m.group(1).decode("utf-8")


class BudgetSorterPlaidTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.orig_data = C.DATA
        C.DATA = self.tmp.name
        C.RULES_FILE = os.path.join(self.tmp.name, "rules.json")
        app_mod.SESSIONS.clear()
        security._FAILED_LOGINS.clear()
        for env_key in ("PLAID_CLIENT_ID", "PLAID_SECRET", "PLAID_ENV", "PLAID_REDIRECT_URI"):
            os.environ.pop(env_key, None)
        app_mod.app.config["TESTING"] = True
        self.client = app_mod.app.test_client()

    def tearDown(self):
        C.DATA = self.orig_data
        C.RULES_FILE = os.path.join(self.orig_data, "rules.json")
        app_mod.SESSIONS.clear()
        security._FAILED_LOGINS.clear()
        self.tmp.cleanup()

    def _setup_and_login(self, username="ethan", password="StrongPassword123!"):
        r = self.client.get("/setup")
        tok = _csrf(r.data)
        r = self.client.post(
            "/setup",
            data={
                "csrf_token": tok,
                "username": username,
                "password": password,
                "confirm": password,
            },
            follow_redirects=True,
        )
        self.assertEqual(r.status_code, 200)
        return _csrf(r.data)

    def test_categories_page_and_merge_route(self):
        tok = self._setup_and_login()
        r = self.client.get("/categories")
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"Merge categories", r.data)
        self.client.post("/categories/add", data={"csrf_token": tok, "name": "Pets"})
        self.assertIn("Pets", C.load_rules())
        self.client.post("/categories/merge", data={"csrf_token": tok, "src": "Pets", "dst": "Shopping"})
        self.assertNotIn("Pets", C.load_rules())

    def test_bucket_board_endpoint(self):
        tok = self._setup_and_login()
        r = self.client.post("/budget/bucket", data={"csrf_token": tok, "cat": "Dining", "bucket": "needs"})
        self.assertEqual(r.status_code, 200)
        r = self.client.post("/budget/bucket", data={"csrf_token": tok, "cat": "Dining", "bucket": "bogus"})
        self.assertEqual(r.status_code, 400)
        html = self.client.get("/budget").data.decode()
        self.assertIn('id="bucket-board"', html)
        self.assertEqual(app_mod._read(app_mod._rule503020_file(), {})["buckets"]["Dining"], "needs")
    def test_transfer_pairs_excluded_and_undoable(self):
        tok = self._setup_and_login()
        P_ = app_mod
        P_._write(os.path.join(C.DATA, "sessions", "chk.json"), {"name": "chk", "txs": [
            {"date": "2026-02-01", "description": "Online Transfer to Sav", "amount": -500.0, "category": "Transfers"},
            {"date": "2026-02-02", "description": "CHIPOTLE", "amount": -12.0, "category": "Dining"}], "info": {}})
        P_._write(os.path.join(C.DATA, "sessions", "sav.json"), {"name": "sav", "txs": [
            {"date": "2026-02-02", "description": "Deposit", "amount": 500.0, "category": None}], "info": {}})
        P_.SESSIONS.clear()
        P_.mark_transfer_pairs()
        sav = P_._read(os.path.join(C.DATA, "sessions", "sav.json"), {})["txs"][0]
        self.assertTrue(sav["transfer_pair"])
        self.assertEqual(sav["category"], "Transfers")
        P_.NEUTRAL = P_.neutral_set()
        self.assertFalse(P_.is_income(sav))
        self.assertTrue(P_.is_spend({"amount": -12.0, "category": "Dining"}))
        self.client.post("/categories/unpair", data={"csrf_token": tok, "sid": "sav", "i": 0})
        sav = P_._read(os.path.join(C.DATA, "sessions", "sav.json"), {})["txs"][0]
        self.assertFalse(sav.get("transfer_pair"))
        P_.mark_transfer_pairs()
        self.assertFalse(P_._read(os.path.join(C.DATA, "sessions", "sav.json"), {})["txs"][0].get("transfer_pair"))

    def test_budget_pace_statuses(self):
        from datetime import date as D
        txs = [
            {"date": "2026-03-02", "description": "A", "amount": -150.0, "category": "Dining"},
            {"date": "2026-03-03", "description": "B", "amount": -120.0, "category": "Shopping"},
            {"date": "2026-03-04", "description": "C", "amount": -10.0, "category": "Groceries"},
        ]
        app_mod.NEUTRAL = set()
        p = app_mod.budget_pace(txs, {"Dining": 300, "Shopping": 100, "Groceries": 500}, D(2026, 3, 10))
        st = {r["cat"]: r["status"] for r in p["rows"]}
        self.assertEqual(st, {"Dining": "warn", "Shopping": "over", "Groceries": "ok"})
        self.assertEqual(p["rows"][0]["cat"], "Shopping")

    def test_budget_plan_remove_and_goals(self):
        tok = self._setup_and_login()
        app_mod._write(app_mod._budget_file(), {"Pets": 50, "Dining": 200})
        self.client.post("/budget/plan/remove", data={"csrf_token": tok, "cat": ["Dining", "Pets"], "remove": "Pets"})
        self.assertNotIn("Pets", app_mod._read(app_mod._budget_file(), {}))
        self.assertIn("Pets", app_mod._read(app_mod._rule503020_file(), {})["hidden"])
        self.client.post("/budget/plan/restore", data={"csrf_token": tok, "cat": "Pets"})
        self.assertNotIn("Pets", app_mod._read(app_mod._rule503020_file(), {})["hidden"])
        self.client.post("/budget/goal", data={"csrf_token": tok, "action": "add", "name": "Trip", "target": "1000", "saved": "200", "monthly": "100"})
        gid = app_mod._read(app_mod._rule503020_file(), {})["goals"][0]["id"]
        self.client.post("/budget/goal", data={"csrf_token": tok, "action": "contribute", "id": gid, "amount": "300"})
        self.assertEqual(app_mod._read(app_mod._rule503020_file(), {})["goals"][0]["saved"], 500.0)
        self.client.post("/budget/plan/save", data={"csrf_token": tok, "cat": ["Dining"], "amt": ["250"]})
        self.assertEqual(app_mod._read(app_mod._budget_file(), {})["Dining"], 250.0)
        html = self.client.get("/budget").data.decode()
        self.assertIn("Savings goals", html)
        self.assertIn("Trip", html)

    def test_recurring_detection(self):
        from datetime import date as D
        app_mod.NEUTRAL = set()
        mk = lambda d, desc, amt: {"date": d, "description": desc, "amount": amt, "category": "Subscriptions"}
        txs = [mk(f"2026-0{m}-05", "NETFLIX.COM 1234", -15.49) for m in (1, 2, 3, 4)]
        txs += [mk("2026-01-03", "RANDOM CAFE", -9.0), mk("2026-02-20", "RANDOM CAFE", -30.0), mk("2026-04-01", "RANDOM CAFE", -4.0)]
        txs += [mk(f"2025-0{m}-10", "OLD GYM", -20.0) for m in (1, 2, 3)]
        r = {x["name"][:7]: x for x in app_mod.detect_recurring(txs, today=D(2026, 4, 20))}
        self.assertIn("NETFLIX", r)
        self.assertEqual(r["NETFLIX"]["freq"], "Monthly")
        self.assertEqual(r["NETFLIX"]["next"], "2026-05-05")
        self.assertNotIn("RANDOM ", r)
        self.assertTrue(r["OLD GYM"]["stale"])
        tok = self._setup_and_login()
        self.assertEqual(self.client.get("/recurring").status_code, 200)

    def test_recurring_crud_and_variable_bill(self):
        tok = self._setup_and_login()
        app_mod._write(os.path.join(C.DATA, "sessions", "u.json"), {"name": "u", "txs": [
            {"date": "2026-01-15", "description": "SWEPCO ELECTRIC", "amount": -95.0, "category": "Utilities & Bills"},
            {"date": "2026-02-15", "description": "SWEPCO ELECTRIC", "amount": -185.0, "category": "Utilities & Bills"},
            {"date": "2026-03-15", "description": "SWEPCO ELECTRIC", "amount": -142.5, "category": "Utilities & Bills"},
        ], "info": {}})
        app_mod.SESSIONS.clear()
        html = self.client.get("/recurring").data.decode()
        self.assertIn("SWEPCO ELECTRIC", html)
        self.assertIn("Variable", html)
        self.client.post("/recurring/save", data={
            "csrf_token": tok, "name": "Water Bill", "amount": "60", "freq": "Monthly", "category": "Utilities & Bills"
        })
        html = self.client.get("/recurring").data.decode()
        self.assertIn("Water Bill", html)
        cid = app_mod._read(app_mod._recurring_custom_file(), {})["items"][0]["id"]
        self.client.post("/recurring/delete", data={"csrf_token": tok, "id": cid})
        self.assertNotIn("Water Bill", self.client.get("/recurring").data.decode())

    def test_anonymous_metrics(self):
        r = self.client.post("/t", json={"event": "demo_click"})
        self.assertEqual(r.status_code, 204)
        self.client.post("/t", json={"event": "invalid_event"})
        m = app_mod._read(app_mod._metrics_file(), {})
        self.assertEqual(m["total"]["demo_click"], 1)
        self.assertNotIn("invalid_event", m["total"])

    def test_split_and_unsplit_transaction(self):
        tok = self._setup_and_login()
        sid = "split_s1"
        app_mod._write(os.path.join(C.DATA, "sessions", f"{sid}.json"), {
            "name": "walmart.csv",
            "txs": [
                {"date": "2026-03-10", "description": "WALMART SUPERCENTER", "amount": -120.0, "category": "Groceries"},
            ],
            "info": {},
        })
        app_mod.SESSIONS.clear()

        # Mismatched sum rejected
        self.client.post(f"/r/{sid}/split", data={
            "csrf_token": tok, "i": "0",
            "categories": ["Groceries", "Entertainment"],
            "amounts": ["95.00", "10.00"],
        })
        tx = app_mod._read(os.path.join(C.DATA, "sessions", f"{sid}.json"), {})["txs"][0]
        self.assertIsNone(tx.get("splits"))

        # Valid 2-way split
        r = self.client.post(f"/r/{sid}/split", data={
            "csrf_token": tok, "i": "0",
            "categories": ["Groceries", "Entertainment"],
            "amounts": ["95.00", "25.00"],
        }, follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        html = r.data.decode("utf-8")
        self.assertIn("Split (2)", html)

        app_mod.NEUTRAL = set()
        bc = app_mod.by_cat(app_mod.get_txs(sid))
        self.assertEqual(bc["Groceries"], 95.0)
        self.assertEqual(bc["Entertainment"], 25.0)

        # Unsplit restores single category
        self.client.post(f"/r/{sid}/unsplit", data={"csrf_token": tok, "i": "0"})
        tx2 = app_mod._read(os.path.join(C.DATA, "sessions", f"{sid}.json"), {})["txs"][0]
        self.assertIsNone(tx2.get("splits"))

    def test_direct_deposit_allocator(self):
        tok = self._setup_and_login()
        app_mod._write(os.path.join(C.DATA, "sessions", "dd1.json"), {
            "name": "checking.csv",
            "txs": [
                {"date": "2026-03-01", "description": "QUICKBOOKS PAYROLL DIRECT DEP", "amount": 2000.0, "category": "Income"},
                {"date": "2026-03-15", "description": "QUICKBOOKS PAYROLL DIRECT DEP", "amount": 2000.0, "category": "Income"},
                {"date": "2026-03-16", "description": "KROGER", "amount": -150.0, "category": "Groceries"},
            ],
            "info": {},
        })
        app_mod._write(app_mod._rule503020_file(), {
            "goals": [{"id": "g1", "name": "Emergency Fund", "target": 5000, "saved": 1000, "monthly": 400}]
        })
        app_mod.SESSIONS.clear()
        html = self.client.get("/budget").data.decode("utf-8")
        self.assertIn("Direct Deposit Detected", html)
        self.assertIn("Biweekly", html)
        self.assertIn("$1000.00", html)  # 50% Needs
        self.assertIn("$600.00", html)   # 30% Wants
        self.assertIn("$400.00", html)   # 20% Savings
        self.assertIn("Emergency Fund", html)

    def test_reviewer_fixes_oauth_demo_and_landing(self):
        # 1. Landing page includes inline 50/30/20 calculator & direct demo link
        lh = self.client.get("/welcome").data.decode("utf-8")
        self.assertIn("home-calculator", lh)
        self.assertIn('href="/demo"', lh)

        # 2. Pricing clarifies Self-Hosted vs Cloud Starter
        ph = self.client.get("/pricing").data.decode("utf-8")
        self.assertIn("Cloud Starter", ph)
        self.assertIn("Run Yourself", ph)

        # 3. Google OAuth callback creates user via security.create_user without 500
        os.environ["GOOGLE_CLIENT_ID"] = "cid"
        os.environ["GOOGLE_CLIENT_SECRET"] = "csec"
        try:
            with self.client.session_transaction() as sess:
                sess["oauth_state"] = "st123"
            class _Resp:
                def __init__(self, payload):
                    self._p = json.dumps(payload).encode("utf-8")
                def read(self):
                    return self._p
                def __enter__(self):
                    return self
                def __exit__(self, *a):
                    return False
            with patch("urllib.request.urlopen", side_effect=[
                _Resp({"access_token": "tok1"}),
                _Resp({"email": "reviewer@gmail.com"}),
            ]):
                r = self.client.get("/auth/google/callback?state=st123&code=abc", follow_redirects=False)
                self.assertEqual(r.status_code, 302)
            self.assertTrue(security.has_users())
        finally:
            os.environ.pop("GOOGLE_CLIENT_ID", None)
            os.environ.pop("GOOGLE_CLIENT_SECRET", None)

        # 4. /demo-enter logs directly into demo when DEMO_MODE is True
        app_mod.app.config["DEMO_MODE"] = True
        try:
            r = self.client.get("/demo-enter", follow_redirects=False)
            self.assertEqual(r.status_code, 302)
            with self.client.session_transaction() as sess:
                self.assertEqual(sess.get("user"), "demo")
        finally:
            app_mod.app.config["DEMO_MODE"] = False

    def test_demo_redirect_and_env_badge(self):
        r = self.client.get("/demo", follow_redirects=False)
        self.assertEqual(r.status_code, 302)
        self.assertIn("financial-tracker-demo", r.location)
        tok = self._setup_and_login()
        html = self.client.get("/").data.decode("utf-8")
        self.assertIn("PRIVATE &middot; LOCAL", html)

    def test_security_headers_and_sid_validation(self):
        r = self.client.get("/setup")
        self.assertEqual(r.headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(r.headers.get("X-Frame-Options"), "DENY")
        self.assertEqual(r.headers.get("Referrer-Policy"), "strict-origin-when-cross-origin")
        self.assertIn("default-src 'self'", r.headers.get("Content-Security-Policy", ""))

        tok = self._setup_and_login()
        for bad_sid in ("../secret", "foo.bar", "a/b", ""):
            self.assertIsNone(app_mod.get_txs(bad_sid))
            with self.assertRaises(ValueError):
                app_mod.save(bad_sid)

        # Verify ProxyFix respects X-Forwarded-For when enabled
        from werkzeug.middleware.proxy_fix import ProxyFix
        orig_wsgi = app_mod.app.wsgi_app
        app_mod.app.wsgi_app = ProxyFix(orig_wsgi, x_for=1, x_proto=1, x_host=1)
        try:
            with app_mod.app.test_request_context("/", headers={"X-Forwarded-For": "203.0.113.42"}):
                pass
            # Full WSGI call through ProxyFix
            captured = {}
            with app_mod.app.request_context({"REQUEST_METHOD": "GET", "PATH_INFO": "/welcome", "HTTP_X_FORWARDED_FOR": "203.0.113.42", "wsgi.url_scheme": "http", "SERVER_NAME": "localhost", "SERVER_PORT": "5000"}):
                pass
            env = {"REQUEST_METHOD": "GET", "PATH_INFO": "/robots.txt", "HTTP_X_FORWARDED_FOR": "203.0.113.42", "REMOTE_ADDR": "10.0.0.1", "wsgi.url_scheme": "http", "SERVER_NAME": "localhost", "SERVER_PORT": "5000", "wsgi.input": io.BytesIO()}
            app_mod.app.wsgi_app(env, lambda s, h: None)
            self.assertEqual(env["REMOTE_ADDR"], "203.0.113.42")
        finally:
            app_mod.app.wsgi_app = orig_wsgi

    def test_accounts_cash_management_and_crud(self):
        tok = self._setup_and_login()
        app_mod._write(app_mod._plaid_overview_file(), {
            "depository": [
                {"account_id": "sofi_1", "item_id": "it_1", "institution": "SoFi", "name": "Emergency Fund", "subtype": "cash management", "last4": "4501", "current": 2680.11, "available": 2680.11},
            ],
            "investments": [],
        })
        html = self.client.get("/accounts").data.decode("utf-8")
        self.assertIn("savings", html)
        self.assertNotIn("cash management", html)

        # Edit detected account
        self.client.post("/accounts/edit", data={
            "csrf_token": tok, "account_id": "sofi_1",
            "institution": "SoFi", "name": "Emergency Vault", "last4": "4501",
            "subtype": "savings", "available": "2700.00", "current": "2700.00",
        })
        html = self.client.get("/accounts").data.decode("utf-8")
        self.assertIn("Emergency Vault", html)

        # Add manual account
        self.client.post("/accounts/add", data={
            "csrf_token": tok, "institution": "Ally", "name": "Car Fund",
            "last4": "9999", "subtype": "savings", "current": "500.00",
        })
        html = self.client.get("/accounts").data.decode("utf-8")
        self.assertIn("Car Fund", html)
        self.assertIn("$3200.00", html)

        # Remove & restore detected account
        self.client.post("/accounts/delete", data={"csrf_token": tok, "account_id": "sofi_1"})
        html = self.client.get("/accounts").data.decode("utf-8")
        self.assertNotIn("2700.00", html)
        self.client.post("/accounts/restore", data={"csrf_token": tok, "account_id": "sofi_1"})
        html = self.client.get("/accounts").data.decode("utf-8")
        self.assertIn("Emergency Vault", html)

    def _configure_plaid(self, env="sandbox", client_id="cid_test_123", secret="sec_super_secret_xyz"):
        r = self.client.get("/account")
        tok = _csrf(r.data)
        r = self.client.post(
            "/account",
            data={
                "csrf_token": tok,
                "action": "plaid",
                "env": env,
                "client_id": client_id,
                "secret": secret,
                "redirect_uri": "",
            },
            follow_redirects=True,
        )
        self.assertEqual(r.status_code, 200)
        return _csrf(r.data)

    def test_auth_setup_lockout_csrf_ratelimit_password_change(self):
        # First run redirects to /setup
        r = self.client.get("/")
        self.assertEqual(r.status_code, 302)
        self.assertIn("/setup", r.headers["Location"])

        # API endpoints return 401 before setup
        r = self.client.post("/plaid/link-token", json={})
        self.assertEqual(r.status_code, 401)

        # Create account via /setup
        tok = self._setup_and_login()

        # /setup is locked out once a user exists
        r = self.client.get("/setup")
        self.assertEqual(r.status_code, 302)
        self.assertIn("/login", r.headers["Location"])

        # CSRF rejection when token missing
        r = self.client.post("/debt/save", data={"new_provider": "Test"})
        self.assertEqual(r.status_code, 400)

        # Change password
        r = self.client.get("/account")
        tok = _csrf(r.data)
        r = self.client.post(
            "/account",
            data={
                "csrf_token": tok,
                "action": "password",
                "current_password": "StrongPassword123!",
                "new_password": "NewStrongPassword456!",
                "confirm_password": "NewStrongPassword456!",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Password updated", r.data)

        # Logout redirects to login
        tok = _csrf(r.data)
        r = self.client.post("/logout", data={"csrf_token": tok}, follow_redirects=False)
        self.assertEqual(r.status_code, 302)
        self.assertIn("/login", r.headers["Location"])

        # Unauthenticated /plaid/* returns 401 JSON
        r = self.client.post("/plaid/link-token", json={})
        self.assertEqual(r.status_code, 401)

        # 5 failed logins trigger rate limit on the 6th
        r = self.client.get("/login")
        tok = _csrf(r.data)
        for _ in range(5):
            r = self.client.post(
                "/login",
                data={"csrf_token": tok, "username": "ethan", "password": "wrong"},
            )
            self.assertEqual(r.status_code, 401)
            tok = _csrf(r.data)
        r = self.client.post(
            "/login",
            data={"csrf_token": tok, "username": "ethan", "password": "NewStrongPassword456!"},
        )
        self.assertEqual(r.status_code, 429)

        # Clearing failures lets the user log in with the new password
        security.clear_failures("127.0.0.1")
        r = self.client.post(
            "/login",
            data={"csrf_token": tok, "username": "ethan", "password": "NewStrongPassword456!"},
            follow_redirects=True,
        )
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"Upload one or more bank statements", r.data)

    def test_encryption_at_rest_and_link_token_payloads(self):
        self._setup_and_login()
        tok = self._configure_plaid(env="sandbox", secret="sec_super_secret_xyz")

        # Raw secret and inner fields must not appear on disk (full Fernet envelope)
        with open(os.path.join(C.DATA, "plaid_config.json"), encoding="utf-8") as f:
            cfg_raw = f.read()
        self.assertNotIn("sec_super_secret_xyz", cfg_raw)
        self.assertNotIn("cid_test_123", cfg_raw)
        self.assertEqual(json.loads(cfg_raw).get("_enc"), "fernet1")

        # Saving empty secret preserves existing encrypted secret when switching env
        r = self.client.post(
            "/account",
            data={
                "csrf_token": tok,
                "action": "plaid",
                "env": "production",
                "client_id": "cid_test_123",
                "secret": "",
                "redirect_uri": "",
            },
            follow_redirects=True,
        )
        self.assertEqual(r.status_code, 200)
        creds = security.get_plaid_creds()
        self.assertEqual(creds["env"], "production")
        self.assertEqual(creds["secret"], "sec_super_secret_xyz")

        # Verify /plaid/link-token payload for normal mode, investments mode, and Update Mode
        calls = []

        def fake_post(path, payload, creds=None):
            calls.append((path, payload))
            return {"link_token": "link-sandbox-abc"}

        with patch.object(P, "plaid_post", side_effect=fake_post):
            r = self.client.post(
                "/plaid/link-token",
                json={"mode": "all"},
                headers={"X-CSRF-Token": tok},
            )
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.get_json()["link_token"], "link-sandbox-abc")
            _, body = calls[-1]
            self.assertEqual(body["products"], ["transactions"])
            self.assertEqual(body["additional_consented_products"], ["liabilities", "investments"])
            self.assertEqual(body["transactions"], {"days_requested": 730})
            self.assertNotIn("redirect_uri", body)

            # Investments-only mode
            r = self.client.post(
                "/plaid/link-token",
                json={"mode": "investments"},
                headers={"X-CSRF-Token": tok},
            )
            self.assertEqual(r.status_code, 200)
            self.assertEqual(calls[-1][1]["products"], ["investments"])

            # Seed an item and test Update Mode
            items = [
                {
                    "item_id": "item_upd",
                    "institution": "Chase",
                    "access_token_enc": security.encrypt_str("access-prod-secret-token"),
                    "cursor": "",
                    "last_synced": "",
                    "needs_reauth": True,
                    "error": "expired",
                }
            ]
            app_mod._write(app_mod._plaid_items_file(), items)
            r = self.client.post(
                "/plaid/link-token",
                json={"item_id": "item_upd"},
                headers={"X-CSRF-Token": tok},
            )
            self.assertEqual(r.status_code, 200)
            _, upd_body = calls[-1]
            self.assertEqual(upd_body["access_token"], "access-prod-secret-token")
            self.assertNotIn("products", upd_body)

    def test_full_plaid_sync_merge_debt_accounts_txs_reauth_disconnect(self):
        tok = self._setup_and_login()
        self._configure_plaid()

        # Pre-seed a PDF Southwest card (should merge with Plaid Southwest) and a PDF BofA card (should NOT merge)
        app_mod._write(
            app_mod._accounts_file(),
            [
                {
                    "id": "pdfsw1",
                    "provider": "Southwest",
                    "last4": "4321",
                    "balance": 1500.00,
                    "limit": 8000.00,
                    "min_payment": 35.00,
                    "due": "2026-12-20",
                    "apr": "",
                    "as_of": "2026-12-01",
                    "source": "sw.pdf",
                },
                {
                    "id": "pdfbofa1",
                    "provider": "Bank of America",
                    "last4": "1111",
                    "balance": 400.00,
                    "limit": 3000.00,
                    "min_payment": 25.00,
                    "due": "2026-12-25",
                    "apr": "19.99%",
                    "as_of": "2026-12-01",
                    "source": "bofa.pdf",
                },
            ],
        )

        # State for mock Plaid API
        sync_round = {"n": 0}

        def fake_plaid_post(path, payload, creds=None):
            if path == "/item/public_token/exchange":
                return {"access_token": "access-sandbox-token-999", "item_id": "item_1"}
            if path == "/accounts/get":
                return {
                    "accounts": [
                        {
                            "account_id": "acct_chk",
                            "name": "SoFi Checking",
                            "official_name": "SoFi Checking",
                            "type": "depository",
                            "subtype": "checking",
                            "mask": "1001",
                            "balances": {"current": 2500.00, "available": 2400.00, "limit": None},
                        },
                        {
                            "account_id": "acct_sw",
                            "name": "Southwest Rapid Rewards",
                            "official_name": "Chase Southwest Rapid Rewards Visa",
                            "type": "credit",
                            "subtype": "credit card",
                            "mask": "4321",
                            "balances": {"current": 1200.00, "available": 6800.00, "limit": 8000.00},
                        },
                        {
                            "account_id": "acct_loan",
                            "name": "Federal Student Loan",
                            "official_name": "Direct Unsubsidized Loan",
                            "type": "loan",
                            "subtype": "student",
                            "mask": "7777",
                            "balances": {"current": 5000.00, "available": None, "limit": None},
                        },
                        {
                            "account_id": "acct_inv",
                            "name": "Brokerage",
                            "official_name": "SoFi Invest",
                            "type": "investment",
                            "subtype": "brokerage",
                            "mask": "8888",
                            "balances": {"current": 10000.00, "available": None, "limit": None},
                        },
                    ]
                }
            if path == "/liabilities/get":
                return {
                    "liabilities": {
                        "credit": [
                            {
                                "account_id": "acct_sw",
                                "minimum_payment_amount": 40.00,
                                "next_payment_due_date": "2027-01-15",
                                "aprs": [
                                    {"apr_type": "cash_apr", "apr_percentage": 29.99},
                                    {"apr_type": "purchase_apr", "apr_percentage": 22.49},
                                ],
                            }
                        ],
                        "student": [
                            {
                                "account_id": "acct_loan",
                                "minimum_payment_amount": 110.00,
                                "next_payment_due_date": "2027-01-20",
                                "interest_rate_percentage": 5.50,
                            }
                        ],
                    }
                }
            if path == "/investments/holdings/get":
                return {
                    "securities": [
                        {"security_id": "sec_vti", "ticker_symbol": "VTI", "name": "Vanguard Total Stock"}
                    ],
                    "holdings": [
                        {
                            "account_id": "acct_inv",
                            "security_id": "sec_vti",
                            "quantity": 10,
                            "institution_price": 300.00,
                            "institution_value": 3000.00,
                            "cost_basis": 2500.00,
                        }
                    ],
                }
            if path == "/transactions/sync":
                cur = payload.get("cursor", "")
                if sync_round["n"] == 0:
                    if cur == "":
                        return {
                            "added": [
                                {
                                    "transaction_id": "tx_1",
                                    "account_id": "acct_chk",
                                    "date": "2026-12-10",
                                    "name": "CHICK-FIL-A #00026",
                                    "merchant_name": "Chick-fil-A",
                                    "amount": 15.00,  # outflow positive in Plaid -> -15.00
                                    "pending": False,
                                    "personal_finance_category": {"primary": "FOOD_AND_DRINK"},
                                },
                                {
                                    "transaction_id": "tx_pending",
                                    "account_id": "acct_chk",
                                    "date": "2026-12-11",
                                    "name": "PENDING HOLD",
                                    "merchant_name": "",
                                    "amount": 9.99,
                                    "pending": True,
                                    "personal_finance_category": {"primary": "OTHER"},
                                },
                            ],
                            "modified": [],
                            "removed": [],
                            "next_cursor": "cur_page_2",
                            "has_more": True,
                        }
                    else:
                        return {
                            "added": [
                                {
                                    "transaction_id": "tx_pay",
                                    "account_id": "acct_chk",
                                    "date": "2026-12-12",
                                    "name": "PAYROLL ACME CORP",
                                    "merchant_name": "",
                                    "amount": -2000.00,  # inflow negative in Plaid -> +2000.00
                                    "pending": False,
                                    "personal_finance_category": {"primary": "INCOME"},
                                },
                                {
                                    "transaction_id": "tx_sw_pay",
                                    "account_id": "acct_chk",
                                    "date": "2026-12-13",
                                    "name": "SOUTHWEST CREDIT CARD PAYMENT",
                                    "merchant_name": "",
                                    "amount": 200.00,
                                    "pending": False,
                                    "personal_finance_category": {"primary": "LOAN_PAYMENTS"},
                                },
                                {
                                    "transaction_id": "tx_bofa_pay",
                                    "account_id": "acct_chk",
                                    "date": "2026-12-14",
                                    "name": "BANK OF AMERICA CREDIT CARD PAYMENT",
                                    "merchant_name": "",
                                    "amount": 100.00,
                                    "pending": False,
                                    "personal_finance_category": {"primary": "LOAN_PAYMENTS"},
                                },
                            ],
                            "modified": [],
                            "removed": [],
                            "next_cursor": "cur_done_1",
                            "has_more": False,
                        }
                else:
                    # Round 2: remove pending tx and re-emit tx_1 (should preserve manual user_cat)
                    return {
                        "added": [],
                        "modified": [
                            {
                                "transaction_id": "tx_1",
                                "account_id": "acct_chk",
                                "date": "2026-12-10",
                                "name": "CHICK-FIL-A #00026",
                                "merchant_name": "Chick-fil-A",
                                "amount": 15.00,
                                "pending": False,
                                "personal_finance_category": {"primary": "FOOD_AND_DRINK"},
                            }
                        ],
                        "removed": [{"transaction_id": "tx_pending"}],
                        "next_cursor": "cur_done_2",
                        "has_more": False,
                    }
            if path == "/item/remove":
                return {"removed": True}
            raise AssertionError(f"Unexpected Plaid call: {path}")

        with patch.object(P, "plaid_post", side_effect=fake_plaid_post):
            r = self.client.post(
                "/plaid/exchange",
                json={
                    "public_token": "public-sandbox-xyz",
                    "institution": {"name": "SoFi & Chase Demo", "institution_id": "ins_demo"},
                },
                headers={"X-CSRF-Token": tok},
            )
            self.assertEqual(r.status_code, 200)
            self.assertTrue(r.get_json()["ok"])

        # Access token and inner fields must be encrypted inside the Fernet envelope
        with open(app_mod._plaid_items_file(), encoding="utf-8") as f:
            items_raw = f.read()
        self.assertNotIn("access-sandbox-token-999", items_raw)
        self.assertNotIn("SoFi & Chase Demo", items_raw)
        self.assertEqual(json.loads(items_raw).get("_enc"), "fernet1")

        # Southwest PDF card merged with Plaid (not duplicated); BofA PDF still present; Loan added
        accts = app_mod._read(app_mod._accounts_file(), [])
        self.assertEqual(len(accts), 3)
        sw = [a for a in accts if a["provider"] == "Southwest"][0]
        self.assertEqual(sw["source"], "plaid")
        self.assertEqual(sw["balance"], 1200.00)
        self.assertEqual(sw["apr"], "22.49%")  # picked purchase_apr over cash_apr
        self.assertEqual(sw["min_payment"], 40.00)
        self.assertEqual(sw["due"], "2027-01-15")

        loan = [a for a in accts if a.get("acct_type") == "loan"][0]
        self.assertEqual(loan["balance"], 5000.00)
        self.assertEqual(loan["apr"], "5.50%")

        # Check /debt calculations:
        #   Southwest (Plaid): 1200.00 (payment 200 NOT subtracted!)
        #   Student Loan (Plaid): 5000.00
        #   BofA (PDF): 400.00 - 100.00 = 300.00
        #   Total debt = 6500.00
        #   Credit utilization (excludes loan): (1200 + 300) / (8000 + 3000) = 1500 / 11000 = 13.6% -> 14%
        r = self.client.get("/debt")
        self.assertEqual(r.status_code, 200)
        html = r.data.decode("utf-8")
        self.assertIn("$6500.00", html)
        self.assertIn("14%", html)
        self.assertIn("of $11000 credit limit", html)

        # Check /accounts overview & Net Worth:
        #   Cash 2500 + Investments 10000 - Debt 6500 = 6000.00
        r = self.client.get("/accounts")
        self.assertEqual(r.status_code, 200)
        ah = r.data.decode("utf-8")
        self.assertIn("$6000.00", ah)
        self.assertIn("$2500.00", ah)
        self.assertIn("$10000.00", ah)
        self.assertIn("VTI", ah)
        self.assertIn("+500.00", ah)

        # Verify transaction sign inversion & /r/plaid
        plaid_sess = app_mod._read(os.path.join(app_mod._sess_dir(), "plaid.json"), {})
        tx_by_id = {t["plaid_tx_id"]: t for t in plaid_sess["txs"]}
        self.assertEqual(tx_by_id["tx_1"]["amount"], -15.00)
        self.assertEqual(tx_by_id["tx_pay"]["amount"], 2000.00)
        self.assertEqual(tx_by_id["tx_pay"]["category"], "Income")

        # Manually recategorize tx_1 to "Treats"
        idx = next(i for i, t in enumerate(plaid_sess["txs"]) if t["plaid_tx_id"] == "tx_1")
        r = self.client.post(
            "/r/plaid/recategorize",
            data={"csrf_token": tok, "i": str(idx), "category": "Treats"},
            follow_redirects=False,
        )
        self.assertEqual(r.status_code, 302)

        # Refresh round 2: pending tx removed; manual category "Treats" preserved!
        sync_round["n"] = 1
        with patch.object(P, "plaid_post", side_effect=fake_plaid_post):
            r = self.client.post("/plaid/refresh", data={"csrf_token": tok}, follow_redirects=True)
            self.assertEqual(r.status_code, 200)

        plaid_sess2 = app_mod._read(os.path.join(app_mod._sess_dir(), "plaid.json"), {})
        tx_by_id2 = {t["plaid_tx_id"]: t for t in plaid_sess2["txs"]}
        self.assertNotIn("tx_pending", tx_by_id2)
        self.assertEqual(tx_by_id2["tx_1"]["category"], "Treats")
        self.assertTrue(tx_by_id2["tx_1"]["user_cat"])

        # /r/plaid renders cleanly (once tx_pending is gone, all txs are categorized)
        r = self.client.get("/r/plaid")
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"CHICK-FIL-A #00026", r.data)

        # ITEM_LOGIN_REQUIRED marks item as needs_reauth without crashing
        def fail_reauth(path, payload, creds=None):
            raise P.PlaidError("ITEM_LOGIN_REQUIRED", "Please re-authenticate")

        with patch.object(P, "plaid_post", side_effect=fail_reauth):
            r = self.client.post("/plaid/refresh", data={"csrf_token": tok}, follow_redirects=True)
            self.assertEqual(r.status_code, 200)
        r = self.client.get("/debt")
        self.assertIn(b"Login expired", r.data)
        self.assertIn(b"Reconnect", r.data)

        # Disconnect removes item and its synced accounts/txs (BofA PDF card stays!)
        with patch.object(P, "plaid_post", side_effect=fake_plaid_post):
            r = self.client.post(
                "/plaid/disconnect/item_1",
                data={"csrf_token": tok},
                follow_redirects=True,
            )
            self.assertEqual(r.status_code, 200)
        self.assertEqual(app_mod._read(app_mod._plaid_items_file(), []), [])
        remaining = app_mod._read(app_mod._accounts_file(), [])
        self.assertEqual([a["provider"] for a in remaining], ["Bank of America"])
        ov = app_mod._read(app_mod._plaid_overview_file(), {})
        self.assertEqual(ov["depository"], [])
        self.assertEqual(ov["investments"], [])
        plaid_after = app_mod._read(os.path.join(app_mod._sess_dir(), "plaid.json"), {})
        self.assertEqual(plaid_after["txs"], [])

    def test_existing_csv_upload_works_with_auth(self):
        tok = self._setup_and_login()
        csv_data = b"Date,Description,Amount\n2026-12-01,STARBUCKS #123,-5.50\n2026-12-02,PAYROLL ACME,1500.00\n"
        r = self.client.post(
            "/",
            data={"csrf_token": tok, "file": (io.BytesIO(csv_data), "test.csv")},
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"STARBUCKS #123", r.data)
        self.assertIn(b"1500.00", r.data)

    def test_all_json_files_encrypted_at_rest(self):
        tok = self._setup_and_login()
        self._configure_plaid()

        # Upload CSV, learn a category rule, save budget & neutral categories, and save an account
        csv_data = b"Date,Description,Amount\n2026-12-01,STARBUCKS #123,-5.50\n2026-12-02,MYSTERY VET,-80.00\n"
        r = self.client.post(
            "/",
            data={"csrf_token": tok, "file": (io.BytesIO(csv_data), "sample.csv")},
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        sid = r.request.path.split("/")[-1]
        self.client.post(
            f"/r/{sid}/categorize",
            data={"csrf_token": tok, "description": "MYSTERY VET", "new": "Pets"},
        )
        self.client.post(
            f"/r/{sid}/budgets",
            data={"csrf_token": tok, "b_Dining": "250"},
        )
        self.client.post(
            f"/r/{sid}/neutral",
            data={"csrf_token": tok, "neutral": ["Transfers"]},
        )
        self.client.post(
            "/debt/save",
            data={
                "csrf_token": tok,
                "new_provider": "Southwest",
                "new_last4": "4321",
                "new_balance": "2500",
            },
        )
        app_mod._write(
            app_mod._plaid_overview_file(),
            {
                "depository": [{"name": "SoFi Checking", "current": 2500.0}],
                "investments": [{"name": "Brokerage", "holdings": [{"ticker": "VTI"}]}],
            },
        )

        # Every .json file under C.DATA must use the Fernet envelope and leak no plaintext
        found_files = []
        forbidden = [
            "STARBUCKS",
            "MYSTERY VET",
            "Pets",
            "Southwest",
            "4321",
            "VTI",
            "ethan",
            "StrongPassword",
            "2500",
        ]
        for dirpath, _, filenames in os.walk(C.DATA):
            for fn in filenames:
                if not fn.endswith(".json"):
                    continue
                full = os.path.join(dirpath, fn)
                found_files.append(os.path.relpath(full, C.DATA))
                with open(full, encoding="utf-8") as f:
                    raw = f.read()
                doc = json.loads(raw)
                self.assertEqual(doc.get("_enc"), "fernet1", f"{fn} is not encrypted")
                self.assertTrue(doc.get("ct"), f"{fn} missing ciphertext")
                for secret_word in forbidden:
                    self.assertNotIn(secret_word, raw, f"{fn} leaked {secret_word!r}")
        for expected in ("users.json", "rules.json", "budgets.json", "neutral.json", "accounts.json", "plaid_config.json", "plaid_overview.json"):
            self.assertIn(expected, found_files)

        # Key location appears on /account
        ah = self.client.get("/account").data.decode("utf-8")
        self.assertIn("Data Encryption at Rest", ah)
        self.assertIn("APP_SECRET_KEY environment variable", ah)

    def test_legacy_plaintext_and_key_migration(self):
        # 1. Plaintext JSON files migrate in place without losing data
        os.makedirs(os.path.join(C.DATA, "sessions"), exist_ok=True)
        with open(os.path.join(C.DATA, "rules.json"), "w", encoding="utf-8") as f:
            json.dump({"Pets": ["mystery vet"]}, f)
        with open(os.path.join(C.DATA, "accounts.json"), "w", encoding="utf-8") as f:
            json.dump(
                [
                    {
                        "id": "legacy1",
                        "provider": "Chase",
                        "last4": "9999",
                        "balance": 750.0,
                        "limit": 5000.0,
                        "min_payment": 25.0,
                        "due": "2027-01-10",
                        "apr": "21.00%",
                        "as_of": "2026-12-01",
                        "source": "legacy.pdf",
                    }
                ],
                f,
            )
        with open(os.path.join(C.DATA, "sessions", "old.json"), "w", encoding="utf-8") as f:
            json.dump(
                {
                    "name": "old.csv",
                    "info": {},
                    "txs": [
                        {
                            "date": "2026-12-01",
                            "description": "MYSTERY VET",
                            "amount": -42.0,
                            "category": "Pets",
                        }
                    ],
                },
                f,
            )

        migrated = security.migrate_all_data()
        self.assertEqual(migrated, 3)

        # Verify on-disk encryption envelope after migration
        for rel in ("rules.json", "accounts.json", os.path.join("sessions", "old.json")):
            with open(os.path.join(C.DATA, rel), encoding="utf-8") as f:
                doc = json.load(f)
            self.assertEqual(doc.get("_enc"), "fernet1")

        # Verify data reads back cleanly through normal app routes
        self.assertEqual(C.load_learned(), {"Pets": ["mystery vet"]})
        self._setup_and_login()
        d = self.client.get("/debt").data.decode("utf-8")
        self.assertIn("Chase", d)
        self.assertIn("750.00", d)
        r = self.client.get("/r/old").data.decode("utf-8")
        self.assertIn("MYSTERY VET", r)

        # 2. Legacy data/secret.key migrates to preferred user-local key path preserving the value
        with tempfile.TemporaryDirectory() as key_tmp:
            legacy_key = os.path.join(C.DATA, "secret.key")
            pref_key = os.path.join(key_tmp, "FinancialTracker", "secret.key")
            with open(legacy_key, "w", encoding="utf-8") as f:
                f.write("legacy-master-key-value")
            orig_env = os.environ.pop("APP_SECRET_KEY", None)
            try:
                with patch.object(security, "_key_file_path", return_value=pref_key):
                    val = security._get_master_secret()
                self.assertEqual(val, "legacy-master-key-value")
                self.assertTrue(os.path.exists(pref_key))
                self.assertFalse(os.path.exists(legacy_key))
            finally:
                if orig_env is not None:
                    os.environ["APP_SECRET_KEY"] = orig_env


    def test_ui_shell_static_assets_and_encrypted_avatar(self):
        # Static assets load cleanly even before login
        for path in ("/static/index.css", "/static/logo.png", "/static/default_pfp.png"):
            r = self.client.get(path)
            self.assertEqual(r.status_code, 200, f"{path} failed")
            self.assertGreater(len(r.data), 100)

        tok = self._setup_and_login()

        # Logged-in pages render sidebar, logo, topbar settings button, and PFP trigger
        for route in ("/", "/debt", "/accounts", "/account"):
            r = self.client.get(route)
            self.assertEqual(r.status_code, 200)
            html = r.data.decode("utf-8")
            self.assertIn('id="app-sidebar"', html)
            self.assertIn('id="nav-settings"', html)
            self.assertNotIn('id="topbar-settings-btn"', html)
            self.assertIn('id="user-menu-trigger"', html)
            self.assertIn("/avatar", html)

        # Default avatar serves default_pfp.png bytes
        r = self.client.get("/avatar")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.mimetype, "image/png")

        # Upload custom 1x1 PNG avatar -> stored Fernet-encrypted in data/avatar.json
        tiny_png = (
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
            b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
            b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
        )
        r = self.client.post(
            "/account",
            data={
                "csrf_token": tok,
                "action": "avatar",
                "avatar": (io.BytesIO(tiny_png), "me.png"),
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"Profile picture updated", r.data)

        # Encrypted at rest on disk
        avatar_path = os.path.join(C.DATA, "avatar.json")
        with open(avatar_path, encoding="utf-8") as f:
            doc = json.load(f)
        self.assertEqual(doc.get("_enc"), "fernet1")

        # Serving /avatar returns the exact uploaded bytes
        r = self.client.get("/avatar")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data, tiny_png)

        # Reset restores default avatar and removes avatar.json
        tok = _csrf(self.client.get("/account").data)
        r = self.client.post(
            "/account",
            data={"csrf_token": tok, "action": "avatar", "reset": "1"},
            follow_redirects=True,
        )
        self.assertEqual(r.status_code, 200)
        self.assertFalse(os.path.exists(avatar_path))

    def test_budget_50_30_20_calculator_and_analyzer(self):
        tok = self._setup_and_login()

        # 1. Empty-state calculator mode
        r = self.client.get("/budget")
        self.assertEqual(r.status_code, 200)
        self.assertIn(b'id="nav-budget-rule"', r.data)
        self.assertIn(b'id="dd-budget-rule"', r.data)

        r = self.client.post(
            "/budget/save",
            data={
                "csrf_token": tok,
                "action": "income",
                "period": "month",
                "source": "all",
                "monthly_income": "5000",
                "extra_monthly_savings": "200",
            },
            follow_redirects=True,
        )
        self.assertEqual(r.status_code, 200)
        html = r.data.decode("utf-8")
        self.assertIn("$2500.00", html)  # 50% Needs
        self.assertIn("$1500.00", html)  # 30% Wants
        self.assertIn("$1000.00", html)  # 20% Savings
        self.assertIn("$200.00", html)   # Extra monthly savings counted

        # Yearly scaling (12x)
        yh = self.client.get("/budget?period=year").data.decode("utf-8")
        self.assertIn("$30000.00", yh)
        self.assertIn("$18000.00", yh)
        self.assertIn("$12000.00", yh)

        # 2. Live analysis with uploaded transactions & smart defaults
        csv_data = (
            b"Date,Description,Amount\n"
            b"2026-12-01,PAYROLL ACME,4000.00\n"
            b"2026-12-05,SAFEWAY #100,-600.00\n"
            b"2026-12-08,CHICK-FIL-A #26,-250.00\n"
            b"2026-12-10,CUSTOM VAULT DEPOSIT,-700.00\n"
        )
        r = self.client.post(
            "/",
            data={"csrf_token": tok, "file": (io.BytesIO(csv_data), "dec.csv")},
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        sid = r.request.path.split("/")[-1]
        # Categorize unknown merchant as "Savings Transfer" (auto-maps to savings bucket)
        r = self.client.post(
            f"/r/{sid}/categorize",
            data={"csrf_token": tok, "description": "CUSTOM VAULT DEPOSIT", "new": "Savings Transfer"},
            follow_redirects=True,
        )
        self.assertEqual(r.status_code, 200)

        # Switch to auto-detected income
        r = self.client.post(
            "/budget/save",
            data={
                "csrf_token": tok,
                "action": "income",
                "period": "month",
                "source": "all",
                "use_detected": "1",
            },
            follow_redirects=True,
        )
        self.assertEqual(r.status_code, 200)
        bh = r.data.decode("utf-8")
        # Detected income = 4000 -> Targets: 2000 / 1200 / 800
        self.assertIn("$2000.00", bh)
        self.assertIn("$1200.00", bh)
        self.assertIn("$800.00", bh)
        # Actuals: Needs=600, Wants=250, Savings=700 + 200 extra = 900
        self.assertIn("$600.00", bh)
        self.assertIn("$250.00", bh)
        self.assertIn("$900.00", bh)

        # 3. Reassign Dining from wants -> needs
        r = self.client.post(
            "/budget/save",
            data={
                "csrf_token": tok,
                "action": "buckets",
                "period": "month",
                "source": "all",
                "bucket_Dining": "needs",
            },
            follow_redirects=True,
        )
        self.assertEqual(r.status_code, 200)
        rh = r.data.decode("utf-8")
        # Needs becomes 600 + 250 = 850; Wants becomes 0.00
        self.assertIn("$850.00", rh)
        self.assertIn('<b>$0.00</b>', rh)

        # 4. Verify rule_503020.json is Fernet-encrypted at rest
        cfg_path = app_mod._rule503020_file()
        with open(cfg_path, encoding="utf-8") as f:
            raw = f.read()
        self.assertEqual(json.loads(raw).get("_enc"), "fernet1")
        self.assertNotIn("Dining", raw)
        self.assertNotIn("5000", raw)


class IncomeDetectionTests(unittest.TestCase):
    def test_direct_deposit_and_p2p(self):
        import categories as C, app as A
        self.assertEqual(C.categorize("QUICKBOOKS PAYROLL DIRECT DEP"), "Income")
        self.assertEqual(C.categorize("INTUIT 12345 DEPOSIT"), "Income")
        self.assertTrue(A.is_income({"amount": 50, "category": "Zelle & Cash App"}))
        self.assertFalse(A.is_income({"amount": -50, "category": "Zelle & Cash App"}))
        self.assertTrue(A.is_income({"amount": 900, "category": "Income"}))


class TwoFactorAuthTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.orig_data = C.DATA
        C.DATA = self.tmp.name
        C.RULES_FILE = os.path.join(self.tmp.name, "rules.json")
        app_mod.SESSIONS.clear()
        security._FAILED_LOGINS.clear()
        app_mod.app.config["TESTING"] = True
        app_mod.app.config["DEMO_MODE"] = False
        self.client = app_mod.app.test_client()

    def tearDown(self):
        C.DATA = self.orig_data
        C.RULES_FILE = os.path.join(self.orig_data, "rules.json")
        app_mod.app.config["DEMO_MODE"] = False
        app_mod.SESSIONS.clear()
        security._FAILED_LOGINS.clear()
        self.tmp.cleanup()

    def test_totp_2fa_enroll_login_recovery_and_disable(self):
        tok = _csrf(self.client.get("/setup").data)
        self.client.post(
            "/setup",
            data={"csrf_token": tok, "username": "alice", "password": "StrongPassword123!", "confirm": "StrongPassword123!"},
            follow_redirects=True,
        )
        tok = _csrf(self.client.get("/account").data)
        r = self.client.post("/account", data={"csrf_token": tok, "action": "2fa_start"}, follow_redirects=True)
        html = r.data.decode("utf-8")
        self.assertIn("data:image/svg+xml", html)
        self.assertIn("Why we recommend this:", html)
        secret = re.search(r'id="twofa-secret-text"[^>]*>([A-Z2-7]+)<', html).group(1)

        # Bad code rejected
        tok = _csrf(r.data)
        r = self.client.post("/account", data={"csrf_token": tok, "action": "2fa_confirm", "code": "000000"}, follow_redirects=True)
        self.assertFalse(security.has_2fa("alice"))

        # Valid code enables 2FA and returns 8 one-time recovery codes
        valid = security.totp_code(secret)
        tok = _csrf(r.data)
        r = self.client.post("/account", data={"csrf_token": tok, "action": "2fa_confirm", "code": valid}, follow_redirects=True)
        self.assertTrue(security.has_2fa("alice"))
        html = r.data.decode("utf-8")
        box = re.search(r'id="recovery-codes-box"[^>]*>(.*?)</div>', html, re.S).group(1)
        codes = re.findall(r">([2-9A-HJ-NP-Z]{4}-[2-9A-HJ-NP-Z]{4})</code>", box)
        self.assertEqual(len(codes), 8)

        # Secret and recovery codes are NOT plaintext on disk
        with open(security._users_file(), encoding="utf-8") as f:
            raw_users = f.read()
        self.assertNotIn(secret, raw_users)
        self.assertNotIn(codes[0], raw_users)

        # Logout and sign back in: password alone redirects to /login/2fa and blocks /
        tok = _csrf(r.data)
        self.client.post("/logout", data={"csrf_token": tok})
        tok = _csrf(self.client.get("/login").data)
        r = self.client.post("/login", data={"csrf_token": tok, "username": "alice", "password": "StrongPassword123!"})
        self.assertEqual(r.status_code, 302)
        self.assertIn("/login/2fa", r.headers["Location"])
        self.assertEqual(self.client.get("/").status_code, 302)

        # Wrong 2FA code returns 401
        tok = _csrf(self.client.get("/login/2fa").data)
        r = self.client.post("/login/2fa", data={"csrf_token": tok, "code": "111111"})
        self.assertEqual(r.status_code, 401)

        # Valid TOTP logs in
        r = self.client.post("/login/2fa", data={"csrf_token": tok, "code": security.totp_code(secret)})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.client.get("/").status_code, 200)

        # Single-use recovery code works once, fails on reuse
        tok = _csrf(self.client.get("/account").data)
        self.client.post("/logout", data={"csrf_token": tok})
        tok = _csrf(self.client.get("/login").data)
        self.client.post("/login", data={"csrf_token": tok, "username": "alice", "password": "StrongPassword123!"})
        tok = _csrf(self.client.get("/login/2fa").data)
        r = self.client.post("/login/2fa", data={"csrf_token": tok, "code": codes[0]})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(security.recovery_codes_left("alice"), 7)
        tok = _csrf(self.client.get("/account").data)
        self.client.post("/logout", data={"csrf_token": tok})
        tok = _csrf(self.client.get("/login").data)
        self.client.post("/login", data={"csrf_token": tok, "username": "alice", "password": "StrongPassword123!"})
        tok = _csrf(self.client.get("/login/2fa").data)
        r = self.client.post("/login/2fa", data={"csrf_token": tok, "code": codes[0]})
        self.assertEqual(r.status_code, 401)

        # Complete login and test password-gated disable
        r = self.client.post("/login/2fa", data={"csrf_token": tok, "code": security.totp_code(secret)})
        self.assertEqual(r.status_code, 302)
        tok = _csrf(self.client.get("/account").data)
        self.client.post("/account", data={"csrf_token": tok, "action": "2fa_disable", "current_password": "wrong"}, follow_redirects=True)
        self.assertTrue(security.has_2fa("alice"))
        self.client.post("/account", data={"csrf_token": tok, "action": "2fa_disable", "current_password": "StrongPassword123!"}, follow_redirects=True)
        self.assertFalse(security.has_2fa("alice"))


if __name__ == "__main__":
    unittest.main()


class CategoryMergeTests(unittest.TestCase):
    def test_merge_rewrites_and_sticks(self):
        import tempfile, importlib
        import categories as C, app as A
        tmp = tempfile.mkdtemp()
        old = C.DATA
        C.DATA = tmp
        try:
            os.makedirs(os.path.join(tmp, "sessions"))
            A._write(os.path.join(tmp, "sessions", "s.json"),
                     {"txs": [{"date": "2026-01-01", "description": "NETFLIX", "amount": -9, "category": "Subscriptions"}]})
            A.SESSIONS.clear()
            self.assertEqual(A.merge_category("Subscriptions", "Utilities & Bills"), 1)
            self.assertEqual(A._read(os.path.join(tmp, "sessions", "s.json"), {})["txs"][0]["category"], "Utilities & Bills")
            self.assertEqual(C.categorize("netflix"), "Utilities & Bills")
            self.assertNotIn("Subscriptions", C.load_rules())
        finally:
            C.DATA = old


class TestPublicSEO(unittest.TestCase):
    def setUp(self):
        import tempfile
        import categories as C, app as A, security as S
        self.C = C
        self.A = A
        self.S = S
        self.tmp = tempfile.mkdtemp()
        self.old_data = C.DATA
        C.DATA = self.tmp
        S.DATA_DIR = self.tmp
        A.app.config["TESTING"] = True
        self.client = A.app.test_client()

    def tearDown(self):
        self.C.DATA = self.old_data
        self.S.DATA_DIR = self.old_data
        os.environ.pop("PUBLIC_SITE_MODE", None)
        os.environ.pop("K_SERVICE", None)
        os.environ.pop("SITE_URL", None)

    def test_public_pages_accessible_without_login(self):
        for path in ("/welcome", "/tools/50-30-20-calculator", "/pricing"):
            r = self.client.get(path)
            self.assertEqual(r.status_code, 200, f"Expected 200 for {path}")
            html = r.get_data(as_text=True)
            self.assertIn('content="index, follow"', html)
            self.assertIn('rel="canonical"', html)
            self.assertIn('property="og:title"', html)

    def test_private_pages_have_noindex(self):
        r = self.client.get("/setup")
        self.assertEqual(r.status_code, 200)
        self.assertIn('content="noindex, nofollow"', r.get_data(as_text=True))

    def test_robots_and_sitemap(self):
        os.environ["SITE_URL"] = "https://budgetsorter.example.com"
        r = self.client.get("/robots.txt")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.mimetype, "text/plain")
        body = r.get_data(as_text=True)
        self.assertIn("Disallow: /plaid/", body)
        self.assertIn("Disallow: /login", body)
        self.assertIn("Sitemap: https://budgetsorter.example.com/sitemap.xml", body)

        s = self.client.get("/sitemap.xml")
        self.assertEqual(s.status_code, 200)
        self.assertEqual(s.mimetype, "application/xml")
        xml = s.get_data(as_text=True)
        self.assertIn("<loc>https://budgetsorter.example.com/</loc>", xml)
        self.assertIn("<loc>https://budgetsorter.example.com/tools/50-30-20-calculator</loc>", xml)
        self.assertIn("<loc>https://budgetsorter.example.com/pricing</loc>", xml)

    def test_public_site_mode_root_behavior(self):
        # Default (local-first): GET / redirects to /setup when no users exist
        r_local = self.client.get("/")
        self.assertEqual(r_local.status_code, 302)
        self.assertIn("/setup", r_local.location)

        # Public site mode: GET / serves the landing page
        os.environ["PUBLIC_SITE_MODE"] = "1"
        r_pub = self.client.get("/")
        self.assertEqual(r_pub.status_code, 200)
        self.assertIn("Private 50/30/20 budgeting", r_pub.get_data(as_text=True))

    def test_plaid_never_available_in_public_or_cloud_mode(self):
        for env_key, env_val in (("PUBLIC_SITE_MODE", "1"), ("K_SERVICE", "budget-sorter")):
            os.environ.pop("PUBLIC_SITE_MODE", None)
            os.environ.pop("K_SERVICE", None)
            os.environ[env_key] = env_val

            with self.client.session_transaction() as sess:
                sess.clear()

            # Sign up & log in as a public user
            r_su = self.client.get("/signup")
            tok = _csrf(r_su.data)
            r_post = self.client.post(
                "/signup",
                data={
                    "csrf_token": tok,
                    "username": f"pub_{env_key.lower()}",
                    "password": "StrongPassword123!",
                    "confirm": "StrongPassword123!",
                },
                follow_redirects=True,
            )
            self.assertEqual(r_post.status_code, 200)
            tok = _csrf(r_post.data)

            # /accounts, /debt, and /account must never expose Plaid key setup or Plaid UI
            for route in ("/accounts", "/debt", "/account"):
                html = self.client.get(route).get_data(as_text=True)
                self.assertNotIn("Set up Plaid keys", html, f"{route} leaked Plaid link under {env_key}")
                self.assertNotIn("Plaid API Keys", html, f"{route} leaked Plaid form under {env_key}")
                self.assertNotIn("Live Bank Sync (Plaid)", html, f"{route} leaked Plaid widget under {env_key}")
                self.assertNotIn('name="action" value="plaid"', html, f"{route} leaked Plaid action under {env_key}")

            # Direct POST /account action=plaid is rejected and does not save config
            r_save = self.client.post(
                "/account",
                data={
                    "csrf_token": tok,
                    "action": "plaid",
                    "env": "sandbox",
                    "client_id": "bad_cid",
                    "secret": "bad_sec",
                },
            )
            self.assertEqual(r_save.status_code, 404)
            self.assertFalse(os.path.exists(os.path.join(self.tmp, "plaid_config.json")))

            # All /plaid/* endpoints return 404
            self.assertEqual(self.client.get("/plaid/oauth").status_code, 404)
            for ep in ("/plaid/link-token", "/plaid/exchange", "/plaid/refresh", "/plaid/disconnect/item_1"):
                r_ep = self.client.post(ep, json={}, headers={"X-CSRF-Token": tok})
                self.assertEqual(r_ep.status_code, 404, f"{ep} was not 404 under {env_key}")


class TestModernDynamicUI(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.orig_data = C.DATA
        C.DATA = self.tmp.name
        C.RULES_FILE = os.path.join(self.tmp.name, "rules.json")
        app_mod.SESSIONS.clear()
        security._FAILED_LOGINS.clear()
        app_mod.app.config["TESTING"] = True
        self.client = app_mod.app.test_client()

    def tearDown(self):
        C.DATA = self.orig_data
        C.RULES_FILE = os.path.join(self.orig_data, "rules.json")
        app_mod.SESSIONS.clear()
        security._FAILED_LOGINS.clear()
        self.tmp.cleanup()

    def _login(self):
        r = self.client.get("/setup")
        tok = _csrf(r.data)
        r = self.client.post(
            "/setup",
            data={"csrf_token": tok, "username": "ethan", "password": "StrongPassword123!", "confirm": "StrongPassword123!"},
            follow_redirects=True,
        )
        return _csrf(r.data)

    def test_modern_static_assets_and_shell_elements(self):
        for path in ("/static/css/modern.css", "/static/js/core.js", "/static/js/report.js", "/static/js/budget.js", "/static/js/debt.js"):
            r = self.client.get(path)
            self.assertEqual(r.status_code, 200, f"{path} failed")
            r.close()
        self._login()
        html = self.client.get("/").get_data(as_text=True)
        self.assertIn('id="theme-toggle-btn"', html)
        self.assertIn('id="cmdk-trigger-btn"', html)
        self.assertIn('id="toast-region"', html)

    def test_json_recategorize_bulk_and_split_flow(self):
        tok = self._login()
        sid = "dyn_s1"
        app_mod._write(os.path.join(C.DATA, "sessions", f"{sid}.json"), {
            "name": "chk.csv",
            "txs": [
                {"date": "2026-04-01", "description": "TRADER JOES", "amount": -50.0, "category": "Shopping"},
                {"date": "2026-04-02", "description": "TARGET", "amount": -100.0, "category": "Shopping"},
            ],
            "info": {},
        })
        app_mod.SESSIONS.clear()
        headers = {"X-CSRF-Token": tok, "X-Requested-With": "fetch"}

        r1 = self.client.post(
            f"/r/{sid}/recategorize",
            json={"i": 0, "category": "Groceries", "learn": True, "period": "all"},
            headers=headers,
        )
        self.assertEqual(r1.status_code, 200)
        d1 = r1.get_json()
        self.assertTrue(d1["ok"])
        self.assertEqual(d1["category"], "Groceries")
        self.assertIsNotNone(d1["snapshot"])

        r2 = self.client.post(
            f"/r/{sid}/bulk-recategorize",
            json={"items": [{"sid": sid, "i": 0}, {"sid": sid, "i": 1}], "category": "Dining", "period": "all"},
            headers=headers,
        )
        self.assertEqual(r2.status_code, 200)
        d2 = r2.get_json()
        self.assertEqual(d2["updated"], 2)

        r3 = self.client.post(
            f"/r/{sid}/split",
            json={"i": 1, "categories": ["Groceries", "Shopping"], "amounts": [60, 40], "period": "all"},
            headers=headers,
        )
        self.assertEqual(r3.status_code, 200)
        self.assertEqual(len(r3.get_json()["splits"]), 2)

    def test_json_budget_recurring_and_debt_upsert_delete(self):
        tok = self._login()
        headers = {"X-CSRF-Token": tok, "X-Requested-With": "fetch"}

        rb = self.client.post("/budget/bucket", json={"cat": "Dining", "bucket": "needs"}, headers=headers)
        self.assertEqual(rb.status_code, 200)
        self.assertIn("snapshot", rb.get_json())

        rr = self.client.post(
            "/recurring/save",
            data={"csrf_token": tok, "name": "Cloud Storage", "amount": "9.99", "freq": "Monthly", "category": "Subscriptions"},
            headers=headers,
        )
        self.assertEqual(rr.status_code, 200)
        self.assertTrue(any(x["name"] == "Cloud Storage" for x in rr.get_json()["active"]))

        rd1 = self.client.post(
            "/debt/save",
            json={"action": "upsert", "card": {"provider": "Amex", "last4": "1001", "balance": "1200", "limit": "5000", "apr": "21.99%"}},
            headers=headers,
        )
        self.assertEqual(rd1.status_code, 200)
        accts = rd1.get_json()["accts"]
        self.assertEqual(len(accts), 1)
        cid = accts[0]["id"]

        rd2 = self.client.post("/debt/save", json={"action": "delete", "id": cid}, headers=headers)
        self.assertEqual(rd2.status_code, 200)
        self.assertEqual(len(rd2.get_json()["accts"]), 0)


"""Minimal Plaid REST API client using Python stdlib urllib."""
import json
import urllib.error
import urllib.request

import security

HOSTS = {
    "sandbox": "https://sandbox.plaid.com",
    "development": "https://development.plaid.com",
    "production": "https://production.plaid.com",
}
PLAID_VERSION = "2020-09-14"


class PlaidError(Exception):
    def __init__(self, code: str, message: str, error_type: str = "", status: int = 0):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.error_type = error_type
        self.status = status

    def __str__(self) -> str:
        return f"{self.code}: {self.message}"


def plaid_post(path: str, payload: dict, creds: dict | None = None) -> dict:
    creds = creds or security.get_plaid_creds()
    if not creds.get("configured"):
        raise PlaidError("NOT_CONFIGURED", "Plaid API keys are not configured yet.")
    env = creds.get("env", "sandbox")
    host = HOSTS.get(env, HOSTS["sandbox"])
    body = {**payload, "client_id": creds["client_id"], "secret": creds["secret"]}
    req = urllib.request.Request(
        host + path,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "Plaid-Version": PLAID_VERSION},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raw = ""
        try:
            raw = e.read().decode("utf-8", "replace")
            err = json.loads(raw)
        except Exception:
            err = {}
        raise PlaidError(
            err.get("error_code", "HTTP_ERROR"),
            err.get("display_message") or err.get("error_message") or raw or str(e),
            err.get("error_type", ""),
            e.code,
        ) from e
    except urllib.error.URLError as e:
        raise PlaidError("NETWORK_ERROR", str(e.reason)) from e


def create_link_token(
    user_id: str,
    creds: dict | None = None,
    mode: str = "all",
    access_token: str | None = None,
) -> str:
    creds = creds or security.get_plaid_creds()
    body = {
        "user": {"client_user_id": str(user_id)},
        "client_name": "Budget Sorter",
        "country_codes": ["US"],
        "language": "en",
    }
    redir = (creds.get("redirect_uri") or "").strip()
    if redir.startswith("https://") or (
        creds.get("env") == "sandbox" and redir.startswith("http://localhost")
    ):
        body["redirect_uri"] = redir

    if access_token:
        # Update Mode: omit products so existing consent/Item slot is reused
        body["access_token"] = access_token
    elif mode == "investments":
        body["products"] = ["investments"]
    else:
        body["products"] = ["transactions"]
        body["additional_consented_products"] = ["liabilities", "investments"]
        body["transactions"] = {"days_requested": 730}

    return plaid_post("/link/token/create", body, creds)["link_token"]


def exchange_public_token(public_token: str, creds: dict | None = None) -> dict:
    return plaid_post("/item/public_token/exchange", {"public_token": public_token}, creds)


def get_accounts(access_token: str, creds: dict | None = None) -> dict:
    return plaid_post("/accounts/get", {"access_token": access_token}, creds)


def get_institution_name(institution_id: str, creds: dict | None = None) -> str:
    if not institution_id:
        return "Connected Bank"
    try:
        resp = plaid_post(
            "/institutions/get_by_id",
            {"institution_id": institution_id, "country_codes": ["US"]},
            creds,
        )
        return (resp.get("institution") or {}).get("name") or institution_id
    except PlaidError:
        return institution_id


def get_liabilities(access_token: str, creds: dict | None = None) -> dict | None:
    try:
        return plaid_post("/liabilities/get", {"access_token": access_token}, creds)
    except PlaidError as e:
        if e.code in (
            "PRODUCTS_NOT_SUPPORTED",
            "NO_LIABILITY_ACCOUNTS",
            "INVALID_PRODUCT",
            "PRODUCT_NOT_READY",
        ):
            return None
        raise


def get_investments(access_token: str, creds: dict | None = None) -> dict | None:
    try:
        return plaid_post("/investments/holdings/get", {"access_token": access_token}, creds)
    except PlaidError as e:
        if e.code in (
            "PRODUCTS_NOT_SUPPORTED",
            "NO_INVESTMENT_ACCOUNTS",
            "INVALID_PRODUCT",
            "PRODUCT_NOT_READY",
        ):
            return None
        raise


def sync_transactions(access_token: str, cursor: str = "", creds: dict | None = None) -> dict:
    retries = 0
    while True:
        added, modified, removed = [], [], []
        cur = cursor or ""
        try:
            while True:
                payload = {"access_token": access_token, "count": 500}
                if cur:
                    payload["cursor"] = cur
                resp = plaid_post("/transactions/sync", payload, creds)
                added.extend(resp.get("added") or [])
                modified.extend(resp.get("modified") or [])
                removed.extend(resp.get("removed") or [])
                cur = resp.get("next_cursor") or ""
                if not resp.get("has_more"):
                    break
            return {
                "added": added,
                "modified": modified,
                "removed": removed,
                "next_cursor": cur,
                "ready": bool(cur or added),
            }
        except PlaidError as e:
            if e.code == "TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION" and retries < 3:
                retries += 1
                continue
            if e.code in ("PRODUCTS_NOT_SUPPORTED", "INVALID_PRODUCT", "PRODUCT_NOT_READY"):
                return {
                    "added": [],
                    "modified": [],
                    "removed": [],
                    "next_cursor": cursor or "",
                    "ready": False,
                }
            raise


def remove_item(access_token: str, creds: dict | None = None):
    return plaid_post("/item/remove", {"access_token": access_token}, creds)

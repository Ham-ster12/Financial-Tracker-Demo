"""Local authentication, key derivation, Fernet encryption for all data JSON files, rate limiting, and Plaid config."""
import base64
import hashlib
import hmac
import json
import os
import secrets
import socket
import struct
import time
from datetime import datetime
from urllib.parse import quote

from cryptography.fernet import Fernet, InvalidToken
from werkzeug.security import check_password_hash, generate_password_hash

import categories as C

_REPO_DATA = os.path.abspath(C.DATA)
_ENC_TAG = "fernet1"
_VALID_ENVS = ("sandbox", "development", "production")
_RATE_WINDOW = 300
_RATE_MAX = 5
_FAILED_LOGINS = {}  # ip -> list[float timestamps]


def _data_dir() -> str:
    return C.DATA


def _key_file_path() -> str:
    if os.path.abspath(_data_dir()) != _REPO_DATA:
        # Tests or custom DATA overrides keep the key inside the isolated directory
        return os.path.join(_data_dir(), "secret.key")
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        return os.path.join(base, "FinancialTracker", "secret.key")
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "financial-tracker", "secret.key")


def key_storage_label() -> str:
    if os.environ.get("APP_SECRET_KEY", "").strip():
        return "APP_SECRET_KEY environment variable"
    return _key_file_path()


def _get_master_secret() -> str:
    env_key = os.environ.get("APP_SECRET_KEY", "").strip()
    if env_key:
        return env_key

    pref = _key_file_path()
    legacy = os.path.join(_data_dir(), "secret.key")

    if os.path.exists(pref):
        with open(pref, encoding="utf-8") as f:
            val = f.read().strip()
        if val:
            if os.path.abspath(pref) != os.path.abspath(legacy) and os.path.exists(legacy):
                try:
                    os.remove(legacy)
                except OSError:
                    pass
            return val

    if os.path.abspath(pref) != os.path.abspath(legacy) and os.path.exists(legacy):
        with open(legacy, encoding="utf-8") as f:
            val = f.read().strip()
        if val:
            os.makedirs(os.path.dirname(pref), exist_ok=True)
            with open(pref, "w", encoding="utf-8") as f:
                f.write(val)
            try:
                os.chmod(pref, 0o600)
            except OSError:
                pass
            try:
                os.remove(legacy)
            except OSError:
                pass
            return val

    os.makedirs(os.path.dirname(pref), exist_ok=True)
    val = secrets.token_urlsafe(32)
    with open(pref, "w", encoding="utf-8") as f:
        f.write(val)
    try:
        os.chmod(pref, 0o600)
    except OSError:
        pass
    return val


def get_flask_secret() -> str:
    raw = _get_master_secret().encode("utf-8")
    return hashlib.sha256(b"flask:" + raw).hexdigest()


def _fernet() -> Fernet:
    raw = _get_master_secret().encode("utf-8")
    key = base64.urlsafe_b64encode(hashlib.sha256(b"fernet:" + raw).digest())
    return Fernet(key)


def encrypt_str(s: str) -> str:
    if not s:
        return ""
    return _fernet().encrypt(s.encode("utf-8")).decode("ascii")


def decrypt_str(tok: str) -> str:
    if not tok:
        return ""
    try:
        return _fernet().decrypt(tok.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError):
        return ""


def write_json(path: str, obj):
    """Atomically write any JSON-serializable object encrypted with Fernet."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    plaintext = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    ct = _fernet().encrypt(plaintext).decode("ascii")
    envelope = json.dumps({"_enc": _ENC_TAG, "ct": ct})
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(envelope)
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def read_json(path: str, default, migrate: bool = True):
    """Read Fernet-encrypted JSON (auto-migrating legacy plaintext JSON if migrate=True)."""
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as f:
        doc = json.load(f)
    if isinstance(doc, dict) and doc.get("_enc") == _ENC_TAG:
        try:
            raw = _fernet().decrypt(doc["ct"].encode("ascii"))
        except (InvalidToken, KeyError, ValueError, TypeError) as e:
            raise RuntimeError(
                f"Cannot decrypt {os.path.basename(path)}: encryption key mismatch."
            ) from e
        return json.loads(raw.decode("utf-8"))
    if migrate:
        write_json(path, doc)
    return doc


def migrate_all_data() -> int:
    """Encrypt any legacy plaintext .json files under data/ in place."""
    root = _data_dir()
    if not os.path.isdir(root):
        return 0
    count = 0
    for dirpath, _, filenames in os.walk(root):
        for fn in filenames:
            if not fn.endswith(".json"):
                continue
            full = os.path.join(dirpath, fn)
            with open(full, encoding="utf-8") as f:
                doc = json.load(f)
            if not (isinstance(doc, dict) and doc.get("_enc") == _ENC_TAG):
                write_json(full, doc)
                count += 1
    return count


# ---------- User accounts ----------

def _users_file() -> str:
    return os.path.join(_data_dir(), "users.json")


def has_users() -> bool:
    return bool(read_json(_users_file(), {}))


def create_user(username: str, password: str) -> tuple[bool, str]:
    u = (username or "").strip()
    if len(u) < 2:
        return False, "Username must be at least 2 characters."
    if len(password or "") < 8:
        return False, "Password must be at least 8 characters."
    users = read_json(_users_file(), {})
    if u in users:
        return False, "That username already exists."
    users[u] = {
        "pw": generate_password_hash(password),
        "created": datetime.now().isoformat(timespec="seconds"),
    }
    write_json(_users_file(), users)
    return True, ""


def verify_user(username: str, password: str) -> bool:
    u = (username or "").strip()
    users = read_json(_users_file(), {})
    rec = users.get(u)
    if not rec or not password:
        return False
    return check_password_hash(rec["pw"], password)


def change_password(username: str, current_pw: str, new_pw: str) -> tuple[bool, str]:
    u = (username or "").strip()
    users = read_json(_users_file(), {})
    rec = users.get(u)
    if not rec or not check_password_hash(rec["pw"], current_pw or ""):
        return False, "Current password is incorrect."
    if len(new_pw or "") < 8:
        return False, "New password must be at least 8 characters."
    rec["pw"] = generate_password_hash(new_pw)
    write_json(_users_file(), users)
    return True, ""


# ---------- Zero-PII Two-Factor Auth (TOTP RFC 6238 + recovery codes) ----------

_RECOVERY_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"


def generate_totp_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def _normalize_b32(secret: str) -> bytes:
    s = (secret or "").strip().replace(" ", "").upper()
    pad = (-len(s)) % 8
    return base64.b32decode(s + ("=" * pad), casefold=True)


def totp_code(secret: str, for_time: float | None = None, step: int = 30) -> str:
    key = _normalize_b32(secret)
    counter = int((time.time() if for_time is None else for_time) // step)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code_int = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return f"{code_int % 1_000_000:06d}"


def verify_totp(secret: str, code: str, window: int = 1, step: int = 30) -> bool:
    cleaned = "".join(ch for ch in (code or "") if ch.isdigit())
    if len(cleaned) != 6 or not secret:
        return False
    now = time.time()
    try:
        for delta in range(-window, window + 1):
            expected = totp_code(secret, for_time=now + delta * step, step=step)
            if hmac.compare_digest(expected, cleaned):
                return True
    except Exception:
        return False
    return False


def totp_uri(username: str, secret: str, issuer: str = "Budget Sorter") -> str:
    label = quote(f"{issuer}:{username}", safe=":")
    return (
        f"otpauth://totp/{label}?secret={quote(secret, safe='')}"
        f"&issuer={quote(issuer, safe='')}&algorithm=SHA1&digits=6&period=30"
    )


def generate_recovery_codes(n: int = 8) -> list[str]:
    codes = []
    for _ in range(n):
        part1 = "".join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(4))
        part2 = "".join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(4))
        codes.append(f"{part1}-{part2}")
    return codes


def _norm_recovery(code: str) -> str:
    return "".join(ch for ch in (code or "").upper() if ch.isalnum())


def has_2fa(username: str) -> bool:
    rec = read_json(_users_file(), {}).get((username or "").strip()) or {}
    return bool(rec.get("totp_secret_enc"))


def recovery_codes_left(username: str) -> int:
    rec = read_json(_users_file(), {}).get((username or "").strip()) or {}
    return len(rec.get("recovery_hashes") or [])


def enable_2fa(username: str, secret: str, recovery_codes: list[str]) -> bool:
    u = (username or "").strip()
    users = read_json(_users_file(), {})
    rec = users.get(u)
    if not rec:
        return False
    rec["totp_secret_enc"] = encrypt_str(secret)
    rec["recovery_hashes"] = [generate_password_hash(_norm_recovery(c)) for c in recovery_codes]
    rec["totp_enabled_at"] = datetime.now().isoformat(timespec="seconds")
    write_json(_users_file(), users)
    return True


def disable_2fa(username: str, password: str) -> tuple[bool, str]:
    u = (username or "").strip()
    users = read_json(_users_file(), {})
    rec = users.get(u)
    if not rec or not check_password_hash(rec["pw"], password or ""):
        return False, "Current password is incorrect."
    rec.pop("totp_secret_enc", None)
    rec.pop("recovery_hashes", None)
    rec.pop("totp_enabled_at", None)
    write_json(_users_file(), users)
    return True, ""


def verify_2fa(username: str, code: str) -> tuple[bool, str]:
    """Verify either a 6-digit TOTP code or a single-use recovery code.

    Returns (ok, method) where method is 'totp', 'recovery', or ''.
    """
    u = (username or "").strip()
    users = read_json(_users_file(), {})
    rec = users.get(u)
    if not rec or not rec.get("totp_secret_enc"):
        return False, ""
    secret = decrypt_str(rec["totp_secret_enc"])
    if verify_totp(secret, code):
        return True, "totp"
    norm = _norm_recovery(code)
    if norm:
        hashes = list(rec.get("recovery_hashes") or [])
        for idx, h in enumerate(hashes):
            if check_password_hash(h, norm):
                hashes.pop(idx)
                rec["recovery_hashes"] = hashes
                write_json(_users_file(), users)
                return True, "recovery"
    return False, ""


# ---------- Login rate limiting ----------

def _prune(ip: str, now: float) -> list[float]:
    ts = [t for t in _FAILED_LOGINS.get(ip, []) if now - t < _RATE_WINDOW]
    if ts:
        _FAILED_LOGINS[ip] = ts
    else:
        _FAILED_LOGINS.pop(ip, None)
    return ts


def is_rate_limited(ip: str) -> tuple[bool, int]:
    now = time.monotonic()
    ts = _prune(ip or "unknown", now)
    if len(ts) >= _RATE_MAX:
        wait = max(1, int(_RATE_WINDOW - (now - ts[0])))
        return True, wait
    return False, 0


def record_failure(ip: str):
    key = ip or "unknown"
    now = time.monotonic()
    ts = _prune(key, now)
    ts.append(now)
    _FAILED_LOGINS[key] = ts


def clear_failures(ip: str):
    _FAILED_LOGINS.pop(ip or "unknown", None)


# ---------- Plaid credentials (encrypted at rest) ----------

def _plaid_config_file() -> str:
    return os.path.join(_data_dir(), "plaid_config.json")


def get_plaid_creds() -> dict:
    saved = read_json(_plaid_config_file(), {})
    env_cid = os.environ.get("PLAID_CLIENT_ID", "").strip()
    env_sec = os.environ.get("PLAID_SECRET", "").strip()
    env_name = os.environ.get("PLAID_ENV", "").strip().lower()
    env_redir = os.environ.get("PLAID_REDIRECT_URI", "").strip()

    cid = env_cid or (saved.get("client_id") or "").strip()
    sec = env_sec or decrypt_str(saved.get("secret_enc", ""))
    env = env_name or (saved.get("env") or "sandbox").strip().lower()
    if env not in _VALID_ENVS:
        env = "sandbox"
    redir = env_redir or (saved.get("redirect_uri") or "").strip()

    return {
        "client_id": cid,
        "secret": sec,
        "env": env,
        "redirect_uri": redir,
        "configured": bool(cid and sec),
        "from_env": bool(env_cid and env_sec),
        "has_saved_secret": bool(saved.get("secret_enc")),
    }


def save_plaid_creds(client_id: str, secret: str, env: str, redirect_uri: str = ""):
    saved = read_json(_plaid_config_file(), {})
    env = (env or "sandbox").strip().lower()
    if env not in _VALID_ENVS:
        env = "sandbox"
    secret = (secret or "").strip()
    secret_enc = encrypt_str(secret) if secret else saved.get("secret_enc", "")
    rec = {
        "client_id": (client_id or "").strip(),
        "secret_enc": secret_enc,
        "env": env,
        "redirect_uri": (redirect_uri or "").strip(),
    }
    write_json(_plaid_config_file(), rec)


# ---------- LAN IP helper ----------

def get_lan_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()

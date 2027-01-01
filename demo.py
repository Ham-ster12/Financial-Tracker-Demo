"""Run the app with fake demo data:  python demo.py   (login: demo / demodemo123)
Uses an isolated folder (demo_data/) so your real data is never touched."""
import os, random, uuid, shutil
from datetime import date, timedelta
import categories as C

C.DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "demo_data")
C.RULES_FILE = os.path.join(C.DATA, "rules.json")
shutil.rmtree(C.DATA, ignore_errors=True)
os.makedirs(os.path.join(C.DATA, "sessions"))
os.environ.setdefault("APP_SECRET_KEY", "demo-only-key-not-secret")

import security
import app as A

A.app.config["DEMO_MODE"] = True

random.seed(7)
today = date.today()
txs = []
def add(d, desc, amt):
    txs.append({"date": d.isoformat(), "description": desc, "amount": round(amt, 2)})

SPEND = [
    ("WHOLE FOODS MARKET", 45, 140, 6), ("TRADER JOES", 30, 90, 4), ("STARBUCKS", 4, 9, 12),
    ("CHIPOTLE", 11, 22, 5), ("UBER EATS", 18, 45, 4), ("SHELL GAS STATION", 35, 65, 4),
    ("AMAZON MARKETPLACE", 12, 120, 6), ("TARGET", 20, 110, 3), ("UBER TRIP", 9, 30, 4),
    ("CVS PHARMACY", 8, 40, 2), ("AMC THEATRES", 15, 40, 1),
]
for m in range(3):
    base = (today.replace(day=1) - timedelta(days=30 * m))
    base = base.replace(day=1)
    add(base + timedelta(days=0), "ACME CORP PAYROLL DIRECT DEP", 3200)
    add(base + timedelta(days=14), "ACME CORP PAYROLL DIRECT DEP", 3200)
    add(base + timedelta(days=0), "SUNSET APARTMENTS RENT", -1650)
    add(base + timedelta(days=4), "PG&E ELECTRIC", -random.uniform(70, 120))
    add(base + timedelta(days=6), "COMCAST XFINITY INTERNET", -69.99)
    add(base + timedelta(days=8), "NETFLIX.COM", -15.49)
    add(base + timedelta(days=8), "SPOTIFY USA", -11.99)
    add(base + timedelta(days=10), "PLANET FITNESS", -24.99)
    add(base + timedelta(days=12), "STATE FARM INSURANCE", -112)
    for name, lo, hi, n in SPEND:
        for _ in range(n):
            d = base + timedelta(days=random.randint(0, 27))
            if d <= today:
                add(d, name, -random.uniform(lo, hi))
txs = [t for t in txs if t["date"] <= today.isoformat()]
txs.sort(key=lambda t: t["date"])
A.apply_rules(txs)

sid = "demo"
A.SESSIONS[sid] = {"name": "demo_checking_statement.csv", "txs": txs, "info": {}}
A.save(sid)

security.create_user("demo", "demodemo123")
iso = today.isoformat()
A._write(A._accounts_file(), [
    {"id": "d1", "provider": "Chase", "last4": "4821", "balance": 2840.12, "limit": 9000, "min_payment": 85, "due": "", "apr": "22.99%", "as_of": iso, "source": "demo"},
    {"id": "d2", "provider": "Capital One", "last4": "1093", "balance": 1215.40, "limit": 5000, "min_payment": 40, "due": "", "apr": "26.49%", "as_of": iso, "source": "demo"},
    {"id": "d3", "provider": "Discover", "last4": "7765", "balance": 430.00, "limit": 6000, "min_payment": 25, "due": "", "apr": "19.99%", "as_of": iso, "source": "demo"},
])
A._write(A._plaid_overview_file(), {
    "depository": [
        {"account_id": "a1", "item_id": "i1", "institution": "Demo Bank", "name": "Everyday Checking", "subtype": "checking", "last4": "0001", "current": 4310.55, "available": 4210.55},
        {"account_id": "a2", "item_id": "i1", "institution": "Demo Bank", "name": "High-Yield Savings", "subtype": "savings", "last4": "0002", "current": 12750.00, "available": 12750.00},
    ],
    "investments": [
        {"account_id": "a3", "item_id": "i2", "institution": "Demo Brokerage", "name": "Roth IRA", "subtype": "roth", "last4": "9911", "balance": 18420.30,
         "holdings": [
            {"ticker": "VTI", "name": "Vanguard Total Stock Market ETF", "qty": 60, "price": 260.5, "value": 15630.0, "cost": 12800.0},
            {"ticker": "VXUS", "name": "Vanguard Total Intl Stock ETF", "qty": 45, "price": 61.96, "value": 2788.2, "cost": 2500.0}]},
    ],
})

if __name__ == "__main__":
    print("Demo running -> http://localhost:5001  login: demo / demodemo123")
    A.app.run(host="0.0.0.0", port=5001)

app = A.app

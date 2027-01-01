"""Extract transactions (date, description, amount) from CSV/XLSX/PDF."""
import csv, io, re

DATE_RE = r"(\d{1,2}/\d{1,2}(?:/\d{2,4})?|\d{4}-\d{2}-\d{2})"
AMT_RE = r"(-?\$?\(?-?[\d,]+\.\d{2}\)?-?)"
LINE_RE = re.compile(rf"^{DATE_RE}\s+(.+?)\s+{AMT_RE}(?:\s+{AMT_RE})?$")

def to_amount(s):
    if s is None: return None
    if isinstance(s, (int, float)): return float(s)
    s = str(s).strip()
    neg = "(" in s or s.startswith("-") or s.endswith("-")
    s = re.sub(r"[^\d.]", "", s)
    if not s: return None
    return -float(s) if neg else float(s)

def from_rows(rows):
    """rows: list of lists, first non-empty row containing headers."""
    rows = [r for r in rows if any(c not in (None, "") for c in r)]
    if not rows: return []
    hdr = [str(c or "").strip().lower() for c in rows[0]]
    def find(*names):
        for i, h in enumerate(hdr):
            if any(n in h for n in names): return i
    di = find("date"); ni = find("description", "merchant", "payee", "name", "memo", "details")
    ai = find("amount"); debit = find("debit", "withdrawal"); credit = find("credit", "deposit")
    if di is None or ni is None or (ai is None and debit is None):
        raise ValueError("Couldn't find Date / Description / Amount columns. Headers seen: " + ", ".join(hdr))
    out = []
    for r in rows[1:]:
        r = list(r) + [None] * len(hdr)
        if ai is not None:
            amt = to_amount(r[ai])
        else:
            d, c = to_amount(r[debit]), to_amount(r[credit]) if credit is not None else None
            amt = -abs(d) if d else (abs(c) if c else None)
        if amt is None or not r[ni]: continue
        out.append({"date": str(r[di])[:10], "description": str(r[ni]).strip(), "amount": amt})
    return out

def from_pdf(file):
    import pdfplumber
    out = []
    with pdfplumber.open(file) as pdf:
        for page in pdf.pages:
            for line in (page.extract_text() or "").splitlines():
                m = LINE_RE.match(line.strip())
                if m:
                    # with two trailing numbers, the last is usually a running balance
                    amt = to_amount(m.group(3))
                    out.append({"date": m.group(1), "description": m.group(2), "amount": amt})
    if not out:
        raise ValueError("No transactions found in PDF (scanned/image PDFs aren't supported).")
    return out

def iso_date(s):
    from datetime import datetime
    s = str(s).strip()[:10] if re.match(r"\d{4}-\d{2}-\d{2}", str(s).strip()) else str(s).strip()
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%m-%d-%Y", "%d-%b-%Y", "%b %d, %Y", "%B %d, %Y"):
        try: return datetime.strptime(s, fmt).strftime("%Y-%m-%d")
        except ValueError: pass
    try:
        return datetime.strptime(s + f"/{datetime.now().year}", "%m/%d/%Y").strftime("%Y-%m-%d")
    except ValueError:
        return None

def parse(filename, data):
    txs = _parse(filename, data)
    for t in txs:
        t["date"] = iso_date(t["date"]) or t["date"]
    txs = [t for t in txs if re.match(r"\d{4}-\d{2}-\d{2}$", t["date"])]
    if not txs:
        raise ValueError("Found rows but couldn't read any dates.")
    # credit-card style exports list purchases as positive numbers: flip so spending is negative
    if sum(t["amount"] > 0 for t in txs) > 0.7 * len(txs):
        for t in txs: t["amount"] = -t["amount"]
    return txs

def _parse(filename, data):
    name = filename.lower()
    if name.endswith(".csv"):
        return from_rows(list(csv.reader(io.StringIO(data.decode("utf-8-sig", "replace")))))
    if name.endswith((".xlsx", ".xlsm")):
        import openpyxl
        ws = openpyxl.load_workbook(io.BytesIO(data), data_only=True).active
        return from_rows([list(r) for r in ws.iter_rows(values_only=True)])
    if name.endswith(".pdf"):
        return from_pdf(io.BytesIO(data))
    raise ValueError("Unsupported file type. Use CSV, XLSX or PDF.")

# ---------- statement summary extraction (balances, interest, APY, ...) ----------
LABELS = {
    "Current balance": ["current balance", "ending balance", "closing balance", "new balance", "statement balance"],
    "Beginning balance": ["beginning balance", "opening balance", "previous balance"],
    "Interest paid (period)": ["monthly interest paid", "interest paid this period", "interest earned this period", "interest paid"],
    "APY earned": ["annual percentage yield earned", "annual percentage yield", "apy earned", "apy"],
    "Interest paid (year to date)": ["year-to-date interest paid", "year to date interest paid", "ytd interest paid", "interest paid year to date"],
    "Total deposits": ["total deposits", "deposits and other credits", "total credits"],
    "Total withdrawals": ["total withdrawals", "withdrawals and other debits", "total debits"],
    "Minimum payment due": ["minimum payment due", "minimum payment"],
    "Payment due date": ["payment due date"],
    "Credit limit": ["credit limit", "total credit line"],
    "APR": ["purchase apr", "annual percentage rate"],
    "Statement period": ["statement period"],
    "Statement date": ["statement date", "statement closing date", "closing date"],
}
_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.? \d{1,2}, \d{4}"
_VAL = re.compile(rf"(-?\$\s?[\d,]+\.\d{{2}}|\d+(?:\.\d+)?\s?%|{_MONTH}|\d{{1,2}}/\d{{1,2}}/\d{{2,4}})", re.I)
_ASOF = re.compile(rf"as of ({_MONTH}|\d{{1,2}}/\d{{1,2}}/\d{{2,4}})", re.I)
_LBL = sorted(((p, k) for k, ps in LABELS.items() for p in ps), key=lambda x: -len(x[0]))
_LBL_RE = re.compile("|".join(re.escape(p) for p, _ in _LBL), re.I)
_LBL_KEY = {p: k for p, k in _LBL}

def pdf_text(data):
    import pdfplumber
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        return "\n".join((p.extract_text() or "") for p in pdf.pages)

def extract_info(filename, data):
    if not filename.lower().endswith(".pdf"): return {}
    try: text = pdf_text(data)
    except Exception: return {}
    text = re.sub(r"[¹²³*†]", "", text)
    lines = [l.strip() for l in text.splitlines()]
    info = {}
    for n, line in enumerate(lines):
        found = [(m.start(), m.end(), _LBL_KEY[m.group(0).lower()]) for m in _LBL_RE.finditer(line)]
        if not found: continue
        keys = [k for _, _, k in found]
        tail = line[found[-1][1]:] if len(found) == 1 else line
        vals = [(m.group(0)) for m in _VAL.finditer(tail)]
        src = n
        if len(vals) < len(keys):          # values sit on the following line(s)
            for j in range(n + 1, min(n + 3, len(lines))):
                v2 = [m.group(0) for m in _VAL.finditer(lines[j])]
                if len(v2) >= 1: vals, src = v2, j; break
        for k, v in zip(keys, vals):
            info.setdefault(k, v.strip())
        asof = _ASOF.search(" ".join(lines[n:src + 2]))
        if asof and "Current balance" in keys: info.setdefault("As of", asof.group(1))
    low = text.lower()
    info["_card"] = any(w in low for w in ("minimum payment", "credit limit", "credit line", "credit card", "payment due"))
    info["_provider"] = detect_provider(text, filename)
    m = re.search(r"(?:ending in|account (?:number|ending)[^\d\n]{0,20}|card ending)\D{0,6}(\d{4})\b", text, re.I)
    info["_last4"] = m.group(1) if m else ""
    # derive net change
    try:
        c, b = to_amount(info["Current balance"]), to_amount(info["Beginning balance"])
        info["Net change"] = f"{'+' if c-b>=0 else '-'}${abs(c-b):,.2f}"
    except (KeyError, TypeError): pass
    return info


PROVIDERS = [  # most specific first (co-branded cards are often issued by Chase/Citi/etc.)
    ("Amazon Prime Visa", ["prime visa", "amazon prime rewards", "amazon rewards visa", "amazon visa"]),
    ("Southwest", ["southwest"]),
    ("SoFi", ["sofi"]),
    ("Chase", ["chase"]),
    ("Bank of America", ["bank of america", "bofa", "bankofamerica"]),
    ("Citi", ["citibank", "citi "]),
    ("Capital One", ["capital one", "capitalone"]),
    ("Discover", ["discover"]),
    ("American Express", ["american express", "amex"]),
    ("Wells Fargo", ["wells fargo", "wellsfargo"]),
    ("Barclays", ["barclay"]),
    ("Apple Card", ["apple card"]),
    ("Synchrony", ["synchrony"]),
]

def detect_provider(text, filename=""):
    head = (text[:900] + " " + filename).lower()
    for scope in (head, text.lower()):
        for name, kws in PROVIDERS:
            if any(k in scope for k in kws): return name
    return ""

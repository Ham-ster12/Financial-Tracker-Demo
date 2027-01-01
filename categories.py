"""Keyword rules: built-in defaults + merchants you teach it (data/rules.json)."""
import json, os, re

DATA = os.path.join(os.path.dirname(__file__), "data")
RULES_FILE = os.path.join(DATA, "rules.json")

DEFAULT_RULES = {
    "Transfers": ["transfer to sav", "transfer from sav", "transfer to chk", "transfer from chk",
                  "online transfer", "internal transfer", "transfer to", "transfer from", "xfer", "money move", "moneymove",
                  "to checking", "from checking",
                  "chase credit crd", "citi autopay", "applecard gsbank", "barclaycard us",
                  "savings transfer", "to savings", "from savings", "credit card payment",
                  "autopay", "payment thank you", "online payment", "epayment", "mobile payment"],
    "Zelle & Cash App": ["zelle", "cash app", "cashapp", "venmo", "paypal inst", "apple cash"],
    "Income": ["payroll", "direct dep", "direct deposit", "dir dep", "quickbooks", "qbooks", "intuit", "gusto",
               "paychex", "adp ", "paylocity", "rippling", "ach credit", "salary", "paycheck", "interest paid", "tax refund"],
    "Dining": [
        "chick fil a", "mcdonald", "burger king", "wendy", "taco bell", "chipotle", "subway", "kfc",
        "popeyes", "five guys", "in n out", "whataburger", "sonic drive", "arby", "jack in the box",
        "dairy queen", "panda express", "panera", "domino", "pizza", "papa john", "little caesars",
        "wingstop", "buffalo wild", "raising cane", "zaxby", "culver", "jersey mike", "jimmy john",
        "firehouse sub", "qdoba", "moe s", "del taco", "carls jr", "hardee", "dunkin", "starbucks",
        "dutch bros", "tim hortons", "krispy kreme", "baskin", "cold stone", "smoothie king", "jamba",
        "ihop", "denny", "waffle house", "cracker barrel", "applebee", "chili s", "olive garden",
        "red lobster", "outback", "texas roadhouse", "longhorn", "red robin", "cheesecake factory",
        "buffalo", "bbq", "grill", "diner", "bistro", "kitchen", "cafe", "coffee", "bakery", "donut",
        "sushi", "ramen", "thai", "taqueria", "taco", "burger", "wings", "steakhouse", "restaurant",
        "pub", "tavern", "brewery", "bar &", "doordash", "dd *", "uber eats", "ubereats", "grubhub",
        "postmates", "seamless", "sq *", "tst*", "tst *", "toast", "boba", "creamery", "ice cream",
        "chophouse", "eatery", "deli", "noodle", "pho", "pizzeria", "cantina", "food truck",
    ],
    "Groceries": [
        "walmart", "wal mart", "wm supercenter", "kroger", "safeway", "trader joe", "whole foods",
        "aldi", "costco", "sam s club", "publix", "h e b", "heb", "meijer", "wegmans", "albertsons",
        "food lion", "giant", "stop & shop", "winn dixie", "sprouts", "save a lot", "piggly",
        "harris teeter", "fred meyer", "ralphs", "vons", "fresh market", "grocery", "supermarket",
        "market basket", "instacart", "lidl", "winco", "smith s food",
    ],
    "Gas & Auto": [
        "shell", "chevron", "exxon", "mobil", "bp ", "sunoco", "marathon", "valero", "citgo",
        "speedway", "wawa", "sheetz", "racetrac", "quiktrip", "qt ", "circle k", "7 eleven",
        "casey s", "pilot", "love s", "murphy usa", "murphy express", "kwik", "buc ee", "fuel",
        "gas station", "autozone", "o reilly", "advance auto", "napa auto", "jiffy lube", "valvoline",
        "car wash", "geico", "progressive", "state farm", "allstate", "dmv", "parking", "toll",
    ],
    "Transport": ["uber", "lyft", "transit", "metro", "amtrak", "greyhound", "taxi", "bird scooter"],
    "Subscriptions": [
        "netflix", "spotify", "hulu", "disney", "hbo", "max.com", "paramount", "peacock", "youtube",
        "apple.com/bill", "apple com bill", "itunes", "google *", "google play", "icloud", "amazon prime",
        "prime video", "audible", "patreon", "onlyfans", "openai", "chatgpt", "adobe", "microsoft",
        "dropbox", "playstation", "xbox", "nintendo", "steam", "twitch", "crunchyroll", "gym",
        "planet fitness", "anytime fitness", "la fitness", "membership", "subscription",
    ],
    "Utilities & Bills": [
        "electric", "power", "water", "sewer", "comcast", "xfinity", "spectrum", "verizon", "at&t",
        "att ", "t mobile", "tmobile", "sprint", "cricket", "boost mobile", "mint mobile", "internet",
        "cox", "centurylink", "gas co", "energy", "utilities", "rent", "mortgage", "insurance",
    ],
    "Shopping": [
        "amazon", "amzn", "target", "best buy", "ebay", "etsy", "temu", "shein", "aliexpress",
        "home depot", "lowe s", "ikea", "kohl", "macy", "nordstrom", "tj maxx", "marshalls", "ross",
        "burlington", "old navy", "gap", "h&m", "zara", "nike", "adidas", "foot locker", "dick s",
        "academy sports", "dollar tree", "dollar general", "five below", "big lots", "bed bath",
        "michaels", "hobby lobby", "joann", "ulta", "sephora", "bath & body", "gamestop", "barnes",
        "walgreens", "cvs", "rite aid", "pharmacy", "apple store", "shop", "store",
    ],
    "Entertainment": [
        "amc", "regal", "cinemark", "theater", "theatre", "movie", "ticketmaster", "stubhub",
        "seatgeek", "bowling", "arcade", "dave & buster", "topgolf", "golf", "concert", "museum",
        "zoo", "six flags", "disney world", "casino", "draftkings", "fanduel",
    ],
    "Health": ["doctor", "clinic", "hospital", "dental", "dentist", "medical", "urgent care", "optical", "vision"],
    "Travel": ["airlines", "airline", "delta air", "united air", "southwest", "american air", "jetblue", "spirit air",
               "hotel", "marriott", "hilton", "hyatt", "airbnb", "vrbo", "expedia", "booking.com", "motel", "inn "],
    "Fees & ATM": ["atm", "overdraft", "service fee", "monthly fee", "maintenance fee", "foreign transaction", "nsf"],
}

NOISE = {"purchase", "authorized", "pos", "debit", "card", "ach", "web", "pmt", "payment", "checkcard",
         "recurring", "online", "visa", "mastercard", "on", "the", "inc", "llc"}

def clean(desc):
    """Lowercase, drop dates/numbers/#refs/punctuation -> space separated words."""
    d = desc.lower().replace("&", " & ")
    d = re.sub(r"\d{1,2}/\d{1,2}(/\d{2,4})?", " ", d)
    d = re.sub(r"#?\d+", " ", d)
    d = re.sub(r"[^a-z&*.]", " ", d)
    return " ".join(w for w in d.split() if w not in NOISE)

def _hit(kw, text, squashed):
    kw = kw.lower().strip()
    k = clean(kw) if not any(c in kw for c in "*&.") else kw
    if not k: return False
    if k in text.split() or f" {k} " in f" {text} ":
        return True
    # prefix/substring match for longer keywords ("burger" in "burgerfi")
    return len(k) >= 5 and (k in text or k.replace(" ", "") in squashed)

def _rules_file():
    return os.path.join(DATA, "rules.json")

def load_learned():
    import security
    return security.read_json(_rules_file(), {})

def load_rules():
    """Learned rules first (they win), then defaults."""
    cfg = load_cfg()
    al = cfg["aliases"]
    merged = {}
    for src in (load_learned(), DEFAULT_RULES):
        for c, k in src.items():
            tgt = resolve(c, al)
            lst = merged.setdefault(tgt, [])
            lst.extend(x for x in k if x not in lst)
    for c in cfg["extra"]:
        merged.setdefault(resolve(c, al), [])
    return merged

def merge_learned(src, dst):
    """Move keywords the app learned for `src` over to `dst`."""
    import security
    learned = load_learned()
    if src in learned:
        kws = learned.pop(src)
        lst = learned.setdefault(dst, [])
        lst.extend(x for x in kws if x not in lst)
        security.write_json(_rules_file(), learned)

def normalize(desc):
    words = [w for w in clean(desc).split() if len(w) > 1 or w == "a"]
    return " ".join(words[:3] if words[:1] and len(words[0]) < 4 else words[:2])

def _cfg_file():
    return os.path.join(DATA, "categories.json")

def load_cfg():
    """User category layout: {"aliases": {old: new}, "extra": [empty categories you added]}."""
    import security
    cfg = security.read_json(_cfg_file(), {}) or {}
    cfg.setdefault("aliases", {})
    cfg.setdefault("extra", [])
    return cfg

def save_cfg(cfg):
    import security
    security.write_json(_cfg_file(), cfg)

def resolve(cat, aliases=None):
    """Follow merges (A -> B -> C) so merged-away names never come back."""
    aliases = load_cfg()["aliases"] if aliases is None else aliases
    seen = set()
    while cat in aliases and cat not in seen:
        seen.add(cat)
        cat = aliases[cat]
    return cat

def categorize(desc, rules=None):
    text = clean(desc)
    squashed = text.replace(" ", "")
    learned = load_learned()
    for source in (learned, DEFAULT_RULES):
        for cat, kws in source.items():
            if any(_hit(k, text, squashed) for k in kws):
                return resolve(cat)
    return None

def learn(desc, category, rules=None):
    import security
    kw = normalize(desc)
    if not kw: return
    learned = load_learned()
    category = resolve(category)
    learned.setdefault(category, [])
    if kw not in learned[category]:
        learned[category].append(kw)
    security.write_json(_rules_file(), learned)

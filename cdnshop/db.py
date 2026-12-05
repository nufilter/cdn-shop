"""دیتابیس SQLite. پول همه‌جا به «میلی‌تومان» (عدد صحیح) ذخیره می‌شود تا هیچ گردکردنی حق کسی را نخورد."""
import json
import sqlite3
import threading
import time

from . import config

_local = threading.local()
LOCK = threading.RLock()        # همه تغییرات پولی زیر این قفل

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY, username TEXT, name TEXT,
  balance INTEGER NOT NULL DEFAULT 0,            -- میلی‌تومان
  joined INTEGER, banned INTEGER DEFAULT 0, warn_level INTEGER DEFAULT 0,
  last_menu INTEGER, last_sticker INTEGER, state TEXT, state_data TEXT,
  stickers INTEGER DEFAULT 1, ref_by INTEGER, warn_at INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS accounts(
  id INTEGER PRIMARY KEY AUTOINCREMENT, provider TEXT, label TEXT, cred TEXT,
  status TEXT DEFAULT 'ok', last_error TEXT, max_services INTEGER, created INTEGER, info TEXT
);
CREATE TABLE IF NOT EXISTS services(
  id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, kind TEXT, provider TEXT,
  account_id INTEGER, remote_id TEXT, domain TEXT, origin_ip TEXT, origin_port INTEGER,
  status TEXT, created INTEGER, label TEXT, charged_bytes INTEGER DEFAULT 0,
  charged_mt INTEGER DEFAULT 0, last_poll INTEGER, error TEXT, paused_by TEXT
);
CREATE TABLE IF NOT EXISTS usage(
  service_id INTEGER, hour INTEGER, up INTEGER DEFAULT 0, down INTEGER DEFAULT 0,
  PRIMARY KEY(service_id, hour)
);
CREATE TABLE IF NOT EXISTS tx(
  id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, amount INTEGER, kind TEXT,
  ref TEXT, note TEXT, created INTEGER, balance_after INTEGER
);
CREATE INDEX IF NOT EXISTS tx_user ON tx(user_id, created);
CREATE TABLE IF NOT EXISTS invoices(
  id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, amount INTEGER, method TEXT,
  status TEXT, created INTEGER, paid_at INTEGER, token TEXT UNIQUE, data TEXT, credited INTEGER
);
CREATE TABLE IF NOT EXISTS used_tx(hash TEXT PRIMARY KEY, invoice_id INTEGER, created INTEGER);
CREATE TABLE IF NOT EXISTS ipn_seen(key TEXT PRIMARY KEY, created INTEGER);
CREATE TABLE IF NOT EXISTS tickets(
  id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, subject TEXT, status TEXT,
  created INTEGER, updated INTEGER
);
CREATE TABLE IF NOT EXISTS ticket_msgs(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ticket_id INTEGER, from_admin INTEGER, text TEXT,
  photo TEXT, created INTEGER
);
CREATE TABLE IF NOT EXISTS tutorials(
  id INTEGER PRIMARY KEY AUTOINCREMENT, panel TEXT, kind TEXT, title TEXT, body TEXT,
  image TEXT, file_id TEXT, sort INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS logins(token TEXT PRIMARY KEY, user_id INTEGER, kind TEXT, created INTEGER, ok INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT, created INTEGER, level TEXT, text TEXT);
"""

DEFAULTS = {
    "shop_name": "CDN Shop",
    "price_ws": 2500,            # تومان به ازای هر گیگابایت
    "price_xhttp": 2500,
    "price_cf": 3500,
    "count_mode": "both",        # both = آپلود+دانلود ، down = فقط دانلود
    "min_balance_create": 20000,  # حداقل موجودی برای ساخت سرویس (تومان)
    "max_services_user": 10,
    "warn_levels": [50000, 20000, 5000],   # هشدار وقتی موجودی از این‌ها کمتر شد (تومان)
    "warn_hours": 6,             # هشدار وقتی با مصرف فعلی کمتر از این چند ساعت مانده
    "credit_limit": 0,           # تا چه حد منفی (تومان) سرویس قطع نشود
    "poll_minutes": 5,
    "fastly_max_services": 5,
    "auto_migrate": True,
    "fastly_front": "",          # آدرس پیشنهادی برای کانفیگ (IP/دامین تمیز فستلی)
    "cf_front": "www.coursera.org",
    "blocked_asns": [210644, 216246],
    "blocked_words": ["aeza"],
    "blocked_cidrs": [],
    "guard_fail_closed": True,
    "allowed_ports_cf": "80,443,1024-65535",
    "topup_presets": [100000, 200000, 500000, 1000000],
    "topup_min": 50000,
    "topup_max": 50000000,
    "cards": [],                 # [{"number","holder","bank","active":true}]
    "card_unique": True,
    "card_minutes": 30,
    "card_ask_phone": False,
    "pay_card": True, "pay_tronado": False, "pay_bep20": False, "pay_trx": False,
    "pay_trc20": False, "pay_ton": False,
    "tronado_key": "", "tronado_wallet": "", "tronado_sigkey": "", "tronado_wage": 0,
    "wallet_bep20": "", "wallet_tron": "", "wallet_ton": "",
    "bsc_rpc": "https://bsc-dataseed.bnbchain.org",
    "trongrid_key": "", "toncenter_key": "",
    "rate_mode": "auto",          # auto = نوبیتکس ، manual
    "rate_usdt": 0, "rate_trx": 0, "rate_ton": 0,   # تومان (برای حالت دستی)
    "crypto_markup": 0,           # درصد
    "sticker_set": "", "stickers_on": True, "sticker_cleanup": True,
    "support_username": "",
    "welcome_text": "",
    "app_url": "",
    "maintenance": False,
}


def conn():
    c = getattr(_local, "c", None)
    if c is None:
        c = sqlite3.connect(config.DB_PATH, timeout=30, isolation_level=None, check_same_thread=False)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA busy_timeout=30000")
        _local.c = c
    return c


def init():
    conn().executescript(SCHEMA)


def q(sql, *a):
    return conn().execute(sql, a).fetchall()


def q1(sql, *a):
    return conn().execute(sql, a).fetchone()


def ex(sql, *a):
    return conn().execute(sql, a)


def now():
    return int(time.time())


# ----------------------------------------------------------- settings
_scache = {}


def get(key, default=None):
    if key in _scache:
        return _scache[key]
    r = q1("SELECT value FROM settings WHERE key=?", key)
    v = json.loads(r["value"]) if r else DEFAULTS.get(key, default)
    _scache[key] = v
    return v


def set(key, value):  # noqa: A001
    ex("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
       key, json.dumps(value, ensure_ascii=False))
    _scache[key] = value


def all_settings():
    out = dict(DEFAULTS)
    for r in q("SELECT key,value FROM settings"):
        out[r["key"]] = json.loads(r["value"])
    return out


def log(text, level="info"):
    ex("INSERT INTO events(created,level,text) VALUES(?,?,?)", now(), level, str(text)[:2000])


# ----------------------------------------------------------- users & money
def user(uid):
    return q1("SELECT * FROM users WHERE id=?", uid)


def ensure_user(uid, username=None, name=None):
    u = user(uid)
    if not u:
        ex("INSERT OR IGNORE INTO users(id,username,name,joined) VALUES(?,?,?,?)", uid, username, name, now())
    elif username != u["username"] or name != u["name"]:
        ex("UPDATE users SET username=?, name=? WHERE id=?", username, name, uid)
    return user(uid)


def add_money(uid, amount_mt, kind, ref="", note=""):
    """تنها راه تغییر موجودی؛ هر تغییر یک ردیف در دفتر (tx) دارد."""
    amount_mt = int(amount_mt)
    with LOCK:
        c = conn()
        c.execute("BEGIN IMMEDIATE")
        try:
            c.execute("UPDATE users SET balance=balance+? WHERE id=?", (amount_mt, uid))
            bal = c.execute("SELECT balance FROM users WHERE id=?", (uid,)).fetchone()[0]
            c.execute("INSERT INTO tx(user_id,amount,kind,ref,note,created,balance_after) VALUES(?,?,?,?,?,?,?)",
                      (uid, amount_mt, kind, ref, note, now(), bal))
            c.execute("COMMIT")
        except Exception:
            c.execute("ROLLBACK")
            raise
    return bal


def set_state(uid, state=None, data=None):
    ex("UPDATE users SET state=?, state_data=? WHERE id=?", state,
       json.dumps(data, ensure_ascii=False) if data is not None else None, uid)


def get_state(uid):
    u = user(uid)
    if not u or not u["state"]:
        return None, {}
    return u["state"], json.loads(u["state_data"] or "{}")


# ----------------------------------------------------------- formatting
def toman(mt):
    """میلی‌تومان → متن تومان."""
    v = mt / 1000
    s = f"{abs(v):,.0f}" if abs(v) >= 100 or v == int(v) else f"{abs(v):,.1f}"
    return ("-" if v < 0 else "") + s + " تومان"


def gb(b):
    b = b or 0
    if b >= 1 << 40:
        return f"{b / (1 << 40):.2f} TB"
    if b >= 1 << 30:
        return f"{b / (1 << 30):.2f} GB"
    if b >= 1 << 20:
        return f"{b / (1 << 20):.1f} MB"
    return f"{b / 1024:.0f} KB"


def fa_num(s):
    return str(s).translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹"))


def to_en(s):
    return str(s).translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"))

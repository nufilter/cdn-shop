"""اکانت‌های فستلی/AWS ادمین و چرخه عمر سرویس‌های مشتری."""
import json
import threading

from . import db
from .cloudfront import AwsError, CloudFront
from .fastly import Fastly, FastlyError

KINDS = {
    "ws": {"title": "Fastly WebSocket", "provider": "fastly", "price": "price_ws", "emoji": "⚡️"},
    "xhttp": {"title": "Fastly XHTTP", "provider": "fastly", "price": "price_xhttp", "emoji": "🚀"},
    "cf": {"title": "AWS CloudFront", "provider": "aws", "price": "price_cf", "emoji": "☁️"},
}
STATUS_FA = {"active": "🟢 فعال", "suspended": "🔴 قطع (موجودی)", "paused": "⏸ متوقف", "error": "⚠️ خطا",
             "deleting": "🗑 در حال حذف", "deleted": "حذف شده", "creating": "⏳ در حال ساخت"}
_create_lock = threading.Lock()


class ShopError(Exception):
    pass


# ------------------------------------------------------------------ اکانت‌ها
def accounts(provider=None):
    if provider:
        return db.q("SELECT * FROM accounts WHERE provider=? ORDER BY id", provider)
    return db.q("SELECT * FROM accounts ORDER BY provider, id")


def client(acc):
    if isinstance(acc, int):
        acc = db.q1("SELECT * FROM accounts WHERE id=?", acc)
    if not acc:
        raise ShopError("اکانت پیدا نشد")
    cred = json.loads(acc["cred"])
    if acc["provider"] == "fastly":
        return Fastly(cred["token"])
    return CloudFront(cred["key"], cred["secret"])


def add_account(provider, cred, label=""):
    """کلید را تست می‌کند و ذخیره. خروجی: (id, info)"""
    if provider == "fastly":
        info = Fastly(cred["token"]).check()
        label = label or info.get("email") or "fastly"
        same = [a for a in accounts("fastly") if json.loads(a["cred"]).get("token") == cred["token"]]
    else:
        info = CloudFront(cred["key"], cred["secret"]).check()
        label = label or ("AWS " + cred["key"][-4:])
        same = [a for a in accounts("aws") if json.loads(a["cred"]).get("key") == cred["key"]]
    if same:
        db.ex("UPDATE accounts SET cred=?, status='ok', last_error=NULL, info=? WHERE id=?",
              json.dumps(cred), json.dumps(info, ensure_ascii=False), same[0]["id"])
        return same[0]["id"], info
    cur = db.ex("INSERT INTO accounts(provider,label,cred,status,created,info) VALUES(?,?,?,?,?,?)",
                provider, label, json.dumps(cred), "ok", db.now(), json.dumps(info, ensure_ascii=False))
    return cur.lastrowid, info


def used_count(acc_id):
    return db.q1("SELECT COUNT(*) c FROM services WHERE account_id=? AND status NOT IN ('deleted')", acc_id)["c"]


def capacity(acc):
    if acc["provider"] == "fastly":
        return acc["max_services"] or int(db.get("fastly_max_services") or 5)
    return acc["max_services"] or 200


def pick_account(provider, exclude=()):
    best = None
    for a in accounts(provider):
        if a["status"] != "ok" or a["id"] in exclude:
            continue
        n = used_count(a["id"])
        if n >= capacity(a):
            continue
        if best is None or n < best[1]:
            best = (a, n)
    return best[0] if best else None


def mark_account(acc_id, status, err=None):
    db.ex("UPDATE accounts SET status=?, last_error=? WHERE id=?", status, (err or "")[:500] or None, acc_id)


def is_ban_error(e):
    st = getattr(e, "status", None)
    t = str(e).lower()
    return st in (401, 403) or "access denied" in t or "read only" in t or "suspended" in t or \
        "accountproblem" in t.replace(" ", "") or "invalidclienttokenid" in t


# ------------------------------------------------------------------ ساخت سرویس
def price_mt_per_byte(kind):
    """قیمت هر بایت به میلی‌تومان (قیمت‌ها به ازای هر GiB = 1024³ بایت)."""
    return float(db.get(KINDS[kind]["price"]) or 0) * 1000 / (1 << 30)


def create_service(uid, kind, ip, port, progress=lambda t: None):
    prov = KINDS[kind]["provider"]
    u = db.user(uid)
    if u["balance"] < int(db.get("min_balance_create") or 0) * 1000:
        raise ShopError(f"برای ساخت سرویس حداقل {db.toman(int(db.get('min_balance_create')) * 1000)} موجودی لازم است")
    n = db.q1("SELECT COUNT(*) c FROM services WHERE user_id=? AND status NOT IN ('deleted','deleting')", uid)["c"]
    if n >= int(db.get("max_services_user") or 10):
        raise ShopError("به سقف تعداد سرویس رسیدی؛ اول یکی از سرویس‌ها را حذف کن")
    tried = []
    with _create_lock:
        sid = db.ex("INSERT INTO services(user_id,kind,provider,origin_ip,origin_port,status,created) "
                    "VALUES(?,?,?,?,?,?,?)", uid, kind, prov, ip, port, "creating", db.now()).lastrowid
    while True:
        acc = pick_account(prov, exclude=tried)
        if not acc:
            db.ex("UPDATE services SET status='deleted', error='no account' WHERE id=?", sid)
            db.log(f"ظرفیت {prov} تمام شد (کاربر {uid})", "warn")
            from . import tg
            tg.notify_admins(f"⚠️ ظرفیت <b>{KINDS[kind]['title']}</b> تمام شده! کاربر <code>{uid}</code> نتوانست سرویس بسازد.\n"
                             "یک اکانت جدید اضافه کن.")
            raise ShopError("فعلاً ظرفیت این سرویس پر است؛ به پشتیبانی خبر داده شد. کمی بعد دوباره امتحان کن")
        tried.append(acc["id"])
        db.ex("UPDATE services SET account_id=? WHERE id=?", acc["id"], sid)
        progress(f"⏳ در حال ساخت روی سرور شماره {acc['id']} …")
        try:
            c = client(acc)
            name = f"u{uid}-s{sid}"
            r = c.create(kind, ip, port, name) if prov == "fastly" else c.create(ip, port, name)
        except (FastlyError, AwsError) as e:
            db.log(f"ساخت سرویس {sid} روی اکانت {acc['id']}: {e}", "error")
            if is_ban_error(e):
                mark_account(acc["id"], "blocked", str(e))
                from . import tg
                tg.notify_admins(f"🚫 اکانت <b>{acc['label']}</b> ({prov}) از کار افتاد:\n<code>{str(e)[:300]}</code>")
                continue
            if len(tried) < 3:
                continue
            db.ex("UPDATE services SET status='deleted', error=? WHERE id=?", str(e)[:300], sid)
            raise ShopError("ساخت سرویس خطا داد؛ دوباره امتحان کن یا تیکت بزن")
        db.ex("UPDATE services SET remote_id=?, domain=?, status='active', last_poll=? WHERE id=?",
              r["service_id"], r["domain"], db.now(), sid)
        db.log(f"سرویس {sid} ({kind}) برای {uid} ساخته شد: {r['domain']}")
        return db.q1("SELECT * FROM services WHERE id=?", sid)


def _do(svc, action, *a):
    c = client(svc["account_id"])
    return getattr(c, action)(svc["remote_id"], *a)


def suspend(svc, by="balance"):
    if svc["status"] not in ("active",):
        return
    try:
        _do(svc, "suspend")
    except Exception as e:
        db.log(f"قطع سرویس {svc['id']}: {e}", "error")
    db.ex("UPDATE services SET status=?, paused_by=? WHERE id=?",
          "suspended" if by == "balance" else "paused", by, svc["id"])


def resume(svc):
    if svc["status"] not in ("suspended", "paused"):
        return
    _do(svc, "resume")
    db.ex("UPDATE services SET status='active', paused_by=NULL WHERE id=?", svc["id"])


def set_origin(svc, ip, port):
    _do(svc, "set_origin", ip, port)
    db.ex("UPDATE services SET origin_ip=?, origin_port=? WHERE id=?", ip, port, svc["id"])


def delete(svc):
    """مصرف نهایی حساب می‌شود، بعد حذف."""
    from . import billing
    try:
        billing.poll_service(svc)
    except Exception:
        pass
    try:
        done = _do(svc, "delete")
    except Exception as e:
        db.log(f"حذف سرویس {svc['id']}: {e}", "error")
        done = True
    st = "deleting" if (svc["provider"] == "aws" and done is False) else "deleted"
    db.ex("UPDATE services SET status=? WHERE id=?", st, svc["id"])


def migrate_account(acc_id):
    """اکانت بن شد → سرویس‌های فعالش روی اکانت دیگر دوباره ساخته می‌شوند و به مشتری دامین جدید داده می‌شود."""
    from . import tg
    acc = db.q1("SELECT * FROM accounts WHERE id=?", acc_id)
    moved = 0
    for s in db.q("SELECT * FROM services WHERE account_id=? AND status IN ('active','suspended','paused')", acc_id):
        new = pick_account(acc["provider"], exclude=[acc_id])
        if not new:
            tg.notify_admins("⚠️ برای انتقال سرویس‌ها اکانت سالم با ظرفیت خالی نیست!")
            break
        try:
            c = client(new)
            name = f"u{s['user_id']}-s{s['id']}"
            r = c.create(s["kind"], s["origin_ip"], s["origin_port"], name) if acc["provider"] == "fastly" \
                else c.create(s["origin_ip"], s["origin_port"], name)
            if s["status"] != "active":
                c.suspend(r["service_id"])
        except Exception as e:
            db.log(f"انتقال سرویس {s['id']}: {e}", "error")
            continue
        old = s["domain"]
        db.ex("UPDATE services SET account_id=?, remote_id=?, domain=? WHERE id=?",
              new["id"], r["service_id"], r["domain"], s["id"])
        moved += 1
        tg.safe("sendMessage", chat_id=s["user_id"], parse_mode="HTML",
                text=f"🔄 سرویس <b>#{s['id']}</b> به سرور جدید منتقل شد.\n"
                     f"دامین قبلی: <code>{old}</code>\n✅ دامین جدید: <code>{r['domain']}</code>\n\n"
                     "لطفاً دامین جدید را در Host/SNI کانفیگ‌هایت بگذار.")
    return moved

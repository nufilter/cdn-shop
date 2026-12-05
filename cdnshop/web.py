"""وب: درگاه پرداخت اختصاصی (/pay/…)، IPN ترونادو، پنل مدیریت (/admin)، وب‌اپ مشتری (/app) که اپ اندروید هم همین را باز می‌کند."""
import base64
import hashlib
import hmac
import json
import mimetypes
import re
import secrets
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import apk, billing, config, db, guard, payments, services, tg, tutorials
from .services import KINDS

_fails = {}


# ------------------------------------------------------------------ سشن
def sign(payload):
    raw = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    sig = hmac.new(config.SECRET.encode(), raw.encode(), hashlib.sha256).hexdigest()[:40]
    return f"{raw}.{sig}"


def unsign(tok):
    try:
        raw, sig = tok.rsplit(".", 1)
        if not hmac.compare_digest(sig, hmac.new(config.SECRET.encode(), raw.encode(), hashlib.sha256).hexdigest()[:40]):
            return None
        p = json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))
        return p if p.get("exp", 0) > time.time() else None
    except Exception:
        return None


def check_password(pw):
    h = config.ADMIN_PASS_HASH
    if not h or not pw:
        return False
    try:
        _, salt, digest = h.split("$")
        mine = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), 200000).hex()
        return hmac.compare_digest(mine, digest)
    except Exception:
        return False


class Err(Exception):
    def __init__(self, msg, code=400):
        super().__init__(msg)
        self.code = code


# ------------------------------------------------------------------ هندلر
class H(BaseHTTPRequestHandler):
    server_version = "cdnshop"

    def log_message(self, *a):
        pass

    # --- ابزار
    def ip(self):
        return self.headers.get("CF-Connecting-IP") or self.headers.get("X-Forwarded-For", "").split(",")[0].strip() \
            or self.client_address[0]

    def send_bytes(self, body, ctype="application/json; charset=utf-8", code=200, headers=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def json(self, obj, code=200, headers=None):
        self.send_bytes(json.dumps(obj, ensure_ascii=False, default=str).encode(), code=code, headers=headers)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > 10 * 1024 * 1024:
            raise Err("too large", 413)
        return self.rfile.read(n) if n else b""

    def jbody(self):
        try:
            return json.loads(self.body() or b"{}")
        except ValueError:
            raise Err("bad json")

    def cookie(self, name):
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == name:
                return v
        return None

    def sess(self):
        return unsign(self.headers.get("X-Session") or self.cookie("s") or
                      (self.qs.get("s") if self.command == "GET" else "") or "")

    def need(self, role):
        s = self.sess()
        if not s or (role == "admin" and s.get("role") != "admin"):
            raise Err("unauthorized", 401)
        if role == "admin" and s["role"] == "admin":
            return s
        u = db.user(s["uid"])
        if not u or u["banned"]:
            raise Err("unauthorized", 401)
        return s

    def set_session(self, payload, days=30):
        payload["exp"] = int(time.time()) + days * 86400
        tok = sign(payload)
        sec = "; Secure" if config.PUBLIC_URL.startswith("https") else ""
        return tok, {"Set-Cookie": f"s={tok}; Path=/; HttpOnly; SameSite=Lax; Max-Age={days * 86400}{sec}"}

    def file(self, path, ctype=None):
        try:
            data = path.read_bytes()
        except Exception:
            raise Err("not found", 404)
        self.send_bytes(data, ctype or (mimetypes.guess_type(str(path))[0] or "application/octet-stream"),
                        headers={"Cache-Control": "no-cache"})

    # --- ورود
    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def _handle(self, method):
        try:
            u = urlparse(self.path)
            self.qs = {k: v[0] for k, v in parse_qs(u.query).items()}
            path = u.path.rstrip("/") or "/"
            for pat, m, fn in ROUTES:
                if m != method:
                    continue
                mm = re.fullmatch(pat, path)
                if mm:
                    if method == "POST" and path.startswith("/api/") and not path.startswith("/api/pay/") \
                            and self.headers.get("X-Req") != "1":
                        raise Err("csrf", 403)
                    return fn(self, *mm.groups())
            raise Err("not found", 404)
        except Err as e:
            self.json({"error": str(e)}, e.code)
        except (services.ShopError, payments.PayError, guard.GuardError) as e:
            self.json({"error": re.sub(r"<[^>]+>", "", str(e))}, 400)
        except Exception as e:
            traceback.print_exc()
            self.json({"error": "server error: " + str(e)[:200]}, 500)


# ------------------------------------------------------------------ صفحات
def page(name):
    def fn(h, *a):
        h.file(config.WEB_DIR / name, "text/html; charset=utf-8")
    return fn


def static(h, rel):
    p = (config.STATIC_DIR / rel).resolve()
    if not str(p).startswith(str(config.STATIC_DIR.resolve())):
        raise Err("not found", 404)
    h.file(p)


def media(h, rel):
    p = (config.DATA_DIR / "media" / rel).resolve()
    if not str(p).startswith(str((config.DATA_DIR / "media").resolve())):
        raise Err("not found", 404)
    h.file(p)


def apk_dl(h):
    if not apk.APK.exists():
        raise Err("not ready", 404)
    data = apk.APK.read_bytes()
    h.send_bytes(data, "application/vnd.android.package-archive",
                 headers={"Content-Disposition": 'attachment; filename="CDNShop.apk"'})


# ------------------------------------------------------------------ درگاه پرداخت
def pay_info(h, token):
    i = payments.inv(token)
    if not i:
        raise Err("فاکتور پیدا نشد", 404)
    d = payments.data(i)
    out = {"id": i["id"], "amount": i["amount"], "method": i["method"], "status": i["status"],
           "shop": db.get("shop_name"), "ask_phone": bool(db.get("card_ask_phone")),
           "minutes": int(db.get("card_minutes") or 30), "bot": BOT_USERNAME.get("v")}
    if i["method"] == "card" and i["status"] in ("card_shown", "review", "paid"):
        c = d.get("card") or {}
        out.update(card={"number": c.get("number"), "holder": c.get("holder"), "bank": c.get("bank")},
                   pay_amount=d.get("pay_amount"), payer_name=d.get("payer_name"),
                   expires=(d.get("shown_at") or i["created"]) + int(db.get("card_minutes") or 30) * 60)
    if i["method"] != "card":
        out["data"] = {k: v for k, v in d.items() if k in ("coin", "qty", "address", "net", "memo", "url", "rate")}
    h.json(out)


def pay_start(h, token):
    b = h.jbody()
    i = payments.card_start(token, b.get("name"), b.get("card"), b.get("phone"))
    pay_info(h, i["token"])


def pay_receipt(h, token):
    b = h.jbody()
    payments.card_receipt(token, b.get("tracking"), b.get("image"))
    pay_info(h, token)


def ipn_tronado(h):
    raw = h.body()
    code = payments.tronado_ipn(raw, h.headers.get("X-Tronado-Sig", ""))
    h.json({"ok": code == 200}, code)


# ------------------------------------------------------------------ اپ مشتری
def app_login(h):
    b = h.jbody()
    uid = db.to_en(str(b.get("tg_id") or "")).strip()
    if not uid.isdigit():
        raise Err("آیدی عددی تلگرام را درست وارد کن")
    uid = int(uid)
    k = f"lg:{h.ip()}"
    if _fails.get(k, (0, 0))[0] > 8 and time.time() - _fails[k][1] < 900:
        raise Err("درخواست زیاد؛ ۱۵ دقیقه بعد", 429)
    _fails[k] = (_fails.get(k, (0, 0))[0] + 1, time.time())
    if not db.user(uid):
        raise Err("اول یک بار ربات را /start کن")
    tok = secrets.token_urlsafe(18)
    db.ex("INSERT INTO logins(token,user_id,kind,created) VALUES(?,?,?,?)", tok, uid, "app", db.now())
    try:
        tg.send(uid, "📱 درخواست ورود به اپ/وب با حساب تو. خودت بودی؟",
                tg.kb([tg.btn("✅ بله، وارد شو", f"login:{tok}", "success")]))
    except Exception:
        raise Err("پیام تأیید فرستاده نشد؛ ربات را /start کن")
    h.json({"token": tok, "bot": BOT_USERNAME.get("v")})


def app_login_poll(h, tok):
    r = db.q1("SELECT * FROM logins WHERE token=? AND kind='app'", tok)
    if not r or time.time() - r["created"] > 600:
        raise Err("منقضی شد", 410)
    if not r["ok"]:
        return h.json({"ok": False})
    db.ex("DELETE FROM logins WHERE token=?", tok)
    st, hd = h.set_session({"uid": r["user_id"], "role": "user"})
    h.json({"ok": True, "session": st}, headers=hd)


def svc_json(s):
    u24 = billing.service_usage(s["id"], 24)
    tot = billing.service_usage(s["id"])
    return {"id": s["id"], "kind": s["kind"], "kind_title": KINDS[s["kind"]]["title"], "domain": s["domain"],
            "origin": f"{s['origin_ip']}:{s['origin_port']}", "status": s["status"],
            "status_fa": services.STATUS_FA.get(s["status"], s["status"]), "paused_by": s["paused_by"],
            "up24": u24[0], "down24": u24[1], "up": tot[0], "down": tot[1], "cost_mt": s["charged_mt"],
            "created": s["created"]}


def me(h):
    s = h.need("user")
    u = db.user(s["uid"])
    hl = billing.hours_left(u["id"])
    h.json({"id": u["id"], "name": u["name"], "username": u["username"], "balance_mt": u["balance"],
            "balance": db.toman(u["balance"]), "hours_left": hl, "shop": db.get("shop_name"),
            "prices": {k: int(db.get(v["price"])) for k, v in KINDS.items()},
            "kinds": {k: v["title"] for k, v in KINDS.items()},
            "methods": {m: payments.METHODS[m]["title"] for m in payments.enabled_methods()},
            "presets": db.get("topup_presets"), "is_admin": u["id"] in config.ADMIN_IDS,
            "cf_front": db.get("cf_front"), "fastly_front": db.get("fastly_front"),
            "services": [svc_json(x) for x in db.q("SELECT * FROM services WHERE user_id=? AND status!='deleted' "
                                                   "ORDER BY id DESC", u["id"])]})


def me_tx(h):
    s = h.need("user")
    h.json([dict(r) for r in db.q("SELECT amount,kind,note,created,balance_after FROM tx WHERE user_id=? "
                                  "ORDER BY id DESC LIMIT 100", s["uid"])])


def me_usage(h):
    s = h.need("user")
    out = []
    for r in billing.daily_rows(s["uid"], 14):
        out.append({"day": r["d"] * 86400, "kind": r["kind"], "up": r["up"], "down": r["down"],
                    "cost_mt": billing._bytes(r["up"], r["down"]) * services.price_mt_per_byte(r["kind"])})
    h.json(out)


def me_csv(h):
    s = h.need("user")
    h.send_bytes(billing.usage_csv(s["uid"]).encode("utf-8"), "text/csv; charset=utf-8",
                 headers={"Content-Disposition": f'attachment; filename="usage-{s["uid"]}.csv"'})


def me_buy(h):
    s = h.need("user")
    b = h.jbody()
    k = b.get("kind")
    if k not in KINDS:
        raise Err("نوع نامعتبر")
    ip, port = guard.check(b.get("origin", ""), k)
    sv = services.create_service(s["uid"], k, ip, port)
    tg.notify_admins(f"🆕 سرویس #{sv['id']} ({KINDS[k]['title']}) از اپ برای <code>{s['uid']}</code> ← {sv['domain']}")
    h.json(svc_json(sv))


def me_svc(h, sid, act):
    s = h.need("user")
    sv = db.q1("SELECT * FROM services WHERE id=? AND user_id=? AND status!='deleted'", int(sid), s["uid"])
    if not sv:
        raise Err("پیدا نشد", 404)
    if act == "pause":
        services.suspend(sv, "user")
    elif act == "resume":
        if db.user(s["uid"])["balance"] <= -int(db.get("credit_limit") or 0) * 1000:
            raise Err("موجودی کافی نیست")
        if sv["status"] == "paused" and sv["paused_by"] == "user":
            services.resume(sv)
    elif act == "delete":
        services.delete(sv)
    elif act == "origin":
        ip, port = guard.check(h.jbody().get("origin", ""), sv["kind"])
        services.set_origin(sv, ip, port)
    h.json({"ok": True})


def me_topup(h):
    s = h.need("user")
    b = h.jbody()
    i = payments.create(s["uid"], int(b.get("amount") or 0), b.get("method"))
    d = payments.data(i)
    h.json({"id": i["id"], "token": i["token"], "method": i["method"], "pay_url": payments.pay_url(i),
            "url": d.get("url"), "data": {k: d.get(k) for k in ("coin", "qty", "address", "net", "memo", "rate")}})


def me_verify(h, iid):
    s = h.need("user")
    i = payments.inv(int(iid))
    if not i or i["user_id"] != s["uid"]:
        raise Err("پیدا نشد", 404)
    t = payments.verify_crypto(i["token"], h.jbody().get("txid", ""))
    h.json({"ok": True, "credited": t})


def me_tuts(h):
    h.need("user")
    out = []
    for p, pt in tutorials.PANELS.items():
        for k in KINDS:
            text, img, _ = tutorials.get(p, k)
            r = db.q1("SELECT image FROM tutorials WHERE panel=? AND kind=?", p, k)
            im = None
            if r and r["image"]:
                im = "/media/" + r["image"].split("/")[-1]
            elif tutorials.image_for(p, k):
                im = f"/static/tut/{tutorials.FAMILY[p]}_{k}.png"
            out.append({"panel": p, "panel_title": pt, "kind": k, "kind_title": KINDS[k]["title"], "html": text, "image": im})
    h.json(out)


def logout(h):
    h.json({"ok": True}, headers={"Set-Cookie": "s=; Path=/; Max-Age=0"})


# ------------------------------------------------------------------ ادمین
def admin_login(h):
    k = f"al:{h.ip()}"
    if _fails.get(k, (0, 0))[0] >= 6 and time.time() - _fails[k][1] < 900:
        raise Err("تلاش زیاد؛ ۱۵ دقیقه بعد", 429)
    if not check_password(h.jbody().get("password", "")):
        _fails[k] = (_fails.get(k, (0, 0))[0] + 1, time.time())
        raise Err("رمز اشتباه است", 401)
    _fails.pop(k, None)
    st, hd = h.set_session({"uid": 0, "role": "admin"}, 7)
    h.json({"ok": True, "session": st}, headers=hd)


def admin_link(h):
    t = h.qs.get("t", "")
    r = db.q1("SELECT * FROM logins WHERE token=? AND kind='admin' AND ok=1", t)
    if not r or time.time() - r["created"] > 600:
        return h.send_bytes("لینک منقضی شده".encode(), "text/plain; charset=utf-8", 410)
    db.ex("DELETE FROM logins WHERE token=?", t)
    st, hd = h.set_session({"uid": r["user_id"], "role": "admin"}, 7)
    hd["Location"] = "/admin"
    h.send_bytes(b"", "text/plain", 302, hd)


def a_stats(h):
    h.need("admin")
    now = int(time.time())
    off = 12600
    days = []
    for i in range(13, -1, -1):
        d0 = (now + off) // 86400 * 86400 - off - i * 86400
        d1 = d0 + 86400
        rev = db.q1("SELECT COALESCE(SUM(credited),0) s FROM invoices WHERE status='paid' AND paid_at>=? AND paid_at<?", d0, d1)["s"]
        use = -db.q1("SELECT COALESCE(SUM(amount),0) s FROM tx WHERE kind LIKE 'usage%' AND created>=? AND created<?", d0, d1)["s"]
        tr = {k: 0 for k in KINDS}
        for r in db.q("SELECT s.kind, SUM(u.up)+SUM(u.down) b FROM usage u JOIN services s ON s.id=u.service_id "
                      "WHERE u.hour>=? AND u.hour<? GROUP BY s.kind", d0, d1):
            tr[r["kind"]] = r["b"] or 0
        nu = db.q1("SELECT COUNT(*) c FROM users WHERE joined>=? AND joined<?", d0, d1)["c"]
        days.append({"day": d0, "revenue_mt": rev, "usage_mt": use, "traffic": tr, "new_users": nu})
    top = [dict(r) for r in db.q(
        "SELECT s.user_id, u.username, u.name, SUM(x.up)+SUM(x.down) b FROM usage x JOIN services s ON s.id=x.service_id "
        "JOIN users u ON u.id=s.user_id WHERE x.hour>=? GROUP BY s.user_id ORDER BY b DESC LIMIT 10", now - 7 * 86400)]
    h.json({"days": days, "top": top,
            "users": db.q1("SELECT COUNT(*) c FROM users")["c"],
            "active": db.q1("SELECT COUNT(*) c FROM services WHERE status='active'")["c"],
            "suspended": db.q1("SELECT COUNT(*) c FROM services WHERE status IN ('suspended','paused')")["c"],
            "wallets_mt": db.q1("SELECT COALESCE(SUM(balance),0) s FROM users")["s"],
            "pending": db.q1("SELECT COUNT(*) c FROM invoices WHERE status='review'")["c"],
            "tickets": db.q1("SELECT COUNT(*) c FROM tickets WHERE status='open'")["c"],
            "accounts": [{"id": a["id"], "provider": a["provider"], "label": a["label"], "status": a["status"],
                          "used": services.used_count(a["id"]), "cap": services.capacity(a)} for a in services.accounts()],
            "events": [dict(r) for r in db.q("SELECT * FROM events ORDER BY id DESC LIMIT 30")]})


def a_users(h):
    h.need("admin")
    q = h.qs.get("q", "").strip().lstrip("@")
    if q:
        rows = db.q("SELECT * FROM users WHERE CAST(id AS TEXT) LIKE ? OR username LIKE ? OR name LIKE ? "
                    "ORDER BY joined DESC LIMIT 100", f"%{q}%", f"%{q}%", f"%{q}%")
    else:
        rows = db.q("SELECT * FROM users ORDER BY joined DESC LIMIT 100")
    out = []
    for r in rows:
        d = {k: r[k] for k in ("id", "username", "name", "balance", "joined", "banned")}
        d["services"] = db.q1("SELECT COUNT(*) c FROM services WHERE user_id=? AND status!='deleted'", r["id"])["c"]
        out.append(d)
    h.json(out)


def a_user(h, uid):
    h.need("admin")
    u = db.user(int(uid))
    if not u:
        raise Err("not found", 404)
    h.json({"user": dict(u), "services": [svc_json(s) for s in db.q("SELECT * FROM services WHERE user_id=? AND status!='deleted'", u["id"])],
            "tx": [dict(r) for r in db.q("SELECT * FROM tx WHERE user_id=? ORDER BY id DESC LIMIT 50", u["id"])],
            "invoices": [dict(r) for r in db.q("SELECT id,amount,method,status,created,credited FROM invoices WHERE user_id=? ORDER BY id DESC LIMIT 30", u["id"])]})


def a_user_act(h, uid, act):
    s = h.need("admin")
    uid = int(uid)
    if act == "balance":
        b = h.jbody()
        amt = int(float(b.get("amount") or 0) * 1000)
        if not amt:
            raise Err("مبلغ صفر است")
        bal = db.add_money(uid, amt, "admin", f"web{s['uid']}", b.get("note") or "تغییر توسط پشتیبانی")
        tg.safe("sendMessage", chat_id=uid, parse_mode="HTML",
                text=f"{'🎁' if amt > 0 else '🔻'} موجودی‌ات {db.toman(abs(amt))} {'افزایش' if amt > 0 else 'کاهش'} یافت.\n"
                     f"موجودی: <b>{db.toman(bal)}</b>")
        billing.check_user(uid)
    elif act == "ban":
        db.ex("UPDATE users SET banned=1-banned WHERE id=?", uid)
    elif act == "message":
        tg.send(uid, "📩 <b>پیام پشتیبانی</b>\n\n" + str(h.jbody().get("text", ""))[:3500])
    h.json({"ok": True})


def a_services(h):
    h.need("admin")
    st = h.qs.get("status")
    rows = db.q("SELECT * FROM services WHERE status=? ORDER BY id DESC LIMIT 300", st) if st else \
        db.q("SELECT * FROM services WHERE status!='deleted' ORDER BY id DESC LIMIT 300")
    out = []
    for r in rows:
        d = svc_json(r)
        d.update(user_id=r["user_id"], account_id=r["account_id"], error=r["error"], last_poll=r["last_poll"])
        out.append(d)
    h.json(out)


def a_service_act(h, sid, act):
    h.need("admin")
    sv = db.q1("SELECT * FROM services WHERE id=?", int(sid))
    if not sv:
        raise Err("not found", 404)
    if act == "suspend":
        services.suspend(sv, "admin")
    elif act == "resume":
        services.resume(sv)
    elif act == "delete":
        services.delete(sv)
    elif act == "poll":
        billing.poll_service(sv)
    h.json({"ok": True})


def a_invoices(h):
    h.need("admin")
    st = h.qs.get("status")
    rows = db.q("SELECT * FROM invoices WHERE status=? ORDER BY id DESC LIMIT 200", st) if st else \
        db.q("SELECT * FROM invoices ORDER BY id DESC LIMIT 200")
    out = []
    for r in rows:
        d = dict(r)
        d["data"] = payments.data(r)
        d["has_receipt"] = bool(d["data"].pop("receipt", None))
        out.append(d)
    h.json(out)


def a_invoice_act(h, iid, act):
    s = h.need("admin")
    i = payments.inv(int(iid))
    if not i:
        raise Err("not found", 404)
    b = h.jbody()
    if act == "approve":
        amt = b.get("amount") or payments.data(i).get("pay_amount") or i["amount"]
        if not payments.credit(i["id"], float(amt), "تأیید از پنل", by=f"web{s['uid']}"):
            raise Err("قبلاً بررسی شده")
    elif act == "reject":
        payments.reject(i["id"], b.get("reason", ""), by=f"web{s['uid']}")
    h.json({"ok": True})


def a_receipt(h, iid):
    h.need("admin")
    i = payments.inv(int(iid))
    p = (payments.data(i) or {}).get("receipt") if i else None
    if not p:
        raise Err("not found", 404)
    from pathlib import Path
    h.file(Path(p), "image/jpeg")


def a_accounts(h):
    h.need("admin")
    out = []
    for a in services.accounts():
        d = {k: a[k] for k in ("id", "provider", "label", "status", "last_error", "max_services", "created")}
        d["info"] = json.loads(a["info"] or "{}")
        d["used"], d["cap"] = services.used_count(a["id"]), services.capacity(a)
        cred = json.loads(a["cred"])
        d["key_tail"] = (cred.get("token") or cred.get("key") or "")[-4:]
        out.append(d)
    h.json(out)


def a_account_add(h):
    h.need("admin")
    b = h.jbody()
    if b.get("provider") == "fastly":
        res = []
        for t in str(b.get("token", "")).split():
            try:
                aid, info = services.add_account("fastly", {"token": t.strip()}, b.get("label", ""))
                res.append({"ok": True, "id": aid, "info": info})
            except Exception as e:
                res.append({"ok": False, "error": str(e)[:300], "tail": t[-4:]})
        return h.json(res)
    res = []
    lines = str(b.get("keys", "")).splitlines() or [f"{b.get('key', '')} {b.get('secret', '')}"]
    for line in lines:
        parts = line.replace(",", " ").split()
        if len(parts) < 2:
            continue
        try:
            aid, info = services.add_account("aws", {"key": parts[0], "secret": parts[1]}, b.get("label", ""))
            res.append({"ok": True, "id": aid, "info": info})
        except Exception as e:
            res.append({"ok": False, "error": str(e)[:300], "tail": parts[0][-4:]})
    h.json(res)


def a_account_act(h, aid, act):
    h.need("admin")
    aid = int(aid)
    a = db.q1("SELECT * FROM accounts WHERE id=?", aid)
    if not a:
        raise Err("not found", 404)
    if act == "test":
        try:
            info = services.client(a).check()
            services.mark_account(aid, "ok")
            return h.json({"ok": True, "info": info})
        except Exception as e:
            return h.json({"ok": False, "error": str(e)[:400]})
    if act == "toggle":
        services.mark_account(aid, "disabled" if a["status"] == "ok" else "ok")
    elif act == "migrate":
        return h.json({"moved": services.migrate_account(aid)})
    elif act == "delete":
        if services.used_count(aid):
            raise Err("اول سرویس‌هایش را منتقل کن")
        db.ex("DELETE FROM accounts WHERE id=?", aid)
    elif act == "edit":
        b = h.jbody()
        if "label" in b:
            db.ex("UPDATE accounts SET label=? WHERE id=?", str(b["label"])[:60], aid)
        if "max_services" in b:
            db.ex("UPDATE accounts SET max_services=? WHERE id=?", int(b["max_services"]) or None, aid)
    h.json({"ok": True})


SECRET_KEYS = {"tronado_key", "tronado_sigkey", "trongrid_key", "toncenter_key"}


def a_settings(h):
    h.need("admin")
    s = db.all_settings()
    for k in SECRET_KEYS:
        if s.get(k):
            s[k] = "••••" + str(s[k])[-4:]
    s["_public_url"] = config.PUBLIC_URL
    s["_ipn_url"] = f"{config.PUBLIC_URL}/ipn/tronado"
    h.json(s)


def a_settings_save(h):
    h.need("admin")
    b = h.jbody()
    for k, v in b.items():
        if k not in db.DEFAULTS:
            continue
        if k in SECRET_KEYS and str(v).startswith("••••"):
            continue
        dv = db.DEFAULTS[k]
        if isinstance(dv, bool):
            v = bool(v)
        elif isinstance(dv, int) and not isinstance(dv, bool):
            v = int(float(db.to_en(str(v)).replace(",", "") or 0))
        elif isinstance(dv, list):
            if isinstance(v, str):
                v = [x.strip() for x in re.split(r"[,\n]", v) if x.strip()]
                if k in ("blocked_asns", "warn_levels", "topup_presets"):
                    v = [int(db.to_en(x).replace("AS", "").replace("as", "")) for x in v if
                         db.to_en(x).replace("AS", "").replace("as", "").isdigit()]
        db.set(k, v)
    h.json({"ok": True})


def a_tickets(h):
    h.need("admin")
    st = h.qs.get("status", "open")
    rows = db.q("SELECT t.*, u.username, u.name FROM tickets t LEFT JOIN users u ON u.id=t.user_id "
                + ("WHERE t.status=? " if st != "all" else "WHERE ?=? ") + "ORDER BY t.updated DESC LIMIT 200",
                *((st,) if st != "all" else (1, 1)))
    h.json([dict(r) for r in rows])


def a_ticket(h, tid):
    h.need("admin")
    h.json({"ticket": dict(db.q1("SELECT * FROM tickets WHERE id=?", int(tid)) or {}),
            "msgs": [dict(r) for r in db.q("SELECT * FROM ticket_msgs WHERE ticket_id=? ORDER BY id", int(tid))]})


def a_ticket_act(h, tid, act):
    h.need("admin")
    from . import bot
    if act == "reply":
        bot.add_ticket_msg(int(tid), True, str(h.jbody().get("text", ""))[:3500])
    elif act == "close":
        db.ex("UPDATE tickets SET status='closed', updated=? WHERE id=?", db.now(), int(tid))
    h.json({"ok": True})


def a_tuts(h):
    h.need("admin")
    out = []
    for p, pt in tutorials.PANELS.items():
        for k in KINDS:
            r = db.q1("SELECT * FROM tutorials WHERE panel=? AND kind=?", p, k)
            text, img, _ = tutorials.get(p, k)
            out.append({"panel": p, "panel_title": pt, "kind": k, "kind_title": KINDS[k]["title"], "body": text,
                        "custom": bool(r and r["body"]), "custom_image": bool(r and r["image"]),
                        "image": (f"/static/tut/{tutorials.FAMILY[p]}_{k}.png" if tutorials.image_for(p, k) else None)
                        if not (r and r["image"]) else "/media/" + r["image"].split("/")[-1]})
    h.json(out)


def a_tut_save(h):
    h.need("admin")
    b = h.jbody()
    p, k = b.get("panel"), b.get("kind")
    if p not in tutorials.PANELS or k not in KINDS:
        raise Err("bad")
    if b.get("reset"):
        db.ex("DELETE FROM tutorials WHERE panel=? AND kind=?", p, k)
        return h.json({"ok": True})
    if "body" in b:
        tutorials.save(p, k, body=b["body"])
    if b.get("image"):
        raw = base64.b64decode(b["image"].split(",", 1)[-1])
        dst = config.DATA_DIR / "media"
        dst.mkdir(parents=True, exist_ok=True)
        f = dst / f"{p}_{k}_{secrets.token_hex(3)}.jpg"
        f.write_bytes(raw)
        tutorials.save(p, k, image=str(f))
    h.json({"ok": True})


def a_broadcast(h):
    h.need("admin")
    text = str(h.jbody().get("text", "")).strip()
    if not text:
        raise Err("متن خالی است")

    def run():
        n = 0
        for r in db.q("SELECT id FROM users WHERE banned=0"):
            if tg.safe("sendMessage", chat_id=r["id"], text=text, parse_mode="HTML"):
                n += 1
            time.sleep(0.05)
        tg.notify_admins(f"📣 پیام همگانی برای {n} نفر ارسال شد.")
    threading.Thread(target=run, daemon=True).start()
    h.json({"ok": True})


def a_cards(h):
    h.need("admin")
    b = h.jbody()
    cards = []
    for c in b.get("cards") or []:
        num = db.to_en(str(c.get("number", ""))).replace("-", "").replace(" ", "")
        if len(num) != 16 or not num.isdigit():
            raise Err(f"شماره کارت نامعتبر: {num}")
        cards.append({"number": num, "holder": str(c.get("holder", ""))[:60], "bank": str(c.get("bank", ""))[:30],
                      "active": bool(c.get("active", True))})
    db.set("cards", cards)
    h.json({"ok": True})


def a_apk(h, act):
    h.need("admin")
    if act == "build":
        apk.build()
    h.json(apk.status())


def a_test_ip(h):
    h.need("admin")
    ip = h.jbody().get("ip", "").strip()
    h.json({"lookup": guard.lookup(ip), "blocked": guard.blocked_reason(ip)})


BOT_USERNAME = {}

ROUTES = [
    (r"/", "GET", lambda h: h.send_bytes(b"", "text/plain", 302, {"Location": "/app"})),
    (r"/app", "GET", page("app.html")),
    (r"/admin", "GET", page("admin.html")),
    (r"/admin/login", "GET", admin_link),
    (r"/pay/([\w-]+)", "GET", page("pay.html")),
    (r"/static/(.+)", "GET", static),
    (r"/media/([\w.-]+)", "GET", media),
    (r"/apk", "GET", apk_dl),
    (r"/api/pay/([\w-]+)", "GET", pay_info),
    (r"/api/pay/([\w-]+)/start", "POST", pay_start),
    (r"/api/pay/([\w-]+)/receipt", "POST", pay_receipt),
    (r"/ipn/tronado", "POST", ipn_tronado),
    (r"/api/app/login", "POST", app_login),
    (r"/api/app/login/([\w-]+)", "GET", app_login_poll),
    (r"/api/logout", "POST", logout),
    (r"/api/me", "GET", me),
    (r"/api/me/tx", "GET", me_tx),
    (r"/api/me/usage", "GET", me_usage),
    (r"/api/me/usage.csv", "GET", me_csv),
    (r"/api/me/buy", "POST", me_buy),
    (r"/api/me/service/(\d+)/(pause|resume|delete|origin)", "POST", me_svc),
    (r"/api/me/topup", "POST", me_topup),
    (r"/api/me/invoice/(\d+)/verify", "POST", me_verify),
    (r"/api/me/tutorials", "GET", me_tuts),
    (r"/api/admin/login", "POST", admin_login),
    (r"/api/admin/stats", "GET", a_stats),
    (r"/api/admin/users", "GET", a_users),
    (r"/api/admin/user/(\d+)", "GET", a_user),
    (r"/api/admin/user/(\d+)/(balance|ban|message)", "POST", a_user_act),
    (r"/api/admin/services", "GET", a_services),
    (r"/api/admin/service/(\d+)/(suspend|resume|delete|poll)", "POST", a_service_act),
    (r"/api/admin/invoices", "GET", a_invoices),
    (r"/api/admin/invoice/(\d+)/(approve|reject)", "POST", a_invoice_act),
    (r"/api/admin/receipt/(\d+)", "GET", a_receipt),
    (r"/api/admin/accounts", "GET", a_accounts),
    (r"/api/admin/accounts", "POST", a_account_add),
    (r"/api/admin/account/(\d+)/(test|toggle|migrate|delete|edit)", "POST", a_account_act),
    (r"/api/admin/settings", "GET", a_settings),
    (r"/api/admin/settings", "POST", a_settings_save),
    (r"/api/admin/cards", "POST", a_cards),
    (r"/api/admin/tickets", "GET", a_tickets),
    (r"/api/admin/ticket/(\d+)", "GET", a_ticket),
    (r"/api/admin/ticket/(\d+)/(reply|close)", "POST", a_ticket_act),
    (r"/api/admin/tutorials", "GET", a_tuts),
    (r"/api/admin/tutorials", "POST", a_tut_save),
    (r"/api/admin/broadcast", "POST", a_broadcast),
    (r"/api/admin/apk/(build|status)", "POST", a_apk),
    (r"/api/admin/test-ip", "POST", a_test_ip),
]


def start():
    try:
        BOT_USERNAME["v"] = tg.api("getMe").get("username")
    except Exception:
        pass
    srv = ThreadingHTTPServer((config.WEB_HOST, config.WEB_PORT), H)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv

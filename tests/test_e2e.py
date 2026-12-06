"""تست سرتاسری با سرورهای ساختگی تلگرام و فستلی (بدون اینترنت واقعی).
اجرا: python3 -m tests.test_e2e"""
import json
import os
import re
import shutil
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

TMP = tempfile.mkdtemp()
os.environ.update(CDNSHOP_DIR=TMP, DATA_DIR=TMP + "/data", BOT_TOKEN="123:abc", ADMIN_IDS="1",
                  WEB_PORT="18090", PUBLIC_URL="http://127.0.0.1:18090", SECRET="s3cret",
                  TG_API="http://127.0.0.1:18091")
import hashlib  # noqa: E402
salt = os.urandom(16)
os.environ["ADMIN_PASS_HASH"] = "pbkdf2$" + salt.hex() + "$" + hashlib.pbkdf2_hmac("sha256", b"adminpass", salt, 200000).hex()

import requests  # noqa: E402

# ------------------------------------------------------------------ تلگرام ساختگی
SENT = []
MID = [100]


class TG(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n)
        method = self.path.rsplit("/", 1)[-1]
        ct = self.headers.get("Content-Type", "")
        if "multipart" in ct:
            data = {"_multipart": True}
            for m in re.finditer(rb'name="([^"]+)"\r\n\r\n(.*?)\r\n--', raw, re.S):
                data[m.group(1).decode()] = m.group(2).decode("utf-8", "ignore")
        else:
            data = {k: v[0] for k, v in parse_qs(raw.decode()).items()}
        SENT.append((method, data))
        MID[0] += 1
        res = {"message_id": MID[0]}
        if method == "getUpdates":
            time.sleep(0.2)
            res = []
        elif method == "getStickerSet":
            res = {"stickers": [{"file_id": "STK1"}, {"file_id": "STK2"}]}
        elif method == "getMe":
            res = {"username": "testshopbot"}
        elif method == "sendPhoto":
            res = {"message_id": MID[0], "photo": [{"file_id": "PH1"}]}
        body = json.dumps({"ok": True, "result": res}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


# ------------------------------------------------------------------ فستلی ساختگی
FST = {"services": {}, "stats": {}, "deny": False}


class FS(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, obj, code=200):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _h(self, method):
        u = urlparse(self.path)
        p = u.path
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n).decode() if n else ""
        form = {k: v[0] for k, v in parse_qs(body).items()}
        if FST["deny"]:
            return self._send({"msg": "Access Denied"}, 403)
        if p == "/current_user":
            return self._send({"login": "acc@test", "name": "T", "customer_id": "c1"})
        if p == "/service" and method == "POST":
            sid = f"SID{len(FST['services']) + 1}"
            FST["services"][sid] = {"name": form["name"], "versions": [{"number": 1, "active": False}],
                                    "domains": [], "backends": [], "ws": False, "snip": False, "cache": False}
            return self._send({"id": sid})
        if p == "/service" and method == "GET":
            return self._send([{"id": k} for k in FST["services"]])
        m = re.match(r"/service/(\w+)(.*)", p)
        if m:
            sid, rest = m.groups()
            s = FST["services"].get(sid)
            if not s:
                return self._send({"msg": "nf"}, 404)
            if rest == "" and method == "GET":
                return self._send({"id": sid, "versions": s["versions"]})
            if rest == "" and method == "DELETE":
                FST["services"].pop(sid)
                return self._send({"status": "ok"})
            mv = re.match(r"/version/(\d+)/(\w+)(?:/(.*))?", rest)
            if mv:
                ver, what, extra = mv.groups()
                if what == "domain":
                    s["domains"].append(form["name"])
                elif what == "backend" and method == "POST":
                    s["backends"].append((form["address"], form["port"]))
                elif what == "backend" and method == "GET":
                    return self._send([{"name": "origin"}])
                elif what == "backend" and method == "DELETE":
                    s["backends"] = []
                elif what == "snippet":
                    s["snip"] = form["content"]
                elif what == "cache_settings":
                    s["cache"] = (form["action"], form["ttl"])
                elif what == "activate":
                    for v in s["versions"]:
                        v["active"] = str(v["number"]) == ver
                elif what == "deactivate":
                    for v in s["versions"]:
                        v["active"] = False
                elif what == "clone":
                    nv = len(s["versions"]) + 1
                    s["versions"].append({"number": nv, "active": False})
                    return self._send({"number": nv})
                return self._send({"status": "ok"})
        if p.startswith("/enabled-products/v1/websockets/services/"):
            FST["services"][p.rsplit("/", 1)[-1]]["ws"] = True
            return self._send({"ok": True})
        ms = re.match(r"/stats/service/(\w+)", p)
        if ms:
            return self._send({"status": "success", "data": FST["stats"].get(ms.group(1), [])})
        self._send({"msg": "unhandled " + p}, 404)

    def do_GET(self):
        self._h("GET")

    def do_POST(self):
        self._h("POST")

    def do_PUT(self):
        self._h("PUT")

    def do_DELETE(self):
        self._h("DELETE")


def serve(cls, port):
    s = ThreadingHTTPServer(("127.0.0.1", port), cls)
    threading.Thread(target=s.serve_forever, daemon=True).start()


serve(TG, 18091)
serve(FS, 18092)

from cdnshop import billing, bot, db, fastly, guard, payments, services, web  # noqa: E402

fastly.API = "http://127.0.0.1:18092"
guard.lookup = lambda ip: [(210644, "AEZA GROUP Ltd")] if ip.startswith("5.") else [(24940, "Hetzner Online GmbH")]
db.init()
web.start()
BASE = "http://127.0.0.1:18090"
OK, FAIL = [], []


def check(name, cond, info=""):
    (OK if cond else FAIL).append(name)
    print(("  ✅ " if cond else "  ❌ ") + name + (f"  — {info}" if (info and not cond) else ""))


def cb(uid, data):
    SENT.clear()
    bot.dispatch({"update_id": 1, "callback_query": {"id": "q", "from": {"id": uid, "first_name": "U"},
                                                      "data": data, "message": {"message_id": 5, "chat": {"id": uid}}}})
    return SENT[:]


def msg(uid, text, **extra):
    SENT.clear()
    m = {"message_id": 9, "from": {"id": uid, "first_name": "U", "username": f"u{uid}"}, "chat": {"id": uid, "type": "private"},
         "text": text}
    m.update(extra)
    bot.dispatch({"update_id": 2, "message": m})
    return SENT[:]


def texts(calls):
    return " ".join(d.get("text", "") + d.get("caption", "") for _, d in calls)


def markup(calls):
    return " ".join(d.get("reply_markup", "") for _, d in calls)


print("\n== شروع و منو ==")
db.set("sticker_set", "testpack")
c = msg(2, "/start")
check("start → منو", "خوش آمدی" in texts(c) or "موجودی" in texts(c))
check("استیکر با کلیک", any(m == "sendSticker" for m, _ in c))
check("دکمه رنگی (style)", '"style": "success"' in markup(c))
c = cb(2, "prices")
check("استیکر قبلی پاک شد", any(m == "deleteMessage" for m, _ in c))

print("\n== ادمین: اضافه کردن اکانت فستلی ==")
db.ensure_user(1, "admin", "Admin")
cb(1, "adm:addf")
c = msg(1, "FASTLYTOKEN123")
check("توکن فستلی ثبت شد", "✅" in texts(c), texts(c))
check("اکانت در دیتابیس", len(services.accounts("fastly")) == 1)

print("\n== خرید بدون موجودی ==")
c = cb(2, "buy:ws")
check("پیام حداقل موجودی", "حداقل" in texts(c))

print("\n== شارژ دستی ادمین + خرید ==")
db.add_money(2, 100000 * 1000, "admin", "", "test")
cb(2, "buy:ws")
c = msg(2, "5.10.10.10:2000")
check("آی‌پی Aeza رد شد", "پشتیبانی نمی" in texts(c), texts(c))
c = msg(2, "example.com:2000")
check("دامین به‌عنوان مبدأ رد شد", "فقط آی" in texts(c) or "فرمت" in texts(c), texts(c))
c = msg(2, "10.0.0.1:2000")
check("آی‌پی داخلی رد شد", "عمومی" in texts(c), texts(c))
c = msg(2, "65.21.10.5:2000")
check("تأیید ساخت", "تأیید ساخت" in texts(c), texts(c))
c = cb(2, "mk:go")
s = db.q1("SELECT * FROM services WHERE user_id=2")
check("سرویس ساخته شد", s and s["status"] == "active" and s["domain"].endswith(".global.ssl.fastly.net"), str(dict(s) if s else None))
fs = FST["services"][s["remote_id"]]
check("WS: WebSockets روشن", fs["ws"] is True)
check("WS: VCL snippet درست", "return (upgrade)" in fs["snip"])
check("WS: بک‌اند = مبدأ", fs["backends"] == [("65.21.10.5", "2000")], str(fs["backends"]))
check("WS: نسخه فعال", fs["versions"][0]["active"])

cb(2, "buy:xhttp")
msg(2, "65.21.10.6:2002")
cb(2, "mk:go")
s2 = db.q1("SELECT * FROM services WHERE user_id=2 AND kind='xhttp'")
fx = FST["services"][s2["remote_id"]]
check("XHTTP: cache pass TTL 3600", fx["cache"] == ("pass", "3600"), str(fx["cache"]))
check("XHTTP: بدون websockets", fx["ws"] is False)

print("\n== آمار و صورتحساب ==")
h0 = (int(time.time()) // 3600) * 3600
GiB = 1 << 30
FST["stats"][s["remote_id"]] = [{"start_time": h0 - 3600, "req_body_bytes": GiB // 2, "resp_body_bytes": GiB // 2},
                                {"start_time": h0, "resp_body_bytes": GiB}]
bal0 = db.user(2)["balance"]
billing.poll_service(db.q1("SELECT * FROM services WHERE id=?", s["id"]))
bal1 = db.user(2)["balance"]
price = db.get("price_ws")
check("کسر دقیق ۲ گیگ", bal0 - bal1 == 2 * price * 1000, f"{bal0 - bal1} != {2 * price * 1000}")
billing.poll_service(db.q1("SELECT * FROM services WHERE id=?", s["id"]))
check("پول دوباره کسر نشد (idempotent)", db.user(2)["balance"] == bal1)
FST["stats"][s["remote_id"]][1]["resp_body_bytes"] = GiB // 2          # اصلاح رو به پایین از طرف فستلی
billing.poll_service(db.q1("SELECT * FROM services WHERE id=?", s["id"]))
check("اصلاح مصرف = برگشت پول", db.user(2)["balance"] - bal1 == price * 1000 // 2,
      str(db.user(2)["balance"] - bal1))
txs = db.q("SELECT * FROM tx WHERE user_id=2")
check("هر تغییر در دفتر ثبت شد", sum(t["amount"] for t in txs) == db.user(2)["balance"])

print("\n== هشدار و قطع خودکار ==")
db.ex("UPDATE users SET warn_level=0 WHERE id=2")
cur = db.user(2)["balance"]
db.add_money(2, -(cur - 15000 * 1000), "admin", "", "set 15000")
SENT.clear()
billing.check_user(2)
check("هشدار موجودی رفت", "هشدار موجودی" in texts(SENT), texts(SENT))
SENT.clear()
billing.check_user(2)
check("هشدار تکراری نرفت", "هشدار موجودی" not in texts(SENT))
db.add_money(2, -(db.user(2)["balance"] + 1000), "admin", "", "neg")
SENT.clear()
billing.check_user(2)
check("قطع در صفر", all(r["status"] == "suspended" for r in db.q("SELECT * FROM services WHERE user_id=2")))
check("فستلی غیرفعال شد", not any(v["active"] for v in FST["services"][s["remote_id"]]["versions"]))
check("پیام قطع", "موجودی تمام شد" in texts(SENT))

print("\n== درگاه کارت‌به‌کارت ==")
db.set("cards", [{"number": "6037991234567890", "holder": "تست", "bank": "ملی", "active": True}])
c = cb(2, "pm:card:200000")
i = db.q1("SELECT * FROM invoices WHERE user_id=2 ORDER BY id DESC")
check("فاکتور + دکمه درگاه", i and "/pay/" in markup(c))
r = requests.get(f"{BASE}/pay/{i['token']}")
check("صفحه درگاه باز می‌شود", r.status_code == 200 and "درگاه" in r.text)
j = requests.get(f"{BASE}/api/pay/{i['token']}").json()
check("قبل از ثبت مشخصات، کارت مخفی است", "card" not in j, str(j))
r = requests.post(f"{BASE}/api/pay/{i['token']}/start", json={"name": "علی رضایی", "card": "1234567812345678"})
check("کارت نامعتبر رد شد (لون)", r.status_code == 400)
r = requests.post(f"{BASE}/api/pay/{i['token']}/start", json={"name": "علی رضایی", "card": "6037-9975-9876-5437"})
jj = r.json()
check("بعد از ثبت مشخصات، شماره کارت نمایش داده شد", r.status_code == 200 and jj.get("card", {}).get("number") == "6037991234567890", r.text[:200])
check("مبلغ یکتا", 200000 < jj["pay_amount"] < 201000)
import base64  # noqa: E402
img = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff fake").decode()
SENT.clear()
r = requests.post(f"{BASE}/api/pay/{i['token']}/receipt", json={"tracking": "123456", "image": img})
time.sleep(0.3)
check("رسید ثبت و برای ادمین رفت", r.status_code == 200 and any(m == "sendPhoto" for m, _ in SENT), r.text[:200])
SENT.clear()
cb(1, f"adm:pay:ok:{i['id']}")
check("تأیید ادمین → شارژ", payments.inv(i["id"])["status"] == "paid")
check("بعد از شارژ سرویس‌ها خودکار وصل شدند",
      all(r["status"] == "active" for r in db.q("SELECT * FROM services WHERE user_id=2")),
      str([r["status"] for r in db.q("SELECT * FROM services WHERE user_id=2")]))
check("تأیید دوباره شارژ دوباره نمی‌کند", payments.credit(i["id"], 999) is False)

print("\n== ترونادو IPN ==")
db.set("tronado_sigkey", "SIGKEY")
iid = db.ex("INSERT INTO invoices(user_id,amount,method,status,created,token,data) VALUES(2,300000,'tronado','pending',?,?,?)",
            db.now(), "tok_tr", "{}").lastrowid
body = json.dumps({"PaymentId": f"inv{iid}", "OrderStatusID": 30, "IsPaid": True, "TomanAmountWithoutWage": 290000}).encode()
import hmac  # noqa: E402
r = requests.post(f"{BASE}/ipn/tronado", data=body, headers={"X-Tronado-Sig": "bad"})
check("امضای غلط رد شد", r.status_code == 401)
b0 = db.user(2)["balance"]
sig = hmac.new(b"SIGKEY", body, hashlib.sha512).hexdigest()
r = requests.post(f"{BASE}/ipn/tronado", data=body, headers={"X-Tronado-Sig": sig})
check("IPN درست → شارژ با مبلغ بدون کارمزد", db.user(2)["balance"] - b0 == 290000 * 1000, str(db.user(2)["balance"] - b0))
r = requests.post(f"{BASE}/ipn/tronado", data=body, headers={"X-Tronado-Sig": sig})
check("IPN تکراری شارژ نکرد", db.user(2)["balance"] - b0 == 290000 * 1000)

print("\n== کریپتو ==")
check("آدرس ترون → hex", payments.tron_hex("TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t") == "41a614f803b6fd780986a42c78ec9c7f77e6ded13c")
db.set("wallet_bep20", "0x1111111111111111111111111111111111111111")
db.set("pay_bep20", True)
payments._rates.update(at=time.time(), v={"usdt": 100000.0, "trx": 30000.0, "ton": 300000.0})
ci = payments.create(2, 1000000, "bep20")
d = payments.data(ci)
check("مقدار تتر درست", 10.0 <= d["qty"] < 10.02, str(d["qty"]))
wallet_topic = "0x" + "0" * 24 + "1" * 40
calls = {"eth_getTransactionReceipt": {"status": "0x1", "blockNumber": "0x10", "logs": [
    {"address": payments.USDT_BEP20, "topics": [payments.TRANSFER_TOPIC, "0x" + "0" * 64, wallet_topic],
     "data": hex(int(10.0 * 10 ** 18))}]},
    "eth_blockNumber": "0x20", "eth_getBlockByNumber": {"timestamp": hex(int(time.time()))}}
payments._rpc = lambda m, p: calls[m]
b0 = db.user(2)["balance"]
got = payments.verify_crypto(ci["token"], "0x" + "a" * 64)
check("BEP20 تأیید و شارژ متناسب", abs((db.user(2)["balance"] - b0) - 10.0 * 100000 * 1000) < 1000)
ci2 = payments.create(2, 1000000, "bep20")
try:
    payments.verify_crypto(ci2["token"], "0x" + "a" * 64)
    check("هش تکراری رد شد", False)
except payments.PayError:
    check("هش تکراری رد شد", True)

print("\n== وب‌اپ و ورود ==")
r = requests.post(f"{BASE}/api/app/login", json={"tg_id": "2"}, headers={"X-Req": "1"})
tok = r.json()["token"]
check("پیام تأیید ورود در ربات", any("درخواست ورود" in d.get("text", "") for _, d in SENT))
cb(2, f"login:{tok}")
r = requests.get(f"{BASE}/api/app/login/{tok}")
ses = r.json().get("session")
check("ورود تأیید شد", bool(ses))
H = {"X-Session": ses, "X-Req": "1"}
me = requests.get(f"{BASE}/api/me", headers=H).json()
check("/api/me", me["id"] == 2 and len(me["services"]) == 2)
r = requests.post(f"{BASE}/api/me/buy", json={"kind": "ws", "origin": "5.1.1.1:2000"}, headers=H)
check("اپ هم Aeza را رد می‌کند", r.status_code == 400)
r = requests.get(f"{BASE}/api/me/tutorials", headers=H).json()
check("آموزش‌ها با عکس", len(r) == 15 and any(t["image"] for t in r))
r = requests.get(f"{BASE}/api/me/usage.csv?s={ses}")
check("CSV ریز ساعتی", r.status_code == 200 and "download_bytes" in r.text)
r = requests.post(f"{BASE}/api/me/buy", json={"kind": "ws", "origin": "65.1.1.1:2000"})
check("CSRF بدون هدر رد شد", r.status_code == 403)

print("\n== پنل ادمین ==")
r = requests.post(f"{BASE}/api/admin/login", json={"password": "wrong"}, headers={"X-Req": "1"})
check("رمز غلط رد شد", r.status_code == 401)
r = requests.post(f"{BASE}/api/admin/login", json={"password": "adminpass"}, headers={"X-Req": "1"})
AH = {"X-Session": r.json()["session"], "X-Req": "1"}
st = requests.get(f"{BASE}/api/admin/stats", headers=AH).json()
check("داشبورد", st["users"] >= 2 and len(st["days"]) == 14)
check("کاربر عادی به ادمین دسترسی ندارد", requests.get(f"{BASE}/api/admin/stats", headers=H).status_code == 401)
for path in ("users", "services", "invoices", "accounts", "settings", "tickets?status=all", "tutorials"):
    rr = requests.get(f"{BASE}/api/admin/{path}", headers=AH)
    check(f"GET admin/{path}", rr.status_code == 200, rr.text[:200])
r = requests.post(f"{BASE}/api/admin/settings", json={"price_ws": "3,000", "blocked_asns": "AS210644, 216246, 12345",
                                                       "pay_ton": True}, headers=AH)
check("ذخیره تنظیمات", r.status_code == 200 and db.get("price_ws") == 3000 and 12345 in db.get("blocked_asns"))
for pg in ("/admin", "/app"):
    check(f"صفحه {pg}", requests.get(BASE + pg).status_code == 200)

print("\n== تیکت ==")
cb(2, "tk:new:tech")
SENT.clear()
msg(2, "سرویسم وصل نمی‌شود")
t = db.q1("SELECT * FROM tickets WHERE user_id=2")
check("تیکت ثبت و به ادمین رفت", t and any("تیکت" in d.get("text", "") for _, d in SENT))
cb(1, f"adm:tk:{t['id']}:reply")
SENT.clear()
msg(1, "پورت را باز کن")
check("پاسخ ادمین به کاربر رسید", any(d.get("chat_id") == "2" and "پاسخ پشتیبانی" in d.get("text", "") for _, d in SENT))

print("\n== آموزش در ربات ==")
c = cb(2, "tut:marzban:xhttp")
check("آموزش با عکس و متن", any(m == "sendPhoto" for m, _ in c) and "xhttp" in texts(c))

print("\n== بن شدن اکانت فستلی + انتقال خودکار ==")
services.add_account("fastly", {"token": "SECOND"})
FST_deny_acc = services.accounts("fastly")[0]
old_domain = db.q1("SELECT domain FROM services WHERE id=?", s["id"])["domain"]
FST["deny"] = True
try:
    billing.account_down(FST_deny_acc, "Access Denied")   # فرض: اکانت اول بن شد
finally:
    FST["deny"] = False
# اکانت دوم هم روی همان سرور ساختگی است؛ انتقال را دوباره با deny خاموش اجرا می‌کنیم
moved = services.migrate_account(FST_deny_acc["id"])
s_after = db.q1("SELECT * FROM services WHERE id=?", s["id"])
check("سرویس‌ها به اکانت سالم منتقل شدند", s_after["account_id"] != FST_deny_acc["id"] and s_after["domain"] != old_domain,
      f"moved={moved}")

print("\n== حذف سرویس ==")
s2 = db.q1("SELECT * FROM services WHERE id=?", s2["id"])
cb(2, f"svc:{s2['id']}:delok")
check("حذف شد", db.q1("SELECT status FROM services WHERE id=?", s2["id"])["status"] == "deleted"
      and s2["remote_id"] not in FST["services"], str(dict(s2)))

print("\n== تنظیم درگاه از داخل ربات ==")
db.set("cards", [])
c = cb(1, "adm:gw")
check("منوی درگاه‌ها", "درگاه‌های پرداخت" in texts(c), texts(c)[:200])
cb(1, "adm:gw:addcard")
msg(1, "6037997598765437 | علی رضایی | ملی\nبدشکل")
check("کارت از ربات اضافه شد", len(db.get("cards")) == 1 and db.get("cards")[0]["holder"] == "علی رضایی")
check("کارت به کارت فعال شد", "card" in payments.enabled_methods())
cb(1, "adm:gw:set:wallet_tron:cr")
c = msg(1, "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t")
check("آدرس ترون ثبت و TRX/TRC20 روشن", "trx" in payments.enabled_methods() and "trc20" in payments.enabled_methods())
cb(1, "adm:gw:set:wallet_bep20:cr")
c = msg(1, "0x123")
check("آدرس BEP20 نامعتبر رد شد", "42" in texts(c) or "۴۲" in texts(c))
cb(1, "adm:gw:set:tronado_key:tr")
msg(1, "KEY123")
cb(1, "adm:gw:set:tronado_wallet:tr")
msg(1, "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t")
check("ترونادو فعال شد", "tronado" in payments.enabled_methods())
c = cb(2, "top:200000")
check("کاربر روش‌ها را می‌بیند", "pm:card" in markup(c) and "pm:tronado" in markup(c))
cb(1, "adm:gw:cards:d:0")
check("حذف کارت", db.get("cards") == [])

print(f"\nنتیجه: {len(OK)} موفق، {len(FAIL)} ناموفق")
if FAIL:
    print("ناموفق‌ها:", FAIL)
shutil.rmtree(TMP, ignore_errors=True)
os._exit(1 if FAIL else 0)

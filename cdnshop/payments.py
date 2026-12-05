"""پرداخت‌ها: درگاه اختصاصی کارت‌به‌کارت، ترونادو، USDT (BEP20/TRC20)، ترون (TRX)، تون‌کوین (TON).
هر واریز فقط یک بار شارژ می‌شود (قفل + وضعیت فاکتور + جدول هش‌های مصرف‌شده)."""
import base64
import hashlib
import hmac
import json
import random
import secrets
import threading
import time
from pathlib import Path

import requests

from . import config, db, tg

METHODS = {
    "card": {"title": "💳 کارت به کارت", "style": "success"},
    "tronado": {"title": "🟠 ترونادو (پرداخت ریالی)", "style": "primary"},
    "bep20": {"title": "💵 تتر BEP20", "style": "primary", "coin": "usdt", "net": "BNB Smart Chain (BEP20)"},
    "trc20": {"title": "💵 تتر TRC20", "style": "primary", "coin": "usdt", "net": "TRON (TRC20)"},
    "trx": {"title": "🔺 ترون TRX", "style": "primary", "coin": "trx", "net": "TRON (TRX)"},
    "ton": {"title": "💎 تون‌کوین TON", "style": "primary", "coin": "ton", "net": "TON"},
}
SETTING = {"card": "pay_card", "tronado": "pay_tronado", "bep20": "pay_bep20", "trc20": "pay_trc20",
           "trx": "pay_trx", "ton": "pay_ton"}
USDT_BEP20 = "0x55d398326f99059ff775485246999027b3197955"
USDT_TRC20 = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"
TRANSFER_TOPIC = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
TRONADO = "https://bot.tronado.cloud"
RECEIPTS = config.DATA_DIR / "receipts"
RECEIPTS.mkdir(parents=True, exist_ok=True)
STATUS_FA = {"pending": "⏳ در انتظار پرداخت", "card_shown": "⏳ در انتظار واریز", "review": "🔎 در حال بررسی",
             "paid": "✅ پرداخت شده", "rejected": "❌ رد شده", "expired": "⌛️ منقضی"}


class PayError(Exception):
    pass


def enabled_methods():
    out = []
    for m in METHODS:
        if not db.get(SETTING[m]):
            continue
        if m == "card" and not [c for c in db.get("cards") or [] if c.get("active", True)]:
            continue
        if m == "tronado" and not (db.get("tronado_key") and db.get("tronado_wallet")):
            continue
        if m == "bep20" and not db.get("wallet_bep20"):
            continue
        if m in ("trc20", "trx") and not db.get("wallet_tron"):
            continue
        if m == "ton" and not db.get("wallet_ton"):
            continue
        out.append(m)
    return out


def inv(token_or_id):
    if isinstance(token_or_id, int) or str(token_or_id).isdigit():
        r = db.q1("SELECT * FROM invoices WHERE id=?", int(token_or_id))
    else:
        r = db.q1("SELECT * FROM invoices WHERE token=?", token_or_id)
    return r


def data(i):
    return json.loads(i["data"] or "{}")


def save_data(iid, d, status=None):
    if status:
        db.ex("UPDATE invoices SET data=?, status=? WHERE id=?", json.dumps(d, ensure_ascii=False), status, iid)
    else:
        db.ex("UPDATE invoices SET data=? WHERE id=?", json.dumps(d, ensure_ascii=False), iid)


def pay_url(i):
    return f"{config.PUBLIC_URL}/pay/{i['token']}"


# ------------------------------------------------------------------ نرخ ارز
_rates = {"at": 0, "v": {}}


def rates():
    """تومان به ازای هر واحد: {usdt, trx, ton} (نوبیتکس یا دستی) + درصد کارمزد ادمین."""
    if db.get("rate_mode") == "manual":
        v = {k: float(db.get(f"rate_{k}") or 0) for k in ("usdt", "trx", "ton")}
    else:
        if time.time() - _rates["at"] > 300 or not _rates["v"]:
            try:
                j = requests.get("https://apiv2.nobitex.ir/market/stats",
                                 params={"srcCurrency": "usdt,trx,ton", "dstCurrency": "rls"}, timeout=15).json()
                st = j.get("stats") or {}
                v = {k: float((st.get(f"{k}-rls") or {}).get("latest") or 0) / 10 for k in ("usdt", "trx", "ton")}
                if all(v.values()):
                    _rates.update(at=time.time(), v=v)
            except Exception:
                pass
        v = dict(_rates["v"]) or {k: float(db.get(f"rate_{k}") or 0) for k in ("usdt", "trx", "ton")}
    mk = 1 + float(db.get("crypto_markup") or 0) / 100
    return {k: x * mk for k, x in v.items()}


# ------------------------------------------------------------------ فاکتور
def create(uid, amount, method):
    amount = int(amount)
    if not db.get("topup_min") <= amount <= db.get("topup_max"):
        raise PayError(f"مبلغ باید بین {int(db.get('topup_min')):,} و {int(db.get('topup_max')):,} تومان باشد")
    if method not in enabled_methods():
        raise PayError("این روش پرداخت فعال نیست")
    # فاکتورهای باز قبلی همین کاربر با همین روش منقضی می‌شوند
    db.ex("UPDATE invoices SET status='expired' WHERE user_id=? AND method=? AND status IN ('pending','card_shown')",
          uid, method)
    token = secrets.token_urlsafe(12)
    d = {}
    if method in ("bep20", "trc20", "trx", "ton"):
        coin = METHODS[method]["coin"]
        r = rates().get(coin) or 0
        if r <= 0:
            raise PayError("نرخ ارز در دسترس نیست؛ کمی بعد دوباره امتحان کن")
        dec = {"usdt": 2, "trx": 2, "ton": 3}[coin]
        q = round(round(amount / r, dec) + random.randint(1, 99) / 10 ** (dec + 2), dec + 2)   # مبلغ یکتا
        addr = db.get({"bep20": "wallet_bep20", "trc20": "wallet_tron", "trx": "wallet_tron", "ton": "wallet_ton"}[method])
        d = {"coin": coin, "qty": q, "rate": r, "address": addr, "net": METHODS[method]["net"]}
        if method == "ton":
            d["memo"] = "P" + secrets.token_hex(3).upper()
    iid = db.ex("INSERT INTO invoices(user_id,amount,method,status,created,token,data) VALUES(?,?,?,?,?,?,?)",
                uid, amount, method, "pending", db.now(), token, json.dumps(d, ensure_ascii=False)).lastrowid
    if method == "tronado":
        try:
            d = tronado_order(iid, amount)
        except Exception as e:
            db.ex("UPDATE invoices SET status='expired' WHERE id=?", iid)
            raise PayError(f"ترونادو: {e}")
        save_data(iid, d)
    return inv(iid)


def credit(iid, toman_amount, note="", by=None):
    """شارژ کیف پول — فقط یک بار برای هر فاکتور."""
    with db.LOCK:
        i = inv(iid)
        if not i or i["status"] == "paid":
            return False
        mt = int(round(float(toman_amount) * 1000))
        db.ex("UPDATE invoices SET status='paid', paid_at=?, credited=? WHERE id=?", db.now(), mt, iid)
        bal = db.add_money(i["user_id"], mt, "topup", f"inv{iid}",
                           f"شارژ {METHODS[i['method']]['title']}" + (f" — {note}" if note else ""))
    tg.safe("sendMessage", chat_id=i["user_id"], parse_mode="HTML",
            text=f"✅ <b>پرداخت تأیید شد</b>\nمبلغ <b>{db.toman(mt)}</b> به کیف پولت اضافه شد.\n"
                 f"💰 موجودی فعلی: <b>{db.toman(bal)}</b>",
            reply_markup=tg.kb([tg.btn("🏠 منوی اصلی", "home", "primary")]))
    tg.click_sticker(i["user_id"])
    tg.notify_admins(f"💰 شارژ #{iid}: <code>{i['user_id']}</code> ← {db.toman(mt)} ({METHODS[i['method']]['title']})"
                     + (f"\nتأیید: {by}" if by else ""))
    db.log(f"فاکتور {iid} پرداخت شد: {mt / 1000:.0f} تومان")
    try:
        from . import billing
        billing.check_user(i["user_id"])
    except Exception:
        pass
    return True


def reject(iid, reason="", by=None):
    i = inv(iid)
    if not i or i["status"] in ("paid", "rejected"):
        return False
    d = data(i)
    d["reject_reason"] = reason
    save_data(iid, d, "rejected")
    tg.safe("sendMessage", chat_id=i["user_id"], parse_mode="HTML",
            text=f"❌ پرداخت #{iid} تأیید نشد." + (f"\nدلیل: {reason}" if reason else "") +
                 "\nاگر اشتباهی شده، تیکت بزن.",
            reply_markup=tg.kb([tg.btn("🎫 ثبت تیکت", "tk:new", "primary")]))
    return True


# ------------------------------------------------------------------ کارت به کارت (درگاه اختصاصی)
def luhn(card):
    s, alt = 0, False
    for ch in reversed(card):
        d = int(ch)
        if alt:
            d = d * 2 - 9 if d * 2 > 9 else d * 2
        s += d
        alt = not alt
    return s % 10 == 0


def pick_card():
    cards = [c for c in db.get("cards") or [] if c.get("active", True)]
    if not cards:
        raise PayError("فعلاً کارتی برای واریز تعریف نشده")
    used = db.get("card_rr") or 0
    db.set("card_rr", used + 1)
    return cards[used % len(cards)]


def card_start(token, name, payer_card, phone=""):
    i = inv(token)
    if not i or i["method"] != "card":
        raise PayError("فاکتور پیدا نشد")
    if i["status"] not in ("pending", "card_shown"):
        raise PayError("این فاکتور قبلاً ثبت شده")
    name = (name or "").strip()
    payer_card = db.to_en(payer_card or "").replace("-", "").replace(" ", "")
    if len(name) < 3:
        raise PayError("نام و نام خانوادگی صاحب کارت را کامل بنویس")
    if not (payer_card.isdigit() and len(payer_card) == 16 and luhn(payer_card)):
        raise PayError("شماره کارت ۱۶ رقمی معتبر نیست")
    phone = db.to_en(phone or "").strip()
    if db.get("card_ask_phone") and not (phone.isdigit() and len(phone) == 11 and phone.startswith("09")):
        raise PayError("شماره موبایل معتبر نیست")
    d = data(i)
    if not d.get("card"):
        c = pick_card()
        pay = i["amount"] + (random.randint(1, 999) if db.get("card_unique") else 0)
        d.update(card=c, pay_amount=pay, shown_at=db.now())
    d.update(payer_name=name, payer_card=payer_card, payer_phone=phone)
    save_data(i["id"], d, "card_shown")
    return inv(i["id"])


def card_receipt(token, tracking="", image_b64=None):
    i = inv(token)
    if not i or i["status"] != "card_shown":
        raise PayError("اول مشخصاتت را ثبت کن")
    d = data(i)
    tracking = db.to_en(tracking or "").strip()[:40]
    path = None
    if image_b64:
        raw = image_b64.split(",", 1)[-1]
        try:
            blob = base64.b64decode(raw, validate=False)
        except Exception:
            raise PayError("فایل رسید خراب است")
        if len(blob) > 6 * 1024 * 1024:
            raise PayError("حجم عکس رسید زیاد است (حداکثر ۶ مگ)")
        path = RECEIPTS / f"inv{i['id']}.jpg"
        path.write_bytes(blob)
        d["receipt"] = str(path)
    if not path and not tracking:
        raise PayError("عکس رسید یا شماره پیگیری را بفرست")
    d["tracking"] = tracking
    save_data(i["id"], d, "review")
    notify_review(i["id"])
    tg.safe("sendMessage", chat_id=i["user_id"], parse_mode="HTML",
            text=f"🧾 رسید پرداخت #{i['id']} دریافت شد و در حال بررسی است. نتیجه همین‌جا اطلاع داده می‌شود.")
    return inv(i["id"])


def notify_review(iid):
    i = inv(iid)
    d = data(i)
    u = db.user(i["user_id"])
    c = d.get("card") or {}
    txt = (f"🧾 <b>رسید کارت‌به‌کارت #{iid}</b>\n"
           f"👤 کاربر: <code>{i['user_id']}</code> {('@' + u['username']) if u and u['username'] else ''}\n"
           f"💵 مبلغ قابل واریز: <b>{d.get('pay_amount', i['amount']):,}</b> تومان\n"
           f"🏦 به کارت: <code>{c.get('number', '')}</code> ({c.get('holder', '')})\n"
           f"🙍‍♂️ واریزکننده: <b>{d.get('payer_name', '')}</b>\n"
           f"💳 از کارت: <code>{d.get('payer_card', '')}</code>\n"
           + (f"📱 موبایل: {d.get('payer_phone')}\n" if d.get("payer_phone") else "")
           + (f"🔢 پیگیری: <code>{d.get('tracking')}</code>\n" if d.get("tracking") else ""))
    m = tg.kb([tg.btn("✅ تأیید", f"adm:pay:ok:{iid}", "success"), tg.btn("❌ رد", f"adm:pay:no:{iid}", "danger")],
              [tg.btn("✏️ تأیید با مبلغ دیگر", f"adm:pay:amt:{iid}", "primary")])
    tg.notify_admins(txt, m, photo=d.get("receipt"))


# ------------------------------------------------------------------ ترونادو
def _tronado(path, body, key=True):
    h = {"Content-Type": "application/json"}
    if key:
        h["x-api-key"] = db.get("tronado_key")
    r = requests.post(TRONADO + path, data=json.dumps(body or {}), headers=h, timeout=30)
    try:
        return r.json()
    except ValueError:
        raise PayError(f"پاسخ نامعتبر ({r.status_code})")


def tronado_order(iid, amount):
    pr = _tronado("/Tron/GetPriceToToman", {}, key=False)
    price = float(pr.get("TronPriceToman") or (pr.get("Data") or {}).get("TronPriceToman") or 0)
    if price <= 0:
        raise PayError("قیمت ترون از ترونادو گرفته نشد")
    trx = round(amount / price, 2)
    wage = int(db.get("tronado_wage") or 0)
    body = {"PaymentID": f"inv{iid}", "WalletAddress": db.get("tronado_wallet"), "TronAmount": trx,
            "CallbackUrl": f"{config.PUBLIC_URL}/ipn/tronado"}
    j = _tronado(f"/api/v5/GetOrderToken?wageFromBusinessPercentage={wage}", body)
    dd = j.get("Data") if isinstance(j.get("Data"), dict) else j
    if j.get("IsSuccessful") is False or not (dd or {}).get("Token"):
        raise PayError(j.get("Message") or (dd or {}).get("ErrorMessage") or "ساخت سفارش ناموفق بود")
    tok = dd["Token"]
    return {"trx": trx, "price": price, "tronado_token": tok,
            "url": dd.get("FullPaymentUrl") or f"https://t.me/tronado_robot/customerpayment?startapp={tok}",
            "estimate": dd.get("EstimatedTomanAmount")}


def tronado_credit_amount(i, p):
    wage = int(db.get("tronado_wage") or 0)
    if wage == 0 and p.get("TomanAmountWithoutWage"):
        return float(p["TomanAmountWithoutWage"])
    if wage == 100 and p.get("UserPaidTomanAmount"):
        return float(p["UserPaidTomanAmount"])
    return float(i["amount"])


def tronado_ipn(raw: bytes, sig: str):
    key = db.get("tronado_sigkey") or ""
    if key:
        mine = hmac.new(key.encode(), raw, hashlib.sha512).hexdigest()
        if not hmac.compare_digest(mine, (sig or "").lower()):
            return 401
    p = json.loads(raw.decode("utf-8"))
    pid = str(p.get("PaymentId") or p.get("PaymentID") or "")
    st = p.get("OrderStatusID")
    k = f"tr:{pid}:{st}"
    if db.q1("SELECT 1 FROM ipn_seen WHERE key=?", k):
        return 200
    db.ex("INSERT OR IGNORE INTO ipn_seen(key,created) VALUES(?,?)", k, db.now())
    if not pid.startswith("inv"):
        return 200
    i = inv(int(pid[3:]))
    if not i:
        return 200
    if p.get("IsPaid") or st == 30:
        if not key:   # بدون کلید امضا، وضعیت از خود API دوباره چک می‌شود
            p2 = _tronado("/Order/GetStatusByPaymentID", {"Id": pid})
            p2 = p2.get("Data") if isinstance(p2.get("Data"), dict) else p2
            if not (p2.get("IsPaid") or p2.get("OrderStatusID") == 30):
                return 200
        credit(i["id"], tronado_credit_amount(i, p), "ترونادو")
    elif st in (40, 200):
        if i["status"] == "pending":
            db.ex("UPDATE invoices SET status='expired' WHERE id=?", i["id"])
    return 200


def tronado_poll():
    for i in db.q("SELECT * FROM invoices WHERE method='tronado' AND status='pending' AND created>?",
                  db.now() - 3 * 86400):
        try:
            p = _tronado("/Order/GetStatusByPaymentID", {"Id": f"inv{i['id']}"})
            p = p.get("Data") if isinstance(p.get("Data"), dict) else p
            if p.get("IsPaid") or p.get("OrderStatusID") == 30:
                credit(i["id"], tronado_credit_amount(i, p), "ترونادو")
            elif p.get("OrderStatusID") in (40, 200):
                db.ex("UPDATE invoices SET status='expired' WHERE id=?", i["id"])
        except Exception:
            pass


# ------------------------------------------------------------------ کریپتو
B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def tron_hex(addr):
    """آدرس ترون (T…) → hex با پیشوند 41"""
    n = 0
    for ch in addr:
        n = n * 58 + B58.index(ch)
    raw = n.to_bytes(25, "big")
    if hashlib.sha256(hashlib.sha256(raw[:21]).digest()).digest()[:4] != raw[21:]:
        raise PayError("آدرس ترون نامعتبر است")
    return raw[:21].hex()


def _rpc(method, params):
    r = requests.post(db.get("bsc_rpc"), json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
                      timeout=20).json()
    if r.get("error"):
        raise PayError(str(r["error"]))
    return r.get("result")


def verify_bep20(txid, wallet, since):
    rc = _rpc("eth_getTransactionReceipt", [txid])
    if not rc:
        raise PayError("تراکنش هنوز در شبکه ثبت نشده؛ چند دقیقه بعد دوباره بزن")
    if rc.get("status") != "0x1":
        raise PayError("تراکنش ناموفق است")
    head = int(_rpc("eth_blockNumber", []), 16)
    if head - int(rc["blockNumber"], 16) < 3:
        raise PayError("تراکنش هنوز تأیید کافی نگرفته؛ یک دقیقه بعد دوباره بزن")
    blk = _rpc("eth_getBlockByNumber", [rc["blockNumber"], False])
    if int(blk["timestamp"], 16) < since - 600:
        raise PayError("این تراکنش قدیمی‌تر از فاکتور است")
    want = "0x" + "0" * 24 + wallet.lower().replace("0x", "")
    tot = 0
    for lg in rc.get("logs") or []:
        tp = lg.get("topics") or []
        if lg.get("address", "").lower() == USDT_BEP20 and len(tp) >= 3 and tp[0] == TRANSFER_TOPIC \
                and tp[2].lower() == want:
            tot += int(lg["data"], 16)
    if not tot:
        raise PayError("در این تراکنش تتری به کیف پول ما واریز نشده")
    return tot / 1e18


def _tron(path, body):
    h = {"Content-Type": "application/json"}
    if db.get("trongrid_key"):
        h["TRON-PRO-API-KEY"] = db.get("trongrid_key")
    return requests.post("https://api.trongrid.io" + path, json=body, headers=h, timeout=20).json()


def verify_tron(txid, wallet, since, want_usdt):
    tx = _tron("/wallet/gettransactionbyid", {"value": txid})
    if not tx or not tx.get("raw_data"):
        raise PayError("تراکنش پیدا نشد؛ هش را درست کپی کن یا چند دقیقه بعد دوباره بزن")
    info = _tron("/wallet/gettransactioninfobyid", {"value": txid})
    if not info.get("blockNumber"):
        raise PayError("تراکنش هنوز تأیید نشده؛ یک دقیقه بعد دوباره بزن")
    if (tx.get("ret") or [{}])[0].get("contractRet") != "SUCCESS":
        raise PayError("تراکنش ناموفق است")
    if int(info.get("blockTimeStamp", 0)) / 1000 < since - 600:
        raise PayError("این تراکنش قدیمی‌تر از فاکتور است")
    me = tron_hex(wallet).lower()
    c = tx["raw_data"]["contract"][0]
    v = c["parameter"]["value"]
    if not want_usdt:
        if c["type"] != "TransferContract" or v.get("to_address", "").lower() != me:
            raise PayError("در این تراکنش ترونی به کیف پول ما واریز نشده")
        return int(v["amount"]) / 1e6
    if c["type"] != "TriggerSmartContract" or v.get("contract_address", "").lower() != tron_hex(USDT_TRC20).lower():
        raise PayError("این تراکنش انتقال تتر TRC20 نیست")
    if (info.get("receipt") or {}).get("result") != "SUCCESS":
        raise PayError("تراکنش ناموفق است")
    d = v.get("data", "")
    if not d.startswith("a9059cbb") or len(d) < 136:
        raise PayError("این تراکنش انتقال تتر نیست")
    to = "41" + d[8 + 24:8 + 64]
    if to.lower() != me:
        raise PayError("در این تراکنش تتری به کیف پول ما واریز نشده")
    return int(d[72:136], 16) / 1e6


def ton_find(wallet, memo, since):
    h = {}
    if db.get("toncenter_key"):
        h["X-API-Key"] = db.get("toncenter_key")
    j = requests.get("https://toncenter.com/api/v3/transactions",
                     params={"account": wallet, "limit": 100, "sort": "desc"}, headers=h, timeout=20).json()
    for t in j.get("transactions") or []:
        if int(t.get("now") or 0) < since - 600:
            continue
        m = t.get("in_msg") or {}
        dec = ((m.get("message_content") or {}).get("decoded") or {})
        if str(dec.get("comment") or "").strip().upper() == memo.upper() and int(m.get("value") or 0) > 0:
            return int(m["value"]) / 1e9, t.get("hash")
    return None, None


def verify_crypto(token, txid=""):
    """هش را چک می‌کند (TON با میمو هم خودکار پیدا می‌شود) و شارژ می‌کند. خروجی: مبلغ شارژ (تومان)."""
    i = inv(token)
    if not i or i["method"] not in ("bep20", "trc20", "trx", "ton"):
        raise PayError("فاکتور پیدا نشد")
    if i["status"] == "paid":
        raise PayError("این فاکتور قبلاً پرداخت شده")
    d = data(i)
    txid = (txid or "").strip()
    if i["method"] == "ton":
        got, h = ton_find(d["address"], d["memo"], i["created"])
        if not got:
            raise PayError("واریزی با این میمو پیدا نشد. اگر تازه فرستادی، یک دقیقه بعد دوباره بزن")
        txid = h or f"ton:{d['memo']}"
    else:
        if i["method"] == "bep20":
            txid = txid.lower()
            if not (txid.startswith("0x") and len(txid) == 66):
                raise PayError("هش تراکنش BEP20 باید با 0x شروع شود (۶۶ کاراکتر)")
        else:
            txid = txid.lower().removeprefix("0x")
            if len(txid) != 64:
                raise PayError("هش تراکنش ترون ۶۴ کاراکتر است")
        if db.q1("SELECT 1 FROM used_tx WHERE hash=?", txid):
            raise PayError("این تراکنش قبلاً استفاده شده")
        if i["method"] == "bep20":
            got = verify_bep20(txid, d["address"], i["created"])
        else:
            got = verify_tron(txid, d["address"], i["created"], i["method"] == "trc20")
    with db.LOCK:
        if db.q1("SELECT 1 FROM used_tx WHERE hash=?", txid):
            raise PayError("این تراکنش قبلاً استفاده شده")
        db.ex("INSERT INTO used_tx(hash,invoice_id,created) VALUES(?,?,?)", txid, i["id"], db.now())
    toman = got * float(d["rate"])          # به نسبت مقدار واقعی واریزی (کم یا زیاد)
    d.update(received=got, txid=txid)
    save_data(i["id"], d)
    credit(i["id"], toman, f"{got} {d['coin'].upper()}")
    return toman


def ton_poll():
    for i in db.q("SELECT * FROM invoices WHERE method='ton' AND status='pending' AND created>?", db.now() - 86400):
        try:
            verify_crypto(i["token"])
        except Exception:
            pass


def expire_old():
    mins = int(db.get("card_minutes") or 30)
    db.ex("UPDATE invoices SET status='expired' WHERE status='card_shown' AND created<?", db.now() - mins * 60 * 4)
    db.ex("UPDATE invoices SET status='expired' WHERE status='pending' AND method IN ('card','bep20','trc20','trx','ton') "
          "AND created<?", db.now() - 3 * 3600)


def start():
    def loop():
        while True:
            for fn in (tronado_poll, ton_poll, expire_old):
                try:
                    fn()
                except Exception:
                    pass
            time.sleep(90)
    threading.Thread(target=loop, daemon=True).start()

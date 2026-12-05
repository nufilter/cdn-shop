"""ربات تلگرام: بخش مشتری و بخش مدیریت. هر کلیک = یک استیکر از پک ادمین + منوی تمیز پایین چت."""
import html
import json
import secrets
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor

from . import billing, config, db, guard, payments, services, tg, tutorials
from .services import KINDS, STATUS_FA
from .tg import btn, kb

B = btn
_pool = ThreadPoolExecutor(24)
_ulocks = {}
E = html.escape


def is_admin(uid):
    return uid in config.ADMIN_IDS


def back(to="home", text="🔙 بازگشت"):
    return B(text, to)


def home_btn():
    return B("🏠 منوی اصلی", "home", "primary")


# ------------------------------------------------------------------ نمایش منو
def show(uid, text, markup=None, keep=False):
    u = db.user(uid)
    if u and u["last_menu"] and not keep:
        tg.delete(uid, u["last_menu"])
    m = tg.send(uid, text, markup)
    db.ex("UPDATE users SET last_menu=? WHERE id=?", m["message_id"], uid)
    return m


def main_menu(uid):
    u = db.user(uid)
    name = db.get("shop_name")
    live = db.q1("SELECT COUNT(*) c FROM services WHERE user_id=? AND status='active'", uid)["c"]
    txt = db.get("welcome_text") or ""
    text = (f"✨ <b>{E(name)}</b>\n{E(txt)}\n\n" if txt else f"✨ <b>به {E(name)} خوش آمدی</b>\n\n") + \
        f"💰 موجودی: <b>{db.toman(u['balance'])}</b>\n📦 سرویس فعال: <b>{live}</b>"
    rows = [
        [B("🚀 خرید سرویس جدید", "buy", "success")],
        [B("📦 سرویس‌های من", "svcs", "primary"), B("💰 کیف پول", "wallet", "success")],
        [B("📊 گزارش مصرف", "usage", "primary"), B("💲 تعرفه‌ها", "prices")],
        [B("📚 آموزش تنظیم پنل", "tut"), B("🎫 پشتیبانی", "tk")],
        [B("📱 اپلیکیشن اندروید", "app"), B("⚙️ تنظیمات", "prefs")],
    ]
    if is_admin(uid):
        rows.append([B("🛠 پنل مدیریت", "adm", "danger")])
    show(uid, text, kb(*rows))


# ------------------------------------------------------------------ ورودی‌ها
def dispatch(upd):
    uid = None
    try:
        if "callback_query" in upd:
            uid = upd["callback_query"]["from"]["id"]
        elif "message" in upd:
            uid = upd["message"]["from"]["id"]
            if upd["message"]["chat"]["type"] != "private":
                return
        if not uid:
            return
        lk = _ulocks.setdefault(uid, threading.Lock())
        with lk:
            if "callback_query" in upd:
                on_callback(upd["callback_query"])
            else:
                on_message(upd["message"])
    except Exception:
        traceback.print_exc()
        if uid:
            tg.safe("sendMessage", chat_id=uid, text="⚠️ خطای داخلی؛ دوباره امتحان کن.")


def on_message(m):
    f = m["from"]
    uid = f["id"]
    u = db.ensure_user(uid, f.get("username"), " ".join(x for x in (f.get("first_name"), f.get("last_name")) if x))
    if u["banned"]:
        return
    text = (m.get("text") or m.get("caption") or "").strip()
    if db.get("maintenance") and not is_admin(uid):
        return tg.send(uid, "🛠 ربات در حال بروزرسانی است؛ کمی بعد برگرد.")
    if text.startswith("/start"):
        db.set_state(uid)
        arg = text[6:].strip()
        if arg.startswith("login_"):
            return app_login_prompt(uid, arg[6:])
        tg.delete(uid, m["message_id"])
        tg.click_sticker(uid)
        return main_menu(uid)
    if text in ("/admin",) and is_admin(uid):
        return admin_menu(uid)
    state, sd = db.get_state(uid)
    if state:
        return on_state(uid, state, sd, m, text)
    tg.click_sticker(uid)
    main_menu(uid)


def on_callback(q):
    f = q["from"]
    uid = f["id"]
    u = db.ensure_user(uid, f.get("username"), " ".join(x for x in (f.get("first_name"), f.get("last_name")) if x))
    d = q.get("data") or ""
    if u["banned"]:
        return tg.answer(q["id"], "⛔️", True)
    if db.get("maintenance") and not is_admin(uid):
        return tg.answer(q["id"], "🛠 در حال بروزرسانی", True)
    if d.startswith("adm") and not is_admin(uid):
        return tg.answer(q["id"], "⛔️")
    tg.answer(q["id"])
    if d == "noop":
        return
    if d.startswith("login:"):
        return app_login_ok(uid, d[6:], q)
    q["_st"] = db.get_state(uid)
    db.set_state(uid)
    tg.click_sticker(uid)
    p = d.split(":")
    h = ROUTES.get(p[0])
    if h:
        return h(uid, p, q)
    main_menu(uid)


# ------------------------------------------------------------------ خرید
def r_home(uid, p, q):
    main_menu(uid)


def kind_price_line(k):
    return f"{KINDS[k]['emoji']} <b>{KINDS[k]['title']}</b>: {int(db.get(KINDS[k]['price'])):,} تومان / گیگ"


def r_prices(uid, p, q):
    mode = "آپلود + دانلود" if db.get("count_mode") != "down" else "فقط دانلود"
    t = "💲 <b>تعرفه‌ها</b> (پرداخت به اندازه مصرف)\n\n" + "\n".join(kind_price_line(k) for k in KINDS) + \
        f"\n\n📏 محاسبه: {mode} ، هر گیگ = 1024 مگ\n" \
        "⏱ مصرف ساعت‌به‌ساعت از خود فستلی/AWS خوانده می‌شود و ریزش را در «گزارش مصرف» می‌بینی.\n" \
        f"🔔 قبل از تمام شدن موجودی هشدار می‌گیری."
    show(uid, t, kb([B("🚀 خرید", "buy", "success"), home_btn()]))


def r_buy(uid, p, q):
    if len(p) == 1:
        t = "🚀 <b>نوع سرویس را انتخاب کن</b>\n\n" + "\n".join(kind_price_line(k) for k in KINDS) + \
            "\n\n🔒 محدودیت‌ها: دامین اختصاصی اضافه نمی‌شود (دامین سرویس خودکار ساخته می‌شود) " \
            "و آی‌پی سرورهای Aeza به‌عنوان مبدأ قبول نمی‌شود."
        rows = [[B(f"{KINDS[k]['emoji']} {KINDS[k]['title']}", f"buy:{k}", "success" if k != "cf" else "primary")]
                for k in KINDS if services.accounts(KINDS[k]["provider"])]
        if not rows:
            return show(uid, "فعلاً سرویسی برای فروش فعال نیست.", kb([home_btn()]))
        return show(uid, t, kb(*rows, [home_btn()]))
    k = p[1]
    if k not in KINDS:
        return main_menu(uid)
    u = db.user(uid)
    need = int(db.get("min_balance_create") or 0) * 1000
    if u["balance"] < need:
        return show(uid, f"💰 برای ساخت سرویس حداقل <b>{db.toman(need)}</b> موجودی لازم است.\n"
                         f"موجودی فعلی: <b>{db.toman(u['balance'])}</b>",
                    kb([B("💳 شارژ کیف پول", "wallet:topup", "success")], [home_btn()]))
    db.set_state(uid, "buy_origin", {"kind": k})
    port_hint = "پورت: 80، 443 یا 1024 تا 65535" if k == "cf" else "هر پورتی"
    show(uid, f"{KINDS[k]['emoji']} <b>{KINDS[k]['title']}</b>\n\n"
              "🖥 آی‌پی و پورت سرورت (مبدأ) را بفرست:\n<code>IP:PORT</code>  مثلاً <code>65.21.10.5:2000</code>\n\n"
              f"• فقط آی‌پی (دامین قبول نیست) — {port_hint}\n"
              "• روی همین پورت باید اینباند VLESS بدون TLS داشته باشی (آموزش را ببین)\n"
              "• ⛔️ آی‌پی Aeza قبول نمی‌شود",
         kb([B("📚 آموزش تنظیم پنل", "tut", "primary")], [back("buy", "🔙 انتخاب دیگر")]))


def do_create(uid, k, ip, port):
    msg = tg.send(uid, "⏳ در حال ساخت سرویس… (حدود ۱۰ تا ۳۰ ثانیه)")
    try:
        s = services.create_service(uid, k, ip, port,
                                    progress=lambda t: tg.edit(uid, msg["message_id"], t))
    except services.ShopError as e:
        tg.edit(uid, msg["message_id"], f"❌ {e}")
        return show(uid, "چه کار کنیم؟", kb([B("🔁 دوباره", f"buy:{k}", "primary"), home_btn()]))
    tg.delete(uid, msg["message_id"])
    tg.notify_admins(f"🆕 سرویس #{s['id']} ({KINDS[k]['title']}) برای <code>{uid}</code> ← {s['domain']}")
    svc_view(uid, s["id"], created=True)


def svc_config_text(s):
    k = s["kind"]
    if k == "cf":
        addr = db.get("cf_front") or "www.coursera.org"
        return (f"• Address: <code>{addr}</code>\n• Port: <code>443</code> + TLS\n"
                f"• SNI و Host: <code>{s['domain']}</code>\n• نوع: VLESS + WebSocket (یا XHTTP)")
    front = db.get("fastly_front")
    a = f"<code>{front}</code> یا <code>{s['domain']}</code>" if front else f"<code>{s['domain']}</code> (یا IP تمیز فستلی)"
    net = "WebSocket" if k == "ws" else "XHTTP (mode: packet-up)"
    return (f"• Address: {a}\n• Port: <code>443</code> + TLS (یا 80 بدون TLS)\n"
            f"• SNI و Host: <code>{s['domain']}</code>\n• نوع: VLESS + {net}")


# ------------------------------------------------------------------ سرویس‌ها
def r_svcs(uid, p, q):
    rows = db.q("SELECT * FROM services WHERE user_id=? AND status NOT IN ('deleted') ORDER BY id DESC", uid)
    if not rows:
        return show(uid, "📦 هنوز سرویسی نداری.", kb([B("🚀 خرید سرویس", "buy", "success")], [home_btn()]))
    btns = []
    for s in rows[:30]:
        st = STATUS_FA.get(s["status"], s["status"]).split(" ")[0]
        btns.append([B(f"{st} #{s['id']} {KINDS[s['kind']]['emoji']} {s['domain'] or '—'}", f"svc:{s['id']}",
                       "success" if s["status"] == "active" else ("danger" if s["status"] == "suspended" else None))])
    show(uid, f"📦 <b>سرویس‌های من</b> ({len(rows)})", kb(*btns, [B("🚀 خرید جدید", "buy", "success"), home_btn()]))


def own(uid, sid):
    s = db.q1("SELECT * FROM services WHERE id=?", int(sid))
    if not s or (s["user_id"] != uid and not is_admin(uid)) or s["status"] == "deleted":
        return None
    return s


def svc_view(uid, sid, created=False):
    s = own(uid, sid)
    if not s:
        return r_svcs(uid, [], None)
    u24 = billing.service_usage(s["id"], 24)
    tot = billing._bytes(*billing.service_usage(s["id"]))
    t = ("🎉 <b>سرویس ساخته شد!</b>\n\n" if created else "") + \
        f"{KINDS[s['kind']]['emoji']} <b>سرویس #{s['id']} — {KINDS[s['kind']]['title']}</b>\n" \
        f"وضعیت: {STATUS_FA.get(s['status'], s['status'])}\n" \
        f"🌐 دامین: <code>{s['domain'] or '—'}</code>\n" \
        f"🖥 مبدأ: <code>{s['origin_ip']}:{s['origin_port']}</code>\n\n" \
        f"📊 ۲۴ ساعت اخیر: ⬆️ {db.gb(u24[0])}  ⬇️ {db.gb(u24[1])}\n" \
        f"📈 کل مصرف محاسبه‌شده: <b>{db.gb(tot)}</b> = {db.toman(s['charged_mt'])}\n\n" \
        f"⚙️ <b>تنظیمات کانفیگ:</b>\n{svc_config_text(s)}"
    rows = [[B("🔄 تغییر آی‌پی مبدأ", f"svc:{s['id']}:origin", "primary"),
             B("📚 آموزش", f"tut:pick:{s['kind']}")]]
    if s["status"] == "active":
        rows.append([B("⏸ توقف موقت", f"svc:{s['id']}:pause")])
    elif s["status"] == "paused" and s["paused_by"] == "user":
        rows.append([B("▶️ روشن کردن", f"svc:{s['id']}:resume", "success")])
    elif s["status"] == "suspended":
        rows.append([B("💳 شارژ و وصل خودکار", "wallet:topup", "success")])
    rows.append([B("🗑 حذف سرویس", f"svc:{s['id']}:del", "danger")])
    rows.append([back("svcs", "🔙 سرویس‌ها"), home_btn()])
    show(uid, t, kb(*rows))


def r_svc(uid, p, q):
    sid = p[1]
    s = own(uid, sid)
    if not s:
        return r_svcs(uid, p, q)
    act = p[2] if len(p) > 2 else None
    if act is None:
        return svc_view(uid, sid)
    if act == "origin":
        db.set_state(uid, "svc_origin", {"sid": s["id"]})
        return show(uid, "🖥 آی‌پی و پورت جدید مبدأ را بفرست: <code>IP:PORT</code>", kb([back(f"svc:{sid}")]))
    if act == "pause":
        services.suspend(s, "user")
        return svc_view(uid, sid)
    if act == "resume":
        if db.user(uid)["balance"] <= -int(db.get("credit_limit") or 0) * 1000:
            return show(uid, "💰 موجودی کافی نیست.", kb([B("💳 شارژ", "wallet:topup", "success")], [back(f"svc:{sid}")]))
        try:
            services.resume(s)
        except Exception as e:
            db.log(f"resume {sid}: {e}", "error")
        return svc_view(uid, sid)
    if act == "del":
        return show(uid, f"⚠️ سرویس <b>#{sid}</b> ({s['domain']}) حذف شود؟\nمصرف تا این لحظه حساب می‌شود و دامین دیگر برنمی‌گردد.",
                    kb([B("✅ بله، حذف کن", f"svc:{sid}:delok", "danger"), B("❌ نه", f"svc:{sid}", "success")]))
    if act == "delok":
        services.delete(s)
        tg.notify_admins(f"🗑 سرویس #{sid} توسط <code>{uid}</code> حذف شد")
        return show(uid, f"🗑 سرویس #{sid} حذف شد.", kb([back("svcs", "🔙 سرویس‌ها"), home_btn()]))


# ------------------------------------------------------------------ کیف پول و پرداخت
def r_wallet(uid, p, q):
    if len(p) > 1 and p[1] == "topup":
        return topup_menu(uid)
    if len(p) > 1 and p[1] == "tx":
        rows = db.q("SELECT * FROM tx WHERE user_id=? ORDER BY id DESC LIMIT 25", uid)
        lines = []
        for r in rows:
            t = time.strftime("%m/%d %H:%M", time.gmtime(r["created"] + 12600))
            lines.append(f"{'🟢' if r['amount'] > 0 else '🔻'} {db.toman(r['amount'])} — {E(r['note'] or r['kind'])} <i>{t}</i>")
        return show(uid, "🧾 <b>آخرین تراکنش‌ها</b>\n\n" + ("\n".join(lines) or "—"),
                    kb([B("📥 فایل ریز مصرف ساعتی (CSV)", "usage:csv", "primary")], [back("wallet"), home_btn()]))
    if len(p) > 1 and p[1] == "inv":
        rows = db.q("SELECT * FROM invoices WHERE user_id=? ORDER BY id DESC LIMIT 15", uid)
        lines = [f"#{r['id']} — {r['amount']:,} ت — {payments.METHODS[r['method']]['title']} — "
                 f"{payments.STATUS_FA.get(r['status'], r['status'])}" for r in rows]
        return show(uid, "🧾 <b>پرداخت‌های من</b>\n\n" + ("\n".join(lines) or "—"), kb([back("wallet"), home_btn()]))
    u = db.user(uid)
    hl = billing.hours_left(uid)
    est = "\n".join(f"{KINDS[k]['emoji']} حدود <b>{max(u['balance'], 0) / 1000 / max(int(db.get(KINDS[k]['price'])), 1):.1f} گیگ</b> {KINDS[k]['title']}"
                    for k in KINDS)
    t = f"💰 <b>کیف پول</b>\n\nموجودی: <b>{db.toman(u['balance'])}</b>\n" + \
        (f"⏱ با مصرف فعلی: حدود <b>{hl:.0f} ساعت</b>\n" if hl else "") + f"\nبا این موجودی:\n{est}"
    show(uid, t, kb([B("💳 شارژ کیف پول", "wallet:topup", "success")],
                    [B("🧾 تراکنش‌ها", "wallet:tx", "primary"), B("📑 پرداخت‌ها", "wallet:inv")], [home_btn()]))


def topup_menu(uid):
    pres = db.get("topup_presets") or []
    rows, row = [], []
    for a in pres:
        row.append(B(f"{int(a):,} تومان", f"top:{int(a)}", "success"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([B("✍️ مبلغ دلخواه", "top:custom", "primary")])
    show(uid, "💳 <b>مبلغ شارژ را انتخاب کن</b>", kb(*rows, [back("wallet"), home_btn()]))


def r_top(uid, p, q):
    if p[1] == "custom":
        db.set_state(uid, "top_custom")
        return show(uid, f"✍️ مبلغ را به <b>تومان</b> بفرست (حداقل {int(db.get('topup_min')):,}):", kb([back("wallet:topup")]))
    choose_method(uid, int(p[1]))


def choose_method(uid, amount):
    ms = payments.enabled_methods()
    if not ms:
        return show(uid, "فعلاً روش پرداختی فعال نیست؛ به پشتیبانی پیام بده.", kb([B("🎫 پشتیبانی", "tk", "primary")], [home_btn()]))
    rows = [[B(payments.METHODS[m]["title"], f"pm:{m}:{amount}", payments.METHODS[m]["style"])] for m in ms]
    show(uid, f"💳 شارژ <b>{amount:,} تومان</b>\nروش پرداخت را انتخاب کن:", kb(*rows, [back("wallet:topup"), home_btn()]))


def r_pm(uid, p, q):
    m, amount = p[1], int(p[2])
    try:
        i = payments.create(uid, amount, m)
    except payments.PayError as e:
        return show(uid, f"❌ {e}", kb([back("wallet:topup"), home_btn()]))
    show_invoice(uid, i)


def show_invoice(uid, i):
    d = payments.data(i)
    m = i["method"]
    if m == "card":
        if not config.PUBLIC_URL:
            return show(uid, "❌ آدرس درگاه تنظیم نشده (PUBLIC_URL).", kb([home_btn()]))
        return show(uid, f"💳 <b>پرداخت کارت به کارت — فاکتور #{i['id']}</b>\nمبلغ: <b>{i['amount']:,} تومان</b>\n\n"
                         "روی «ورود به درگاه» بزن، مشخصات کارتت را وارد کن تا شماره کارت مقصد نمایش داده شود، "
                         "بعد از واریز رسید را همان‌جا بفرست.",
                    kb([B("🔐 ورود به درگاه پرداخت", url=payments.pay_url(i), style="success")], [home_btn()]))
    if m == "tronado":
        return show(uid, f"🟠 <b>پرداخت با ترونادو — فاکتور #{i['id']}</b>\nمبلغ: <b>{i['amount']:,} تومان</b>\n"
                         + (f"برآورد پرداختی با کارمزد: {d.get('estimate')} تومان\n" if d.get("estimate") else "") +
                         "\nبعد از پرداخت در ترونادو، کیف پولت خودکار شارژ می‌شود.",
                    kb([B("💳 پرداخت در ترونادو", url=d["url"], style="success")],
                       [B("🔄 بررسی وضعیت", f"inv:{i['id']}:check", "primary")], [home_btn()]))
    coin = d["coin"].upper()
    t = (f"{payments.METHODS[m]['title']} — <b>فاکتور #{i['id']}</b>\n\n"
         f"💵 معادل: {i['amount']:,} تومان (نرخ هر {coin}: {d['rate']:,.0f} تومان)\n"
         f"🔢 مقدار دقیق: <code>{d['qty']}</code> {coin}\n"
         f"🌐 شبکه: <b>{d['net']}</b>\n"
         f"📬 آدرس: <code>{d['address']}</code>\n")
    if m == "ton":
        t += f"📝 <b>کامنت/میمو (اجباری):</b> <code>{d['memo']}</code>\n\nبعد از واریز «✅ پرداخت کردم» را بزن."
        rows = [[B("✅ پرداخت کردم", f"inv:{i['id']}:check", "success")]]
    else:
        t += "\n⚠️ فقط روی همین شبکه بفرست. بعد از واریز، «ارسال هش تراکنش» را بزن."
        rows = [[B("🔗 ارسال هش تراکنش (TxID)", f"inv:{i['id']}:tx", "success")]]
    rows.append([B("📋 کپی آدرس", copy=d["address"])])
    show(uid, t, kb(*rows, [home_btn()]))


def r_inv(uid, p, q):
    i = payments.inv(int(p[1]))
    if not i or i["user_id"] != uid:
        return main_menu(uid)
    act = p[2]
    if i["status"] == "paid":
        return show(uid, f"✅ فاکتور #{i['id']} قبلاً پرداخت شده.", kb([home_btn()]))
    if act == "tx":
        db.set_state(uid, "inv_tx", {"iid": i["id"]})
        return show(uid, "🔗 هش تراکنش (TxID) را بفرست:", kb([back(f"inv:{i['id']}:show")]))
    if act == "show":
        return show_invoice(uid, i)
    if act == "check":
        if i["method"] == "tronado":
            payments.tronado_poll()
            i = payments.inv(i["id"])
            if i["status"] == "paid":
                return
            return show(uid, "⏳ هنوز پرداخت تأیید نشده. بعد از پرداخت خودکار شارژ می‌شود.", kb([back(f"inv:{i['id']}:show"), home_btn()]))
        try:
            payments.verify_crypto(i["token"])
        except payments.PayError as e:
            return show(uid, f"⏳ {e}", kb([B("🔄 دوباره بررسی کن", f"inv:{i['id']}:check", "primary")], [home_btn()]))


# ------------------------------------------------------------------ مصرف
def r_usage(uid, p, q):
    if len(p) > 1 and p[1] == "csv":
        path = config.DATA_DIR / f"usage_{uid}.csv"
        path.write_text(billing.usage_csv(uid), encoding="utf-8")
        try:
            tg.send_doc(uid, str(path), "📥 ریز مصرف ساعت‌به‌ساعت همه سرویس‌ها (اعداد مستقیم از فستلی/AWS)",
                        f"usage-{uid}.csv")
        finally:
            path.unlink(missing_ok=True)
        return main_menu(uid)
    rows = billing.daily_rows(uid, 7)
    days = {}
    for r in rows:
        days.setdefault(r["d"], []).append(r)
    lines = []
    for dd in sorted(days):
        day = time.strftime("%m/%d", time.gmtime(dd * 86400))
        tot = sum(billing._bytes(r["up"], r["down"]) for r in days[dd])
        cost = sum(billing._bytes(r["up"], r["down"]) * services.price_mt_per_byte(r["kind"]) for r in days[dd])
        lines.append(f"📅 {day}: <b>{db.gb(tot)}</b> — {db.toman(cost)}")
    svc = db.q("SELECT * FROM services WHERE user_id=? AND status!='deleted'", uid)
    sl = []
    for s in svc:
        a = billing.service_usage(s["id"], 24)
        sl.append(f"{KINDS[s['kind']]['emoji']} #{s['id']}: ۲۴h ⬆️{db.gb(a[0])} ⬇️{db.gb(a[1])}")
    t = "📊 <b>گزارش مصرف ۷ روز اخیر</b>\n\n" + ("\n".join(lines) or "هنوز مصرفی ثبت نشده") + \
        ("\n\n<b>هر سرویس:</b>\n" + "\n".join(sl) if sl else "") + \
        "\n\nℹ️ اعداد ساعت‌به‌ساعت از خود فستلی/AWS گرفته می‌شود؛ اگر عدد یک ساعت بعداً اصلاح شود، " \
        "اختلافش خودکار برگشت/کسر می‌شود."
    show(uid, t, kb([B("📥 دریافت فایل ریز ساعتی", "usage:csv", "primary")], [home_btn()]))


# ------------------------------------------------------------------ آموزش
def r_tut(uid, p, q):
    if len(p) == 1:
        rows = [[B("📘 " + t, f"tut:{k}", "primary")] for k, t in tutorials.PANELS.items()]
        return show(uid, "📚 <b>آموزش</b>\nپنلت را انتخاب کن:", kb(*rows, [home_btn()]))
    if p[1] == "pick":
        rows = [[B("📘 " + t, f"tut:{k}:{p[2]}", "primary")] for k, t in tutorials.PANELS.items()]
        return show(uid, "📚 پنلت را انتخاب کن:", kb(*rows, [home_btn()]))
    panel = p[1]
    if panel not in tutorials.PANELS:
        return main_menu(uid)
    if len(p) == 2:
        rows = [[B(f"{KINDS[k]['emoji']} {KINDS[k]['title']}", f"tut:{panel}:{k}", "success")] for k in KINDS]
        return show(uid, f"📘 <b>{tutorials.PANELS[panel]}</b>\nکدام سرویس؟", kb(*rows, [back("tut"), home_btn()]))
    k = p[2]
    text, img, tid = tutorials.get(panel, k)
    u = db.user(uid)
    if u["last_menu"]:
        tg.delete(uid, u["last_menu"])
    markup = kb([back(f"tut:{panel}", "🔙 بازگشت"), home_btn()])
    if img:
        try:
            fid = tg.send_photo(uid, img, f"📘 {tutorials.PANELS[panel]} — {KINDS[k]['title']}")
            if fid and "/" in str(img):
                tutorials.save(panel, k, file_id=fid)
        except Exception:
            pass
    m = tg.send(uid, text, markup)
    db.ex("UPDATE users SET last_menu=? WHERE id=?", m["message_id"], uid)


# ------------------------------------------------------------------ تیکت
TK_SUBJ = {"tech": "🛠 فنی", "pay": "💳 مالی", "sale": "🛒 فروش", "other": "💬 سایر"}


def r_tk(uid, p, q):
    if len(p) == 1:
        rows = db.q("SELECT * FROM tickets WHERE user_id=? ORDER BY updated DESC LIMIT 10", uid)
        btns = [[B(f"{'🟢' if r['status'] == 'answered' else ('⚪️' if r['status'] == 'closed' else '🟡')} "
                   f"#{r['id']} {TK_SUBJ.get(r['subject'], r['subject'])}", f"tk:{r['id']}")] for r in rows]
        sup = db.get("support_username")
        extra = [[B("💬 پیام مستقیم به پشتیبانی", url=f"https://t.me/{sup.lstrip('@')}")]] if sup else []
        return show(uid, "🎫 <b>پشتیبانی</b>\nتیکت جدید بساز یا تیکت‌های قبلی را ببین.",
                    kb([B("➕ تیکت جدید", "tk:new", "success")], *btns, *extra, [home_btn()]))
    if p[1] == "new":
        if len(p) == 2:
            return show(uid, "موضوع تیکت؟", kb(*[[B(v, f"tk:new:{k}", "primary")] for k, v in TK_SUBJ.items()], [back("tk")]))
        db.set_state(uid, "tk_new", {"subject": p[2]})
        return show(uid, "✍️ پیامت را بنویس (می‌توانی عکس هم بفرستی):", kb([back("tk")]))
    t = db.q1("SELECT * FROM tickets WHERE id=? AND user_id=?", int(p[1]), uid)
    if not t:
        return r_tk(uid, ["tk"], q)
    if len(p) > 2 and p[2] == "reply":
        db.set_state(uid, "tk_reply", {"tid": t["id"]})
        return show(uid, "✍️ پاسخت را بنویس:", kb([back(f"tk:{t['id']}")]))
    if len(p) > 2 and p[2] == "close":
        db.ex("UPDATE tickets SET status='closed', updated=? WHERE id=?", db.now(), t["id"])
        return r_tk(uid, ["tk"], q)
    show(uid, ticket_text(t["id"]), kb([B("✍️ پاسخ", f"tk:{t['id']}:reply", "success"),
                                        B("🔒 بستن", f"tk:{t['id']}:close", "danger")], [back("tk"), home_btn()]))


def ticket_text(tid):
    t = db.q1("SELECT * FROM tickets WHERE id=?", tid)
    out = [f"🎫 <b>تیکت #{tid}</b> — {TK_SUBJ.get(t['subject'], t['subject'])}"]
    for m in db.q("SELECT * FROM ticket_msgs WHERE ticket_id=? ORDER BY id DESC LIMIT 8", tid)[::-1]:
        who = "👨‍💻 پشتیبانی" if m["from_admin"] else "👤 شما"
        out.append(f"\n<b>{who}:</b> {E(m['text'] or '')}{' 🖼' if m['photo'] else ''}")
    return "\n".join(out)[-3800:]


def add_ticket_msg(tid, from_admin, text, photo=None):
    db.ex("INSERT INTO ticket_msgs(ticket_id,from_admin,text,photo,created) VALUES(?,?,?,?,?)",
          tid, 1 if from_admin else 0, text, photo, db.now())
    db.ex("UPDATE tickets SET status=?, updated=? WHERE id=?", "answered" if from_admin else "open", db.now(), tid)
    t = db.q1("SELECT * FROM tickets WHERE id=?", tid)
    if from_admin:
        mk = kb([B("👀 مشاهده و پاسخ", f"tk:{tid}", "success")])
        txt = f"📩 <b>پاسخ پشتیبانی به تیکت #{tid}</b>\n\n{E(text or '')}"
        if photo:
            tg.safe("sendPhoto", chat_id=t["user_id"], photo=photo, caption=txt, parse_mode="HTML", reply_markup=mk)
        else:
            tg.safe("sendMessage", chat_id=t["user_id"], text=txt, parse_mode="HTML", reply_markup=mk)
    else:
        u = db.user(t["user_id"])
        mk = kb([B("✍️ پاسخ", f"adm:tk:{tid}:reply", "success"), B("🔒 بستن", f"adm:tk:{tid}:close", "danger")])
        txt = (f"🎫 <b>تیکت #{tid}</b> ({TK_SUBJ.get(t['subject'], '')}) از <code>{t['user_id']}</code> "
               f"{('@' + u['username']) if u['username'] else ''}\n\n{E(text or '')}")
        tg.notify_admins(txt, mk, photo=photo)


# ------------------------------------------------------------------ اپ و تنظیمات
def r_app(uid, p, q):
    from . import apk
    rows = []
    if config.PUBLIC_URL:
        rows.append([B("🌐 نسخه وب", url=f"{config.PUBLIC_URL}/app", style="primary")])
    if apk.APK.exists():
        u = db.user(uid)
        if u["last_menu"]:
            tg.delete(uid, u["last_menu"])
        try:
            tg.send_doc(uid, str(apk.APK), "📱 اپلیکیشن اندروید — نصب کن و با آیدی عددی تلگرامت وارد شو.",
                        f"{db.get('shop_name').replace(' ', '')}.apk")
        except Exception:
            pass
        return show(uid, "📱 اپ ارسال شد ☝️", kb(*rows, [home_btn()]))
    if is_admin(uid):
        rows.append([B("🔨 ساخت اپ روی سرور", "adm:apk", "danger")])
    show(uid, "📱 اپ اندروید هنوز آماده نیست.", kb(*rows, [home_btn()]))


def r_prefs(uid, p, q):
    u = db.user(uid)
    if len(p) > 1 and p[1] == "stk":
        db.ex("UPDATE users SET stickers=? WHERE id=?", 0 if u["stickers"] else 1, uid)
        u = db.user(uid)
    show(uid, f"⚙️ <b>تنظیمات</b>\n\n🆔 آیدی عددی: <code>{uid}</code>",
         kb([B(f"استیکر با هر کلیک: {'✅ روشن' if u['stickers'] else '❌ خاموش'}", "prefs:stk",
               "success" if u["stickers"] else "danger")], [home_btn()]))


# ------------------------------------------------------------------ ورود به اپ
def app_login_prompt(uid, token):
    r = db.q1("SELECT * FROM logins WHERE token=?", token)
    if not r or r["user_id"] != uid or time.time() - r["created"] > 600:
        return tg.send(uid, "⌛️ لینک ورود منقضی شده؛ از اپ دوباره درخواست بده.")
    tg.send(uid, "📱 درخواست ورود به اپ/وب با حساب تو. خودت بودی؟",
            kb([B("✅ بله، وارد شو", f"login:{token}", "success")]))


def app_login_ok(uid, token, q):
    r = db.q1("SELECT * FROM logins WHERE token=?", token)
    if not r or r["user_id"] != uid or time.time() - r["created"] > 600:
        return tg.edit(uid, q["message"]["message_id"], "⌛️ منقضی شده")
    db.ex("UPDATE logins SET ok=1 WHERE token=?", token)
    tg.edit(uid, q["message"]["message_id"], "✅ ورود تأیید شد؛ به اپ برگرد.")


# ------------------------------------------------------------------ وضعیت‌ها (ورودی متنی)
def on_state(uid, state, sd, m, text):
    photo = (m.get("photo") or [{}])[-1].get("file_id") if m.get("photo") else None
    if state.startswith("adm") and is_admin(uid):
        from . import admin_bot
        return admin_bot.on_state(uid, state, sd, m, text, photo)
    if state == "buy_origin":
        try:
            ip, port = guard.check(text, sd["kind"])
        except guard.GuardError as e:
            return show(uid, f"❌ {e}\n\nدوباره بفرست:", kb([back("buy")]))
        k = sd["kind"]
        db.set_state(uid, "buy_confirm", {"kind": k, "ip": ip, "port": port})
        return show(uid, f"🧾 <b>تأیید ساخت</b>\n\nنوع: {KINDS[k]['emoji']} {KINDS[k]['title']}\n"
                         f"مبدأ: <code>{ip}:{port}</code>\nتعرفه: {int(db.get(KINDS[k]['price'])):,} تومان / گیگ\n\n"
                         "هزینه فقط به اندازه مصرف واقعی از کیف پول کم می‌شود.",
                    kb([B("✅ بساز", "mk:go", "success"), B("❌ لغو", "home", "danger")]))
    if state == "svc_origin":
        s = own(uid, sd["sid"])
        if not s:
            return main_menu(uid)
        try:
            ip, port = guard.check(text, s["kind"])
        except guard.GuardError as e:
            return show(uid, f"❌ {e}\n\nدوباره بفرست:", kb([back(f"svc:{s['id']}")]))
        db.set_state(uid)
        try:
            services.set_origin(s, ip, port)
        except Exception as e:
            db.log(f"set_origin {s['id']}: {e}", "error")
            return show(uid, "❌ تغییر مبدأ خطا داد؛ دوباره امتحان کن.", kb([back(f"svc:{s['id']}")]))
        if s["status"] == "paused" and s["paused_by"] == "guard":
            try:
                services.resume(s)
            except Exception:
                pass
        return svc_view(uid, s["id"])
    if state == "top_custom":
        v = db.to_en(text).replace(",", "").replace("،", "").strip()
        if not v.isdigit():
            return show(uid, "❌ فقط عدد (تومان) بفرست:", kb([back("wallet:topup")]))
        db.set_state(uid)
        return choose_method(uid, int(v))
    if state == "inv_tx":
        i = payments.inv(sd["iid"])
        db.set_state(uid)
        msg = tg.send(uid, "⏳ در حال بررسی تراکنش روی شبکه…")
        try:
            payments.verify_crypto(i["token"], text)
            tg.delete(uid, msg["message_id"])
        except payments.PayError as e:
            tg.edit(uid, msg["message_id"], f"❌ {e}")
            show(uid, "چه کار کنیم؟", kb([B("🔁 ارسال دوباره هش", f"inv:{i['id']}:tx", "primary")], [home_btn()]))
        return
    if state == "tk_new":
        if not text and not photo:
            return
        db.set_state(uid)
        tid = db.ex("INSERT INTO tickets(user_id,subject,status,created,updated) VALUES(?,?,?,?,?)",
                    uid, sd["subject"], "open", db.now(), db.now()).lastrowid
        add_ticket_msg(tid, False, text, photo)
        return show(uid, f"✅ تیکت #{tid} ثبت شد؛ پاسخ همین‌جا می‌آید.", kb([B("🎫 تیکت‌ها", "tk", "primary"), home_btn()]))
    if state == "tk_reply":
        db.set_state(uid)
        add_ticket_msg(sd["tid"], False, text, photo)
        return show(uid, "✅ ارسال شد.", kb([B("🎫 تیکت", f"tk:{sd['tid']}", "primary"), home_btn()]))
    db.set_state(uid)
    main_menu(uid)


def r_mk(uid, p, q):
    st, sd = q.get("_st") or (None, {})
    if st != "buy_confirm" or not sd:
        return main_menu(uid)
    do_create(uid, sd["kind"], sd["ip"], sd["port"])


def r_adm(uid, p, q):
    from . import admin_bot
    return admin_bot.route(uid, p, q)


def admin_menu(uid):
    from . import admin_bot
    return admin_bot.menu(uid)


ROUTES = {
    "home": r_home, "prices": r_prices, "buy": r_buy, "svcs": r_svcs, "svc": r_svc, "wallet": r_wallet,
    "top": r_top, "pm": r_pm, "inv": r_inv, "usage": r_usage, "tut": r_tut, "tk": r_tk, "app": r_app,
    "prefs": r_prefs, "mk": r_mk, "adm": r_adm,
}


# ------------------------------------------------------------------ polling
def run():
    db.init()
    tg.safe("setMyCommands", commands=[{"command": "start", "description": "منوی اصلی"}])
    offset = None
    while True:
        try:
            ups = tg.api("getUpdates", _timeout=70, offset=offset, allowed_updates=["message", "callback_query"],
                         timeout=50)
        except Exception:
            time.sleep(3)
            continue
        for u in ups or []:
            offset = u["update_id"] + 1
            _pool.submit(dispatch, u)

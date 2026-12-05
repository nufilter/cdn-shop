"""بخش مدیریت داخل ربات (پنل کامل‌تر در وب: /admin)."""
import html
import json
import secrets
import time

from . import apk, billing, bot, config, db, payments, services, tg
from .services import KINDS
from .tg import btn as B, kb

E = html.escape


def stats_text():
    now = int(time.time())
    day = (now + 12600) // 86400 * 86400 - 12600
    month = now - 30 * 86400
    users = db.q1("SELECT COUNT(*) c FROM users")["c"]
    paying = db.q1("SELECT COUNT(DISTINCT user_id) c FROM invoices WHERE status='paid'")["c"]
    act = db.q1("SELECT COUNT(*) c FROM services WHERE status='active'")["c"]
    sus = db.q1("SELECT COUNT(*) c FROM services WHERE status IN ('suspended','paused')")["c"]
    rev_d = db.q1("SELECT COALESCE(SUM(credited),0) s FROM invoices WHERE status='paid' AND paid_at>=?", day)["s"]
    rev_m = db.q1("SELECT COALESCE(SUM(credited),0) s FROM invoices WHERE status='paid' AND paid_at>=?", month)["s"]
    use_d = -db.q1("SELECT COALESCE(SUM(amount),0) s FROM tx WHERE kind LIKE 'usage%' AND created>=?", day)["s"]
    bal = db.q1("SELECT COALESCE(SUM(balance),0) s FROM users")["s"]
    tr = {}
    for r in db.q("SELECT s.kind, SUM(u.up) up, SUM(u.down) down FROM usage u JOIN services s ON s.id=u.service_id "
                  "WHERE u.hour>=? GROUP BY s.kind", day):
        tr[r["kind"]] = (r["up"] or 0) + (r["down"] or 0)
    pend = db.q1("SELECT COUNT(*) c FROM invoices WHERE status='review'")["c"]
    tk = db.q1("SELECT COUNT(*) c FROM tickets WHERE status='open'")["c"]
    accs = services.accounts()
    acc_line = "، ".join(f"{p}: {sum(1 for a in accs if a['provider'] == p and a['status'] == 'ok')}/"
                         f"{sum(1 for a in accs if a['provider'] == p)}" for p in ("fastly", "aws"))
    return (f"📊 <b>آمار</b>\n\n👥 کاربران: <b>{users}</b> (پرداخت‌کرده: {paying})\n"
            f"📦 سرویس فعال: <b>{act}</b> | قطع/متوقف: {sus}\n"
            f"💰 واریز امروز: <b>{db.toman(rev_d)}</b> | ۳۰ روز: <b>{db.toman(rev_m)}</b>\n"
            f"🔻 مصرف امروز (کسر از کیف‌ها): <b>{db.toman(use_d)}</b>\n"
            f"👛 جمع موجودی کیف‌ها: {db.toman(bal)}\n"
            f"📶 ترافیک امروز: " + (" | ".join(f"{KINDS[k]['emoji']} {db.gb(v)}" for k, v in tr.items()) or "—") +
            f"\n🔑 اکانت سالم: {acc_line}\n🧾 رسید در انتظار: <b>{pend}</b> | 🎫 تیکت باز: <b>{tk}</b>")


def menu(uid):
    bot.show(uid, stats_text(), kb(
        [B("🧾 رسیدهای در انتظار", "adm:pays", "success"), B("🎫 تیکت‌ها", "adm:tks", "primary")],
        [B("🔑 اکانت‌های فستلی/AWS", "adm:acc", "primary")],
        [B("➕ توکن فستلی", "adm:addf", "success"), B("➕ کلید AWS", "adm:adda", "success")],
        [B("👤 کاربر (شارژ/کسر/بن)", "adm:user", "primary"), B("📣 پیام همگانی", "adm:bc")],
        [B("⚙️ تنظیمات سریع", "adm:set", "primary"), B("🎭 پک استیکر", "adm:stk")],
        [B("🌐 ورود به پنل وب", "adm:web", "danger"), B("📱 ساخت اپ", "adm:apk")],
        [bot.home_btn()]))


def route(uid, p, q):
    a = p[1] if len(p) > 1 else ""
    if a == "":
        return menu(uid)
    if a == "pays":
        rows = db.q("SELECT * FROM invoices WHERE status='review' ORDER BY id LIMIT 20")
        if not rows:
            return bot.show(uid, "✅ رسید در انتظاری نیست.", kb([B("🔙", "adm")]))
        bot.show(uid, f"🧾 {len(rows)} رسید در انتظار؛ پایین فرستاده شد 👇", kb([B("🔙", "adm")]))
        for r in rows:
            _send_review(uid, r["id"])
        return
    if a == "pay":
        act, iid = p[2], int(p[3])
        i = payments.inv(iid)
        if not i:
            return
        if act == "ok":
            d = payments.data(i)
            ok = payments.credit(iid, d.get("pay_amount", i["amount"]), by=str(uid))
            return tg.send(uid, f"{'✅ تأیید شد' if ok else 'قبلاً بررسی شده'} — #{iid}")
        if act == "no":
            db.set_state(uid, "adm_pay_no", {"iid": iid})
            return tg.send(uid, f"دلیل رد #{iid} را بنویس (یا - برای بدون دلیل):")
        if act == "amt":
            db.set_state(uid, "adm_pay_amt", {"iid": iid})
            return tg.send(uid, f"مبلغ واقعی واریزی #{iid} به تومان:")
    if a == "tks":
        rows = db.q("SELECT * FROM tickets WHERE status='open' ORDER BY updated LIMIT 20")
        btns = [[B(f"#{r['id']} {bot.TK_SUBJ.get(r['subject'], '')} — {r['user_id']}", f"adm:tk:{r['id']}")] for r in rows]
        return bot.show(uid, f"🎫 تیکت‌های باز: {len(rows)}", kb(*btns, [B("🔙", "adm")]))
    if a == "tk":
        tid = int(p[2])
        if len(p) > 3 and p[3] == "reply":
            db.set_state(uid, "adm_tk_reply", {"tid": tid})
            return tg.send(uid, f"✍️ پاسخ تیکت #{tid}:")
        if len(p) > 3 and p[3] == "close":
            db.ex("UPDATE tickets SET status='closed' WHERE id=?", tid)
            return tg.send(uid, f"🔒 تیکت #{tid} بسته شد.")
        return bot.show(uid, bot.ticket_text(tid), kb([B("✍️ پاسخ", f"adm:tk:{tid}:reply", "success"),
                                                       B("🔒 بستن", f"adm:tk:{tid}:close", "danger")], [B("🔙", "adm:tks")]))
    if a == "acc":
        if len(p) > 2:
            return acc_view(uid, int(p[2]), p[3] if len(p) > 3 else None)
        rows = services.accounts()
        btns = []
        for r in rows:
            n = services.used_count(r["id"])
            st = {"ok": "🟢", "blocked": "🔴", "disabled": "⚪️"}.get(r["status"], "?")
            btns.append([B(f"{st} {r['provider']} #{r['id']} {r['label'][:22]} ({n}/{services.capacity(r)})",
                           f"adm:acc:{r['id']}", "success" if r["status"] == "ok" else "danger")])
        return bot.show(uid, "🔑 <b>اکانت‌ها</b>", kb(*btns, [B("➕ فستلی", "adm:addf", "success"),
                                                            B("➕ AWS", "adm:adda", "success")], [B("🔙", "adm")]))
    if a == "addf":
        db.set_state(uid, "adm_fastly")
        return bot.show(uid, "🔑 توکن API فستلی را بفرست (چند توکن = هر خط یکی).\n"
                             "دسترسی لازم: Engineer یا Global (Purge کافی نیست).", kb([B("🔙", "adm")]))
    if a == "adda":
        db.set_state(uid, "adm_aws")
        return bot.show(uid, "🔑 کلید AWS را بفرست:\n<code>ACCESS_KEY_ID SECRET_ACCESS_KEY</code>\n"
                             "(هر اکانت یک خط) — دسترسی لازم: CloudFrontFullAccess و CloudWatchReadOnlyAccess",
                        kb([B("🔙", "adm")]))
    if a == "user":
        db.set_state(uid, "adm_user")
        return bot.show(uid, "🆔 آیدی عددی یا یوزرنیم کاربر را بفرست:", kb([B("🔙", "adm")]))
    if a == "u":
        return user_view(uid, int(p[2]), p[3] if len(p) > 3 else None)
    if a == "bc":
        db.set_state(uid, "adm_bc")
        return bot.show(uid, "📣 متن پیام همگانی را بفرست (عکس هم می‌شود):", kb([B("🔙", "adm")]))
    if a == "stk":
        db.set_state(uid, "adm_stk")
        return bot.show(uid, f"🎭 پک فعلی: <code>{db.get('sticker_set') or '—'}</code>\n"
                             "یک استیکر از پک موردنظر بفرست (یا لینک t.me/addstickers/…).\nبرای خاموش کردن: <code>off</code>",
                        kb([B("🔙", "adm")]))
    if a == "set":
        return settings_menu(uid, p[2] if len(p) > 2 else None)
    if a == "web":
        if not config.PUBLIC_URL:
            return tg.send(uid, "PUBLIC_URL تنظیم نشده؛ با IP سرور و پورت 8090 وارد شو.")
        tok = secrets.token_urlsafe(24)
        db.ex("INSERT INTO logins(token,user_id,kind,created,ok) VALUES(?,?,?,?,1)", tok, uid, "admin", db.now())
        return bot.show(uid, "🌐 لینک ورود یک‌بارمصرف (۱۰ دقیقه):",
                        kb([B("🔐 ورود به پنل مدیریت", url=f"{config.PUBLIC_URL}/admin/login?t={tok}", style="danger")],
                           [B("🔙", "adm")]))
    if a == "apk":
        if apk.build():
            return tg.send(uid, "🔨 ساخت اپ شروع شد (بار اول ۵ تا ۱۵ دقیقه). بعد از ساخت خودکار فرستاده می‌شود.")
        return tg.send(uid, "⏳ " + (apk.status().get("error") or "در حال ساخت است…"))
    menu(uid)


def _send_review(uid, iid):
    i = payments.inv(iid)
    d = payments.data(i)
    c = d.get("card") or {}
    txt = (f"🧾 #{iid} — کاربر <code>{i['user_id']}</code>\n💵 {d.get('pay_amount', i['amount']):,} تومان → "
           f"<code>{c.get('number', '')}</code>\n🙍‍♂️ {E(d.get('payer_name', ''))} | 💳 <code>{d.get('payer_card', '')}</code>"
           + (f"\n🔢 {d.get('tracking')}" if d.get("tracking") else ""))
    m = kb([B("✅ تأیید", f"adm:pay:ok:{iid}", "success"), B("❌ رد", f"adm:pay:no:{iid}", "danger")],
           [B("✏️ مبلغ دیگر", f"adm:pay:amt:{iid}", "primary")])
    try:
        if d.get("receipt"):
            tg.send_photo(uid, d["receipt"], txt, m)
        else:
            tg.send(uid, txt, m)
    except Exception:
        tg.send(uid, txt, m)


def acc_view(uid, aid, act=None):
    a = db.q1("SELECT * FROM accounts WHERE id=?", aid)
    if not a:
        return route(uid, ["adm", "acc"], None)
    if act == "test":
        try:
            services.client(a).check()
            services.mark_account(aid, "ok")
            tg.send(uid, "✅ اکانت سالم است")
        except Exception as e:
            tg.send(uid, f"❌ {E(str(e)[:400])}")
    elif act == "toggle":
        services.mark_account(aid, "disabled" if a["status"] == "ok" else "ok")
    elif act == "migrate":
        n = services.migrate_account(aid)
        tg.send(uid, f"🔄 {n} سرویس منتقل شد.")
    elif act == "del":
        if services.used_count(aid):
            tg.send(uid, "⚠️ اول سرویس‌هایش را منتقل کن (انتقال).")
        else:
            db.ex("DELETE FROM accounts WHERE id=?", aid)
            return route(uid, ["adm", "acc"], None)
    a = db.q1("SELECT * FROM accounts WHERE id=?", aid)
    info = json.loads(a["info"] or "{}")
    t = (f"🔑 <b>اکانت #{aid}</b> ({a['provider']})\nنام: {E(a['label'])}\nوضعیت: {a['status']}\n"
         f"سرویس‌ها: {services.used_count(aid)}/{services.capacity(a)}\n"
         + (f"ایمیل: {E(str(info.get('email')))}\n" if info.get("email") else "")
         + (f"آخرین خطا: <code>{E((a['last_error'] or '')[:300])}</code>" if a["last_error"] else ""))
    bot.show(uid, t, kb([B("🧪 تست", f"adm:acc:{aid}:test", "primary"),
                         B("⏯ فعال/غیرفعال", f"adm:acc:{aid}:toggle")],
                        [B("🔄 انتقال سرویس‌ها به اکانت دیگر", f"adm:acc:{aid}:migrate", "primary")],
                        [B("🗑 حذف اکانت", f"adm:acc:{aid}:del", "danger")], [B("🔙", "adm:acc")]))


def user_view(uid, tid, act=None):
    u = db.user(tid)
    if not u:
        return tg.send(uid, "کاربر پیدا نشد")
    if act == "ban":
        db.ex("UPDATE users SET banned=1-banned WHERE id=?", tid)
        u = db.user(tid)
    if act in ("add", "sub"):
        db.set_state(uid, "adm_bal", {"uid": tid, "sign": 1 if act == "add" else -1})
        return tg.send(uid, f"مبلغ {'افزایش' if act == 'add' else 'کسر'} (تومان) برای {tid}:")
    svc = db.q("SELECT * FROM services WHERE user_id=? AND status!='deleted'", tid)
    t = (f"👤 <b>{E(u['name'] or '')}</b> {('@' + u['username']) if u['username'] else ''}\n🆔 <code>{tid}</code>\n"
         f"💰 {db.toman(u['balance'])}\n📦 سرویس‌ها: " +
         (", ".join(f"#{s['id']} {s['kind']} {s['status']}" for s in svc) or "—") +
         f"\n⛔️ بن: {'بله' if u['banned'] else 'خیر'}")
    bot.show(uid, t, kb([B("➕ افزایش موجودی", f"adm:u:{tid}:add", "success"),
                         B("➖ کسر موجودی", f"adm:u:{tid}:sub", "danger")],
                        [B("🚫 بن / آزاد", f"adm:u:{tid}:ban", "danger")], [B("🔙", "adm")]))


SETTINGS_EDIT = {
    "price_ws": ("قیمت هر گیگ Fastly WS (تومان)", int),
    "price_xhttp": ("قیمت هر گیگ Fastly XHTTP (تومان)", int),
    "price_cf": ("قیمت هر گیگ CloudFront (تومان)", int),
    "min_balance_create": ("حداقل موجودی برای ساخت سرویس", int),
    "fastly_max_services": ("حداکثر سرویس روی هر اکانت فستلی", int),
    "fastly_front": ("آدرس پیشنهادی کانفیگ فستلی (IP/دامین تمیز)", str),
    "cf_front": ("آدرس پیشنهادی کانفیگ کلودفرانت", str),
    "support_username": ("یوزرنیم پشتیبانی", str),
    "shop_name": ("نام فروشگاه", str),
}
TOGGLES = {"pay_card": "کارت به کارت", "pay_tronado": "ترونادو", "pay_bep20": "تتر BEP20", "pay_trc20": "تتر TRC20",
           "pay_trx": "ترون TRX", "pay_ton": "تون‌کوین", "stickers_on": "استیکر", "auto_migrate": "انتقال خودکار",
           "maintenance": "حالت تعمیر"}


def settings_menu(uid, key=None):
    if key in TOGGLES:
        db.set(key, not db.get(key))
    elif key in SETTINGS_EDIT:
        db.set_state(uid, "adm_set", {"key": key})
        return tg.send(uid, f"✍️ {SETTINGS_EDIT[key][0]}\nفعلی: <code>{E(str(db.get(key)))}</code>\nمقدار جدید را بفرست:")
    rows = [[B(f"{v}: {db.get(k)}", f"adm:set:{k}", "primary")] for k, v in
            [(k, SETTINGS_EDIT[k][0].split(" (")[0]) for k in SETTINGS_EDIT]]
    tog, row = [], []
    for k, v in TOGGLES.items():
        row.append(B(f"{'✅' if db.get(k) else '❌'} {v}", f"adm:set:{k}", "success" if db.get(k) else "danger"))
        if len(row) == 2:
            tog.append(row)
            row = []
    if row:
        tog.append(row)
    bot.show(uid, "⚙️ <b>تنظیمات سریع</b>\nکارت‌ها، کیف پول‌های کریپتو، کلید ترونادو و بقیه از پنل وب.",
             kb(*rows, *tog, [B("🔙", "adm")]))


def on_state(uid, state, sd, m, text, photo):
    db.set_state(uid)
    if state == "adm_fastly":
        out = []
        for line in [x.strip() for x in text.split() if x.strip()]:
            try:
                aid, info = services.add_account("fastly", {"token": line})
                out.append(f"✅ #{aid} {E(str(info.get('email')))}")
            except Exception as e:
                out.append(f"❌ …{line[-4:]}: {E(str(e)[:150])}")
        tg.delete(uid, m["message_id"])
        return bot.show(uid, "\n".join(out) or "چیزی دریافت نشد", kb([B("🔑 اکانت‌ها", "adm:acc", "primary")]))
    if state == "adm_aws":
        out = []
        for line in text.splitlines():
            parts = line.replace(",", " ").split()
            if len(parts) < 2:
                continue
            try:
                aid, info = services.add_account("aws", {"key": parts[0], "secret": parts[1]})
                out.append(f"✅ #{aid} AWS …{parts[0][-4:]} ({info.get('count', 0)} توزیع)")
            except Exception as e:
                out.append(f"❌ …{parts[0][-4:]}: {E(str(e)[:150])}")
        tg.delete(uid, m["message_id"])
        return bot.show(uid, "\n".join(out) or "فرمت: ACCESS SECRET", kb([B("🔑 اکانت‌ها", "adm:acc", "primary")]))
    if state == "adm_pay_no":
        payments.reject(sd["iid"], "" if text.strip() == "-" else text, by=str(uid))
        return tg.send(uid, f"❌ #{sd['iid']} رد شد.")
    if state == "adm_pay_amt":
        v = db.to_en(text).replace(",", "").strip()
        if v.isdigit():
            ok = payments.credit(sd["iid"], int(v), "مبلغ اصلاح‌شده توسط ادمین", by=str(uid))
            return tg.send(uid, f"{'✅' if ok else 'قبلاً بررسی شده'} #{sd['iid']} با {int(v):,} تومان")
        return tg.send(uid, "عدد نبود.")
    if state == "adm_tk_reply":
        bot.add_ticket_msg(sd["tid"], True, text, photo)
        return tg.send(uid, f"✅ پاسخ #{sd['tid']} ارسال شد.")
    if state == "adm_user":
        t = text.strip().lstrip("@")
        u = db.user(int(t)) if t.isdigit() else db.q1("SELECT * FROM users WHERE username=? COLLATE NOCASE", t)
        if not u:
            return tg.send(uid, "پیدا نشد.")
        return user_view(uid, u["id"])
    if state == "adm_bal":
        v = db.to_en(text).replace(",", "").strip()
        if not v.isdigit():
            return tg.send(uid, "عدد نبود.")
        amt = int(v) * 1000 * sd["sign"]
        bal = db.add_money(sd["uid"], amt, "admin", str(uid), "تغییر توسط پشتیبانی")
        tg.safe("sendMessage", chat_id=sd["uid"], parse_mode="HTML",
                text=f"{'🎁' if amt > 0 else '🔻'} موجودی‌ات {db.toman(abs(amt))} {'افزایش' if amt > 0 else 'کاهش'} یافت.\n"
                     f"موجودی: <b>{db.toman(bal)}</b>")
        billing.check_user(sd["uid"])
        return user_view(uid, sd["uid"])
    if state == "adm_bc":
        n = 0
        for r in db.q("SELECT id FROM users WHERE banned=0"):
            ok = tg.safe("sendPhoto", chat_id=r["id"], photo=photo, caption=text, parse_mode="HTML") if photo else \
                tg.safe("sendMessage", chat_id=r["id"], text=text, parse_mode="HTML")
            n += 1 if ok else 0
            time.sleep(0.05)
        return tg.send(uid, f"📣 برای {n} نفر ارسال شد.")
    if state == "adm_stk":
        name = None
        if m.get("sticker"):
            name = m["sticker"].get("set_name")
        elif text.lower() == "off":
            db.set("stickers_on", False)
            return tg.send(uid, "استیکرها خاموش شد.")
        elif text:
            name = text.rstrip("/").split("/")[-1]
        if not name:
            return tg.send(uid, "پک پیدا نشد.")
        db.set("sticker_set", name)
        db.set("stickers_on", True)
        n = len(tg.sticker_ids())
        return tg.send(uid, f"🎭 پک <code>{E(name)}</code> ثبت شد ({n} استیکر).")
    if state == "adm_set":
        k = sd["key"]
        typ = SETTINGS_EDIT[k][1]
        v = db.to_en(text).replace(",", "").strip() if typ is int else text.strip()
        if typ is int and not v.isdigit():
            return tg.send(uid, "عدد نبود.")
        db.set(k, typ(v) if typ is int else ("" if v == "-" else v))
        return settings_menu(uid)

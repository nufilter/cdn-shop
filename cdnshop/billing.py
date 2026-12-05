"""آمارگیری و کسر هزینه — منصفانه برای هر دو طرف:

- مصرف هر سرویس ساعت‌به‌ساعت مستقیم از خود فستلی (Historical Stats) و AWS (CloudWatch) خوانده و در جدول usage ذخیره می‌شود.
- اگر عدد یک ساعت بعداً اصلاح شود (دیتای دیررس)، همان ساعت بازنویسی می‌شود؛ هرچه اضافه گرفته شده باشد برمی‌گردد
  و هرچه کم، کسر می‌شود. پس نه دوبار حساب می‌شود، نه از قلم می‌افتد.
- هر کسر/برگشت یک ردیف در دفتر تراکنش (tx) با موجودی بعد از آن دارد؛ مشتری می‌تواند ریز ساعتی را CSV بگیرد.
"""
import threading
import time
import traceback

from . import db, guard, services, tg
from .services import KINDS


def _bytes(up, down):
    return (up or 0) + (down or 0) if db.get("count_mode") != "down" else (down or 0)


def poll_service(svc):
    if not svc["remote_id"]:
        return 0
    now = int(time.time())
    created = svc["created"] or now
    last = svc["last_poll"] or created
    start = max(created // 3600 * 3600, min(last - 7200, now - 26 * 3600), now - 30 * 86400)
    c = services.client(svc["account_id"])
    hours = c.usage_hours(svc["remote_id"], start, now)
    with db.LOCK:
        for h, (up, down) in hours.items():
            if h < created // 3600 * 3600 - 3600:
                continue
            db.ex("INSERT INTO usage(service_id,hour,up,down) VALUES(?,?,?,?) "
                  "ON CONFLICT(service_id,hour) DO UPDATE SET up=excluded.up, down=excluded.down",
                  svc["id"], h, int(up), int(down))
        r = db.q1("SELECT COALESCE(SUM(up),0) u, COALESCE(SUM(down),0) d FROM usage WHERE service_id=?", svc["id"])
        total = _bytes(r["u"], r["d"])
        fresh = db.q1("SELECT charged_bytes FROM services WHERE id=?", svc["id"])["charged_bytes"] or 0
        delta = total - fresh
        db.ex("UPDATE services SET last_poll=? WHERE id=?", now, svc["id"])
        if delta == 0:
            return 0
        cost = round(delta * services.price_mt_per_byte(svc["kind"]))
        db.ex("UPDATE services SET charged_bytes=charged_bytes+?, charged_mt=charged_mt+? WHERE id=?",
              delta, cost, svc["id"])
        if cost:
            note = f"{'مصرف' if delta > 0 else 'اصلاح مصرف'} سرویس #{svc['id']}: {db.gb(abs(delta))}"
            db.add_money(svc["user_id"], -cost, "usage" if delta > 0 else "usage_fix", f"s{svc['id']}", note)
    return delta


def last24_cost_mt(uid):
    since = (int(time.time()) - 86400) // 3600 * 3600
    tot = 0.0
    for r in db.q("SELECT s.kind, COALESCE(SUM(u.up),0) up, COALESCE(SUM(u.down),0) down FROM usage u "
                  "JOIN services s ON s.id=u.service_id WHERE s.user_id=? AND u.hour>=? GROUP BY s.kind", uid, since):
        tot += _bytes(r["up"], r["down"]) * services.price_mt_per_byte(r["kind"])
    return tot


def hours_left(uid):
    u = db.user(uid)
    c = last24_cost_mt(uid)
    if c <= 0 or u["balance"] <= 0:
        return None
    return u["balance"] / (c / 24)


def check_user(uid):
    """هشدار قبل از تمام شدن موجودی، قطع در صفر، وصل خودکار بعد از شارژ."""
    u = db.user(uid)
    if not u:
        return
    bal = u["balance"]
    levels = sorted([int(x) * 1000 for x in db.get("warn_levels") or []], reverse=True)
    limit = -int(db.get("credit_limit") or 0) * 1000
    has_live = db.q1("SELECT COUNT(*) c FROM services WHERE user_id=? AND status='active'", uid)["c"]
    charge_kb = tg.kb([tg.btn("💳 شارژ کیف پول", "wallet:topup", "success")])

    # بازگشت بالای همه سطوح → هشدارها از نو
    if levels and bal >= levels[0] and u["warn_level"]:
        db.ex("UPDATE users SET warn_level=0 WHERE id=?", uid)

    if has_live:
        wl = u["warn_level"] or 0
        crossed = sum(1 for lv in levels if bal < lv)
        if crossed > wl and bal > limit:
            hl = hours_left(uid)
            extra = f"\n⏱ با مصرف ۲۴ ساعت اخیر حدود <b>{hl:.0f} ساعت</b> دیگر کافی است." if hl else ""
            tg.safe("sendMessage", chat_id=uid, parse_mode="HTML", reply_markup=charge_kb,
                    text=f"⚠️ <b>هشدار موجودی</b>\nموجودی کیف پولت به <b>{db.toman(bal)}</b> رسید.{extra}\n"
                         "برای جلوگیری از قطع سرویس‌ها کیف پولت را شارژ کن.")
            db.ex("UPDATE users SET warn_level=? WHERE id=?", crossed, uid)
        wh = float(db.get("warn_hours") or 0)
        hl = hours_left(uid)
        if wh and hl is not None and hl < wh and time.time() - (u["warn_at"] or 0) > 6 * 3600 and bal > limit:
            tg.safe("sendMessage", chat_id=uid, parse_mode="HTML", reply_markup=charge_kb,
                    text=f"⏳ با سرعت مصرف فعلی، موجودی تو حدود <b>{hl:.1f} ساعت</b> دیگر تمام می‌شود.\n"
                         f"موجودی: <b>{db.toman(bal)}</b>")
            db.ex("UPDATE users SET warn_at=? WHERE id=?", int(time.time()), uid)

    if bal <= limit and has_live:
        for s in db.q("SELECT * FROM services WHERE user_id=? AND status='active'", uid):
            services.suspend(s, "balance")
        tg.safe("sendMessage", chat_id=uid, parse_mode="HTML", reply_markup=charge_kb,
                text="🔴 <b>موجودی تمام شد</b>\nسرویس‌هایت موقتاً قطع شدند. بعد از شارژ، خودکار وصل می‌شوند.\n"
                     f"موجودی: <b>{db.toman(bal)}</b>")
        db.log(f"سرویس‌های کاربر {uid} به‌خاطر موجودی قطع شد")
    elif bal > max(limit, 0):
        sus = db.q("SELECT * FROM services WHERE user_id=? AND status='suspended' AND paused_by='balance'", uid)
        back = 0
        for s in sus:
            try:
                services.resume(s)
                back += 1
            except Exception as e:
                db.log(f"وصل دوباره سرویس {s['id']}: {e}", "error")
        if back:
            tg.safe("sendMessage", chat_id=uid, parse_mode="HTML",
                    text=f"🟢 {back} سرویس دوباره وصل شد. ممنون از شارژ 🙏")


def poll_all():
    seen_users = set()
    rows = db.q("SELECT * FROM services WHERE status IN ('active','suspended','paused','deleting') AND remote_id IS NOT NULL")
    bad_accounts = set()
    for s in rows:
        if s["account_id"] in bad_accounts:
            continue
        acc = db.q1("SELECT * FROM accounts WHERE id=?", s["account_id"])
        if not acc or acc["status"] != "ok":
            continue
        try:
            if s["status"] == "deleting":
                if services.client(acc).delete_if_ready(s["remote_id"]):
                    db.ex("UPDATE services SET status='deleted' WHERE id=?", s["id"])
                continue
            poll_service(s)
            seen_users.add(s["user_id"])
        except Exception as e:
            db.ex("UPDATE services SET error=? WHERE id=?", str(e)[:300], s["id"])
            if services.is_ban_error(e):
                bad_accounts.add(acc["id"])
                account_down(acc, str(e))
    for uid in seen_users:
        try:
            check_user(uid)
        except Exception:
            traceback.print_exc()


def account_down(acc, err):
    services.mark_account(acc["id"], "blocked", err)
    tg.notify_admins(f"🚫 اکانت <b>{acc['label']}</b> ({acc['provider']}) از کار افتاد:\n<code>{err[:300]}</code>")
    db.log(f"اکانت {acc['id']} بلاک شد: {err}", "error")
    if db.get("auto_migrate"):
        n = services.migrate_account(acc["id"])
        if n:
            tg.notify_admins(f"🔄 {n} سرویس از اکانت {acc['label']} به اکانت‌های سالم منتقل شد.")


def health_accounts():
    for a in services.accounts():
        if a["status"] == "disabled":
            continue
        try:
            services.client(a).check()
            if a["status"] != "ok":
                services.mark_account(a["id"], "ok")
                tg.notify_admins(f"✅ اکانت <b>{a['label']}</b> دوباره سالم است.")
        except Exception as e:
            if services.is_ban_error(e) and a["status"] == "ok":
                account_down(a, str(e))
            else:
                db.ex("UPDATE accounts SET last_error=? WHERE id=?", str(e)[:300], a["id"])


def guard_recheck():
    for s in db.q("SELECT * FROM services WHERE status='active'"):
        try:
            why = guard.blocked_reason(s["origin_ip"])
        except Exception:
            continue
        if why and "ممکن نشد" not in why:
            services.suspend(s, "guard")
            tg.safe("sendMessage", chat_id=s["user_id"], parse_mode="HTML",
                    text=f"⛔️ سرویس <b>#{s['id']}</b> متوقف شد: {why}\nمبدأ را به یک آی‌پی مجاز عوض کن.")


def _loop(fn, every_fn):
    while True:
        try:
            fn()
        except Exception:
            traceback.print_exc()
        time.sleep(every_fn())


def start():
    threading.Thread(target=_loop, args=(poll_all, lambda: max(1, int(db.get("poll_minutes") or 5)) * 60),
                     daemon=True).start()
    threading.Thread(target=_loop, args=(health_accounts, lambda: 600), daemon=True).start()
    threading.Thread(target=_loop, args=(guard_recheck, lambda: 86400), daemon=True).start()


# ------------------------------------------------------------------ گزارش‌ها
def service_usage(sid, hours=None):
    if hours:
        since = (int(time.time()) - hours * 3600) // 3600 * 3600
        r = db.q1("SELECT COALESCE(SUM(up),0) u, COALESCE(SUM(down),0) d FROM usage WHERE service_id=? AND hour>=?",
                  sid, since)
    else:
        r = db.q1("SELECT COALESCE(SUM(up),0) u, COALESCE(SUM(down),0) d FROM usage WHERE service_id=?", sid)
    return r["u"], r["d"]


def daily_rows(uid, days=7):
    """[(روز, kind, up, down, هزینه)] به وقت تهران."""
    off = 12600
    since = (int(time.time()) + off) // 86400 * 86400 - off - (days - 1) * 86400
    rows = db.q("SELECT (u.hour+?)/86400 d, s.kind, SUM(u.up) up, SUM(u.down) down FROM usage u "
                "JOIN services s ON s.id=u.service_id WHERE s.user_id=? AND u.hour>=? GROUP BY d, s.kind ORDER BY d",
                off, uid, since)
    return rows


def usage_csv(uid):
    import csv
    import io
    from datetime import datetime, timedelta, timezone
    tz = timezone(timedelta(hours=3, minutes=30))
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["service", "type", "domain", "hour (Tehran)", "upload_bytes", "download_bytes", "billed_bytes"])
    for r in db.q("SELECT s.id, s.kind, s.domain, u.hour, u.up, u.down FROM usage u JOIN services s "
                  "ON s.id=u.service_id WHERE s.user_id=? ORDER BY u.hour DESC LIMIT 20000", uid):
        w.writerow([r["id"], KINDS[r["kind"]]["title"], r["domain"],
                    datetime.fromtimestamp(r["hour"], tz).strftime("%Y-%m-%d %H:00"), r["up"], r["down"],
                    _bytes(r["up"], r["down"])])
    return "﻿" + out.getvalue()

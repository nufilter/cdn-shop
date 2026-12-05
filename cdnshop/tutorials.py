"""آموزش‌های پیش‌فرض: تنظیمات هر پنل برای هر نوع سرویس (ادمین از پنل وب قابل ویرایش/عکس جدید دارد)."""
from . import config, db

PANELS = {
    "marzban": "مرزبان (Marzban)",
    "rebecca": "ربکا (Rebecca)",
    "pasarguard": "پاسارگاد (PasarGuard)",
    "sanaei": "ثنایی (3x-ui)",
    "marzneshin": "مرزنشین (Marzneshin)",
}
FAMILY = {"marzban": "mz", "rebecca": "mz", "pasarguard": "mz", "marzneshin": "mz", "sanaei": "xui"}

INB = {
    "ws": '{\n  "tag": "VLESS WS CDN",\n  "listen": "0.0.0.0",\n  "port": PORT,\n  "protocol": "vless",\n'
          '  "settings": {"clients": [], "decryption": "none"},\n'
          '  "streamSettings": {"network": "ws", "security": "none",\n'
          '    "wsSettings": {"path": "/"}}\n}',
    "xhttp": '{\n  "tag": "VLESS XHTTP CDN",\n  "listen": "0.0.0.0",\n  "port": PORT,\n  "protocol": "vless",\n'
             '  "settings": {"clients": [], "decryption": "none"},\n'
             '  "streamSettings": {"network": "xhttp", "security": "none",\n'
             '    "xhttpSettings": {"path": "/", "mode": "packet-up"}}\n}',
}
INB["cf"] = INB["ws"]


def _host_block(kind, panel_title):
    if kind == "cf":
        front = db.get("cf_front") or "www.coursera.org"
        return (f"<b>۲) هاست</b> (در {panel_title} بخش Hosts روی همین اینباند):\n"
                f"• Address: <code>{front}</code>\n"
                "• Port: <code>443</code>\n"
                "• Security: <b>TLS</b>\n"
                "• SNI: دامین سرویس (<code>dXXXX.cloudfront.net</code>)\n"
                "• Host: همان دامین سرویس\n"
                "• Path: همان مسیر اینباند (مثلاً <code>/</code>)\n"
                "• Fingerprint: <code>chrome</code> ، ALPN: <code>http/1.1</code>")
    front = db.get("fastly_front") or ""
    addr = f"<code>{front}</code> (یا خود دامین سرویس)" if front else "دامین سرویس یا یک IP تمیز فستلی"
    alpn = "http/1.1" if kind == "ws" else "h2,http/1.1"
    return (f"<b>۲) هاست</b> (در {panel_title} بخش Hosts روی همین اینباند):\n"
            f"• Address: {addr}\n"
            "• Port: <code>443</code> با TLS  — یا <code>80</code> بدون TLS\n"
            "• Security: <b>TLS</b> (برای پورت 80: None)\n"
            "• SNI: دامین سرویس (<code>xxxx.global.ssl.fastly.net</code>)\n"
            "• Host: همان دامین سرویس\n"
            "• Path: همان مسیر اینباند (مثلاً <code>/</code>)\n"
            f"• Fingerprint: <code>chrome</code> ، ALPN: <code>{alpn}</code>")


def default_text(panel, kind, port="PORT"):
    title = PANELS[panel]
    nets = {"ws": "WebSocket", "xhttp": "XHTTP", "cf": "WebSocket (کلودفرانت)"}[kind]
    inb = INB[kind].replace("PORT", str(port))
    if FAMILY[panel] == "xui":
        host = "دامین سرویس"
        tls_note = "۴۴۳ و Force TLS = <b>TLS</b> (برای ۸۰: None)"
        if kind == "cf":
            dest, tls_note = f"<code>{db.get('cf_front') or 'www.coursera.org'}</code>", "۴۴۳ و Force TLS = <b>TLS</b>"
        else:
            dest = "دامین سرویس"
        extra = ("\n• Mode: <code>packet-up</code>" if kind == "xhttp" else "")
        return (f"📘 <b>{title} — {nets}</b>\n\n"
                "<b>۱) اینباند</b> (Inbounds ← Add Inbound):\n"
                "• Protocol: <code>vless</code>\n"
                f"• Port: همان پورتی که موقع خرید دادی ({port})\n"
                f"• Transmission: <code>{'xhttp' if kind == 'xhttp' else 'ws'}</code> ، Path: <code>/</code>{extra}\n"
                f"• Host (در تنظیمات Transmission): {host}\n"
                "• Security: <b>none</b>\n\n"
                "<b>۲) External Proxy</b> (همان اینباند، تیک External Proxy):\n"
                f"• Dest: {dest}\n• Port و TLS: {tls_note}\n\n"
                "<b>۳)</b> پورت را در فایروال سرور باز کن (ufw allow PORT).\n"
                "<b>۴)</b> لینک کاربر را کپی کن؛ اگر SNI خالی بود، در کلاینت SNI = دامین سرویس بگذار.")
    core = {"marzneshin": "Services/Inbounds ← Core", "pasarguard": "Core Settings", "rebecca": "Core Settings",
            "marzban": "Core Settings"}[panel]
    return (f"📘 <b>{title} — {nets}</b>\n\n"
            f"<b>۱) اینباند</b> ({core} ← داخل inbounds اضافه کن):\n<pre>{inb}</pre>\n"
            f"پورت باید همان پورتی باشد که موقع خرید دادی ({port}). بعد Save و ری‌استارت هسته.\n\n"
            + _host_block(kind, title) +
            "\n\n<b>۳)</b> پورت را در فایروال سرور (و نودها) باز کن.\n"
            "<b>۴)</b> لینک ساب را آپدیت کن و تست بگیر ✅")


def image_for(panel, kind):
    p = config.STATIC_DIR / "tut" / f"{FAMILY[panel]}_{kind}.png"
    return str(p) if p.exists() else None


def get(panel, kind):
    """(متن، مسیر عکس یا file_id) — اول نسخه ویرایش‌شده ادمین، وگرنه پیش‌فرض."""
    r = db.q1("SELECT * FROM tutorials WHERE panel=? AND kind=?", panel, kind)
    text = r["body"] if r and r["body"] else default_text(panel, kind)
    img = (r["file_id"] or r["image"]) if r and (r["file_id"] or r["image"]) else image_for(panel, kind)
    return text, img, (r["id"] if r else None)


def save(panel, kind, body=None, image=None, file_id=None):
    r = db.q1("SELECT * FROM tutorials WHERE panel=? AND kind=?", panel, kind)
    if not r:
        db.ex("INSERT INTO tutorials(panel,kind,title) VALUES(?,?,?)", panel, kind, PANELS.get(panel, panel))
    if body is not None:
        db.ex("UPDATE tutorials SET body=? WHERE panel=? AND kind=?", body or None, panel, kind)
    if image is not None:
        db.ex("UPDATE tutorials SET image=?, file_id=NULL WHERE panel=? AND kind=?", image or None, panel, kind)
    if file_id is not None:
        db.ex("UPDATE tutorials SET file_id=? WHERE panel=? AND kind=?", file_id or None, panel, kind)

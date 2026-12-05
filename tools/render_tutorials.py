"""ساخت عکس‌های آموزشی (ماکت فرم تنظیمات پنل با مقادیر درست و هایلایت) — اجرا: python3 tools/render_tutorials.py
خروجی: cdnshop/static/tut/{mz,xui}_{ws,xhttp,cf}.png"""
import base64
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "cdnshop" / "static" / "tut"
FONT = base64.b64encode((ROOT / "cdnshop" / "static" / "fonts" / "Vazirmatn.woff2").read_bytes()).decode()

CSS = """
@font-face{font-family:V;src:url(data:font/woff2;base64,%s) format('woff2');font-weight:100 900}
*{box-sizing:border-box}body{margin:0;background:#0b1020;font-family:V,sans-serif;color:#e8ecff;width:1000px}
.wrap{padding:30px}
.t{display:flex;align-items:center;gap:12px;margin-bottom:18px}.t .b{background:linear-gradient(135deg,#5b8cff,#a855f7);border-radius:12px;padding:8px 14px;font-weight:800}
.t h1{font-size:24px;margin:0}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:18px}
.win{background:#121a33;border:1px solid #24305a;border-radius:18px;overflow:hidden}
.win .bar{background:#0e1530;padding:10px 14px;display:flex;gap:7px;align-items:center;border-bottom:1px solid #24305a;font-size:14px;color:#97a3d1}
.win .bar i{width:11px;height:11px;border-radius:50%%;display:inline-block}
.win .body{padding:16px}
.f{display:flex;justify-content:space-between;align-items:center;padding:9px 12px;border-radius:11px;margin-bottom:8px;background:#0d1430;border:1px solid #1d2850;direction:ltr;font-size:15px}
.f span{color:#97a3d1}.f b{font-family:monospace;font-size:15px}
.f.hl{border:2px solid #22c55e;background:rgba(34,197,94,.08);box-shadow:0 0 0 4px rgba(34,197,94,.08)}
.f.hl b{color:#4ade80}
.n{display:inline-grid;place-items:center;width:28px;height:28px;border-radius:50%%;background:#f59e0b;color:#111;font-weight:900;margin-left:8px}
pre{direction:ltr;background:#0a1026;border:1px solid #1d2850;border-radius:12px;padding:14px;font-size:13.5px;line-height:1.5;margin:0;color:#c7d2fe}
pre .k{color:#4ade80;font-weight:700}
.note{margin-top:16px;background:#141d3d;border-right:4px solid #5b8cff;padding:12px 16px;border-radius:10px;font-size:16px;line-height:1.9}
""" % FONT


def field(k, v, hl=False):
    return f'<div class="f{" hl" if hl else ""}"><span>{k}</span><b>{v}</b></div>'


def win(title, body):
    return (f'<div class="win"><div class="bar"><i style="background:#ef4444"></i><i style="background:#f59e0b"></i>'
            f'<i style="background:#22c55e"></i>&nbsp; {title}</div><div class="body">{body}</div></div>')


def inbound_json(kind):
    net = "xhttp" if kind == "xhttp" else "ws"
    extra = ',\n      <span class="k">"xhttpSettings"</span>: {\n        "path": "/",\n        <span class="k">"mode": "packet-up"</span>\n      }' \
        if kind == "xhttp" else ',\n      "wsSettings": {"path": "/"}'
    return (f'{{\n  "tag": "VLESS {net.upper()} CDN",\n  "listen": "0.0.0.0",\n  <span class="k">"port": 2000</span>,\n'
            f'  "protocol": "vless",\n  "settings": {{"clients": [], "decryption": "none"}},\n'
            f'  "streamSettings": {{\n      <span class="k">"network": "{net}"</span>,\n'
            f'      <span class="k">"security": "none"</span>{extra}\n  }}\n}}')


def mz(kind):
    dom = "dXXXXXXXX.cloudfront.net" if kind == "cf" else "abcd1234efgh.global.ssl.fastly.net"
    addr = "www.coursera.org" if kind == "cf" else dom
    alpn = "h2,http/1.1" if kind == "xhttp" else "http/1.1"
    left = win('<span class="n">1</span> Core Settings → inbounds', f"<pre>{inbound_json(kind)}</pre>")
    right = win('<span class="n">2</span> Hosts → VLESS ' + ("XHTTP" if kind == "xhttp" else "WS") + " CDN", "".join([
        field("Remark", "🇩🇪 CDN"), field("Address", addr, True), field("Port", "443", True),
        field("Host", dom, True), field("SNI", dom, True), field("Path", "/"),
        field("Security", "TLS", True), field("ALPN", alpn), field("Fingerprint", "chrome")]))
    title = {"ws": "Fastly WebSocket", "xhttp": "Fastly XHTTP", "cf": "AWS CloudFront"}[kind]
    note = ("پورت اینباند = همان پورتی که موقع خرید دادی. Host و SNI = دامین سرویس که ربات داد. "
            "اگر بدون TLS می‌خواهی، پورت هاست را ۸۰ و Security را None بگذار.")
    return f'<div class="wrap"><div class="t"><span class="b">مرزبان / ربکا / پاسارگاد</span><h1>{title}</h1></div>' \
           f'<div class="grid">{left}{right}</div><div class="note">{note}</div></div>'


def xui(kind):
    dom = "dXXXXXXXX.cloudfront.net" if kind == "cf" else "abcd1234efgh.global.ssl.fastly.net"
    dest = "www.coursera.org" if kind == "cf" else dom
    net = "xhttp" if kind == "xhttp" else "ws"
    left = win('<span class="n">1</span> Inbounds → Add Inbound', "".join([
        field("Protocol", "vless"), field("Port", "2000", True), field("Transmission", net, True),
        field("Path", "/"), field("Host", dom, True)] + ([field("Mode", "packet-up", True)] if kind == "xhttp" else [])
        + [field("Security", "none", True)]))
    right = win('<span class="n">2</span> External Proxy', "".join([
        field("External Proxy", "ON ✓", True), field("Force TLS", "TLS", True), field("Dest", dest, True),
        field("Port", "443", True)]))
    title = {"ws": "Fastly WebSocket", "xhttp": "Fastly XHTTP", "cf": "AWS CloudFront"}[kind]
    note = "اگر در لینک ساخته‌شده SNI خالی بود، در کلاینت SNI = دامین سرویس بگذار. پورت را در فایروال سرور باز کن."
    return f'<div class="wrap"><div class="t"><span class="b">ثنایی (3x-ui)</span><h1>{title}</h1></div>' \
           f'<div class="grid">{left}{right}</div><div class="note">{note}</div></div>'


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page(viewport={"width": 1000, "height": 600}, device_scale_factor=1.5)
        for fam, fn in (("mz", mz), ("xui", xui)):
            for kind in ("ws", "xhttp", "cf"):
                pg.set_content(f'<html dir="rtl"><head><meta charset="utf-8"><style>{CSS}</style></head>'
                               f'<body>{fn(kind)}</body></html>')
                pg.wait_for_timeout(150)
                el = pg.query_selector(".wrap")
                el.screenshot(path=str(OUT / f"{fam}_{kind}.png"), type="png")
                print("ok", fam, kind)
        b.close()


if __name__ == "__main__":
    sys.exit(main())

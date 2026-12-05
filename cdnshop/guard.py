"""بررسی آی‌پی مبدأ: فقط IPv4 عمومی؛ آی‌پی‌های Aeza (و هر ASN/کلمه/رنج دیگری که ادمین ببندد) رد می‌شوند."""
import ipaddress
import re
import time

import requests

from . import db

_cache = {}


class GuardError(Exception):
    pass


def parse_origin(text):
    """«1.2.3.4:2000» → (ip, port). دامین قبول نیست تا کسی بعداً DNS را به Aeza عوض نکند."""
    t = db.to_en(text or "").strip().replace(" ", "")
    t = re.sub(r"^[a-z]+://", "", t, flags=re.I).strip("/")
    m = re.fullmatch(r"(\d{1,3}(?:\.\d{1,3}){3}):(\d{1,5})", t)
    if not m:
        raise GuardError("فرمت درست: <code>IP:PORT</code> مثل <code>65.21.10.5:2000</code>\n(فقط آی‌پی؛ دامین قبول نمی‌شود)")
    ip, port = m.group(1), int(m.group(2))
    try:
        a = ipaddress.IPv4Address(ip)
    except ValueError:
        raise GuardError("آی‌پی معتبر نیست")
    if not a.is_global or a.is_multicast:
        raise GuardError("آی‌پی باید عمومی باشد (آی‌پی داخلی/رزرو شده قبول نیست)")
    if not 1 <= port <= 65535:
        raise GuardError("پورت باید بین 1 تا 65535 باشد")
    return ip, port


def port_ok_cf(port):
    for part in str(db.get("allowed_ports_cf") or "").split(","):
        part = part.strip()
        if "-" in part:
            a, b = part.split("-", 1)
            if a.isdigit() and b.isdigit() and int(a) <= port <= int(b):
                return True
        elif part.isdigit() and int(part) == port:
            return True
    return False


def lookup(ip):
    """[(asn, holder)] از RIPEstat؛ اگر نشد ip-api. کش ۱۲ ساعته."""
    c = _cache.get(ip)
    if c and time.time() - c[0] < 43200:
        return c[1]
    res = []
    try:
        j = requests.get("https://stat.ripe.net/data/prefix-overview/data.json",
                         params={"resource": ip}, timeout=15).json()
        for a in (j.get("data") or {}).get("asns") or []:
            res.append((int(a.get("asn") or 0), str(a.get("holder") or "")))
    except Exception:
        pass
    if not res:
        try:
            j = requests.get(f"http://ip-api.com/json/{ip}", params={"fields": "status,as,org,isp"}, timeout=15).json()
            if j.get("status") == "success":
                m = re.match(r"AS(\d+)\s*(.*)", j.get("as") or "")
                res.append((int(m.group(1)) if m else 0, " ".join([j.get("as") or "", j.get("org") or "", j.get("isp") or ""])))
        except Exception:
            pass
    if res:
        _cache[ip] = (time.time(), res)
    return res


def blocked_reason(ip):
    """None = مجاز ؛ متن = دلیل رد."""
    a = ipaddress.IPv4Address(ip)
    for cidr in db.get("blocked_cidrs") or []:
        try:
            if a in ipaddress.ip_network(str(cidr).strip(), strict=False):
                return f"رنج {cidr} مسدود است"
        except ValueError:
            pass
    info = lookup(ip)
    if not info:
        if db.get("guard_fail_closed"):
            return "بررسی مالک آی‌پی الان ممکن نشد؛ چند دقیقه بعد دوباره امتحان کن"
        return None
    bad_asn = {int(x) for x in db.get("blocked_asns") or [] if str(x).isdigit()}
    words = [w.lower() for w in db.get("blocked_words") or [] if w]
    for asn, holder in info:
        if asn in bad_asn or any(w in holder.lower() for w in words):
            return f"آی‌پی‌های این دیتاسنتر (AS{asn}) پشتیبانی نمی‌شوند"
    return None


def check(text, kind):
    ip, port = parse_origin(text)
    if kind == "cf" and not port_ok_cf(port):
        raise GuardError("برای کلودفرانت پورت باید 80، 443 یا بین 1024 تا 65535 باشد")
    why = blocked_reason(ip)
    if why:
        raise GuardError("⛔️ " + why)
    return ip, port

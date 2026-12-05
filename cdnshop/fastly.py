"""فستلی: ساخت سرویس WS و XHTTP برای مشتری با همان تنظیمات قبلی، آمار مصرف ساعتی، قطع/وصل، تغییر مبدأ.

WS    : WebSockets روشن (قبل از فعال‌سازی) + VCL snippet  if (req.http.Upgrade) { return (upgrade);}
XHTTP : Cache Setting  →  Action=pass ، TTL=3600
دامین فقط رندوم *.global.ssl.fastly.net (مشتری نمی‌تواند دامین اضافه کند).
"""
import random
import string
import time

import requests

API = "https://api.fastly.com"
WS_SNIPPET = "if (req.http.Upgrade) {\n  return (upgrade);}"


class FastlyError(Exception):
    def __init__(self, msg, status=None):
        super().__init__(msg)
        self.status = status


def random_domain():
    name = "".join(random.choices(string.ascii_lowercase, k=4)) + \
        "".join(random.choices(string.ascii_lowercase + string.digits, k=8))
    return f"{name}.global.ssl.fastly.net"


class Fastly:
    def __init__(self, token):
        if not token:
            raise FastlyError("توکن فستلی خالی است")
        self.s = requests.Session()
        self.s.headers.update({"Fastly-Key": token, "Accept": "application/json"})

    def _req(self, method, path, **kw):
        try:
            r = self.s.request(method, API + path, timeout=60, **kw)
        except requests.RequestException as e:
            raise FastlyError(f"شبکه: {e}")
        if r.status_code >= 400:
            raise FastlyError(f"Fastly {method} {path} → {r.status_code}: {r.text[:300]}", r.status_code)
        try:
            return r.json() if r.text else {}
        except ValueError:
            return {}

    # ------------------------------------------------------------ اکانت
    def check(self):
        u = self._req("GET", "/current_user")
        return {"email": u.get("login"), "name": u.get("name"), "customer_id": u.get("customer_id")}

    def count_services(self):
        return len(self._req("GET", "/service", params={"per_page": 200}) or [])

    # ------------------------------------------------------------ ساخت
    def _active_version(self, sid):
        svc = self._req("GET", f"/service/{sid}")
        vers = svc.get("versions") or []
        act = next((v["number"] for v in vers if v.get("active")), None)
        last = vers[-1]["number"] if vers else 1
        return act, last

    def _add_domain(self, sid, ver):
        last = None
        for _ in range(6):
            d = random_domain()
            try:
                self._req("POST", f"/service/{sid}/version/{ver}/domain", data={"name": d})
                return d
            except FastlyError as e:
                if e.status in (401, 403):
                    raise
                last = e
        raise last

    def _add_backend(self, sid, ver, ip, port):
        self._req("POST", f"/service/{sid}/version/{ver}/backend", data={
            "name": "origin", "address": ip, "port": int(port), "use_ssl": "false",
            "connect_timeout": 5000, "first_byte_timeout": 60000, "between_bytes_timeout": 60000})

    def create(self, kind, ip, port, name):
        """kind: ws | xhttp → {"service_id", "domain"}"""
        j = self._req("POST", "/service", data={"name": name, "type": "vcl"})
        sid, ver = j["id"], 1
        try:
            domain = self._add_domain(sid, ver)
            self._add_backend(sid, ver, ip, port)
            if kind == "ws":
                self.enable_websockets(sid)          # باید قبل از activate باشد
                self._req("POST", f"/service/{sid}/version/{ver}/snippet", data={
                    "name": "websocket", "type": "recv", "dynamic": 0, "priority": 100,
                    "content": WS_SNIPPET})
            else:
                self._req("POST", f"/service/{sid}/version/{ver}/cache_settings", data={
                    "name": "xhttp-pass", "ttl": 3600, "action": "pass"})
            self._req("PUT", f"/service/{sid}/version/{ver}/activate")
        except Exception:
            try:
                self._req("DELETE", f"/service/{sid}")
            except Exception:
                pass
            raise
        return {"service_id": sid, "domain": domain}

    def enable_websockets(self, sid):
        try:
            return self._req("PUT", f"/enabled-products/v1/websockets/services/{sid}", json={})
        except FastlyError as e:
            if e.status in (401, 403):
                raise
            return self._req("PUT", f"/enabled-products/websockets/services/{sid}")

    # ------------------------------------------------------------ مدیریت
    def suspend(self, sid):
        act, _ = self._active_version(sid)
        if act:
            self._req("PUT", f"/service/{sid}/version/{act}/deactivate")

    def resume(self, sid):
        act, last = self._active_version(sid)
        if not act:
            self._req("PUT", f"/service/{sid}/version/{last}/activate")

    def delete(self, sid):
        try:
            act, _ = self._active_version(sid)
        except FastlyError as e:
            if e.status == 404:
                return
            raise
        if act:
            self._req("PUT", f"/service/{sid}/version/{act}/deactivate")
        self._req("DELETE", f"/service/{sid}")

    def set_origin(self, sid, ip, port):
        act, last = self._active_version(sid)
        base = act or last
        nv = self._req("PUT", f"/service/{sid}/version/{base}/clone")["number"]
        for b in self._req("GET", f"/service/{sid}/version/{nv}/backend") or []:
            self._req("DELETE", f"/service/{sid}/version/{nv}/backend/{b['name']}")
        self._add_backend(sid, nv, ip, port)
        if act:
            self._req("PUT", f"/service/{sid}/version/{nv}/activate")

    # ------------------------------------------------------------ مصرف
    def usage_hours(self, sid, start, end):
        """{hour_start_unix: (up_bytes, down_bytes)} — آپلود = بایت دریافتی از کاربر، دانلود = بایت ارسالی به کاربر
        (شامل وب‌سوکت). اعداد مستقیم از Historical Stats خود فستلی."""
        j = self._req("GET", f"/stats/service/{sid}", params={"from": int(start), "to": int(end), "by": "hour"})
        data = j.get("data") or []
        if isinstance(data, dict):
            data = data.get(sid) or []
        out = {}
        for row in data:
            g = lambda k: int(row.get(k) or 0)  # noqa: E731
            up = g("req_header_bytes") + g("req_body_bytes") + g("websocket_req_header_bytes") + \
                g("websocket_req_body_bytes")
            down = g("resp_header_bytes") + g("resp_body_bytes") + g("websocket_resp_header_bytes") + \
                g("websocket_resp_body_bytes")
            h = int(row.get("start_time") or 0) // 3600 * 3600
            pu, pd = out.get(h, (0, 0))
            out[h] = (pu + up, pd + down)
        return out


def domain_alive(domain, timeout=12):
    try:
        r = requests.get(f"https://{domain}/", timeout=timeout, allow_redirects=False)
    except requests.RequestException:
        return None
    body = (r.text or "")[:2000].lower()
    return not ("unknown domain" in body or "domain not found" in body)


def hourly_window(hours=26):
    end = int(time.time())
    return end - hours * 3600, end

"""ساخت APK اپ اندروید روی همین سرور (build_apk.sh) و ارسال خودکار به ادمین‌ها."""
import os
import subprocess
import threading
import time
from pathlib import Path

from . import config, db, tg

SCRIPT = config.BASE_DIR / "build_apk.sh"
APK = config.DATA_DIR / "CDNShop.apk"
LOG = config.DATA_DIR / "apk-build.log"
_state = {"building": False, "started": 0, "error": None}
_lock = threading.Lock()


def status():
    return {"building": _state["building"], "ready": APK.exists(), "error": _state["error"],
            "size": APK.stat().st_size if APK.exists() else 0,
            "minutes": round((time.time() - _state["started"]) / 60, 1) if _state["building"] else 0}


def log_tail(n=15):
    try:
        return "\n".join(LOG.read_text(encoding="utf-8", errors="ignore").strip().splitlines()[-n:])
    except Exception:
        return ""


def build():
    with _lock:
        if _state["building"]:
            return False
        if not SCRIPT.exists():
            _state["error"] = "build_apk.sh روی سرور نیست"
            return False
        _state.update(building=True, started=time.time(), error=None)
    threading.Thread(target=_run, daemon=True).start()
    return True


def _run():
    ok = False
    try:
        with open(LOG, "w", encoding="utf-8") as f:
            env = dict(os.environ, CDNSHOP_DIR=str(config.BASE_DIR), APP_URL=config.PUBLIC_URL or "",
                       APP_NAME=str(db.get("shop_name") or "CDN Shop"))
            r = subprocess.run(["bash", str(SCRIPT)], stdout=f, stderr=subprocess.STDOUT, env=env, timeout=3600)
        ok = r.returncode == 0 and APK.exists()
        msg = "✅ اپ اندروید ساخته شد" if ok else "❌ ساخت اپ خطا داد:\n<code>" + log_tail()[-1500:] + "</code>"
    except Exception as e:
        msg = f"❌ ساخت اپ خطا داد: {e}"
    _state["building"] = False
    _state["error"] = None if ok else msg
    for a in config.ADMIN_IDS:
        try:
            if ok:
                tg.send_doc(a, str(APK), msg, "CDNShop.apk")
            else:
                tg.send(a, msg)
        except Exception:
            pass

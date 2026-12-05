"""تنظیمات پایه از فایل .env (بقیه تنظیمات داخل دیتابیس و از پنل قابل تغییرند)."""
import os
from pathlib import Path

BASE_DIR = Path(os.environ.get("CDNSHOP_DIR") or Path(__file__).resolve().parent.parent)


def _load_env():
    p = BASE_DIR / ".env"
    if not p.exists():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())


_load_env()

BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
ADMIN_IDS = {int(x) for x in os.environ.get("ADMIN_IDS", "").replace(" ", "").split(",") if x.strip().lstrip("-").isdigit()}
WEB_HOST = os.environ.get("WEB_HOST", "127.0.0.1")
WEB_PORT = int(os.environ.get("WEB_PORT", "8090"))
PUBLIC_URL = os.environ.get("PUBLIC_URL", "").rstrip("/")          # https://pay.example.com
ADMIN_PASS_HASH = os.environ.get("ADMIN_PASS_HASH", "")
SECRET = os.environ.get("SECRET", "change-me")
DATA_DIR = Path(os.environ.get("DATA_DIR") or BASE_DIR / "data")
DB_PATH = DATA_DIR / "cdnshop.db"
STATIC_DIR = Path(__file__).resolve().parent / "static"
WEB_DIR = Path(__file__).resolve().parent / "web"
TG_API = os.environ.get("TG_API", "https://api.telegram.org")
DATA_DIR.mkdir(parents=True, exist_ok=True)

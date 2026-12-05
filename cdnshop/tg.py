"""کلاینت ساده Bot API با پشتیبانی از رنگ دکمه‌ها (style: success سبز / danger قرمز / primary آبی)."""
import json
import random
import threading
import time

import requests

from . import config, db

_s = requests.Session()
_stickers = {"set": None, "ids": [], "at": 0}
_last_sticker = {}
_lock = threading.Lock()


class TgError(Exception):
    pass


def api(method, files=None, _timeout=60, **params):
    url = f"{config.TG_API}/bot{config.BOT_TOKEN}/{method}"
    data = {}
    for k, v in params.items():
        if v is None:
            continue
        data[k] = json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v
    for attempt in range(3):
        try:
            r = _s.post(url, data=data, files=files, timeout=_timeout)
            j = r.json()
        except Exception as e:
            if attempt == 2 or files:
                raise TgError(str(e))
            time.sleep(1)
            continue
        if j.get("ok"):
            return j.get("result")
        if j.get("error_code") == 429:
            time.sleep(int((j.get("parameters") or {}).get("retry_after", 2)) + 0.5)
            continue
        raise TgError(j.get("description", "telegram error"))
    raise TgError("telegram error")


def safe(method, **kw):
    try:
        return api(method, **kw)
    except Exception:
        return None


# ------------------------------------------------------------------ کیبورد
def btn(text, data=None, style=None, url=None, web_app=None, copy=None):
    b = {"text": text}
    if url:
        b["url"] = url
    elif web_app:
        b["web_app"] = {"url": web_app}
    elif copy:
        b["copy_text"] = {"text": copy}
    else:
        b["callback_data"] = data or "noop"
    if style in ("success", "danger", "primary"):
        b["style"] = style
    return b


def kb(*rows):
    return {"inline_keyboard": [r if isinstance(r, list) else [r] for r in rows if r]}


def send(chat, text, markup=None, **kw):
    return api("sendMessage", chat_id=chat, text=text, parse_mode="HTML", reply_markup=markup,
               disable_web_page_preview=True, **kw)


def edit(chat, mid, text, markup=None):
    try:
        return api("editMessageText", chat_id=chat, message_id=mid, text=text, parse_mode="HTML",
                   reply_markup=markup, disable_web_page_preview=True)
    except TgError as e:
        if "not modified" in str(e):
            return None
        raise


def delete(chat, mid):
    if mid:
        safe("deleteMessage", chat_id=chat, message_id=mid)


def send_photo(chat, photo, caption="", markup=None):
    """photo: file_id یا مسیر فایل. خروجی: file_id ذخیره‌شدنی."""
    if isinstance(photo, str) and "/" in photo:
        with open(photo, "rb") as f:
            r = api("sendPhoto", files={"photo": f}, chat_id=chat, caption=caption[:1024],
                    parse_mode="HTML", reply_markup=markup)
    else:
        r = api("sendPhoto", chat_id=chat, photo=photo, caption=caption[:1024], parse_mode="HTML",
                reply_markup=markup)
    try:
        return r["photo"][-1]["file_id"]
    except Exception:
        return None


def send_doc(chat, path, caption="", filename=None):
    with open(path, "rb") as f:
        return api("sendDocument", files={"document": (filename or path.split("/")[-1], f)}, chat_id=chat,
                   caption=caption[:1024], parse_mode="HTML", _timeout=300)


def answer(cb_id, text=None, alert=False):
    safe("answerCallbackQuery", callback_query_id=cb_id, text=text, show_alert=alert)


# ------------------------------------------------------------------ استیکر با هر کلیک
def sticker_ids():
    name = db.get("sticker_set")
    if not name:
        return []
    with _lock:
        if _stickers["set"] == name and _stickers["ids"] and time.time() - _stickers["at"] < 3600:
            return _stickers["ids"]
    try:
        st = api("getStickerSet", name=name)
        ids = [s["file_id"] for s in st.get("stickers", [])]
    except Exception:
        ids = []
    with _lock:
        _stickers.update(set=name, ids=ids, at=time.time())
    return ids


def click_sticker(uid):
    """یک استیکر رندوم از پک ادمین؛ استیکر قبلی پاک می‌شود تا چت شلوغ نشود."""
    if not db.get("stickers_on"):
        return
    u = db.user(uid)
    if u and not u["stickers"]:
        return
    t = time.time()
    if t - _last_sticker.get(uid, 0) < 1.2:
        return
    _last_sticker[uid] = t
    ids = sticker_ids()
    if not ids:
        return
    if db.get("sticker_cleanup") and u and u["last_sticker"]:
        delete(uid, u["last_sticker"])
    m = safe("sendSticker", chat_id=uid, sticker=random.choice(ids))
    if m:
        db.ex("UPDATE users SET last_sticker=? WHERE id=?", m["message_id"], uid)


def notify_admins(text, markup=None, photo=None):
    for a in config.ADMIN_IDS:
        try:
            if photo:
                send_photo(a, photo, text, markup)
            else:
                send(a, text, markup)
        except Exception:
            pass

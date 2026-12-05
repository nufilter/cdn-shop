"""اجرای همه‌چیز: وب (درگاه/پنل/اپ)، آمارگیری و صورتحساب، پرداخت‌ها، ربات."""
import time

from . import billing, bot, config, db, payments, web


def main():
    db.init()
    if not config.BOT_TOKEN:
        raise SystemExit("BOT_TOKEN در .env تنظیم نشده")
    web.start()
    billing.start()
    payments.start()
    print(f"cdnshop: web on {config.WEB_HOST}:{config.WEB_PORT} | public {config.PUBLIC_URL or '-'}", flush=True)
    while True:
        try:
            bot.run()
        except Exception as e:
            print("bot crashed:", e, flush=True)
            time.sleep(5)


if __name__ == "__main__":
    main()

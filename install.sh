#!/usr/bin/env bash
# نصب/آپدیت ربات فروش CDN روی اوبونتو/دبیان.
#   نصب از گیت‌هاب (مخزن خصوصی):
#     GH_TOKEN=ghp_xxx bash <(curl -fsSL -H "Authorization: Bearer ghp_xxx" -H "Accept: application/vnd.github.raw" \
#        "https://api.github.com/repos/nufilter/cdn-shop/contents/install.sh?ref=main")
#   آپدیت بعدی:      cdnshop-update
#   تغییر تنظیمات:   cdnshop-update --reconfigure
set -e
DIR=/opt/cdnshop
GH_REPO="${CDNSHOP_REPO:-nufilter/cdn-shop}"
TOKEN_FILE=/root/.cdnshop-gh-token
[ "$(id -u)" = 0 ] || { echo "با root اجرا کن (sudo)"; exit 1; }

if [ -n "$GH_TOKEN" ]; then umask 077; printf '%s' "$GH_TOKEN" > "$TOKEN_FILE"; umask 022; fi
[ -z "$GH_TOKEN" ] && [ -f "$TOKEN_FILE" ] && GH_TOKEN=$(cat "$TOKEN_FILE")

grep -q '^precedence ::ffff:0:0/96  100' /etc/gai.conf 2>/dev/null || echo 'precedence ::ffff:0:0/96  100' >> /etc/gai.conf
export DEBIAN_FRONTEND=noninteractive
APT="apt-get -o Acquire::ForceIPv4=true -y -q"

# ---- سورس: اگر کنار همین فایل است همان، وگرنه از گیت‌هاب
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd || echo /tmp)"
if [ ! -d "$SRC/cdnshop" ]; then
  command -v git >/dev/null || { $APT update; $APT install git; }
  if [ -n "$GH_TOKEN" ]; then URL="https://x-access-token:${GH_TOKEN}@github.com/${GH_REPO}.git"
  else URL="https://github.com/${GH_REPO}.git"; fi
  rm -rf /opt/cdnshop-src
  git clone -q --depth 1 "$URL" /opt/cdnshop-src
  SRC=/opt/cdnshop-src
fi

echo ">> نصب پیش‌نیازها…"
$APT update >/dev/null
$APT install python3 python3-requests curl ca-certificates >/dev/null

mkdir -p "$DIR/data"
rm -rf "$DIR/cdnshop" "$DIR/android"
cp -r "$SRC/cdnshop" "$SRC/android" "$SRC/build_apk.sh" "$SRC/install.sh" "$DIR"/
[ -f "$SRC/README.md" ] && cp "$SRC/README.md" "$DIR"/

# ---- دستور آپدیت
cat > /usr/local/bin/cdnshop-update <<UPD
#!/usr/bin/env bash
set -e
T=\$(cat $TOKEN_FILE 2>/dev/null || true)
U="https://api.github.com/repos/${GH_REPO}/contents/install.sh?ref=main"
if [ -n "\$T" ]; then curl -fsSL -H "Authorization: Bearer \$T" -H "Accept: application/vnd.github.raw" "\$U" -o /tmp/cdnshop-install.sh
else curl -fsSL -H "Accept: application/vnd.github.raw" "\$U" -o /tmp/cdnshop-install.sh; fi
cd /tmp && bash /tmp/cdnshop-install.sh "\$@"
UPD
chmod +x /usr/local/bin/cdnshop-update

ask() { local __v; read -r -p "$2${3:+ [$3]}: " __v </dev/tty; printf -v "$1" '%s' "${__v:-$3}"; }
askpw() { local __v; read -r -s -p "$2: " __v </dev/tty; echo; printf -v "$1" '%s' "$__v"; }
setenv() {
  python3 - "$DIR/.env" "$1" "$2" <<'PY'
import sys, re, os
path, key, val = sys.argv[1:]
lines = open(path, encoding="utf-8").read().splitlines() if os.path.exists(path) else []
out, done = [], False
for l in lines:
    if re.match(rf"^{re.escape(key)}=", l):
        out.append(f"{key}={val}"); done = True
    else:
        out.append(l)
if not done:
    out.append(f"{key}={val}")
open(path, "w", encoding="utf-8").write("\n".join(out) + "\n")
PY
}

IP=$(curl -s4 --max-time 6 ifconfig.me || hostname -I | awk '{print $1}')
if [ ! -f "$DIR/.env" ] || [ "$1" = "--reconfigure" ]; then
  touch "$DIR/.env"; chmod 600 "$DIR/.env"
  echo
  echo "=============== تنظیمات ربات فروش CDN ==============="
  ask BOT "توکن ربات تلگرام (از BotFather)"
  ask ADM "آیدی عددی ادمین(ها) (با کاما)"
  echo "دامین برای درگاه پرداخت/پنل (مثلاً pay.example.com) — رکورد A آن باید به $IP اشاره کند."
  echo "خالی بگذاری = بدون HTTPS روی http://$IP:8090 (ترونادو HTTPS لازم دارد)"
  ask DOM "دامین"
  while :; do askpw PW "رمز ورود پنل مدیریت وب (حداقل ۸ کاراکتر)"; [ ${#PW} -ge 8 ] && break; echo "کوتاه است"; done
  HASH=$(python3 -c "import hashlib,os,sys;s=os.urandom(16);print('pbkdf2\$'+s.hex()+'\$'+hashlib.pbkdf2_hmac('sha256',sys.argv[1].encode(),s,200000).hex())" "$PW")
  setenv BOT_TOKEN "$BOT"; setenv ADMIN_IDS "$ADM"; setenv ADMIN_PASS_HASH "$HASH"
  grep -q '^SECRET=' "$DIR/.env" || setenv SECRET "$(python3 -c 'import secrets;print(secrets.token_urlsafe(32))')"
  if [ -n "$DOM" ]; then
    setenv DOMAIN "$DOM"; setenv PUBLIC_URL "https://$DOM"; setenv WEB_HOST 127.0.0.1; setenv WEB_PORT 8090
  else
    setenv DOMAIN ""; setenv PUBLIC_URL "http://$IP:8090"; setenv WEB_HOST 0.0.0.0; setenv WEB_PORT 8090
  fi
fi

# ---- HTTPS با Caddy (گواهی خودکار)
DOM=$(grep '^DOMAIN=' "$DIR/.env" | cut -d= -f2-)
if [ -n "$DOM" ]; then
  BUSY=$(ss -ltnp 2>/dev/null | grep -E ':(80|443)\s' | grep -v caddy || true)
  if [ -n "$BUSY" ]; then
    echo "⚠️ پورت 80/443 دست برنامه دیگری است؛ Caddy نصب نشد. پنل روی 0.0.0.0:8090 باز می‌شود."
    echo "   (می‌توانی دامین را با پروکسی کلودفلر و Origin Rule به پورت 8090 ببری.)"
    setenv WEB_HOST 0.0.0.0
  else
    if ! command -v caddy >/dev/null; then
      echo ">> نصب Caddy…"
      $APT install debian-keyring debian-archive-keyring apt-transport-https gnupg >/dev/null || true
      curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | gpg --dearmor --yes -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
      curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' > /etc/apt/sources.list.d/caddy-stable.list
      $APT update >/dev/null && $APT install caddy >/dev/null
    fi
    cat > /etc/caddy/Caddyfile <<CADDY
$DOM {
    encode gzip
    reverse_proxy 127.0.0.1:8090
}
CADDY
    systemctl enable caddy >/dev/null 2>&1 || true
    systemctl restart caddy
  fi
fi

cat > /etc/systemd/system/cdnshop.service <<UNIT
[Unit]
Description=CDN Shop bot + web
After=network-online.target

[Service]
WorkingDirectory=$DIR
ExecStart=/usr/bin/python3 -m cdnshop.main
Restart=always
RestartSec=5
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable cdnshop >/dev/null 2>&1
systemctl restart cdnshop
sleep 2

PUB=$(grep '^PUBLIC_URL=' "$DIR/.env" | cut -d= -f2-)
echo
echo "======================================================"
if systemctl is-active --quiet cdnshop; then echo " ✅ ربات روشن شد — در تلگرام /start بزن"; else echo " ❌ سرویس بالا نیامد: journalctl -u cdnshop -n 50"; fi
echo " پنل مدیریت:   $PUB/admin   (یا از ربات: 🛠 پنل مدیریت ← ورود به پنل وب)"
echo " وب‌اپ مشتری:   $PUB/app"
echo " IPN ترونادو:  $PUB/ipn/tronado"
echo " اپ اندروید:   از ربات ← 🛠 پنل مدیریت ← 📱 ساخت اپ  (روی همین سرور ساخته می‌شود)"
echo " لاگ:          journalctl -u cdnshop -f"
echo " آپدیت:        cdnshop-update      | تغییر تنظیمات: cdnshop-update --reconfigure"
echo "======================================================"

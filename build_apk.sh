#!/usr/bin/env bash
# ساخت APK اپ اندروید فروشگاه روی همین سرور (بدون گیت‌هاب)
# استفاده:  sudo bash build_apk.sh        خروجی: /opt/komaki-panel/data/KomakiPanel.apk
# بار اول Android SDK و Gradle دانلود می‌شوند (~۱ گیگ، ۵ تا ۱۵ دقیقه). دفعه‌های بعد ۱-۲ دقیقه.
set -euo pipefail

DIR="${CDNSHOP_DIR:-/opt/cdnshop}"
SRC="$DIR/android"
OUT="$DIR/data/CDNShop.apk"
SDK=/opt/android-sdk
GRADLE_V=8.9
GRADLE="/opt/gradle-$GRADLE_V/bin/gradle"
CMDTOOLS_URL="https://dl.google.com/android/repository/commandlinetools-linux-11076708_latest.zip"

log() { echo "[apk] $*"; }
export DEBIAN_FRONTEND=noninteractive

# ---- جاوا ۱۷
if ! java -version 2>&1 | grep -q '"17'; then
  log "نصب Java 17…"
  apt-get -o Acquire::ForceIPv4=true update -y -q
  apt-get -o Acquire::ForceIPv4=true install -y -q openjdk-17-jdk-headless unzip wget
fi
command -v unzip >/dev/null || apt-get -o Acquire::ForceIPv4=true install -y -q unzip wget
export JAVA_HOME
JAVA_HOME="$(ls -d /usr/lib/jvm/java-17-openjdk-* | head -1)"
export PATH="$JAVA_HOME/bin:$PATH"

# ---- swap اگر رم کم است (Gradle حدود ۱.۵ گیگ می‌خواهد)
MEM_MB=$(awk '/MemTotal/{print int($2/1024)}' /proc/meminfo)
if [ "$MEM_MB" -lt 3000 ] && ! swapon --show | grep -q /swap-cdnshop; then
  log "رم ${MEM_MB}MB است؛ ساخت swap موقت ۳ گیگ…"
  fallocate -l 3G /swap-cdnshop 2>/dev/null || dd if=/dev/zero of=/swap-cdnshop bs=1M count=3072 status=none
  chmod 600 /swap-cdnshop && mkswap -q /swap-cdnshop && swapon /swap-cdnshop
fi

# ---- Android SDK
if [ ! -x "$SDK/cmdline-tools/latest/bin/sdkmanager" ]; then
  log "دانلود Android command-line tools…"
  mkdir -p "$SDK/cmdline-tools"
  wget -4 -q "$CMDTOOLS_URL" -O /tmp/cmdtools.zip
  rm -rf "$SDK/cmdline-tools/latest" "$SDK/cmdline-tools/cmdline-tools"
  unzip -q -o /tmp/cmdtools.zip -d "$SDK/cmdline-tools"
  mv "$SDK/cmdline-tools/cmdline-tools" "$SDK/cmdline-tools/latest"
  rm -f /tmp/cmdtools.zip
fi
export ANDROID_HOME="$SDK" ANDROID_SDK_ROOT="$SDK"
export JAVA_TOOL_OPTIONS="-Djava.net.preferIPv4Stack=true"
if [ ! -d "$SDK/platforms/android-34" ] || [ ! -d "$SDK/build-tools/34.0.0" ]; then
  log "نصب SDK پلتفرم ۳۴…"
  yes | "$SDK/cmdline-tools/latest/bin/sdkmanager" --licenses >/dev/null 2>&1 || true
  "$SDK/cmdline-tools/latest/bin/sdkmanager" "platforms;android-34" "build-tools;34.0.0" "platform-tools" >/dev/null
fi

# ---- Gradle
if [ ! -x "$GRADLE" ]; then
  log "دانلود Gradle $GRADLE_V…"
  wget -4 -q "https://services.gradle.org/distributions/gradle-$GRADLE_V-bin.zip" -O /tmp/gradle.zip
  unzip -q -o /tmp/gradle.zip -d /opt
  rm -f /tmp/gradle.zip
fi

# ---- آدرس سرور و نام اپ داخل اپ
python3 - "$SRC" "${APP_URL:-}" "${APP_NAME:-CDN Shop}" <<'PY'
import sys, html
src, url, name = sys.argv[1:]
open(f"{src}/app/src/main/res/values/config.xml", "w", encoding="utf-8").write(
    f'<resources>\n    <string name="base_url">{html.escape(url.rstrip("/"))}</string>\n</resources>\n')
open(f"{src}/app/src/main/res/values/strings.xml", "w", encoding="utf-8").write(
    f'<resources>\n    <string name="app_name">{html.escape(name)}</string>\n</resources>\n')
PY

# ---- ساخت
log "ساخت APK…"
cd "$SRC"
echo "sdk.dir=$SDK" > local.properties
export GRADLE_OPTS="-Xmx1536m -Djava.net.preferIPv4Stack=true"
"$GRADLE" assembleRelease --no-daemon -q --console=plain
mkdir -p "$(dirname "$OUT")"
cp app/build/outputs/apk/release/app-release.apk "$OUT"
log "APK_OK $OUT"

#!/usr/bin/env bash
set -euo pipefail

echo "=================================================="
echo "   نصب و راه‌اندازی xui-billing روی سرور ایران"
echo "=================================================="

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

if ! command -v docker >/dev/null 2>&1; then
  echo "[!] Docker نصب نیست. لطفاً ابتدا Docker و Docker Compose را نصب کنید."
  exit 1
fi

if ! docker compose version >/dev/null 2>&1; then
  echo "[!] پلاگین docker compose در دسترس نیست."
  exit 1
fi

if [ ! -f ".env" ]; then
  echo "[+] ساخت فایل .env از .env.example ..."
  cp .env.example .env

  # Generate secure JWT secret
  JWT_KEY="$(openssl rand -hex 32 2>/dev/null || python3 -c 'import secrets; print(secrets.token_hex(32))')"
  sed -i "s|^JWT_SECRET=.*|JWT_SECRET=${JWT_KEY}|" .env

  read -rp "آدرس کامل پنل 3x-ui (مثال https://panel.example.com:2053/path): " INPUT_XUI_URL
  if [ -n "${INPUT_XUI_URL}" ]; then
    sed -i "s|^XUI_BASE_URL=.*|XUI_BASE_URL=${INPUT_XUI_URL}|" .env
  fi

  read -rsp "توکن REST API پنل 3x-ui (در صورت استفاده از Bearer Token): " INPUT_XUI_TOKEN
  echo
  if [ -n "${INPUT_XUI_TOKEN}" ]; then
    sed -i "s|^XUI_API_TOKEN=.*|XUI_API_TOKEN=${INPUT_XUI_TOKEN}|" .env
  fi

  read -rp "نام کاربری مدیر پنل مالی [admin]: " INPUT_ADMIN_USER
  INPUT_ADMIN_USER="${INPUT_ADMIN_USER:-admin}"
  sed -i "s|^ADMIN_USERNAME=.*|ADMIN_USERNAME=${INPUT_ADMIN_USER}|" .env

  read -rsp "رمز عبور مدیر پنل مالی (حداقل ۶ کاراکتر): " INPUT_ADMIN_PASS
  echo
  if [ -n "${INPUT_ADMIN_PASS}" ]; then
    sed -i "s|^ADMIN_PASSWORD=.*|ADMIN_PASSWORD=${INPUT_ADMIN_PASS}|" .env
  fi

  read -rp "پورت محلی اجرا (پشت Nginx) [8080]: " INPUT_PORT
  INPUT_PORT="${INPUT_PORT:-8080}"
  sed -i "s|^APP_PORT=.*|APP_PORT=${INPUT_PORT}|" .env
else
  echo "[i] فایل .env از قبل وجود دارد؛ تنظیمات فعلی حفظ شد."
fi

mkdir -p data

echo "[+] بیلد و اجرای کانتینر xui-billing ..."
docker compose up -d --build

echo ""
echo "[✓] سرویس xui-billing با موفقیت اجرا شد!"
echo "    آدرس داخلی: http://127.0.0.1:$(grep -E '^APP_PORT=' .env | cut -d= -f2 || echo 8080)"
echo "    برای اتصال دامنه و HTTPS، فایل nginx/xui-billing.conf را در Nginx قرار دهید."
echo "    مشاهده لاگ‌ها: docker compose logs -f"

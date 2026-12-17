# xui-billing — سیستم مدیریت مالی، تمدید تک‌کلیکی و رصد خودکار 3x-ui

یک سرویس سبک و مستقل (Docker + FastAPI + SQLite + داشبورد فارسی RTL) برای پنل **`MHSanaei/3x-ui`** با روش **ترکیبی (Hybrid)**:

- **تمدید تک‌کلیکی (Billing-First):** تمدید تاریخ، حجم و ریست مصرف کاربر مستقیماً از داخل داشبورد مالی روی API پنل 3x-ui + ثبت آنی فاکتور بدون احتمال ثبت تکراری.
- **رصد خودکار (Auto-Sync):** بررسی دوره‌ای کاربران 3x-ui برای تشخیص تمدیدهای دستی، کاربران جدید، افزایش حجم و ریست مصرف + تطبیق با پلن‌های ثابت و ارسال تغییرات غیرمنتظره (مثل روزهای هدیه) به صف **«نیاز به تأیید»**.
- **تفکیک گروه‌ها / نمایندگان:** تشخیص خودکار گروه از پیشوند، پسوند یا Regex فیلد `email` (مثل `Storyo_ali`, `Lucifer_reza`, `Free_test1`)، معاف کردن گروه `Free` و مدیریت تسویه‌حساب نمایندگان.
- **خروجی گزارش:** دانلود مستقیم **Excel (`.xlsx`)** و **CSV (UTF-8 BOM)** با پشتیبانی کامل فارسی.

---

## نصب سریع روی سرور ایران

1. پوشه `xui-billing` را به سرور ایران منتقل کنید (مثلاً در `/opt/xui-billing`).
2. اسکریپت نصب را اجرا کنید:

```bash
cd /opt/xui-billing
chmod +x deploy.sh
./deploy.sh
```

3. کانفیگ نمونه `nginx/xui-billing.conf` را در `/etc/nginx/sites-available/xui-billing.conf` کپی کنید، دامنه خود را جایگزین کنید و با `certbot --nginx` گواهی SSL بگیرید.

## تست محلی بدون نیاز به سرور 3x-ui (حالت Mock)

```bash
cp .env.example .env
# در فایل .env مقدار XUI_MOCK_MODE=true قرار دهید
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8080
```

# AGENTS.md

## دستورات ساخت و اجرا

- نیاز به `setup.sh` یا نصب وابستگی نیست (Node.js 22 خالص، بدون کتابخانه بیرونی).
- اجرا: `bash run.sh /abs/path/feed.json /abs/path/outdir`
- دستور داخلی: `node src/main.mjs "$1" "$2"`
- تست واحد: `bash test.sh`

## قواعد اختصاصی این چالش (نباید نقض شوند)

1. **محاسبات پولی فقط با عدد صحیح (`BigInt`)**: هرگز از `float` یا `Math.round` استفاده نشود. کارمزد دقیقاً با فرمول زیر حساب شود:
   `fee = ((2n * amount * feeBps + 10000n * R) / (20000n * R)) * R`
2. **مرتب‌سازی قطعی (Ordinal)**: مرتب‌سازی `txId` و `accountId` فقط با مقایسه کاراکتری ساده (`a < b ? -1 : a > b ? 1 : 0`) انجام شود؛ هرگز از `localeCompare` استفاده نشود.
3. **مقایسه زمان (`at`)**: همیشه بر اساس لحظه واقعی UTC (`Date.parse(at)`) و مستقل از `TZ` سیستم باشد.
4. **ترتیب دقیق بررسی‌ها**:
   - تکراری/تعارض: اولین نسخه هر `txId` در ترتیب پردازش نسخه اصلی است (حتی اگر رد شود). نسخه‌های بعدی فقط با آن روی ۴ فیلد (`type`, `accountId`, `amount`, `originalTxId`) مقایسه می‌شوند (`duplicate` یا `conflict`).
   - `unknown_account` ← `invalid_amount` ← منطق هر نوع (`topup`، `purchase` با `insufficient_funds`، `refund`).
   - استرداد: `unknown_original` ← (مرحله ۲: `out_of_window` با `diffSeconds > refundWindowDays * 86400`) ← `refund_exceeds`.
5. **صفحه HTML**: کاملاً استاتیک (بدون اینترنت و بدون `fetch` روی `file://`)، همه `data-v`ها عدد صحیح انگلیسی بدون جداکننده، برچسب فارسی دلیل رد در همان `<tr>` یا `<li>` کنار `txId`، و `data-k="empty"` فقط وقتی `txs` خالی است.
6. **محدودیت نوشتن**: هنگام اجرا فقط در `outdir` نوشته شود و هیچ فایلی در ریشه پروژه تغییر نکند.

## بررسی پس از هر تغییر

پس از هر تغییر، دستورات زیر را اجرا کن و خروجی را بررسی کن:

- `python3 selfcheck.py`
- `bash test.sh`

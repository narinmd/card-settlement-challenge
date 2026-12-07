## چطور درستی را چک کردم

- اجرای `py selfcheck.py` و `bash test.sh` پس از هر تغییر.
- آزمون‌های مرزی در `tests/cases/` شامل `fee-midpoint` (گرد کردن رو به بالا و موجودی دقیق)، `ordinal-and-tz` (آفست‌های زمانی و ترتیب کاراکتری)، `dedupe-conflict`، `refund-boundaries`، `refund-window` و `empty-feed` دستی بررسی و اجرا شدند.
- با بازبینی مستقل روی `tests/cases/` مشخص شد مرزهای ترتیب حروف بزرگ/کوچک (`B-1`/`a-1`)، حساب بی‌تراکنش و `duplicate/conflict` با `originalTxId` غایب پوشش داده نشده بود؛ آزمون‌های `case-tiebreak-and-accounts` و `refund-null-original-dedupe` اضافه شدند.
- در تطبیق کدهای رد در `src/settlement.mjs`، به‌هم‌ریختگی استخراج راست‌به‌چپ PDF (مثل `funds_insufficient`) با سند `.md` و `samples/*-expected.json` راستی‌آزمایی شد.

## یک تصمیم و دلیلش

- تمام محاسبات پولی و کارمزد با `BigInt` و فرمول تقسیم صحیح بخش ۵ پیاده‌سازی شد تا خطای اعشاری و گرد کردن به عدد زوج رخ ندهد.
- صفحه `index.html` به‌صورت کاملاً استاتیک در `src/renderHtml.mjs` تولید می‌شود تا بدون اینترنت و بدون `fetch` روی `file://` باز شود و تمام `data-k` و `data-v`ها مستقیم در DOM باشند.
- مرحله اول (بخش‌های ۲ تا ۱۰) ابتدا کامل پیاده‌سازی، تست و در Git کامیت شد و سپس در کامیت جداگانه، قاعده مرحله دوم (`refundWindowDays` و `out_of_window`) به `src/settlement.mjs` اضافه شد.

## چه چیزی ناقص مانده

- نمودار اختیاری حجم خرید روزانه (بی‌نمره) در صفحه `index.html` پیاده‌سازی نشده تا تمرکز روی دقت محاسبات، سادگی و خوانایی گزارش باشد.

const REASON_LABELS = {
  duplicate: "تکراری",
  conflict: "تعارض شناسه",
  unknown_account: "حساب ناشناس",
  invalid_amount: "مبلغ نامعتبر",
  insufficient_funds: "موجودی ناکافی",
  unknown_original: "خرید مرجع نامعتبر",
  refund_exceeds: "بیشتر از مانده خرید",
  out_of_window: "خارج از مهلت",
};

function escapeHtml(str) {
  return String(str)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function formatToman(num) {
  const sign = num < 0 ? "-" : "";
  const absFormatted = Math.abs(num).toLocaleString("fa-IR");
  return `${sign}${absFormatted}`;
}

export function renderHtml(feed, result) {
  const isEmpty = feed.txs.length === 0;

  const reasonCounts = new Map();
  for (const item of result.rejected) {
    reasonCounts.set(item.reason, (reasonCounts.get(item.reason) || 0) + 1);
  }

  const reasonBadgesHtml = Array.from(reasonCounts.entries())
    .map(([code, count]) => {
      const label = REASON_LABELS[code] || code;
      return `<div class="badge">
        <span>${escapeHtml(label)}:</span>
        <strong data-k="reason.${escapeHtml(code)}" data-v="${count}">${count.toLocaleString("fa-IR")}</strong>
      </div>`;
    })
    .join("\n");

  const accountRowsHtml = result.accounts
    .map((acc) => {
      const netChange = acc.balance - acc.openingBalance;
      const netClass = netChange > 0 ? "pos" : netChange < 0 ? "neg" : "zero";
      return `<tr data-account="${escapeHtml(acc.accountId)}">
        <td class="mono">${escapeHtml(acc.accountId)}</td>
        <td>${formatToman(acc.openingBalance)}</td>
        <td class="${netClass}">${netChange > 0 ? "+" : ""}${formatToman(netChange)}</td>
        <td><strong>${formatToman(acc.balance)}</strong></td>
        <td>${formatToman(acc.feesPaid)}</td>
      </tr>`;
    })
    .join("\n");

  const rejectedRowsHtml = result.rejected
    .map((item) => {
      const label = REASON_LABELS[item.reason] || item.reason;
      return `<tr>
        <td class="mono">${escapeHtml(item.txId)}</td>
        <td>${escapeHtml(label)}</td>
      </tr>`;
    })
    .join("\n");

  const emptyBlockHtml = isEmpty
    ? `<section class="card empty-state" data-k="empty">داده‌ای برای نمایش وجود ندارد (فهرست تراکنش‌ها خالی است).</section>`
    : "";

  return `<!DOCTYPE html>
<html lang="fa" dir="rtl">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>گزارش تسویه کارت</title>
  <style>
    :root {
      --bg: #f8fafc;
      --surface: #ffffff;
      --border: #e2e8f0;
      --text: #0f172a;
      --muted: #64748b;
      --accent: #0f172a;
      --pos: #15803d;
      --neg: #b91c1c;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      padding: 24px;
      background: var(--bg);
      color: var(--text);
      font-family: system-ui, -apple-system, "Segoe UI", Tahoma, sans-serif;
      line-height: 1.6;
    }
    .container { max-width: 1040px; margin: 0 auto; }
    header { margin-bottom: 20px; }
    h1 { margin: 0 0 4px; font-size: 1.5rem; }
    .subtitle { color: var(--muted); font-size: 0.9rem; margin: 0; }
    .grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
      gap: 12px;
      margin-bottom: 20px;
    }
    .card {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 16px;
    }
    .kpi-label { color: var(--muted); font-size: 0.85rem; margin-bottom: 6px; }
    .kpi-value { font-size: 1.25rem; font-weight: 700; }
    h2 { margin: 0 0 12px; font-size: 1.1rem; }
    .section { margin-bottom: 20px; }
    table { width: 100%; border-collapse: collapse; font-size: 0.92rem; }
    th, td { padding: 10px 12px; border-bottom: 1px solid var(--border); text-align: right; }
    th { background: #f1f5f9; font-weight: 600; color: var(--muted); }
    .mono { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; direction: ltr; text-align: right; }
    .pos { color: var(--pos); }
    .neg { color: var(--neg); }
    .zero { color: var(--muted); }
    .badges { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 12px; }
    .badge {
      background: #f1f5f9;
      border: 1px solid var(--border);
      border-radius: 999px;
      padding: 4px 12px;
      font-size: 0.85rem;
      display: inline-flex;
      gap: 6px;
    }
    .empty-state {
      text-align: center;
      color: var(--muted);
      font-weight: 600;
      margin-bottom: 20px;
    }
  </style>
</head>
<body>
  <div class="container">
    <header>
      <h1>گزارش تسویه کارت</h1>
      <p class="subtitle">همه مبالغ به تومان است.</p>
    </header>

    <section class="grid">
      <div class="card">
        <div class="kpi-label">کارمزد جمع‌شده</div>
        <div class="kpi-value" data-k="fees.collected" data-v="${result.fees.collected}">${formatToman(result.fees.collected)} تومان</div>
      </div>
      <div class="card">
        <div class="kpi-label">مجموع شارژ</div>
        <div class="kpi-value" data-k="totals.topup" data-v="${result.totals.topup}">${formatToman(result.totals.topup)} تومان</div>
      </div>
      <div class="card">
        <div class="kpi-label">مجموع خرید</div>
        <div class="kpi-value" data-k="totals.purchase" data-v="${result.totals.purchase}">${formatToman(result.totals.purchase)} تومان</div>
      </div>
      <div class="card">
        <div class="kpi-label">مجموع استرداد</div>
        <div class="kpi-value" data-k="totals.refund" data-v="${result.totals.refund}">${formatToman(result.totals.refund)} تومان</div>
      </div>
      <div class="card">
        <div class="kpi-label">تراکنش‌های ردشده</div>
        <div class="kpi-value" data-k="rejected.count" data-v="${result.rejected.length}">${result.rejected.length.toLocaleString("fa-IR")}</div>
      </div>
    </section>

    ${emptyBlockHtml}

    <section class="card section">
      <h2>وضعیت حساب‌ها</h2>
      ${
        result.accounts.length > 0
          ? `
      <table>
        <thead>
          <tr>
            <th>شناسه حساب</th>
            <th>موجودی اول</th>
            <th>تغییر خالص</th>
            <th>موجودی نهایی</th>
            <th>کارمزد پرداختی</th>
          </tr>
        </thead>
        <tbody>
          ${accountRowsHtml}
        </tbody>
      </table>`
          : `<p class="subtitle">حسابی در ورودی ثبت نشده است.</p>`
      }
    </section>

    <section class="card section">
      <h2>تراکنش‌های ردشده</h2>
      ${
        result.rejected.length > 0
          ? `
      <div class="badges">${reasonBadgesHtml}</div>
      <table>
        <thead>
          <tr>
            <th>شناسه تراکنش</th>
            <th>دلیل رد</th>
          </tr>
        </thead>
        <tbody>
          ${rejectedRowsHtml}
        </tbody>
      </table>`
          : `<p class="subtitle">هیچ تراکنش ردشده‌ای وجود ندارد.</p>`
      }
    </section>
  </div>
</body>
</html>`;
}

export function compareOrdinal(a, b) {
  if (a < b) return -1;
  if (a > b) return 1;
  return 0;
}

export function calculateFee(amount, feeBps, feeRounding) {
  if (feeBps === 0n) return 0n;
  const numerator = 2n * amount * feeBps + 10000n * feeRounding;
  const denominator = 20000n * feeRounding;
  return (numerator / denominator) * feeRounding;
}

export function settle(feed) {
  const feeBps = BigInt(feed.feeBps);
  const feeRounding = BigInt(feed.feeRounding);
  const refundWindowMs =
    feed.refundWindowDays != null ? feed.refundWindowDays * 86400 * 1000 : null;

  const accountMap = new Map();
  for (const acc of feed.accounts) {
    const opening = BigInt(acc.openingBalance);
    accountMap.set(acc.accountId, {
      accountId: acc.accountId,
      openingBalance: opening,
      balance: opening,
      feesPaid: 0n,
    });
  }

  const sortedTxs = feed.txs
    .map((tx) => ({
      tx,
      atMs: Date.parse(tx.at),
    }))
    .sort((a, b) => {
      if (a.atMs !== b.atMs) return a.atMs - b.atMs;
      return compareOrdinal(a.tx.txId, b.tx.txId);
    });

  const seenOriginal = new Map();

  const appliedPurchases = new Map();

  const applied = [];
  const rejected = [];

  let totalTopup = 0n;
  let totalPurchase = 0n;
  let totalRefund = 0n;
  let totalFees = 0n;

  for (const { tx, atMs } of sortedTxs) {
    const txOriginalId = tx.originalTxId ?? null;

    // قاعده ۳: نسخه اصلی و تکرار/تعارض
    if (seenOriginal.has(tx.txId)) {
      const orig = seenOriginal.get(tx.txId);
      const isSame =
        orig.type === tx.type &&
        orig.accountId === tx.accountId &&
        orig.amount === tx.amount &&
        orig.originalTxId === txOriginalId;

      rejected.push({
        txId: tx.txId,
        reason: isSame ? "duplicate" : "conflict",
      });
      continue;
    }

    seenOriginal.set(tx.txId, {
      type: tx.type,
      accountId: tx.accountId,
      amount: tx.amount,
      originalTxId: txOriginalId,
    });

    const account = accountMap.get(tx.accountId);
    if (!account) {
      rejected.push({ txId: tx.txId, reason: "unknown_account" });
      continue;
    }

    const amount = BigInt(tx.amount);
    if (amount <= 0n) {
      rejected.push({ txId: tx.txId, reason: "invalid_amount" });
      continue;
    }

    if (tx.type === "topup") {
      account.balance += amount;
      totalTopup += amount;
      applied.push({
        txId: tx.txId,
        type: "topup",
        amount: Number(amount),
        fee: 0,
      });
      continue;
    }

    if (tx.type === "purchase") {
      const fee = calculateFee(amount, feeBps, feeRounding);
      if (account.balance < amount + fee) {
        rejected.push({ txId: tx.txId, reason: "insufficient_funds" });
        continue;
      }

      account.balance -= amount + fee;
      account.feesPaid += fee;
      totalPurchase += amount;
      totalFees += fee;

      appliedPurchases.set(tx.txId, {
        accountId: tx.accountId,
        remaining: amount,
        atMs,
      });

      applied.push({
        txId: tx.txId,
        type: "purchase",
        amount: Number(amount),
        fee: Number(fee),
      });
      continue;
    }

    if (tx.type === "refund") {
      const origPurchase = txOriginalId
        ? appliedPurchases.get(txOriginalId)
        : null;
      if (!origPurchase || origPurchase.accountId !== tx.accountId) {
        rejected.push({ txId: tx.txId, reason: "unknown_original" });
        continue;
      }
      if (
        refundWindowMs !== null &&
        atMs - origPurchase.atMs > refundWindowMs
      ) {
        rejected.push({ txId: tx.txId, reason: "out_of_window" });
        continue;
      }
      if (amount > origPurchase.remaining) {
        rejected.push({ txId: tx.txId, reason: "refund_exceeds" });
        continue;
      }

      origPurchase.remaining -= amount;
      account.balance += amount;
      totalRefund += amount;

      applied.push({
        txId: tx.txId,
        type: "refund",
        amount: Number(amount),
        fee: 0,
      });
    }
  }

  const accounts = Array.from(accountMap.values())
    .sort((a, b) => compareOrdinal(a.accountId, b.accountId))
    .map((acc) => ({
      accountId: acc.accountId,
      openingBalance: Number(acc.openingBalance),
      balance: Number(acc.balance),
      feesPaid: Number(acc.feesPaid),
    }));

  return {
    accounts,
    fees: { collected: Number(totalFees) },
    applied,
    rejected,
    totals: {
      topup: Number(totalTopup),
      purchase: Number(totalPurchase),
      refund: Number(totalRefund),
    },
  };
}

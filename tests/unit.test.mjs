import test from 'node:test';
import assert from 'node:assert/strict';
import { calculateFee, compareOrdinal } from '../src/settlement.mjs';

test('calculateFee rounds half-up without intermediate truncation', () => {
  assert.equal(calculateFee(150000n, 150n, 100n), 2300n);
  assert.equal(calculateFee(1236000n, 150n, 100n), 18500n);
  assert.equal(calculateFee(385000n, 150n, 100n), 5800n);
  assert.equal(calculateFee(10051n, 99n, 1n), 100n);
  assert.equal(calculateFee(500000n, 0n, 100n), 0n);
});

test('compareOrdinal sorts by code point, not locale', () => {
  assert.ok(compareOrdinal('E-10', 'E-9') < 0);
  assert.ok(compareOrdinal('B-1', 'a-1') < 0);
});

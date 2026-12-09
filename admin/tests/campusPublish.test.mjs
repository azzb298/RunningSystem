import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createPublishAttempt } from '../src/campusPublish.ts';

test('uncertain request retries retain identity and captured input', () => {
  let next = 0;
  const attempt = createPublishAttempt(() => `request-${++next}`);
  const rules = { target_runs: 2 };
  const first = attempt.request('plan-a', 3, rules);
  first.rules.target_runs = 99;
  const retry = attempt.request('plan-a', 3, rules);
  assert.equal(retry.request_key, first.request_key);
  assert.equal(retry.rules.target_runs, 2);
  assert.equal(retry.expected_version, 3);
  assert.equal(next, 1);
});

test('changed plan, version or rules receives a new identity', () => {
  let next = 0;
  const attempt = createPublishAttempt(() => `request-${++next}`);
  const inputs = [['a', 0, { n: 1 }], ['b', 0, { n: 1 }],
                  ['b', 1, { n: 1 }], ['b', 1, { n: 2 }]];
  assert.equal(new Set(inputs.map(args => attempt.request(...args).request_key)).size, 4);
});

test('explicit editor refresh clears the previous identity', () => {
  let next = 0;
  const attempt = createPublishAttempt(() => `request-${++next}`);
  const first = attempt.request('a', 1, {});
  attempt.reset();
  assert.notEqual(attempt.request('a', 1, {}).request_key, first.request_key);
});

import { test, assert, assertEqual, assertRejects } from './harness.js';

test('harness: assertEqual deep equality', () => {
  assertEqual({ a: [1, 2] }, { a: [1, 2] });
  assert(true);
});

test('harness: assertRejects checks err.code', async () => {
  await assertRejects(Promise.reject(Object.assign(new Error('x'), { code: 'TIMEOUT' })), 'TIMEOUT');
});

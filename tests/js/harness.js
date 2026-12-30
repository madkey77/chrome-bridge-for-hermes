// Minimal JS test harness (no dependencies).
const tests = [];

export function test(name, fn) {
  tests.push({ name, fn });
}

export function assert(cond, msg) {
  if (!cond) throw new Error(msg || 'assertion failed');
}

export function assertEqual(a, b, msg) {
  const sa = JSON.stringify(a);
  const sb = JSON.stringify(b);
  if (sa !== sb) {
    throw new Error((msg ? msg + ': ' : '') + `expected ${sb}, got ${sa}`);
  }
}

export async function assertRejects(promise, code) {
  try {
    await promise;
  } catch (err) {
    if (err && err.code === code) return;
    throw new Error(`expected rejection with code ${code}, got ${err && err.code}: ${err && err.message}`);
  }
  throw new Error(`expected rejection with code ${code}, but promise resolved`);
}

export async function run() {
  let passed = 0;
  const failed = [];
  for (const t of tests) {
    try {
      let timer;
      const timeout = new Promise((_, rej) => {
        timer = setTimeout(() => rej(new Error('test timed out after 5000ms')), 5000);
      });
      try {
        await Promise.race([Promise.resolve().then(t.fn), timeout]);
      } finally {
        clearTimeout(timer);
      }
      passed++;
    } catch (err) {
      failed.push({ name: t.name, error: String((err && err.stack) || err) });
    }
  }
  return { passed, failed };
}

import { test, assertEqual } from './harness.js';
import { checkLatest, noticeFor, compareVersions, checkDue, CHECK_INTERVAL_MS, RELEASES_API } from '../../extension/lib/updater.js';

const DAY = CHECK_INTERVAL_MS;
const NOW = 1_800_000_000_000;
const release = (tag, url = 'https://github.com/madkey77/chrome-bridge-for-hermes/releases/tag/' + tag) => ({ tag_name: tag, html_url: url });

function fake(body, { ok = true, fail = false } = {}) {
  const calls = [];
  const fetchFn = async (url, init) => {
    calls.push({ url, init });
    if (fail) throw new Error('offline');
    return { ok, json: async () => body };
  };
  return { fetchFn, calls };
}
const run = (f, over = {}) => checkLatest({ fetchFn: f.fetchFn, now: NOW, lastCheck: 0, runningVersion: '0.2.0', enabled: true, ...over });

test('updater: checks at most once a day', async () => {
  const f = fake(release('v0.3.0'));
  assertEqual(await run(f, { lastCheck: NOW - DAY + 1000 }), null);
  assertEqual(f.calls.length, 0);
  assertEqual(checkDue(NOW, NOW - DAY + 1000), false);
  assertEqual(checkDue(NOW, NOW - DAY), true);
  assertEqual(checkDue(NOW, 0), true);
  assertEqual(checkDue(NOW, NOW + 5 * DAY), true); // clock moved back: do not wait forever
  const r = await run(f, { lastCheck: NOW - DAY });
  assertEqual(f.calls.length, 1);
  assertEqual(r.newer, true);
});

test('updater: disabled check never fetches', async () => {
  const f = fake(release('v9.0.0'));
  assertEqual(await run(f, { enabled: false }), null);
  assertEqual(await run(f, { enabled: undefined }), null);
  assertEqual(f.calls.length, 0);
});

test('updater: asks GitHub without cookies', async () => {
  const f = fake(release('v0.2.0'));
  await run(f);
  assertEqual(f.calls[0].url, RELEASES_API);
  assertEqual(f.calls[0].url.startsWith('https://api.github.com/repos/madkey77/chrome-bridge-for-hermes/'), true);
  assertEqual(f.calls[0].init.credentials, 'omit');
});

test('updater: newer version detected with semver compare', async () => {
  const f = fake(release('v0.10.0'));
  assertEqual(await run(f), { newer: true, version: '0.10.0', url: 'https://github.com/madkey77/chrome-bridge-for-hermes/releases/tag/v0.10.0' });
  assertEqual((await run(fake(release('v0.2.0')))).newer, false);
  assertEqual((await run(fake(release('v0.1.9')))).newer, false);
  assertEqual((await run(fake(release('v1.0.0')))).newer, true);
  assertEqual(compareVersions('0.9.0', '0.10.0'), -1);
  assertEqual(compareVersions('1.2.3', '1.2.3'), 0);
  assertEqual(compareVersions('2.0.0', '1.99.99'), 1);
});

test('updater: a link outside the project releases is replaced by the releases page', async () => {
  const r = await run(fake(release('v0.3.0', 'https://evil.example/x')));
  assertEqual(r.url, 'https://github.com/madkey77/chrome-bridge-for-hermes/releases/latest');
  const r2 = await run(fake(release('v0.3.0', 'javascript:alert(1)')));
  assertEqual(r2.url, 'https://github.com/madkey77/chrome-bridge-for-hermes/releases/latest');
});

test('updater: network error returns null', async () => {
  assertEqual(await run(fake(null, { fail: true })), null);
  assertEqual(await run(fake(release('v0.3.0'), { ok: false })), null);
  assertEqual(await run(fake({})), null);
  assertEqual(await run(fake(release('not-a-version'))), null);
  assertEqual(await run(fake(release('v0.3.0-rc1'))), null);
  assertEqual(await run(fake(null)), null);
  assertEqual(await run({ fetchFn: async () => ({ ok: true, json: async () => { throw new Error('bad json'); } }) }), null);
});

test('updater: stored notice is hidden once the running version has caught up', () => {
  const rel = { version: '0.3.0', url: 'https://github.com/madkey77/chrome-bridge-for-hermes/releases/tag/v0.3.0' };
  assertEqual(noticeFor(rel, '0.2.0'), rel);
  assertEqual(noticeFor(rel, '0.3.0'), null);
  assertEqual(noticeFor(rel, '0.4.0'), null);
  assertEqual(noticeFor({ ...rel, url: 'https://evil.example/' }, '0.2.0'), null);
  assertEqual(noticeFor({ version: 'x', url: rel.url }, '0.2.0'), null);
  assertEqual(noticeFor(null, '0.2.0'), null);
});

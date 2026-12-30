import { test, assert, assertEqual } from './harness.js';
import { makeFakeStorage } from './fake_chrome.js';
import { loadRules, saveRules, DEFAULT_RULES, Policy } from '../../extension/lib/policy.js';
import { Grants } from '../../extension/lib/grants.js';
import { loadConfig, saveConfig, effectiveConfig, pairingExpired, PAIRING_TTL_MS } from '../../extension/lib/config.js';
import {
  setAskMode, setOption, addSite, removeSite, siteList, revokeGrant, submitPairing, cancelPairing, loadPairing,
} from '../../extension/lib/settings.js';
import { createRouter } from '../../extension/lib/messages.js';

const ID = 'abcdefghijklmnopabcdefghijklmnop';
const BASE = `chrome-extension://${ID}/`;

test('settings: defaults are ask always, blocklist, approve in Chrome off, version check on, scheduled off', async () => {
  const r = await loadRules(makeFakeStorage());
  assertEqual([r.askMode, r.siteMode, r.browserApproval, r.updateCheck, r.allowUnattended],
    ['always', 'blocklist', false, true, false]);
});

test('settings: choosing never requires confirmation', async () => {
  const area = makeFakeStorage();
  const asked = [];
  assertEqual(await setAskMode(area, 'never', async () => { asked.push(1); return false; }), false);
  assertEqual((await loadRules(area)).askMode, 'always');
  assertEqual(await setAskMode(area, 'never'), false); // no confirmation at all: refused
  assertEqual((await loadRules(area)).askMode, 'always');
  assertEqual(await setAskMode(area, 'never', async () => true), true);
  assertEqual((await loadRules(area)).askMode, 'never');
  assertEqual(asked.length, 1);
  // The other choices need no confirmation.
  assertEqual(await setAskMode(area, 'actions', async () => { throw new Error('not asked'); }), true);
  assertEqual((await loadRules(area)).askMode, 'actions');
  assertEqual(await setAskMode(area, 'sometimes', async () => true), false);
});

test('settings: removing a site only from options page', async () => {
  const area = makeFakeStorage();
  await addSite(area, 'Bank.Test', 'ask');
  assertEqual(new Policy(await loadRules(area)).access('https://bank.test/'), 'ask');
  await removeSite(area, 'bank.test');
  assertEqual(new Policy(await loadRules(area)).access('https://bank.test/'), 'allow');
  await removeSite(area, 'web.telegram.org'); // a default entry can be removed by the user too
  assert(!(await loadRules(area)).sites.some((s) => s.host === 'web.telegram.org'));

  // The service worker has no message that changes rules or grants, and it ignores every
  // message that does not come from the extension's own pages.
  const calls = [];
  const route = createRouter({
    runtimeId: ID, baseUrl: BASE,
    handlers: {
      pause: { pages: ['popup.html'], fn: async () => { calls.push('pause'); return { ok: true }; } },
      'approval.answer': { pages: ['approve.html'], fn: async () => { calls.push('answer'); return { ok: true }; } },
    },
  });
  const fromOther = { id: 'zzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzz', url: 'chrome-extension://zzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzz/popup.html' };
  const fromPage = { id: ID, url: 'https://evil.test/popup.html', tab: { id: 1 } };
  const fromPopup = { id: ID, url: BASE + 'popup.html' };
  for (const type of ['rules.remove', 'rules.set', 'grants.revoke', 'policy.remove']) {
    assertEqual(route({ type, host: 'localhost' }, fromPopup), null, type);
  }
  assertEqual(route({ type: 'pause' }, fromOther), null);
  assertEqual(route({ type: 'pause' }, fromPage), null);
  assertEqual(route({ type: 'pause' }, undefined), null);
  assertEqual(route({ type: 'approval.answer', id: 'x', answer: 'task' }, fromPopup), null); // wrong page
  assertEqual(calls, []);
  assertEqual(await route({ type: 'pause' }, fromPopup), { ok: true });
  assertEqual(await route({ type: 'approval.answer' }, { id: ID, url: BASE + 'approve.html?id=x' }), { ok: true });
  assertEqual(calls, ['pause', 'answer']);
});

test('settings: sites list with levels; allow entries only matter in allowlist mode', async () => {
  const area = makeFakeStorage();
  await setOption(area, 'siteMode', 'allowlist');
  await addSite(area, 'docs.test', 'allow');
  await addSite(area, 'bank.test', 'ask');
  const p = new Policy(await loadRules(area));
  assertEqual(p.access('https://docs.test/'), 'allow');
  assertEqual(p.access('https://bank.test/'), 'ask'); // an ask site is usable in allowlist mode
  assertEqual(p.access('https://other.test/'), 'block');
  const list = siteList(await loadRules(area));
  assert(list.some((e) => e.host === 'docs.test' && e.level === 'allow'));
  assert(list.some((e) => e.host === 'bank.test' && e.level === 'ask'));
  await addSite(area, 'bank.test', 'block'); // changing the level replaces the entry
  const after = siteList(await loadRules(area)).filter((e) => e.host === 'bank.test');
  assertEqual(after.map((e) => e.level), ['block']);
  let threw = false;
  try { await addSite(area, 'a/b', 'block'); } catch { threw = true; }
  assert(threw, 'junk host refused');
});

test('settings: options are stored and validated', async () => {
  const area = makeFakeStorage();
  for (const [k, v] of [['browserApproval', true], ['allowUnattended', true], ['updateCheck', false], ['siteMode', 'allowlist']]) {
    await setOption(area, k, v);
    assertEqual((await loadRules(area))[k], v, k);
  }
  let threw = false;
  try { await setOption(area, 'askMode', 'never'); } catch { threw = true; } // only through setAskMode
  assert(threw);
});

test('settings: revoke clears the grant', async () => {
  const grants = new Grants(makeFakeStorage());
  await grants.grant('chat-A', ['a.test'], 'task');
  await grants.grant('chat-B', ['a.test'], 'session');
  const active = await grants.active();
  assertEqual(active.length, 2);
  assert(active.every((g) => typeof g.id === 'string' && g.id));
  await revokeGrant(grants, active.find((g) => g.session === 'chat-A').id);
  assert(!(await grants.allows('chat-A', 'a.test')));
  assert(await grants.allows('chat-B', 'a.test'));
  assertEqual((await grants.active()).length, 1);
});

test('settings: pairing keeps the stored token and address until the bridge accepts the code', async () => {
  const local = makeFakeStorage();
  const session = makeFakeStorage();
  await saveConfig(local, { serverUrl: 'ws://old:18765', token: 'working-token', enabled: false });
  assertEqual((await submitPairing({ local, session }, { serverUrl: 'ws://new:18765', code: 'nope' })).error, 'bad_code');
  assertEqual((await submitPairing({ local, session }, { serverUrl: 'http://x', code: 'k7qm 2xpa 9zzz' })).error, 'bad_url');
  const r = await submitPairing({ local, session }, { serverUrl: ' ws://new:18765 ', code: 'k7qm 2xpa 9zzz' }, () => 5000);
  assertEqual(r, { ok: true });
  // Nothing in local storage changes before the bridge accepts the code (Minor 2).
  const cfg = await loadConfig(local);
  assertEqual([cfg.serverUrl, cfg.token, cfg.enabled], ['ws://old:18765', 'working-token', false]);
  const p = await loadPairing(session);
  assertEqual([p.code, p.url, p.since], ['K7QM2XPA9ZZZ', 'ws://new:18765', 5000]);
  // While the code waits, the worker connects to the new address with the code, even if off.
  const eff = effectiveConfig(cfg, p, 6000);
  assertEqual([eff.serverUrl, eff.pairingCode, eff.enabled, eff.token], ['ws://new:18765', 'K7QM2XPA9ZZZ', true, 'working-token']);
});

test('settings: unreachable address: the user can cancel and resubmit', async () => {
  const local = makeFakeStorage();
  const session = makeFakeStorage();
  await saveConfig(local, { serverUrl: '', token: '', enabled: false });
  await submitPairing({ local, session }, { serverUrl: 'ws://127.0.0.1:1', code: 'K7QM-2XPA-9ZZZ' }, () => 1000);
  // A second submit replaces the waiting code and address.
  await submitPairing({ local, session }, { serverUrl: 'ws://127.0.0.1:18765', code: 'AAAA-BBBB-CCCC' }, () => 2000);
  const p = await loadPairing(session);
  assertEqual([p.code, p.url], ['AAAABBBBCCCC', 'ws://127.0.0.1:18765']);
  await cancelPairing(session);
  const q = await loadPairing(session);
  assertEqual([q.code, q.url], ['', '']);
  const eff = effectiveConfig(await loadConfig(local), q, 3000);
  assertEqual([eff.serverUrl, eff.pairingCode, eff.enabled], ['', '', false]);
});

test('settings: a waiting code is dropped after its 10 minutes', async () => {
  const cfg = { serverUrl: 'ws://old:18765', token: 't', enabled: true };
  const p = { code: 'AAAABBBBCCCC', url: 'ws://new:18765', since: 1000 };
  assertEqual(effectiveConfig(cfg, p, 1000 + PAIRING_TTL_MS - 1).serverUrl, 'ws://new:18765');
  const late = effectiveConfig(cfg, p, 1000 + PAIRING_TTL_MS);
  assertEqual([late.serverUrl, late.pairingCode, late.token], ['ws://old:18765', '', 't']);
  assert(pairingExpired(p, 1000 + PAIRING_TTL_MS));
  assert(!pairingExpired({ code: '', url: '', since: 0 }, 1e12));
  assertEqual(PAIRING_TTL_MS, 10 * 60 * 1000);
});

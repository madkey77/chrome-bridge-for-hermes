import { test, assert, assertEqual, assertRejects } from './harness.js';
import { makeFakeStorage } from './fake_chrome.js';
import { Grants } from '../../extension/lib/grants.js';
import { Policy, loadRules, saveRules, DEFAULT_RULES } from '../../extension/lib/policy.js';
import { createControl } from '../../extension/lib/control.js';

function setup() {
  const area = makeFakeStorage();
  const grants = new Grants(makeFakeStorage());
  return { area, grants, onControl: createControl({ area, grants }) };
}

test('control: grant stores a grant for that session only', async () => {
  const { grants, onControl } = setup();
  const r = await onControl({ type: 'grant', id: 'r1', session: 'chat-A', sites: ['a.test'], scope: 'task' });
  assert(r.until > Date.now());
  assert(await grants.allows('chat-A', 'a.test'));
  assert(!(await grants.allows('chat-B', 'a.test')));
});

test('control: bad grant messages are BAD_REQUEST', async () => {
  const { onControl } = setup();
  for (const m of [{ session: '', sites: ['a.test'], scope: 'task' }, { session: 'S', sites: [], scope: 'task' },
    { session: 'S', sites: 'a.test', scope: 'task' }, { session: 'S', sites: ['a.test'], scope: 'forever' }, { sites: ['a.test'], scope: 'task' }]) {
    await assertRejects(onControl({ type: 'grant', ...m }), 'BAD_REQUEST');
  }
});

test('control: scheduled sessions cannot be granted access unless allowUnattended', async () => {
  const { area, grants, onControl } = setup();
  const msg = { type: 'grant', session: 'cron-nightly', sites: ['a.test'], scope: 'task' };
  await assertRejects(onControl(msg), 'DISABLED');
  assert(!(await grants.allows('cron-nightly', 'a.test')));
  await saveRules(area, { ...DEFAULT_RULES, allowUnattended: true });
  await onControl(msg);
  assert(await grants.allows('cron-nightly', 'a.test'));
});

test('control: policy.block adds a block entry and persists it; repeating is a no-op', async () => {
  const { area, onControl } = setup();
  assertEqual(await onControl({ type: 'policy.block', host: 'Bank.Test' }), { added: true });
  assertEqual(await onControl({ type: 'policy.block', host: 'bank.test' }), { added: false });
  assertEqual(new Policy(await loadRules(area)).access('https://www.bank.test/'), 'block');
});

test('control: concurrent policy.block calls both land', async () => {
  const { area, onControl } = setup();
  await Promise.all(['a.test', 'b.test', 'c.test'].map((host) => onControl({ type: 'policy.block', host })));
  const p = new Policy(await loadRules(area));
  for (const h of ['a.test', 'b.test', 'c.test']) assertEqual(p.access(`https://${h}/`), 'block');
});

test('control: policy.block rejects junk and cannot weaken anything', async () => {
  const { area, onControl } = setup();
  await assertRejects(onControl({ type: 'policy.block', host: 'a/b' }), 'BAD_REQUEST');
  await assertRejects(onControl({ type: 'policy.block' }), 'BAD_REQUEST');
  const before = JSON.stringify(await loadRules(area));
  for (const type of ['policy.remove', 'policy.set', 'policy.allow', 'rules.set', 'nope']) {
    await assertRejects(onControl({ type, host: 'localhost' }), 'BAD_REQUEST');
  }
  assertEqual(JSON.stringify(await loadRules(area)), before);
});

test('control: policy.status lists blocked, ask sites and live grants', async () => {
  const { onControl } = setup();
  await onControl({ type: 'policy.block', host: 'bank.test' });
  await onControl({ type: 'grant', session: 'S', sites: ['a.test'], scope: 'session' });
  const st = await onControl({ type: 'policy.status', id: 'r2' });
  assertEqual([st.askMode, st.siteMode, st.browserApproval, st.allowUnattended], ['always', 'blocklist', false, false]);
  assert(st.blocked.includes('bank.test') && st.blocked.includes('localhost'));
  assertEqual(st.ask, ['accounts.google.com']);
  assertEqual(st.grants.map((g) => [g.session, g.sites, g.scope]), [['S', ['a.test'], 'session']]);
  assert(typeof st.grants[0].until === 'number');
});

test('control: a scheduled task only gets "only this time" (scope task), even with allowUnattended', async () => {
  const { area, grants, onControl } = setup();
  await saveRules(area, { ...DEFAULT_RULES, allowUnattended: true });
  await assertRejects(onControl({ type: 'grant', session: 'cron-nightly', sites: ['a.test'], scope: 'session' }), 'BAD_REQUEST');
  assertEqual(await grants.active(), []);
  await onControl({ type: 'grant', session: 'cron-nightly', sites: ['a.test'], scope: 'task' });
  assertEqual((await grants.active()).map((g) => g.scope), ['task']);
});

// Hosts a grant may not name: a public suffix would cover every site under it.
export const BAD_GRANT_HOSTS = ['com', 'br', 'com.br', 'co.uk', 'gov.br', 'org.au', 'ac.jp', 'net.br', '*', '*.github.com',
  'git*.com', 'github.com:443', '[::1]', '192.168', '10', '0.1', '1.2.3', 'localhost', 'a..b', 'https://github.com', 'github.com/x'];
export const GOOD_GRANT_HOSTS = ['github.com', 'mail.google.com', 'example.co.uk', 'foo.com.br', 'a.test', 'x.io', '192.168.0.10', 'GitHub.com.'];

test('control: grant refuses public suffixes, wildcards, ports and IP ranges', async () => {
  const { grants, onControl } = setup();
  for (const h of BAD_GRANT_HOSTS) {
    await assertRejects(onControl({ type: 'grant', session: 'chat-A', sites: [h], scope: 'task' }), 'BAD_REQUEST');
    await assertRejects(onControl({ type: 'grant', session: 'chat-A', sites: ['ok.test', h], scope: 'task' }), 'BAD_REQUEST');
  }
  assertEqual(await grants.active(), []);
  for (const h of GOOD_GRANT_HOSTS) await onControl({ type: 'grant', session: 'chat-A', sites: [h], scope: 'task' });
  assert(await grants.allows('chat-A', 'www.github.com'));
  assert(!(await grants.allows('chat-A', 'bank.com.br')));
});

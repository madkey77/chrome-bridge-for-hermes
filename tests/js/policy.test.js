import { test, assert, assertEqual, assertRejects } from './harness.js';
import { makeFakeChrome, makeFakeStorage } from './fake_chrome.js';
import { CdpSessions } from '../../extension/lib/cdp.js';
import { Feedback } from '../../extension/lib/feedback.js';
import { createCommands, dispatch } from '../../extension/lib/commands.js';
import { DEFAULT_RULES, Policy, loadRules, saveRules } from '../../extension/lib/policy.js';
import { Grants } from '../../extension/lib/grants.js';

const policyWith = (over = {}) => new Policy({ ...DEFAULT_RULES, ...over });
const access = (url, over) => policyWith(over).access(url);

test('policy: defaults', () => {
  assertEqual(DEFAULT_RULES.askMode, 'always');
  assertEqual(DEFAULT_RULES.siteMode, 'blocklist');
  assertEqual(DEFAULT_RULES.browserApproval, false);
  assertEqual(DEFAULT_RULES.allowUnattended, false);
  assertEqual(DEFAULT_RULES.updateCheck, true);
  assertEqual(DEFAULT_RULES.sites.filter((s) => s.level === 'block').map((s) => s.host),
    ['web.telegram.org', 'web.whatsapp.com', 'discord.com', 'app.slack.com', 'teams.microsoft.com', 'teams.live.com',
      'teams.cloud.microsoft', 'chat.google.com', 'app.element.io', 'messages.google.com', 'localhost', '127.0.0.1', '[::1]']);
  // Gmail is not blocked by default (reading mail is a core use); setup suggests "ask" for it.
  assertEqual(access('https://mail.google.com/mail/u/0/'), 'allow');
  assertEqual(DEFAULT_RULES.sites.filter((s) => s.level === 'ask').map((s) => s.host), ['accounts.google.com']);
});

test('policy: block entries match subdomains, not look-alikes', () => {
  for (const url of ['https://web.telegram.org/k/', 'https://a.b.web.whatsapp.com/', 'http://localhost:3000/',
    'http://127.0.0.1/', 'http://[::1]:8080/', 'https://WEB.TELEGRAM.ORG./x']) assertEqual(access(url), 'block', url);
  for (const url of ['https://notweb.telegram.org.evil.test/', 'https://xlocalhost/', 'https://example.test/'])
    assertEqual(access(url), 'allow', url);
});

test('policy: port-specific entries only match that port', () => {
  const rules = { sites: [{ host: 'vault.test', port: 8443, level: 'block' }] };
  assertEqual(access('https://vault.test:8443/#/x', rules), 'block');
  assertEqual(access('https://sub.vault.test:8443/', rules), 'block');
  assertEqual(access('https://vault.test/', rules), 'allow');
  assertEqual(access('https://vault.test:444/', rules), 'allow');
  assertEqual(access('https://vault.test:443/', { sites: [{ host: 'vault.test', port: 443, level: 'block' }] }), 'block');
});

test('policy: ask level and block wins over ask', () => {
  assertEqual(access('https://accounts.google.com/signin'), 'ask');
  assertEqual(access('https://x.accounts.google.com/'), 'ask');
  const both = { sites: [{ host: 'a.test', level: 'ask' }, { host: 'a.test', level: 'block' }] };
  assertEqual(access('https://a.test/', both), 'block');
});

test('policy: non-http(s) and malformed URLs are blocked, about:blank allowed', () => {
  for (const url of ['file:///C:/x', 'view-source:https://ok.test/', 'chrome://settings', 'javascript:alert(1)',
    'data:text/html,x', 'chrome-extension://abc/popup.html', null, undefined, 5, '', 'not a url']) assertEqual(access(url), 'block', String(url));
  assertEqual(access('about:blank'), 'allow');
  assertEqual(access(' ABOUT:BLANK '), 'allow');
});

test('policy: loopback and unspecified addresses are blocked in every spelling', () => {
  const urls = ['http://127.0.0.2/', 'http://127.255.255.254:8080/', 'http://127.1/', 'http://2130706433/', 'http://0x7f.0.0.1/',
    'http://0.0.0.0:3000/', 'http://0.1.2.3/', 'http://[::1]/', 'http://[::]:80/', 'http://[0:0:0:0:0:0:0:1]/',
    'http://[::ffff:127.0.0.1]:8080/', 'http://[::ffff:7f00:1]/', 'http://[::ffff:127.9.9.9]/', 'http://[::ffff:0.0.0.0]/',
    'http://[::127.0.0.1]/', 'http://[0:0:0:0:0:ffff:7f00:1]/'];
  for (const u of urls) assertEqual(access(u, { sites: [] }), 'block', u);
  // the real URL class serializes these, so the check sees what Chrome sees
  assert(new URL('http://[::ffff:127.0.0.1]:8080/').hostname === '[::ffff:7f00:1]');
  for (const u of ['http://128.0.0.1/', 'http://126.255.255.255/', 'http://1.2.3.4/', 'http://[::ffff:8.8.8.8]/', 'http://[2001:db8::1]/',
    'https://127.example.test/']) assertEqual(access(u, { sites: [] }), 'allow', u);
});

test('policy: allowlist mode blocks unlisted', () => {
  const over = { siteMode: 'allowlist', allowlist: [{ host: 'docs.test' }, { host: 'app.test', port: 8080 }] };
  assertEqual(access('https://docs.test/', over), 'allow');
  assertEqual(access('https://a.docs.test/', over), 'allow');
  assertEqual(access('https://other.test/', over), 'block');
  assertEqual(access('https://app.test:8080/', over), 'allow');
  assertEqual(access('https://app.test/', over), 'block');
  assertEqual(access('about:blank', over), 'allow');
  // block entries still win, ask entries still ask
  const mixed = { ...over, sites: [{ host: 'docs.test', level: 'ask' }, { host: 'a.docs.test', level: 'block' }] };
  assertEqual(access('https://docs.test/', mixed), 'ask');
  assertEqual(access('https://a.docs.test/', mixed), 'block');
});

test('policy: webstore always blocked even if allowlisted', () => {
  const over = { siteMode: 'allowlist', allowlist: [{ host: 'google.com' }, { host: 'chromewebstore.google.com' }, { host: 'chrome.google.com' }] };
  assertEqual(access('https://chromewebstore.google.com/detail/x', over), 'block');
  assertEqual(access('https://chrome.google.com/webstore/category/extensions', over), 'block');
  assertEqual(access('https://chrome.google.com/other', over), 'allow');
  assertEqual(access('https://chromewebstore.google.com/', { sites: [] }), 'block');
});

test('policy: addBlock is idempotent and lowercases', () => {
  const p = policyWith();
  const before = p.rules.sites.length;
  assertEqual(p.addBlock('Bank.Example.TEST'), true);
  assertEqual(p.addBlock('bank.example.test'), false);
  assertEqual(p.addBlock('*.bank.example.test.'), false);
  assertEqual(p.rules.sites.length, before + 1);
  assertEqual(p.access('https://www.bank.example.test/'), 'block');
  assertEqual(p.addBlock('shop.test:8443'), true);
  assertEqual(p.access('https://shop.test:8443/'), 'block');
  assertEqual(p.access('https://shop.test/'), 'allow');
});

test('policy: addBlock rejects junk and does not touch DEFAULT_RULES', () => {
  const p = policyWith();
  for (const bad of ['', '  ', 'a/b', 'has space', 5, null, 'x.test:notaport']) {
    let threw = false;
    try { p.addBlock(bad); } catch { threw = true; }
    assert(threw, String(bad));
  }
  p.addBlock('mine.test');
  assert(!DEFAULT_RULES.sites.some((s) => s.host === 'mine.test'));
  assert(!new Policy(DEFAULT_RULES).rules.sites.some((s) => s.host === 'mine.test'));
});

test('policy: siteKey is the hostname', () => {
  const p = policyWith();
  assertEqual(p.siteKey('https://WWW.Example.test:8443/a?b#c'), 'www.example.test');
  assertEqual(p.siteKey('about:blank'), null);
  assertEqual(p.siteKey('chrome://x'), null);
  assertEqual(p.siteKey(null), null);
});

test('policy: loadRules/saveRules round trip; garbage falls back to strict defaults', async () => {
  const area = makeFakeStorage();
  assertEqual(await loadRules(area), DEFAULT_RULES);
  const p = policyWith();
  p.addBlock('saved.test');
  await saveRules(area, p.rules);
  assertEqual(new Policy(await loadRules(area)).access('https://saved.test/'), 'block');
  await area.set({ rules: { askMode: 'sometimes', siteMode: 7, sites: 'x', browserApproval: 'yes', allowlist: [{ host: 5 }] } });
  assertEqual(await loadRules(area), DEFAULT_RULES);
  await area.set({ rules: 'nope' });
  assertEqual(await loadRules(area), DEFAULT_RULES);
});

// ---- dispatch ---------------------------------------------------------------------------

function setup(rulesOver = {}) {
  const c = makeFakeChrome();
  const cdp = new CdpSessions(c.debugger);
  const feedback = new Feedback({ chrome: c, cdp, storage: c.storage.local });
  const commands = createCommands({ chrome: c, cdp, feedback });
  const policy = policyWith({ askMode: 'never', ...rulesOver }); // grants: see grants.test.js
  const ctx = { chrome: c, policy, grants: new Grants(makeFakeStorage()), session: 'S' };
  const run = (cmd, args) => dispatch(commands, feedback, cmd, args, ctx);
  const calls = (m) => c.cdpCalls.filter((x) => x.method === m);
  return { c, cdp, feedback, commands, policy, run, calls };
}

test('policy: rules have no remove entry point', () => {
  const { commands } = setup();
  for (const name of ['policy.remove', 'policy.set', 'policy.unblock', 'policy.block', 'policy.allow']) {
    assert(!Object.prototype.hasOwnProperty.call(commands, name), name);
  }
  for (const m of Object.getOwnPropertyNames(Policy.prototype)) {
    assert(!/^(remove|delete|unblock|set|clear)/i.test(m), m);
  }
});

test('policy: commands on a blocked tab are refused before reaching the page', async () => {
  const { c, run, calls } = setup();
  c.addTab({ id: 7, url: 'https://web.telegram.org/k/', active: true });
  for (const [cmd, args] of [['page.read', { tabId: 7 }], ['page.screenshot', { tabId: 7 }], ['page.click', { tabId: 7, selector: 'a' }],
    ['page.type', { tabId: 7, text: 'x' }], ['page.wait', { tabId: 7, text: 'x' }], ['tabs.close', { tabId: 7 }],
    ['page.navigate', { tabId: 7, action: 'reload' }], ['page.read', {}]]) {
    await assertRejects(run(cmd, args), 'BLOCKED_SITE');
  }
  assertEqual(c.cdpCalls.length, 0);
  assert(c.tabsState.has(7));
  assertEqual(calls('Runtime.evaluate').length, 0);
});

test('policy: opening or navigating to a blocked URL is refused', async () => {
  const { c, run } = setup();
  c.addTab({ id: 7, url: 'https://ok.test/', active: true });
  await assertRejects(run('tabs.open', { url: 'https://x.web.whatsapp.com/' }), 'BLOCKED_SITE');
  await assertRejects(run('tabs.open', { url: 'file:///C:/Users' }), 'BLOCKED_SITE');
  await assertRejects(run('page.navigate', { tabId: 7, url: 'http://localhost:8080/' }), 'BLOCKED_SITE');
  await assertRejects(run('tabs.open', { url: 5 }), 'BLOCKED_SITE');
  assertEqual(c.tabsState.size, 1);
  assertEqual(c.cdpCalls.length, 0);
});

test('policy: unknown tab is TAB_NOT_FOUND, bad tabId is BAD_REQUEST', async () => {
  const { run } = setup();
  await assertRejects(run('page.read', { tabId: 99 }), 'TAB_NOT_FOUND');
  await assertRejects(run('page.read', { tabId: '7' }), 'BAD_REQUEST');
});

test('policy: ask site is refused with the site named', async () => {
  const { c, run } = setup();
  c.addTab({ id: 7, url: 'https://accounts.google.com/signin', active: true });
  try {
    await run('page.read', { tabId: 7 });
    throw new Error('should have been refused');
  } catch (e) {
    assertEqual(e.code, 'APPROVAL_REQUIRED');
    assert(e.message.includes('accounts.google.com'), e.message);
  }
});

test('policy: tabs.list redacts blocked and ask tabs', async () => {
  const { c, run } = setup();
  c.addTab({ id: 1, url: 'https://ok.test/page', title: 'OK' });
  c.addTab({ id: 2, url: 'https://web.telegram.org/k/#@someone', title: 'Chat with X' });
  c.addTab({ id: 3, url: 'https://accounts.google.com/signin?x=1', title: 'Sign in' });
  const { tabs } = await run('tabs.list', {});
  assertEqual(tabs[0].title, 'OK');
  assertEqual(tabs[0].url, 'https://ok.test/page');
  assertEqual([tabs[1].url, tabs[1].title, tabs[1].blocked], ['https://web.telegram.org/', '[blocked]', true]);
  assertEqual([tabs[2].url, tabs[2].title, tabs[2].approvalRequired, tabs[2].site],
    ['https://accounts.google.com/', '[approval required]', true, 'accounts.google.com']);
});

test('policy: result dropped when tab redirects to unapproved site', async () => {
  const { c, run } = setup();
  c.addTab({ id: 7, url: 'https://ok.test/', active: true });
  c.cdpHandlers['Runtime.evaluate'] = () => {
    c.tabsState.get(7).url = 'https://web.telegram.org/k/'; // redirect while the page is being read
    return { result: { value: 'secret text' } };
  };
  try {
    await run('page.read', { tabId: 7 });
    throw new Error('result should have been dropped');
  } catch (e) {
    assertEqual(e.code, 'BLOCKED_SITE');
    assert(!JSON.stringify(e).includes('secret') && !e.message.includes('secret'));
  }
});

test('policy: screenshot dropped when tab moves to an ask site', async () => {
  const { c, run } = setup();
  c.addTab({ id: 7, url: 'https://ok.test/', active: true });
  c.cdpHandlers['Runtime.evaluate'] = () => ({ result: { value: { w: 100, h: 100, dpr: 1, x: 0, y: 0 } } });
  c.cdpHandlers['Page.captureScreenshot'] = () => {
    c.tabsState.get(7).url = 'https://accounts.google.com/';
    return { data: 'AAAA' };
  };
  try {
    await run('page.screenshot', { tabId: 7 });
    throw new Error('result should have been dropped');
  } catch (e) {
    assertEqual(e.code, 'APPROVAL_REQUIRED');
    assert(e.message.includes('accounts.google.com'), e.message);
  }
});

test('policy: a pending navigation to a blocked site counts too', async () => {
  const { c, run } = setup();
  c.addTab({ id: 7, url: 'https://ok.test/', pendingUrl: 'http://localhost:9/', active: true });
  await assertRejects(run('page.read', { tabId: 7 }), 'BLOCKED_SITE');
});

test('policy: tabs.open landing on a blocked site returns a redacted url', async () => {
  const { c, run } = setup();
  const create = c.tabs.create;
  c.tabs.create = async (o) => {
    const t = await create({ ...o, url: 'https://ok.test/' });
    c.tabsState.get(t.id).url = 'https://web.telegram.org/k/?secret=1'; // server-side redirect
    return t;
  };
  const r = await run('tabs.open', { url: 'https://ok.test/' });
  assertEqual(r.url, 'https://web.telegram.org/');
  assertEqual(r.blocked, true);
});

test('policy: allowed sites work as before', async () => {
  const { c, run } = setup();
  c.addTab({ id: 7, url: 'https://ok.test/', active: true });
  c.cdpHandlers['Runtime.evaluate'] = () => ({ result: { value: 'hello' } });
  const r = await run('page.read', {});
  assertEqual(r.content, 'hello');
  assertEqual(r.tabId, 7);
});

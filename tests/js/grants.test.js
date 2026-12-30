import { test, assert, assertEqual, assertRejects } from './harness.js';
import { makeFakeChrome, makeFakeStorage } from './fake_chrome.js';
import { CdpSessions } from '../../extension/lib/cdp.js';
import { Feedback } from '../../extension/lib/feedback.js';
import { createCommands, dispatch } from '../../extension/lib/commands.js';
import { Policy } from '../../extension/lib/policy.js';
import { Grants, TASK_IDLE_MS, TASK_CAP_MS, SESSION_CAP_MS } from '../../extension/lib/grants.js';
import { DEFAULT_RULES, saveRules, loadRules } from '../../extension/lib/policy.js';
import { createControl } from '../../extension/lib/control.js';
import { Approvals, APPROVAL_TIMEOUT_MS } from '../../extension/lib/approvals.js';

const MIN = 60 * 1000;
function clockAt() {
  const c = { t: 1_000_000, now: () => c.t, advance(ms) { c.t += ms; } };
  return c;
}
function newGrants() {
  const clock = clockAt();
  const area = makeFakeStorage();
  return { clock, area, grants: new Grants(area, clock.now) };
}

test('grants: a grant is per session', async () => {
  const { grants } = newGrants();
  await grants.grant('chat-A', ['a.test'], 'task');
  assert(await grants.allows('chat-A', 'a.test'));
  assert(!(await grants.allows('chat-B', 'a.test')));
  assert(!(await grants.allows('cron-1', 'a.test')));
  assert(!(await grants.allows('chat-A', 'b.test')));
  assert(!(await grants.allows('', 'a.test')));
});

test('grants: a grant covers subdomains of the listed host only', async () => {
  const { grants } = newGrants();
  await grants.grant('S', ['a.test'], 'task');
  assert(await grants.allows('S', 'www.a.test'));
  assert(!(await grants.allows('S', 'nota.test')));
  assert(!(await grants.allows('S', 'a.test.evil.test')));
});

test('grants: task grant lapses after 20 min idle and use keeps it alive', async () => {
  const { clock, grants } = newGrants();
  await grants.grant('S', ['a.test'], 'task');
  clock.advance(TASK_IDLE_MS - MIN);
  assert(await grants.allows('S', 'a.test'));
  await grants.touch('S');
  clock.advance(TASK_IDLE_MS - MIN);
  assert(await grants.allows('S', 'a.test'), 'touch renewed it');
  clock.advance(2 * MIN);
  assert(!(await grants.allows('S', 'a.test')), 'idle for more than 20 min');
});

test('grants: task grant hard cap 4h', async () => {
  const { clock, grants } = newGrants();
  await grants.grant('S', ['a.test'], 'task');
  for (let i = 0; i < 23; i++) { clock.advance(10 * MIN); await grants.touch('S'); } // 230 min of steady use
  assert(await grants.allows('S', 'a.test'));
  clock.advance(10 * MIN);
  await grants.touch('S');
  assert(!(await grants.allows('S', 'a.test')), 'kept alive by use but past 4h');
  assertEqual(await grants.active(), []);
});

test('grants: session grant 24h cap, not renewed by use', async () => {
  const { clock, grants } = newGrants();
  await grants.grant('S', ['a.test'], 'session');
  clock.advance(SESSION_CAP_MS - MIN);
  await grants.touch('S');
  assert(await grants.allows('S', 'a.test'));
  clock.advance(2 * MIN);
  assert(!(await grants.allows('S', 'a.test')));
});

test('grants: active lists id, session, sites, scope and until', async () => {
  const { clock, grants } = newGrants();
  await grants.grant('S', ['A.test', 'b.test.'], 'task'); // '*.b.test' is refused now (hosts.js)
  await grants.grant('T', ['c.test'], 'session');
  const act = await grants.active();
  assert(act.every((g) => /^[0-9a-f]{24}$/.test(g.id)) && act[0].id !== act[1].id, 'each record has its own id');
  assertEqual(act.map(({ id, ...g }) => g), [
    { session: 'S', sites: ['a.test', 'b.test'], scope: 'task', until: clock.t + TASK_IDLE_MS },
    { session: 'T', sites: ['c.test'], scope: 'session', until: clock.t + SESSION_CAP_MS },
  ]);
});

test('grants: a new grant adds to earlier ones and each record expires on its own', async () => {
  const { clock, grants } = newGrants();
  await grants.grant('S', ['a.test'], 'task');
  clock.advance(15 * MIN);
  await grants.grant('S', ['b.test'], 'task'); // a new site mid-task: a.test must stay allowed
  assert(await grants.allows('S', 'a.test'));
  assert(await grants.allows('S', 'b.test'));
  assertEqual((await grants.active()).length, 2);
  clock.advance(6 * MIN); // a.test idle for 21 min, b.test for 6
  assert(!(await grants.allows('S', 'a.test')));
  assert(await grants.allows('S', 'b.test'));
});

test('grants: a newer grant covering the same sites supersedes the older record', async () => {
  const { grants } = newGrants();
  await grants.grant('S', ['a.test', 'b.test'], 'task');
  await grants.grant('S', ['a.test'], 'task');
  assertEqual((await grants.active()).length, 2); // b.test is not covered by the newer one
  await grants.grant('S', ['a.test', 'b.test', 'c.test'], 'task');
  assertEqual((await grants.active()).length, 1);
});

test('grants: survive worker restart', async () => {
  const { clock, area, grants } = newGrants();
  await grants.grant('S', ['a.test'], 'session');
  const reborn = new Grants(area, clock.now); // a new worker over the same storage.session
  assert(await reborn.allows('S', 'a.test'));
  assertEqual((await reborn.active()).length, 1);
});

test('grants: ask site never accepts session scope', async () => {
  const { grants } = newGrants();
  await grants.grant('S', ['accounts.test'], 'session');
  assert(await grants.allows('S', 'accounts.test'));
  assert(!(await grants.allows('S', 'accounts.test', 'task')));
  await grants.grant('S', ['accounts.test'], 'task');
  assert(await grants.allows('S', 'accounts.test', 'task'));
  assert(!(await grants.allows('S', 'sub.accounts.test', 'task')), 'ask sites need the exact host');
});

test('grants: bad input is refused', async () => {
  const { grants } = newGrants();
  for (const [s, sites, sc] of [['', ['a.test'], 'task'], ['S', [], 'task'], ['S', 'a.test', 'task'], ['S', [5], 'task'], ['S', ['a.test'], 'forever']]) {
    let threw = false;
    try { await grants.grant(s, sites, sc); } catch { threw = true; }
    assert(threw, JSON.stringify([s, sites, sc]));
  }
});

// ---- enforced in dispatch ---------------------------------------------------------------

function setup(rules = {}, session = 'chat-A') {
  const c = makeFakeChrome();
  const cdp = new CdpSessions(c.debugger);
  const feedback = new Feedback({ chrome: c, cdp, storage: c.storage.local });
  const commands = createCommands({ chrome: c, cdp, feedback });
  const clock = clockAt();
  const grants = new Grants(makeFakeStorage(), clock.now);
  const policy = new Policy({ sites: [{ host: 'accounts.test', level: 'ask' }, { host: 'blocked.test', level: 'block' }], ...rules });
  const run = (cmd, args, sess = session) => dispatch(commands, feedback, cmd, args, { chrome: c, policy, grants, session: sess });
  c.cdpHandlers['Runtime.evaluate'] = () => ({ result: { value: 'page text' } });
  return { c, grants, policy, run, clock };
}

async function refusal(promise) {
  try { await promise; } catch (e) { return e; }
  throw new Error('should have been refused');
}

test('commands: approval required names the site', async () => {
  const { c, run } = setup();
  c.addTab({ id: 7, url: 'https://www.example.test/x', active: true });
  const e = await refusal(run('page.read', { tabId: 7 }));
  assertEqual(e.code, 'APPROVAL_REQUIRED');
  assertEqual(e.message, 'approval required: {"site":"www.example.test"}');
  assertEqual(c.cdpCalls.length, 0);
  const o = await refusal(run('tabs.open', { url: 'https://other.test/' }));
  assertEqual(o.message, 'approval required: {"site":"other.test"}');
  assertEqual(c.tabsState.size, 1);
});

test('commands: a grant for the site lets the session read it, another session still cannot', async () => {
  const { c, grants, run } = setup();
  c.addTab({ id: 7, url: 'https://www.example.test/x', active: true });
  await grants.grant('chat-A', ['example.test'], 'session');
  assertEqual((await run('page.read', { tabId: 7 })).content, 'page text');
  assertEqual((await refusal(run('page.read', { tabId: 7 }, 'chat-B'))).code, 'APPROVAL_REQUIRED');
  assertEqual((await refusal(run('page.read', { tabId: 7 }, 'cron-nightly'))).code, 'DISABLED');
});

test('commands: askMode actions lets reads through, not actions', async () => {
  const { c, run } = setup({ askMode: 'actions' });
  c.addTab({ id: 7, url: 'https://www.example.test/', active: true });
  assertEqual((await run('page.read', { tabId: 7 })).content, 'page text');
  assertEqual((await run('tabs.list', {})).tabs.length, 1);
  assertEqual((await refusal(run('page.click', { tabId: 7, x: 1, y: 1 }))).code, 'APPROVAL_REQUIRED');
  assertEqual((await refusal(run('tabs.open', { url: 'https://x.test/' }))).code, 'APPROVAL_REQUIRED');
});

test('commands: askMode never still applies block, ask and the fixed locks', async () => {
  const { c, run } = setup({ askMode: 'never' });
  c.addTab({ id: 7, url: 'https://www.example.test/', active: true });
  c.addTab({ id: 8, url: 'https://accounts.test/', active: false });
  assertEqual((await run('page.click', { tabId: 7, x: 1, y: 1 })).x, 1);
  assertEqual((await refusal(run('page.read', { tabId: 8 }))).code, 'APPROVAL_REQUIRED');
  assertEqual((await refusal(run('tabs.open', { url: 'https://blocked.test/' }))).code, 'BLOCKED_SITE');
  assertEqual((await refusal(run('tabs.open', { url: 'chrome://settings' }))).code, 'BLOCKED_SITE');
});

test('commands: ask site needs a task grant naming it; a session grant is not enough', async () => {
  const { c, grants, run } = setup({ askMode: 'never' });
  c.addTab({ id: 8, url: 'https://accounts.test/', active: true });
  await grants.grant('chat-A', ['accounts.test'], 'session');
  assertEqual((await refusal(run('page.read', { tabId: 8 }))).code, 'APPROVAL_REQUIRED');
  await grants.grant('chat-A', ['accounts.test'], 'task');
  assertEqual((await run('page.read', { tabId: 8 })).content, 'page text');
  assertEqual((await refusal(run('page.read', { tabId: 8 }, 'chat-B'))).code, 'APPROVAL_REQUIRED');
});

test('commands: redirect mid-task outside the grant drops the result and names the new domain', async () => {
  const { c, grants, run } = setup();
  c.addTab({ id: 7, url: 'https://ok.test/', active: true });
  await grants.grant('chat-A', ['ok.test'], 'task');
  c.cdpHandlers['Runtime.evaluate'] = () => {
    c.tabsState.get(7).url = 'https://elsewhere.test/login';
    return { result: { value: 'secret text' } };
  };
  const e = await refusal(run('page.read', { tabId: 7 }));
  assertEqual(e.code, 'APPROVAL_REQUIRED');
  assertEqual(e.message, 'approval required: {"site":"elsewhere.test"}');
  assert(!JSON.stringify(e).includes('secret'));
  // the next command on that tab is refused too
  assertEqual((await refusal(run('page.read', { tabId: 7 }))).message, 'approval required: {"site":"elsewhere.test"}');
});

test('commands: a grant is renewed by use and lapses when idle', async () => {
  const { c, grants, run, clock } = setup();
  c.addTab({ id: 7, url: 'https://ok.test/', active: true });
  await grants.grant('chat-A', ['ok.test'], 'task');
  clock.advance(15 * MIN);
  await run('page.read', { tabId: 7 });
  clock.advance(15 * MIN);
  await run('page.read', { tabId: 7 });
  clock.advance(21 * MIN);
  assertEqual((await refusal(run('page.read', { tabId: 7 }))).code, 'APPROVAL_REQUIRED');
});

test('commands: scheduled sessions get DISABLED in every askMode unless allowUnattended', async () => {
  for (const askMode of ['never', 'actions', 'always']) {
    const off = setup({ askMode });
    off.c.addTab({ id: 7, url: 'https://ok.test/', active: true });
    await off.grants.grant('cron-nightly', ['ok.test'], 'session');
    for (const [cmd, args] of [['page.read', { tabId: 7 }], ['page.click', { tabId: 7, x: 1, y: 1 }], ['tabs.open', { url: 'https://ok.test/' }]]) {
      const e = await refusal(off.run(cmd, args, 'cron-nightly'));
      assertEqual(e.code, 'DISABLED', askMode + ' ' + cmd);
      assert(e.message.includes('scheduled'), e.message);
    }
    assertEqual(off.c.cdpCalls.length, 0);
  }
  const on = setup({ allowUnattended: true });
  on.c.addTab({ id: 7, url: 'https://ok.test/', active: true });
  await on.grants.grant('cron-nightly', ['ok.test'], 'session');
  assertEqual((await on.run('page.read', { tabId: 7 }, 'cron-nightly')).content, 'page text');
  const never = setup({ allowUnattended: true, askMode: 'never' });
  never.c.addTab({ id: 7, url: 'https://ok.test/', active: true });
  assertEqual((await never.run('page.read', { tabId: 7 }, 'cron-nightly')).content, 'page text');
});

test('commands: a session id is required', async () => {
  const { c, run } = setup({ askMode: 'never' });
  c.addTab({ id: 7, url: 'https://ok.test/', active: true });
  await assertRejects(run('page.read', { tabId: 7 }, null), 'BAD_REQUEST');
  await assertRejects(run('tabs.list', {}, ''), 'BAD_REQUEST');
  await assertRejects(run('tabs.list', {}, 5), 'BAD_REQUEST');
});

test('commands: tabs.list shows an ask tab only to a session with a task grant', async () => {
  const { c, grants, run } = setup();
  c.addTab({ id: 8, url: 'https://accounts.test/signin?x=1', title: 'Sign in', active: true });
  assertEqual((await run('tabs.list', {})).tabs[0].title, '[approval required]');
  await grants.grant('chat-A', ['accounts.test'], 'task');
  assertEqual((await run('tabs.list', {})).tabs[0].title, 'Sign in');
  assertEqual((await run('tabs.list', {}, 'chat-B')).tabs[0].title, '[approval required]');
});

test('commands: tabs.list redacts allowed tabs the session has no grant for under askMode always', async () => {
  const { c, grants, run } = setup();
  c.addTab({ id: 1, url: 'https://www.example.test/inbox?x=1', title: 'Inbox', active: true });
  await grants.grant('chat-A', ['example.test'], 'task');
  const full = (await run('tabs.list', {})).tabs[0];
  assertEqual([full.url, full.title, full.approvalRequired], ['https://www.example.test/inbox?x=1', 'Inbox', undefined]);
  for (const other of ['chat-B', 'cron-nightly']) {
    const t = (await run('tabs.list', {}, other)).tabs[0];
    assertEqual([t.url, t.title, t.approvalRequired, t.site, t.tabId, t.hermes],
      ['https://www.example.test/', '[approval required]', true, 'www.example.test', 1, false], other);
  }
});

test('commands: tabs.list shows allowed tabs under askMode actions and never, except to scheduled sessions', async () => {
  for (const askMode of ['actions', 'never']) {
    const { c, run } = setup({ askMode });
    c.addTab({ id: 1, url: 'https://www.example.test/inbox', title: 'Inbox', active: true });
    assertEqual((await run('tabs.list', {}, 'chat-B')).tabs[0].title, 'Inbox');
    assertEqual((await run('tabs.list', {}, 'cron-nightly')).tabs[0].title, '[approval required]');
  }
});


// ---- approve in Chrome (Task 8) ---------------------------------------------------------------

function fakeTimers() {
  const t = { list: [], set(fn, ms) { const h = { fn, ms, live: true }; t.list.push(h); return h; }, clear(h) { if (h) h.live = false; },
    fire() { for (const h of t.list.splice(0)) if (h.live) h.fn(); } };
  return t;
}

async function approvalSetup(over = {}) {
  const clock = clockAt();
  const area = makeFakeStorage();
  await saveRules(area, { ...DEFAULT_RULES, browserApproval: true, ...over });
  const grants = new Grants(makeFakeStorage(), clock.now);
  const ui = { opened: [], closed: [], notified: [], cleared: [], nextWindow: 70,
    async open(id) { ui.opened.push(id); return ui.nextWindow++; },
    async close(wid) { ui.closed.push(wid); },
    async notify(id, info) { ui.notified.push({ id, info }); },
    async clearNotice(id) { ui.cleared.push(id); } };
  const timers = fakeTimers();
  const approvals = new Approvals({ grants, rules: () => loadRules(area), ui, timers, clock: clock.now });
  const onControl = createControl({ area, grants, approvals });
  return { clock, area, grants, ui, timers, approvals, onControl };
}
const ASK = { type: 'approval.ask', id: 'r1', session: 'chat-A', sites: ['a.test', 'b.test'], plan: 'Read the inbox on a.test.' };
const settle = () => new Promise((r) => setTimeout(r, 0));
async function opened(s) { for (let i = 0; i < 50 && !s.ui.opened.length; i++) await settle(); return s.ui.opened[s.ui.opened.length - 1]; }

test('approvals: grant from bridge ignored when browser approval on', async () => {
  const { grants, onControl } = await approvalSetup();
  await assertRejects(onControl({ type: 'grant', session: 'chat-A', sites: ['a.test'], scope: 'session' }), 'BROWSER_APPROVAL_ON');
  assert(!(await grants.allows('chat-A', 'a.test')));
  assertEqual(await grants.active(), []);
});

test('approvals: approval window answer creates grant', async () => {
  const s = await approvalSetup();
  const pending = s.onControl(ASK);
  const id = await opened(s);
  assert(/^[0-9a-f]{32}$/.test(id), 'unguessable id');
  assertEqual(s.ui.notified.length, 1);
  // The window shows the session, its sites and its plan.
  const d = s.approvals.details(id, 70);
  assertEqual([d.session, d.plan, d.sites.map((x) => x.host), d.sessionAllowed], ['chat-A', ASK.plan, ['a.test', 'b.test'], true]);
  assertEqual(s.approvals.details(id, 99), null); // another window cannot read it
  // Only the window that was opened for it can answer.
  await assertRejects(s.approvals.answer(id, 99, 'session'), 'BAD_REQUEST');
  await assertRejects(s.approvals.answer('nope', 70, 'session'), 'BAD_REQUEST');
  await assertRejects(s.approvals.answer(id, 70, 'forever'), 'BAD_REQUEST');
  await s.approvals.answer(id, 70, 'session');
  const r = await pending;
  assertEqual(r.granted, 'session');
  assert(r.until > s.clock.now());
  assert(await s.grants.allows('chat-A', 'a.test'));
  assert(!(await s.grants.allows('chat-B', 'a.test')));
  assertEqual((await s.grants.active())[0].scope, 'session');
  assertEqual(s.ui.closed, [70]);
  assertEqual(s.ui.cleared, [id]);
  await assertRejects(s.approvals.answer(id, 70, 'task'), 'BAD_REQUEST'); // answered once only
});

test('approvals: only this time gives a task grant; ask sites never get this session', async () => {
  const s = await approvalSetup();
  const p1 = s.onControl({ ...ASK, sites: ['accounts.google.com'] });
  const id = await opened(s);
  assertEqual(s.approvals.details(id, 70).sessionAllowed, false);
  assertEqual(s.approvals.details(id, 70).sites[0].level, 'ask');
  await assertRejects(s.approvals.answer(id, 70, 'session'), 'BAD_REQUEST');
  await s.approvals.answer(id, 70, 'task');
  assertEqual((await p1).granted, 'task');
  assert(await s.grants.allows('chat-A', 'accounts.google.com', 'task'));
});

test('approvals: no answer in 5 min denies', async () => {
  assertEqual(APPROVAL_TIMEOUT_MS, 5 * 60 * 1000);
  const s = await approvalSetup();
  const pending = s.onControl(ASK);
  const id = await opened(s);
  assertEqual(s.timers.list[0].ms, APPROVAL_TIMEOUT_MS);
  s.timers.fire();
  await assertRejects(pending, 'DENIED');
  assertEqual(await s.grants.active(), []);
  assertEqual(s.ui.closed, [70]);
  await assertRejects(s.approvals.answer(id, 70, 'task'), 'BAD_REQUEST'); // too late
});

test('approvals: deny and closing the window deny', async () => {
  const s = await approvalSetup();
  const p1 = s.onControl(ASK);
  const id1 = await opened(s);
  await s.approvals.answer(id1, 70, 'deny');
  await assertRejects(p1, 'DENIED');
  const p2 = s.onControl(ASK);
  for (let i = 0; i < 50 && s.ui.opened.length < 2; i++) await settle();
  s.approvals.windowClosed(71);
  await assertRejects(p2, 'DENIED');
  assertEqual(await s.grants.active(), []);
});

test('approvals: refused when the mode is off, for scheduled tasks unless allowed, and when too many wait', async () => {
  const off = await approvalSetup({ browserApproval: false });
  await assertRejects(off.onControl(ASK), 'DISABLED');
  assertEqual(off.ui.opened, []);
  const cron = await approvalSetup();
  await assertRejects(cron.onControl({ ...ASK, session: 'cron-nightly' }), 'DISABLED');
  const s = await approvalSetup();
  for (const bad of [{ sites: [] }, { sites: ['a/b'] }, { plan: '' }, { plan: 'x'.repeat(3000) }, { session: '' }, { sites: ['a.test', 'b.test', 'c.test', 'd.test', 'e.test', 'f.test'] }]) {
    await assertRejects(s.onControl({ ...ASK, ...bad }), 'BAD_REQUEST');
  }
  const waiting = [s.onControl(ASK), s.onControl(ASK), s.onControl(ASK)];
  for (let i = 0; i < 50 && s.ui.opened.length < 3; i++) await settle();
  await assertRejects(s.onControl(ASK), 'BUSY');
  s.timers.fire();
  for (const w of waiting) await assertRejects(w, 'DENIED');
});

test('approvals: a scheduled task only gets "only this time", never "this session"', async () => {
  const s = await approvalSetup({ allowUnattended: true });
  const pending = s.onControl({ ...ASK, session: 'cron-nightly' });
  const id = await opened(s);
  assertEqual(s.approvals.details(id, 70).sessionAllowed, false);
  await assertRejects(s.approvals.answer(id, 70, 'session'), 'BAD_REQUEST');
  await s.approvals.answer(id, 70, 'task');
  assertEqual((await pending).granted, 'task');
  assertEqual((await s.grants.active()).map((g) => g.scope), ['task']);
});

test('grants: Grants.grant itself refuses a public suffix or a wildcard', async () => {
  const { grants } = newGrants();
  for (const h of ['com', 'com.br', 'co.uk', '*', '*.a.test', 'a.test:8080']) {
    let threw = false;
    try { await grants.grant('S', [h], 'task'); } catch { threw = true; }
    assert(threw, h);
  }
  assertEqual(await grants.active(), []);
});

test('approvals: a request naming a public suffix is refused before any window opens', async () => {
  const s = await approvalSetup();
  for (const h of ['com.br', 'co.uk', 'com', '*', '192.168']) {
    await assertRejects(s.onControl({ ...ASK, sites: [h] }), 'BAD_REQUEST');
  }
  assertEqual(s.ui.opened, []);
});

test('commands: back/forward to a blocked or ungranted history entry is refused before it loads', async () => {
  const { c, grants, run } = setup();
  c.addTab({ id: 7, url: 'https://ok.test/', active: true });
  await grants.grant('chat-A', ['ok.test'], 'task');
  const entries = [{ id: 1, url: 'https://blocked.test/inbox' }, { id: 2, url: 'https://ok.test/' }, { id: 3, url: 'https://other.test/' }];
  c.cdpHandlers['Page.getNavigationHistory'] = () => ({ currentIndex: 1, entries });
  const loads = () => c.cdpCalls.filter((x) => x.method === 'Page.navigateToHistoryEntry');
  assertEqual((await refusal(run('page.navigate', { tabId: 7, action: 'back' }))).code, 'BLOCKED_SITE');
  assertEqual((await refusal(run('page.navigate', { tabId: 7, action: 'forward' }))).code, 'APPROVAL_REQUIRED');
  assertEqual(loads().length, 0);
  // Granted: it goes ahead.
  await grants.grant('chat-A', ['other.test'], 'task');
  c.cdpHandlers['Page.navigateToHistoryEntry'] = () => {
    c.tabsState.get(7).url = 'https://other.test/';
    c.emitEvent(7, 'Page.frameNavigated', { frame: { id: 'f', url: 'https://other.test/' } });
    return {};
  };
  c.cdpHandlers['Runtime.evaluate'] = () => ({ result: { value: 'complete' } });
  assertEqual((await run('page.navigate', { tabId: 7, action: 'forward' })).url, 'https://other.test/');
  assertEqual(loads().length, 1);
});

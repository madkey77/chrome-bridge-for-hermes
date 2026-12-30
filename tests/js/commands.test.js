import { test, assert, assertEqual, assertRejects } from './harness.js';
import { makeFakeChrome } from './fake_chrome.js';
import { CdpSessions } from '../../extension/lib/cdp.js';
import { Feedback, HIDE_EXPR, SHOW_EXPR } from '../../extension/lib/feedback.js';
import { createCommands, dispatch, NAV_TIMEOUT_MS } from '../../extension/lib/commands.js';
import { Policy } from '../../extension/lib/policy.js';

function setup(opts = {}) {
  const c = makeFakeChrome();
  const cdp = new CdpSessions(c.debugger);
  const feedback = new Feedback({ chrome: c, cdp, storage: c.storage.local });
  const commands = createCommands({ chrome: c, cdp, feedback, ...opts });
  const tab = c.addTab({ id: 7, url: 'https://example.test/', title: 'Example', active: true });
  const ctx = { chrome: c, policy: new Policy({ askMode: 'never' }), session: 'S' }; // grants are covered in grants.test.js
  const run = (cmd, args) => dispatch(commands, feedback, cmd, args, ctx);
  const calls = (m) => c.cdpCalls.filter((x) => x.method === m);
  const val = (value) => () => ({ result: { value } });
  return { c, cdp, feedback, commands, tab, run, calls, val };
}

test('commands: tabs.list shape', async () => {
  const { c, run, feedback } = setup();
  const other = c.addTab({ id: 8, url: 'https://b.test/', title: 'B' });
  await feedback.addToGroup(other.id);
  const r = await run('tabs.list', {});
  assertEqual(r.tabs, [
    { tabId: 7, windowId: 1, url: 'https://example.test/', title: 'Example', active: true, hermes: false },
    { tabId: 8, windowId: 1, url: 'https://b.test/', title: 'B', active: false, hermes: true },
  ]);
});
test('commands: tabs.open groups the tab', async () => {
  const { c, run, feedback } = setup();
  const r = await run('tabs.open', { url: 'https://x.test/' });
  assertEqual(r.url, 'https://x.test/');
  assert(await feedback.isHermesTab(r.tabId));
  assertEqual([...c.groupsState.values()][0].title, 'Hermes');
});
test('commands: tabs.close', async () => {
  const { c, run } = setup();
  assertEqual(await run('tabs.close', { tabId: 7 }), { closed: true });
  assert(!c.tabsState.has(7));
  await assertRejects(run('tabs.close', { tabId: 7 }), 'TAB_NOT_FOUND');
});
test('commands: unknown -> UNKNOWN_COMMAND', async () => {
  const { run } = setup();
  await assertRejects(run('nope.nothing', {}), 'UNKNOWN_COMMAND');
  await assertRejects(run('constructor', {}), 'UNKNOWN_COMMAND');
});
test('commands: paused -> PAUSED', async () => {
  const { run, feedback } = setup();
  await feedback.pause();
  await assertRejects(run('tabs.list', {}), 'PAUSED');
});
test('commands: bad args -> BAD_REQUEST', async () => {
  const { run } = setup();
  await assertRejects(run('tabs.list', 'x'), 'BAD_REQUEST');
  await assertRejects(run('tabs.list', null), 'BAD_REQUEST');
  await assertRejects(run('tabs.open', {}), 'BAD_REQUEST');
  await assertRejects(run('page.type', {}), 'BAD_REQUEST');
});
test('commands: badge returns to connected after a command', async () => {
  const { c, run, feedback } = setup();
  await feedback.setState('connected');
  await run('tabs.list', {});
  assertEqual(c.badge.text, 'ON');
});
test('commands: page.click selector computes center', async () => {
  const { c, run, calls, val } = setup();
  c.cdpHandlers['Runtime.evaluate'] = val({ x: 10, y: 20 });
  const r = await run('page.click', { selector: '#go' });
  assertEqual(r, { x: 10, y: 20 });
  const ev = calls('Input.dispatchMouseEvent');
  assertEqual(ev.length, 3);
  assertEqual(ev.map((e) => e.params.type), ['mouseMoved', 'mousePressed', 'mouseReleased']);
  assert(ev.every((e) => e.params.x === 10 && e.params.y === 20));
  const exprs = calls('Runtime.evaluate').map((e) => e.params.expression).join('\n');
  assert(exprs.includes(JSON.stringify('#go')));
  assert(calls('Runtime.evaluate').some((e) => e.params.returnByValue === true));
});
test('commands: page.click x,y without selector', async () => {
  const { run, calls } = setup();
  assertEqual(await run('page.click', { x: 3, y: 4 }), { x: 3, y: 4 });
  assertEqual(calls('Input.dispatchMouseEvent').length, 3);
});
test('commands: page.click needs selector or coords', async () => {
  const { run } = setup();
  await assertRejects(run('page.click', {}), 'BAD_REQUEST');
});
test('commands: missing selector -> ELEMENT_NOT_FOUND', async () => {
  const { c, run, val } = setup();
  c.cdpHandlers['Runtime.evaluate'] = val(null);
  await assertRejects(run('page.click', { selector: '#nope' }), 'ELEMENT_NOT_FOUND');
  await assertRejects(run('page.read', { selector: '#nope' }), 'ELEMENT_NOT_FOUND');
});
test('commands: bad tabId -> TAB_NOT_FOUND', async () => {
  const { run } = setup();
  await assertRejects(run('page.read', { tabId: 4242 }), 'TAB_NOT_FOUND');
  await assertRejects(run('page.click', { tabId: 4242, x: 1, y: 1 }), 'TAB_NOT_FOUND');
});
test('commands: default target is the active tab', async () => {
  const { c, run, val } = setup();
  c.addTab({ id: 9, active: false });
  c.cdpHandlers['Runtime.evaluate'] = val('hello');
  const r = await run('page.read', {});
  assertEqual(r.tabId, 7);
  assertEqual(r.content, 'hello');
  assertEqual([r.format, r.url, r.title, r.truncated], ['text', 'https://example.test/', 'Example', false]);
});
test('commands: page.read truncates', async () => {
  const { c, run, val } = setup();
  c.cdpHandlers['Runtime.evaluate'] = val('abcdefghij');
  const r = await run('page.read', { maxChars: 5 });
  assertEqual([r.truncated, r.content], [true, 'abcde']);
  assertEqual(r.content.length, 5);
});
test('commands: page.read ax flattens tree', async () => {
  const { c, run } = setup();
  c.cdpHandlers['Accessibility.getFullAXTree'] = () => ({
    nodes: [
      { nodeId: '1', childIds: ['2', '3'], role: { value: 'RootWebArea' }, name: { value: 'Page' } },
      { nodeId: '2', parentId: '1', ignored: true, childIds: ['4'], role: { value: 'generic' } },
      { nodeId: '3', parentId: '1', childIds: [], role: { value: 'button' }, name: { value: 'Go' } },
      { nodeId: '4', parentId: '2', childIds: [], role: { value: 'link' }, name: { value: '' } },
    ],
  });
  const r = await run('page.read', { format: 'ax' });
  assertEqual(r.content, 'RootWebArea "Page"\n  link\n  button "Go"');
});
test('commands: page.read html', async () => {
  const { c, run, val } = setup();
  c.cdpHandlers['Runtime.evaluate'] = val('<p>x</p>');
  const r = await run('page.read', { format: 'html' });
  assertEqual([r.format, r.content], ['html', '<p>x</p>']);
  await assertRejects(run('page.read', { format: 'pdf' }), 'BAD_REQUEST');
});
test('commands: page.wait times out -> TIMEOUT', async () => {
  const { c, run, val } = setup();
  c.cdpHandlers['Runtime.evaluate'] = val(false);
  await assertRejects(run('page.wait', { selector: '#x', timeoutMs: 50 }), 'TIMEOUT');
});
test('commands: page.wait matches', async () => {
  const { c, run, val } = setup();
  c.cdpHandlers['Runtime.evaluate'] = val(true);
  const r = await run('page.wait', { text: 'hi', timeoutMs: 50 });
  assertEqual(r.matched, true);
  assert(typeof r.elapsedMs === 'number');
});
test('commands: page.wait needs a condition -> BAD_REQUEST', async () => {
  const { run } = setup();
  await assertRejects(run('page.wait', { timeoutMs: 50 }), 'BAD_REQUEST');
});
test('commands: page.type submit sends Enter', async () => {
  const { c, run, calls, val } = setup();
  c.cdpHandlers['Runtime.evaluate'] = val('ok');
  const r = await run('page.type', { selector: '#q', text: 'hello', clear: true, submit: true });
  assertEqual(r, { typed: 5 });
  assertEqual(calls('Input.insertText')[0].params, { text: 'hello' });
  const keys = calls('Input.dispatchKeyEvent');
  assertEqual(keys.map((k) => k.params.type), ['keyDown', 'keyUp']);
  assertEqual(keys[0].params, { type: 'keyDown', key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13, text: '\r' });
});
test('commands: page.type missing selector -> ELEMENT_NOT_FOUND', async () => {
  const { c, run, val } = setup();
  c.cdpHandlers['Runtime.evaluate'] = val(false);
  await assertRejects(run('page.type', { selector: '#q', text: 'x' }), 'ELEMENT_NOT_FOUND');
});
test('commands: page.type element that cannot take focus -> ELEMENT_NOT_FOUND, nothing typed', async () => {
  const { c, run, val, calls } = setup();
  c.cdpHandlers['Runtime.evaluate'] = val('nofocus');
  const p = run('page.type', { selector: '#wrapper', text: 'x', submit: true });
  await assertRejects(p, 'ELEMENT_NOT_FOUND');
  assertEqual(calls('Input.insertText').length, 0);
  assertEqual(calls('Input.dispatchKeyEvent').length, 0);
  const ex = calls('Runtime.evaluate').map((e) => e.params.expression).find((e) => e.includes('.focus()'));
  assert(ex.includes('document.activeElement'), 'snippet must verify focus');
});
test('commands: page.type clear on contenteditable does not wipe the DOM', async () => {
  const { c, run, val, calls } = setup();
  c.cdpHandlers['Runtime.evaluate'] = val('ok');
  await run('page.type', { text: 'x', clear: true });
  const ex = calls('Runtime.evaluate').map((e) => e.params.expression).find((e) => e.includes('isContentEditable'));
  assert(ex.includes('execCommand'), 'uses select-all + delete');
  assert(!ex.includes('textContent'), 'must not touch textContent');
});
test('commands: nav timeout stays below the bridge request timeout', () => {
  assert(NAV_TIMEOUT_MS <= 25000 && NAV_TIMEOUT_MS > 0, String(NAV_TIMEOUT_MS));
});
const METRICS = { w: 800, h: 600, dpr: 2 };
test('commands: page.screenshot captures in CSS px and reports size', async () => {
  const { c, run, calls, val } = setup();
  c.cdpHandlers['Runtime.evaluate'] = val(METRICS);
  c.cdpHandlers['Page.captureScreenshot'] = () => ({ data: 'AAAA' });
  const r = await run('page.screenshot', {});
  assertEqual(r, { mime: 'image/png', data: 'AAAA', width: 800, height: 600 });
  assertEqual(calls('Page.captureScreenshot')[0].params,
    { format: 'png', clip: { x: 0, y: 0, width: 800, height: 600, scale: 0.5 } });
});
test('commands: page.screenshot times out on an invisible tab -> CDP_ERROR', async () => {
  const { c, run, calls, val } = setup({ screenshotTimeoutMs: 40 });
  c.cdpHandlers['Runtime.evaluate'] = val(METRICS);
  c.cdpHandlers['Page.captureScreenshot'] = () => new Promise(() => {});
  let err;
  try { await run('page.screenshot', {}); } catch (e) { err = e; }
  assert(err && err.code === 'CDP_ERROR', String(err && err.code));
  assert(/visible/.test(err.message) && /activate/.test(err.message), err.message);
  assertEqual(c.badge.text, 'ON'); // dispatch finished cleanly
  assert(calls('Runtime.evaluate').length > 0);
});
test('commands: page.screenshot activate:true activates the tab first', async () => {
  const { c, run, val } = setup();
  c.addTab({ id: 9, active: false });
  c.cdpHandlers['Runtime.evaluate'] = val(METRICS);
  c.cdpHandlers['Page.captureScreenshot'] = () => ({ data: 'A' });
  await run('page.screenshot', { tabId: 9 });
  assertEqual(c.tabsState.get(9).active, false);
  await run('page.screenshot', { tabId: 9, activate: true });
  assertEqual(c.tabsState.get(9).active, true);
});
test('commands: page.screenshot hides overlay', async () => {
  const { c, run, val } = setup();
  c.cdpHandlers['Runtime.evaluate'] = val(METRICS);
  c.cdpHandlers['Page.captureScreenshot'] = () => ({ data: 'AAAA' });
  const r = await run('page.screenshot', {});
  assertEqual(r.data, 'AAAA');
  const seq = c.cdpCalls
    .map((x) => (x.method === 'Runtime.evaluate'
      ? (x.params.expression === HIDE_EXPR ? 'hide' : x.params.expression === SHOW_EXPR ? 'show' : null)
      : x.method === 'Page.captureScreenshot' ? 'capture' : null))
    .filter(Boolean);
  assertEqual(seq, ['hide', 'capture', 'show']);
});
test('commands: page.screenshot jpeg', async () => {
  const { c, run, calls } = setup();
  c.cdpHandlers['Runtime.evaluate'] = () => ({ result: { value: { w: 100, h: 50, dpr: 1 } } });
  c.cdpHandlers['Page.captureScreenshot'] = () => ({ data: 'B' });
  const r = await run('page.screenshot', { format: 'jpeg', quality: 50 });
  assertEqual(r.mime, 'image/jpeg');
  assertEqual(calls('Page.captureScreenshot')[0].params,
    { format: 'jpeg', clip: { x: 0, y: 0, width: 100, height: 50, scale: 1 }, quality: 50 });
});
const NAVIGATED = { frame: { id: 'f' } };
test('commands: page.navigate url waits for complete', async () => {
  const { c, run, calls } = setup();
  let navigated = false;
  c.cdpHandlers['Page.navigate'] = () => { navigated = true; c.emitEvent(7, 'Page.frameNavigated', NAVIGATED); return { frameId: 'f' }; };
  c.cdpHandlers['Runtime.evaluate'] = () => ({ result: { value: navigated ? 'complete' : 'loading' } });
  c.tabsState.get(7).url = 'https://new.test/';
  const r = await run('page.navigate', { url: 'https://new.test/' });
  assertEqual([r.tabId, r.url], [7, 'https://new.test/']);
  assertEqual(calls('Page.navigate')[0].params, { url: 'https://new.test/' });
});
test('commands: page.navigate does not return before the navigation event', async () => {
  const { c, run } = setup();
  // old document keeps reporting "complete" until the new one commits
  c.cdpHandlers['Runtime.evaluate'] = () => ({ result: { value: 'complete' } });
  let settled = false;
  const p = run('page.navigate', { url: 'https://slow.test/' }).then(() => { settled = true; });
  await new Promise((r) => setTimeout(r, 150));
  assert(!settled, 'returned before navigation event');
  c.emitEvent(7, 'Page.frameNavigated', NAVIGATED);
  await p;
  assert(settled);
});
test('commands: page.navigate ignores subframe navigations; accepts same-document', async () => {
  const { c, run } = setup();
  c.cdpHandlers['Runtime.evaluate'] = () => ({ result: { value: 'complete' } });
  let settled = false;
  const p = run('page.navigate', { url: 'https://x.test/#a' }).then(() => { settled = true; });
  await new Promise((r) => setTimeout(r, 100));
  c.emitEvent(7, 'Page.frameNavigated', { frame: { id: 'sub', parentId: 'f' } });
  await new Promise((r) => setTimeout(r, 100));
  assert(!settled, 'subframe event must not count');
  c.emitEvent(7, 'Page.navigatedWithinDocument', { frameId: 'f', url: 'https://x.test/#a' });
  await p;
});
test('commands: page.navigate errorText -> CDP_ERROR; needs url|action', async () => {
  const { c, run } = setup();
  c.cdpHandlers['Page.navigate'] = () => ({ errorText: 'net::ERR_NAME_NOT_RESOLVED' });
  await assertRejects(run('page.navigate', { url: 'https://x.invalid/' }), 'CDP_ERROR');
  await assertRejects(run('page.navigate', {}), 'BAD_REQUEST');
  await assertRejects(run('page.navigate', { action: 'sideways' }), 'BAD_REQUEST');
});
test('commands: page.navigate reload', async () => {
  const { c, run, calls } = setup();
  let navigated = false;
  c.cdpHandlers['Page.reload'] = () => { setTimeout(() => { navigated = true; c.emitEvent(7, 'Page.frameNavigated', NAVIGATED); }, 60); return {}; };
  c.cdpHandlers['Runtime.evaluate'] = () => ({ result: { value: navigated ? 'complete' : 'loading' } });
  await run('page.navigate', { action: 'reload' });
  assert(navigated);
  assertEqual(calls('Page.reload').length, 1);
});
test('commands: page.click zero-size element -> ELEMENT_NOT_FOUND', async () => {
  const { c, run, val, calls } = setup();
  c.cdpHandlers['Runtime.evaluate'] = val({ notVisible: true });
  await assertRejects(run('page.click', { selector: '#hidden' }), 'ELEMENT_NOT_FOUND');
  assertEqual(calls('Input.dispatchMouseEvent').length, 0);
});
test('commands: page.click scrolls instantly and checks size in-page', async () => {
  const { c, run, val, calls } = setup();
  c.cdpHandlers['Runtime.evaluate'] = val({ x: 1, y: 2 });
  await run('page.click', { selector: '#go' });
  const ex = calls('Runtime.evaluate').map((e) => e.params.expression).find((e) => e.includes('scrollIntoView'));
  assert(ex.includes('behavior: "instant"') && ex.includes('r.width > 0 && r.height > 0'));
});

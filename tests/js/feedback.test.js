import { test, assert, assertEqual } from './harness.js';
import { makeFakeChrome } from './fake_chrome.js';
import { CdpSessions } from '../../extension/lib/cdp.js';
import { Feedback } from '../../extension/lib/feedback.js';
import { OVERLAY_SOURCE, overlaySource } from '../../extension/lib/overlay.js';

function setup(opts = {}) {
  const c = makeFakeChrome();
  const cdp = new CdpSessions(c.debugger);
  const fb = new Feedback({ chrome: c, cdp, storage: c.storage.local, ...opts });
  return { c, cdp, fb };
}

test('feedback: badge text and colour per state', async () => {
  const { c, fb } = setup();
  const want = { off: ['', null], connected: ['ON', '#16a34a'], busy: ['…', '#d97706'], paused: ['II', '#dc2626'], error: ['!', '#dc2626'] };
  for (const [state, [text, color]] of Object.entries(want)) {
    c.badge.color = '';
    await fb.setState(state);
    assertEqual(c.badge.text, text, state);
    if (color) assertEqual(c.badge.color, color, state);
  }
});
test('feedback: addToGroup creates "Hermes" group once', async () => {
  const { c, fb } = setup();
  const a = c.addTab(), b = c.addTab();
  await fb.addToGroup(a.id);
  await fb.addToGroup(b.id);
  assertEqual(c.groupsState.size, 1);
  const g = [...c.groupsState.values()][0];
  assertEqual([g.title, g.color], ['Hermes', 'blue']);
  assertEqual(c.tabsState.get(a.id).groupId, g.id);
  assertEqual(c.tabsState.get(b.id).groupId, g.id);
  assert(await fb.isHermesTab(a.id));
  assert(!(await fb.isHermesTab(12345)));
  const plain = c.addTab();
  assert(!(await fb.isHermesTab(plain.id)));
  // simulated service worker restart: fresh Feedback, same Chrome state
  const fb2 = new Feedback({ chrome: c, cdp: new CdpSessions(c.debugger), storage: c.storage.local });
  assert(await fb2.isHermesTab(a.id));
  assert(!(await fb2.isHermesTab(plain.id)));
});
test('feedback: bindingCalled __hermesStop pauses', async () => {
  const { c, fb } = setup();
  await fb.setState('connected');
  c.emitEvent(1, 'Runtime.bindingCalled', { name: '__hermesStop', payload: 'stop' });
  await new Promise((r) => setTimeout(r, 0));
  assert(fb.paused);
  assertEqual(c.badge.text, 'II');
  assertEqual((await c.storage.local.get('paused')).paused, true);
});
test('feedback: other bindings are ignored', async () => {
  const { c, fb } = setup();
  c.emitEvent(1, 'Runtime.bindingCalled', { name: 'other', payload: '' });
  assert(!fb.paused);
});
test('feedback: resume clears pause', async () => {
  const { c, fb } = setup();
  await fb.setState('connected');
  await fb.pause();
  await fb.resume();
  assert(!fb.paused);
  assertEqual(c.badge.text, 'ON');
  assertEqual((await c.storage.local.get('paused')).paused, false);
});
test('feedback: load restores persisted pause', async () => {
  const { c, fb } = setup();
  await c.storage.local.set({ paused: true });
  await fb.load();
  assert(fb.paused);
});
test('feedback: showOverlay installs binding, script, shows; once per attach', async () => {
  const { c, cdp, fb } = setup();
  const t = c.addTab();
  await fb.showOverlay(t.id);
  await fb.showOverlay(t.id);
  const m = c.cdpCalls.map((x) => x.method);
  assertEqual(m.filter((x) => x === 'Runtime.addBinding').length, 1);
  assertEqual(m.filter((x) => x === 'Page.addScriptToEvaluateOnNewDocument').length, 1);
  const add = c.cdpCalls.find((x) => x.method === 'Runtime.addBinding');
  assertEqual(add.params, { name: '__hermesStop' });
  const script = c.cdpCalls.find((x) => x.method === 'Page.addScriptToEvaluateOnNewDocument');
  assertEqual(script.params.source, OVERLAY_SOURCE);
  const ev = c.cdpCalls.filter((x) => x.method === 'Runtime.evaluate');
  assert(ev.every((x) => x.params.expression.includes(OVERLAY_SOURCE) && x.params.expression.includes('__hermesOverlay.show()')));
  c.emitDetach(t.id);
  await fb.showOverlay(t.id);
  assertEqual(c.cdpCalls.filter((x) => x.method === 'Runtime.addBinding').length, 2);
  await cdp.detachAll();
});
test('feedback: overlay hides after idle', async () => {
  const { c, cdp, fb } = setup({ overlayIdleMs: 30 });
  const t = c.addTab();
  await fb.showOverlay(t.id);
  c.cdpCalls.length = 0;
  await new Promise((r) => setTimeout(r, 80));
  assert(c.cdpCalls.some((x) => x.method === 'Runtime.evaluate' && x.params.expression.includes('hide()')));
  await cdp.detachAll();
});
test('feedback: overlay source is an idempotent closed-shadow installer', () => {
  assert(OVERLAY_SOURCE.includes('hermes-overlay'));
  assert(OVERLAY_SOURCE.includes("mode: 'closed'") || OVERLAY_SOURCE.includes('mode:"closed"'));
  assert(OVERLAY_SOURCE.includes('__hermesStop'));
  new Function(OVERLAY_SOURCE); // parses
});
test('overlay: pointer-events none except the Stop button', () => {
  const orig = Element.prototype.attachShadow;
  let root;
  Element.prototype.attachShadow = function (o) { root = orig.call(this, { ...o, mode: 'open' }); return root; };
  try {
    (0, eval)(OVERLAY_SOURCE);
    const host = document.querySelector('hermes-overlay');
    assert(host && root, 'overlay installed');
    window.__hermesOverlay.show();
    const pe = (el) => getComputedStyle(el).pointerEvents;
    assertEqual(pe(host), 'none');
    const nodes = [...root.querySelectorAll('*')];
    assert(nodes.length >= 4);
    for (const el of nodes) assertEqual(pe(el), el.tagName === 'BUTTON' ? 'auto' : 'none', el.tagName);
    assert(!document.body.innerText.includes('Hermes está'));
  } finally {
    Element.prototype.attachShadow = orig;
    document.querySelectorAll('hermes-overlay').forEach((e) => e.remove());
    delete window.__hermesOverlay;
  }
});
test('overlay: installs at document start (no documentElement yet) without throwing', async () => {
  // addScriptToEvaluateOnNewDocument runs before the parser has created <html>.
  const frame = document.createElement('iframe');
  document.body.appendChild(frame);
  try {
    const win = frame.contentWindow;
    const doc = win.document;
    doc.removeChild(doc.documentElement);
    assertEqual(doc.documentElement, null);
    win.eval(OVERLAY_SOURCE);
    assert(win.__hermesOverlay, 'overlay API defined before documentElement exists');
    win.__hermesOverlay.show(); // must not throw either
    doc.appendChild(doc.createElement('html'));
    await new Promise((r) => setTimeout(r, 0)); // let the MutationObserver run
    const host = doc.documentElement.querySelector('hermes-overlay');
    assert(host, 'host attached once documentElement appears');
    assertEqual(host.style.display, 'block');
  } finally {
    frame.remove();
  }
});

test('feedback: user cancelling the debugger infobar pauses; other detaches do not', async () => {
  const { c, cdp, fb } = setup();
  const t = c.addTab();
  await cdp.send(t.id, 'A');
  c.emitDetach(t.id, 'target_closed');
  await new Promise((r) => setTimeout(r, 0));
  assertEqual(fb.paused, false);
  await cdp.send(t.id, 'A');
  c.emitDetach(t.id, 'canceled_by_user');
  await new Promise((r) => setTimeout(r, 0));
  assertEqual(fb.paused, true);
  assertEqual(c.badge.text, 'II');
});

test('feedback: the overlay label and Stop button use the given language', async () => {
  const text = { label: 'Hermes est\u00e1 usando "esta" aba', stop: 'Parar </script>' };
  const src = overlaySource(text);
  new Function(src); // still parses with quotes in the text
  assert(src.includes(JSON.stringify(text.label)) && src.includes(JSON.stringify(text.stop)));
  assert(OVERLAY_SOURCE.includes('"Hermes is using this tab"'));
  const { c, cdp, fb } = setup({ overlayText: text });
  const t = c.addTab();
  await fb.showOverlay(t.id);
  assertEqual(c.cdpCalls.find((x) => x.method === 'Page.addScriptToEvaluateOnNewDocument').params.source, src);
  await cdp.detachAll();
});

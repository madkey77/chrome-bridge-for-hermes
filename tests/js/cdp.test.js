import { test, assert, assertEqual, assertRejects } from './harness.js';
import { makeFakeChrome } from './fake_chrome.js';
import { CdpSessions } from '../../extension/lib/cdp.js';

test('cdp: attaches once for two sends', async () => {
  const c = makeFakeChrome();
  const t = c.addTab();
  const cdp = new CdpSessions(c.debugger);
  await cdp.send(t.id, 'Runtime.evaluate', {});
  await cdp.send(t.id, 'Runtime.evaluate', {});
  assertEqual(c.attachCalls, [t.id]);
  assert(cdp.isAttached(t.id));
  await cdp.detachAll();
});
test('cdp: concurrent sends attach once', async () => {
  const c = makeFakeChrome();
  const t = c.addTab();
  const cdp = new CdpSessions(c.debugger);
  await Promise.all([cdp.send(t.id, 'A'), cdp.send(t.id, 'B')]);
  assertEqual(c.attachCalls, [t.id]);
  await cdp.detachAll();
});
test('cdp: reattaches after onDetach', async () => {
  const c = makeFakeChrome();
  const t = c.addTab();
  const cdp = new CdpSessions(c.debugger);
  await cdp.send(t.id, 'A');
  c.emitDetach(t.id);
  assert(!cdp.isAttached(t.id));
  await cdp.send(t.id, 'A');
  assertEqual(c.attachCalls, [t.id, t.id]);
  await cdp.detachAll();
});
test('cdp: tab error -> TAB_NOT_FOUND', async () => {
  const c = makeFakeChrome();
  const cdp = new CdpSessions(c.debugger);
  await assertRejects(cdp.send(999, 'A'), 'TAB_NOT_FOUND');
});
test('cdp: other errors -> CDP_ERROR', async () => {
  const c = makeFakeChrome();
  const t = c.addTab();
  c.cdpHandlers.Boom = () => { throw new Error('kaboom'); };
  const cdp = new CdpSessions(c.debugger);
  await assertRejects(cdp.send(t.id, 'Boom'), 'CDP_ERROR');
  await cdp.detachAll();
});
test('cdp: events are forwarded', async () => {
  const c = makeFakeChrome();
  const cdp = new CdpSessions(c.debugger);
  const got = [];
  cdp.onEvent((tabId, m, p) => got.push([tabId, m, p]));
  c.emitEvent(5, 'X.y', { a: 1 });
  assertEqual(got, [[5, 'X.y', { a: 1 }]]);
});
test('cdp: idle timer detaches', async () => {
  const c = makeFakeChrome();
  const t = c.addTab();
  const cdp = new CdpSessions(c.debugger, { idleDetachMs: 30 });
  await cdp.send(t.id, 'A');
  await new Promise((r) => setTimeout(r, 80));
  assert(!cdp.isAttached(t.id));
  assertEqual(c.detachCalls, [t.id]);
});
test('cdp: already attached by us (race) is treated as attached', async () => {
  const c = makeFakeChrome();
  const t = c.addTab();
  await c.debugger.attach({ tabId: t.id }, '1.3'); // attached behind cdp's back
  const cdp = new CdpSessions(c.debugger);
  await cdp.send(t.id, 'A');
  assert(cdp.isAttached(t.id));
  await cdp.detachAll();
});

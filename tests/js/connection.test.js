import { test, assert, assertEqual } from './harness.js';
import { Connection } from '../../extension/lib/connection.js';
import { extProof, srvProof, pairExtProof, pairSrvProof, derivePairToken } from '../../extension/lib/auth.js';
import { CommandError } from '../../extension/lib/protocol.js';

const TOKEN = 'test-token';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
async function until(fn, ms = 500) {
  const end = Date.now() + ms;
  while (Date.now() < end) { if (fn()) return; await sleep(2); }
  throw new Error('timeout waiting for condition');
}

class FakeWebSocket {
  static instances = [];
  constructor(url) { this.url = url; this.sent = []; this.closed = false; FakeWebSocket.instances.push(this); }
  send(d) { this.sent.push(JSON.parse(d)); }
  close() { this.closed = true; if (this.onclose) this.onclose({}); }
  open() { this.onopen({}); }
  recv(obj) { return this.onmessage({ data: JSON.stringify(obj) }); }
}

function make(opts = {}) {
  FakeWebSocket.instances = [];
  const states = [];
  const conn = new Connection({
    url: 'ws://x', token: TOKEN, WebSocketImpl: FakeWebSocket,
    onRequest: async () => ({}), onState: (s) => states.push(s),
    backoff: { initial: 10, max: 40 }, ...opts,
  });
  return { conn, states };
}

async function handshake(conn, goodProof = true) {
  conn.start();
  const ws = FakeWebSocket.instances[0];
  ws.open();
  ws.recv({ type: 'hello', protocol: 2, nonce: 'n1' });
  await until(() => ws.sent.length > 0);
  const auth = ws.sent[0];
  assertEqual(auth.type, 'auth');
  assertEqual(auth.mac, await extProof(TOKEN, 'n1', auth.nonce));
  const mac = goodProof ? await srvProof(TOKEN, 'n1', auth.nonce) : 'bad';
  ws.recv({ type: 'auth_ok', mac });
  return ws;
}

test('connection: authenticates', async () => {
  const { conn } = make();
  try {
    await handshake(conn);
    await until(() => conn.state === 'connected');
  } finally { conn.stop(); }
});

test('connection: rejects bad server proof', async () => {
  const { conn } = make();
  try {
    const ws = await handshake(conn, false);
    await until(() => ws.closed);
    assert(conn.state !== 'connected');
  } finally { conn.stop(); }
});

test('connection: answers request', async () => {
  const { conn } = make({ onRequest: async (cmd, args) => ({ cmd, args }) });
  try {
    const ws = await handshake(conn);
    await until(() => conn.state === 'connected');
    ws.recv({ type: 'request', id: 'r1', cmd: 'x', args: { a: 1 } });
    await until(() => ws.sent.length > 1);
    assertEqual(ws.sent[1], { type: 'response', id: 'r1', ok: true, result: { cmd: 'x', args: { a: 1 } } });
  } finally { conn.stop(); }
});

test('connection: maps thrown CommandError', async () => {
  const { conn } = make({ onRequest: async () => { throw new CommandError('ELEMENT_NOT_FOUND', 'nope'); } });
  try {
    const ws = await handshake(conn);
    await until(() => conn.state === 'connected');
    ws.recv({ type: 'request', id: 'r2', cmd: 'click', args: {} });
    await until(() => ws.sent.length > 1);
    assertEqual(ws.sent[1].ok, false);
    assertEqual(ws.sent[1].error.code, 'ELEMENT_NOT_FOUND');
  } finally { conn.stop(); }
});

test('connection: reconnects after server close', async () => {
  const { conn } = make();
  try {
    conn.start();
    FakeWebSocket.instances[0].onclose({});
    await until(() => FakeWebSocket.instances.length === 2, 100);
  } finally { conn.stop(); }
});

test('connection: stop prevents reconnect', async () => {
  const { conn } = make();
  conn.start();
  const ws = FakeWebSocket.instances[0];
  conn.stop();
  ws.onclose({});
  await sleep(80);
  assertEqual(FakeWebSocket.instances.length, 1);
  assertEqual(conn.state, 'disconnected');
});

test('connection: keepalive pings', async () => {
  const { conn } = make({ keepaliveMs: 20 });
  try {
    const ws = await handshake(conn);
    await until(() => ws.sent.some((m) => m.type === 'ping'), 300);
  } finally { conn.stop(); }
});

const CODE = 'K7QM2XPA9ZZZ';

async function pairHandshake(conn, goodProof = true) {
  conn.start();
  const ws = FakeWebSocket.instances[0];
  ws.open();
  ws.recv({ type: 'hello', protocol: 2, nonce: 'n1', pairing: true });
  await until(() => ws.sent.length > 0);
  const msg = ws.sent[0];
  assertEqual(msg.type, 'pair');
  assertEqual(msg.mac, await pairExtProof(CODE, 'n1', msg.nonce));
  ws.recv({ type: 'pair_ok', mac: goodProof ? await pairSrvProof(CODE, 'n1', msg.nonce) : 'bad' });
  return { ws, n2: msg.nonce };
}

test('connection: pairs with a messy code and hands over the derived token', async () => {
  const paired = [];
  const { conn } = make({ token: '', pairingCode: ' k7qm 2xpa-9zzz ', onPaired: (t) => paired.push(t) });
  try {
    const { n2 } = await pairHandshake(conn);
    await until(() => conn.state === 'connected');
    assertEqual(paired, [await derivePairToken(CODE, 'n1', n2)]);
    assertEqual(conn.token, paired[0]);
  } finally { conn.stop(); }
});

test('connection: bad server proof during pairing fails and hands over nothing', async () => {
  const paired = [];
  const { conn } = make({ token: '', pairingCode: CODE, onPaired: (t) => paired.push(t) });
  try {
    const { ws } = await pairHandshake(conn, false);
    await until(() => ws.closed);
    assertEqual(paired, []);
    assert(conn.state !== 'connected');
  } finally { conn.stop(); }
});

test('connection: pair_error explains and does not retry (attempts are limited)', async () => {
  const details = [];
  const { conn } = make({ token: '', pairingCode: CODE, onState: (s, d) => { if (s === 'error') details.push(d); } });
  conn.start();
  const ws = FakeWebSocket.instances[0];
  ws.open();
  ws.recv({ type: 'hello', protocol: 2, nonce: 'n1', pairing: true });
  await until(() => ws.sent.length > 0);
  ws.recv({ type: 'pair_error', reason: 'locked' });
  await sleep(100);
  assertEqual(FakeWebSocket.instances.length, 1);
  assert(/too many/i.test(details[0]), details[0]);
  conn.stop();
});

test('connection: no token and no code gives a clear error', async () => {
  const details = [];
  const { conn } = make({ token: '', onState: (s, d) => { if (s === 'error') details.push(d); } });
  conn.start();
  const ws = FakeWebSocket.instances[0];
  ws.open();
  ws.recv({ type: 'hello', protocol: 2, nonce: 'n1' });
  await until(() => details.length > 0);
  assert(/pairing code/i.test(details[0]), details[0]);
  conn.stop();
});

test('connection: refuses a bridge speaking another protocol', async () => {
  const { conn } = make();
  conn.start();
  const ws = FakeWebSocket.instances[0];
  ws.open();
  ws.recv({ type: 'hello', protocol: 1, nonce: 'n1' });
  await until(() => ws.closed);
  assertEqual(ws.sent.length, 0);
  conn.stop();
});

test('connection: a pairing code is tried before the stored token, which is kept if the code is refused', async () => {
  const paired = [];
  const failed = [];
  const { conn } = make({ pairingCode: CODE, onPaired: (t) => paired.push(t), onPairFailed: (r) => failed.push(r) });
  conn.start();
  const ws = FakeWebSocket.instances[0];
  ws.open();
  ws.recv({ type: 'hello', protocol: 2, nonce: 'n1', pairing: true });
  await until(() => ws.sent.length > 0);
  assertEqual(ws.sent[0].type, 'pair');
  ws.recv({ type: 'pair_error', reason: 'bad_code' });
  await until(() => failed.length > 0);
  assertEqual(failed, ['bad_code']);
  assertEqual(paired, []);
  assertEqual(conn.token, TOKEN); // the working token survives a mistyped code
  conn.stop();
});

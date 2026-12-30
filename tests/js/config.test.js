import { test, assertEqual } from './harness.js';
import { DEFAULTS, loadConfig, saveConfig, appendLog, getLog, keepConnection } from '../../extension/lib/config.js';

function fakeStorage() {
  const m = new Map();
  return {
    async get(keys) {
      const ks = Array.isArray(keys) ? keys : [keys];
      const out = {};
      for (const k of ks) if (m.has(k)) out[k] = m.get(k);
      return out;
    },
    async set(obj) { for (const [k, v] of Object.entries(obj)) m.set(k, v); },
  };
}

test('config: defaults on empty storage', async () => {
  assertEqual(await loadConfig(fakeStorage()), DEFAULTS);
  assertEqual(DEFAULTS.serverUrl, '');
});
test('config: saveConfig merges partial', async () => {
  const s = fakeStorage();
  await saveConfig(s, { token: 'abc', enabled: true });
  assertEqual(await loadConfig(s), { serverUrl: DEFAULTS.serverUrl, token: 'abc', enabled: true });
});
test('config: appendLog caps at 20, newest first', async () => {
  const s = fakeStorage();
  for (let i = 0; i < 25; i++) await appendLog(s, { i });
  const log = await getLog(s);
  assertEqual(log.length, 20);
  assertEqual(log[0], { i: 24 });
  assertEqual(log[19], { i: 5 });
});

test('config: keepConnection only for a live connection with the same config', () => {
  const cfg = { serverUrl: 'ws://127.0.0.1:1', token: 't', enabled: true };
  for (const st of ['connected', 'connecting', 'authenticating']) {
    assertEqual(keepConnection(cfg, { ...cfg }, st), true, st);
  }
  // Backing off or failed: a re-apply is a chance to retry now.
  assertEqual(keepConnection(cfg, { ...cfg }, 'disconnected'), false);
  assertEqual(keepConnection(cfg, { ...cfg }, 'error'), false);
  // No connection yet, or any relevant field changed.
  assertEqual(keepConnection(null, cfg, 'connected'), false);
  assertEqual(keepConnection(cfg, cfg, null), false);
  assertEqual(keepConnection(cfg, { ...cfg, token: 'u' }, 'connected'), false);
  assertEqual(keepConnection(cfg, { ...cfg, serverUrl: 'ws://127.0.0.1:2' }, 'connected'), false);
  assertEqual(keepConnection(cfg, { ...cfg, enabled: false }, 'connected'), false);
});

test('config: keepConnection notices a new pairing code', () => {
  const prev = { enabled: true, token: '', serverUrl: 'ws://x', pairingCode: 'AAAA' };
  assertEqual(keepConnection(prev, { ...prev }, 'authenticating'), true);
  assertEqual(keepConnection(prev, { ...prev, pairingCode: 'BBBB' }, 'authenticating'), false);
  assertEqual(keepConnection({ ...prev, pairingCode: undefined }, { ...prev, pairingCode: '' }, 'connected'), true);
});

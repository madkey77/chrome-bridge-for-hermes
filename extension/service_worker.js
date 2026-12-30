import { CdpSessions } from './lib/cdp.js';
import { Feedback } from './lib/feedback.js';
import { createCommands, dispatch } from './lib/commands.js';
import { Connection } from './lib/connection.js';
import { loadConfig, saveConfig, appendLog, keepConnection, effectiveConfig, pairingExpired } from './lib/config.js';
import { loadPairing, cancelPairing } from './lib/settings.js';
import { checkLatest, checkDue } from './lib/updater.js';
import { Policy, loadRules } from './lib/policy.js';
import { Grants } from './lib/grants.js';
import { createControl } from './lib/control.js';
import { Approvals } from './lib/approvals.js';
import { createRouter } from './lib/messages.js';
import { t } from './lib/i18n.js';

const local = chrome.storage.local;
const sessionArea = chrome.storage.session || local; // fallback if session is unavailable

const cdp = new CdpSessions(chrome.debugger);
const feedback = new Feedback({
  chrome, cdp, storage: local, overlayText: { label: t('overlayLabel'), stop: t('overlayStop') },
});
const commands = createCommands({ chrome, cdp, feedback });
// Grants live in chrome.storage.session only: they outlive a worker restart, not a browser restart.
const grants = new Grants(chrome.storage.session);
const NOTICE = 'hermes-approval-';

// "Approve in Chrome": the extension's own window, plus a notification that brings it forward.
const approvals = new Approvals({
  grants,
  rules: () => loadRules(local),
  ui: {
    async open(id) {
      const w = await chrome.windows.create({
        url: chrome.runtime.getURL(`approve.html?id=${id}`), type: 'popup', width: 460, height: 640, focused: true,
      });
      return w.id;
    },
    close: (windowId) => chrome.windows.remove(windowId),
    notify: (id, info) => chrome.notifications.create(NOTICE + id, {
      type: 'basic', iconUrl: 'icons/icon128.png', title: t('approvalNoticeTitle'),
      message: t('approvalNoticeBody', [info.sites.join(', ')]), requireInteraction: true, priority: 2,
    }),
    clearNotice: (id) => chrome.notifications.clear(NOTICE + id),
  },
});
const onControl = createControl({ area: local, grants, approvals });

let connection = null;
let cfg = null;
let connState = 'disconnected';
let connDetail = '';
let pairNotice = ''; // reason the last pairing code was refused (bad_code, expired, locked); until a new code

const hermes = { connection: null, feedback, commands, approvals };
globalThis.hermes = hermes;

async function publishStatus() {
  const state = !cfg || !cfg.enabled ? 'off' : connState;
  try {
    await sessionArea.set({
      status: {
        state, detail: connDetail, paused: feedback.paused, ts: Date.now(),
        ...(state === 'error' && pairNotice && !connection ? { reason: pairNotice } : {}),
      },
    });
  } catch { /* ignore */ }
}

// Badge mapping: connected -> "connected"; error -> "error"; disabled, connecting,
// authenticating and disconnected -> "off" (empty badge). Pause overrides inside Feedback.
async function onConnState(state, detail) {
  connState = state;
  connDetail = detail ? String(detail) : '';
  await feedback.setState(state === 'connected' ? 'connected' : state === 'error' ? 'error' : 'off');
  await publishStatus();
}

async function onRequest(cmd, args, session) {
  const entry = { ts: Date.now(), cmd, ok: true };
  try {
    // Rules are re-read for every request, so a change in the extension applies at once.
    const policy = new Policy(await loadRules(local));
    return await dispatch(commands, feedback, cmd, args, { chrome, policy, grants, session });
  } catch (e) {
    entry.ok = false;
    if (e && e.code) entry.code = e.code;
    throw e;
  } finally {
    try { await appendLog(local, entry); } catch { /* ignore */ }
  }
}

// Once a day, if the setting is on: ask GitHub for the latest release and keep the answer for the
// popup. The attempt is recorded before asking, so a failure waits a day too.
async function maybeCheckVersion() {
  const rules = await loadRules(local);
  if (!rules.updateCheck) return;
  const got = await local.get('lastVersionCheck');
  const last = got && got.lastVersionCheck;
  const now = Date.now();
  if (!checkDue(now, last)) return;
  await local.set({ lastVersionCheck: now });
  const r = await checkLatest({
    fetchFn: fetch, now, lastCheck: last, runningVersion: chrome.runtime.getManifest().version, enabled: true,
  });
  if (!r) return;
  if (r.newer) await local.set({ latestRelease: { version: r.version, url: r.url } });
  else await local.remove('latestRelease');
}

// Serialized: the init path and storage.onChanged can both apply the same freshly
// saved config; without this the second call killed the first, still-connecting socket.
let applyChain = Promise.resolve();
function applyConfig() {
  const run = applyChain.then(doApplyConfig);
  applyChain = run.catch(() => {});
  return run;
}

// The pairing code and its address are typed in the popup and kept only for this browser session.
// A code still waiting after its 10 minutes is dropped (the bridge has forgotten it anyway), so an
// unreachable address can't keep the extension trying forever.
async function currentConfig() {
  const pairing = await loadPairing(sessionArea);
  if (pairingExpired(pairing, Date.now())) {
    pairNotice = 'expired';
    await cancelPairing(sessionArea);
    await sessionArea.set({ pairNotice: { reason: 'expired', ts: Date.now() } });
    pairing.code = '';
  }
  return effectiveConfig(await loadConfig(local), pairing, Date.now());
}

// The token, the address and "on" are written only here, once the bridge has accepted the code:
// a wrong code or address leaves the old pairing working.
// Both writes happen inside the apply chain, so the config re-read their storage events trigger
// sees both and keeps this live connection.
function onPaired(token) {
  cfg = { ...cfg, token, pairingCode: '', enabled: true };
  pairNotice = '';
  const url = cfg.serverUrl;
  const run = applyChain.then(async () => {
    await saveConfig(local, { token, serverUrl: url, enabled: true });
    await cancelPairing(sessionArea);
  });
  applyChain = run.catch(() => {});
  return run;
}

async function onPairFailed(reason) {
  pairNotice = String(reason);
  // A refused code is never retried; the stored address and token (if any) take over again.
  await cancelPairing(sessionArea);
  await sessionArea.set({ pairNotice: { reason: pairNotice, ts: Date.now() } });
}

async function doApplyConfig() {
  const next = await currentConfig();
  if (connection && keepConnection(cfg, next, connection.state)) {
    cfg = next;
    return;
  }
  cfg = next;
  if (connection) {
    connection.stop();
    connection = null;
    hermes.connection = null;
  }
  if (cfg.pairingCode) pairNotice = '';
  if (cfg.enabled && (cfg.token || cfg.pairingCode) && cfg.serverUrl) {
    connection = new Connection({
      url: cfg.serverUrl,
      token: cfg.token,
      pairingCode: cfg.pairingCode,
      onRequest,
      onControl,
      onPaired,
      onPairFailed,
      onState: onConnState,
      clientInfo: {
        name: 'hermes-chrome',
        version: chrome.runtime.getManifest().version,
        userAgent: navigator.userAgent,
      },
    });
    hermes.connection = connection;
    connection.start();
  } else {
    connState = pairNotice ? 'error' : 'disconnected';
    connDetail = '';
    await feedback.setState(pairNotice ? 'error' : 'off');
    await publishStatus();
  }
}

let initPromise = null;
// Runs feedback.load() + applyConfig() once; on failure it is logged and reset so the next handler retries.
function ensureInit() {
  if (!initPromise) {
    initPromise = (async () => {
      await feedback.load();
      // Alarm first: if the first applyConfig throws, the watchdog can still retry.
      try {
        await chrome.alarms.create('hermes-watchdog', { periodInMinutes: 0.5 });
      } catch (e) { console.warn('hermes: alarm create failed', e); }
      await applyConfig();
    })().catch((e) => {
      console.error('hermes: init failed', e);
      initPromise = null;
      throw e;
    });
  }
  return initPromise;
}
ensureInit().catch(() => { /* logged; handlers retry */ });

// Listeners are registered synchronously at top level so Chrome can wake the worker.
// Startup/install only make sure init has run (init already applies config: no double connect).
chrome.runtime.onStartup.addListener(() => { ensureInit().catch(() => {}); });
chrome.runtime.onInstalled.addListener(() => { ensureInit().catch(() => {}); });

// Watchdog: an MV3 worker dies when idle, taking the reconnect timers with it.
chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name !== 'hermes-watchdog') return;
  maybeCheckVersion().catch(() => { /* silent */ });
  (async () => {
    await ensureInit();
    const c = await currentConfig();
    if (!c.pairingCode && cfg && cfg.pairingCode) { await applyConfig(); return; } // code expired
    if (!(c.enabled && c.serverUrl && (c.token || c.pairingCode))) return;
    const st = connection && connection.state;
    if (st === 'connected' || st === 'connecting' || st === 'authenticating') return;
    await applyConfig();
  })().catch((e) => console.error('hermes: watchdog failed', e));
});

chrome.storage.onChanged.addListener((changes, area) => {
  const relevant = area === 'local' ? ['serverUrl', 'token', 'enabled'] : area === 'session' ? ['pairingCode', 'pairingUrl'] : [];
  if (!relevant.some((k) => k in changes)) return;
  ensureInit().then(applyConfig).catch((e) => console.error('hermes: apply failed', e));
});

// Messages from the extension's own pages only (see lib/messages.js). None of them changes rules or
// grants: the settings page writes those itself; an approval is answered only from its own window.
const route = createRouter({
  runtimeId: chrome.runtime.id,
  baseUrl: chrome.runtime.getURL(''),
  handlers: {
    pause: { pages: ['popup.html'], fn: () => setPaused(true) },
    resume: { pages: ['popup.html'], fn: () => setPaused(false) },
    'approval.get': {
      pages: ['approve.html'],
      fn: async (msg, sender) => {
        const details = approvals.details(msg.id, sender.tab && sender.tab.windowId);
        return details ? { ok: true, details } : { ok: false };
      },
    },
    'approval.answer': {
      pages: ['approve.html'],
      fn: async (msg, sender) => {
        await approvals.answer(msg.id, sender.tab && sender.tab.windowId, msg.answer);
        return { ok: true };
      },
    },
  },
});

async function setPaused(paused) {
  await ensureInit();
  if (paused) await feedback.pause();
  else await feedback.resume();
  await publishStatus();
  return { ok: true, paused: feedback.paused };
}

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  const run = route(msg, sender);
  if (!run) return false; // not ours, or not from the right extension page: no answer at all
  run.then(sendResponse, (e) => sendResponse({ ok: false, error: String(e && e.message || e) }));
  return true;
});

// Closing the approval window is a no; the notification brings the window forward.
chrome.windows.onRemoved.addListener((windowId) => approvals.windowClosed(windowId));
chrome.notifications.onClicked.addListener((noticeId) => {
  if (!noticeId.startsWith(NOTICE)) return;
  const windowId = approvals.windowOf(noticeId.slice(NOTICE.length));
  if (windowId !== null) chrome.windows.update(windowId, { focused: true }).catch(() => {});
});

// Also reflect pauses triggered by the overlay's Stop button.
chrome.storage.onChanged.addListener((changes, area) => {
  if (area === 'local' && 'paused' in changes) ensureInit().then(publishStatus).catch(() => {});
});

import { loadConfig, saveConfig, getLog } from './lib/config.js';
import { Grants } from './lib/grants.js';
import { submitPairing, cancelPairing, loadPairing } from './lib/settings.js';
import { t, localize, uiLanguage } from './lib/i18n.js';
import { noticeFor } from './lib/updater.js';

const local = chrome.storage.local;
const sessionArea = chrome.storage.session || local;
const grants = new Grants(chrome.storage.session); // read only here: the popup never writes grants
const $ = (id) => document.getElementById(id);

let cfg = null;
let wantPair = false; // "Pair again" pressed while already paired

function stateLabel(state) {
  switch (state) {
    case 'connecting': return t('stateConnecting');
    case 'authenticating': return t('stateAuthenticating');
    case 'connected': return t('stateConnected');
    case 'error': return t('stateError');
    case 'disconnected': return t('stateDisconnected');
    default: return t('stateOff');
  }
}

function pairErrorText(reason) {
  switch (reason) {
    case 'bad_code': return t('pairErrBadCode');
    case 'expired': return t('pairErrExpired');
    case 'locked': return t('pairErrLocked');
    case 'bad_url': return t('pairErrBadUrl');
    case 'bad_format': return t('pairErrFormat');
    default: return t('pairErrOther');
  }
}

function renderSwitch() {
  $('enabledText').textContent = $('enabled').checked ? t('enabled') : t('disabled');
}

function renderStatus(status) {
  const s = status || { state: 'off', paused: false };
  const on = !!(cfg && cfg.enabled);
  const paused = on && !!s.paused;
  $('status').textContent = paused ? t('statePaused') : stateLabel(on ? s.state : 'off');
  let detail = '';
  if (on && !paused) detail = s.reason ? pairErrorText(s.reason) : (s.state === 'error' ? s.detail || '' : '');
  if (!on) detail = t('stateOffDetail');
  $('statusDetail').textContent = detail;
  const box = $('stateBox');
  box.dataset.state = on ? s.state : 'off';
  box.dataset.paused = String(paused);
  // Pause and Resume only mean something while the extension is on.
  $('resume').hidden = !paused;
  $('pause').hidden = !on || paused;
  $('warn').hidden = !on;
}

function renderConnSummary(url) {
  let text = url || '';
  try { text = new URL(url).host || url; } catch { /* keep raw */ }
  $('connSummary').textContent = text;
  $('connSummary').title = url || '';
}

const NEUTRAL_CODES = new Set(['APPROVAL_REQUIRED', 'BLOCKED_SITE', 'PAUSED', 'DISABLED']);

function renderLog(log) {
  const ul = $('log');
  ul.textContent = '';
  if (!log.length) {
    const li = document.createElement('li');
    li.className = 'empty';
    li.textContent = t('noActions');
    ul.appendChild(li);
    return;
  }
  for (const e of log) {
    const li = document.createElement('li');
    const name = document.createElement('span');
    name.className = 'cmd';
    name.textContent = e.cmd;
    li.append(name);
    if (!e.ok) {
      const code = document.createElement('span');
      // Refusals by the rules are the product working, not failures: only real errors are red.
      code.className = NEUTRAL_CODES.has(e.code) ? 'code' : 'code fail';
      code.textContent = e.code || t('errorShort');
      li.append(code);
    }
    const tm = document.createElement('time');
    tm.className = 't';
    const d = new Date(e.ts);
    tm.dateTime = d.toISOString();
    tm.textContent = d.toLocaleTimeString(uiLanguage(), { hour: '2-digit', minute: '2-digit', second: '2-digit' });
    li.append(tm);
    ul.appendChild(li);
  }
}

async function renderAccess() {
  let list = [];
  try { list = await grants.active(); } catch { /* no session storage */ }
  const n = new Set(list.map((g) => g.session)).size;
  $('accessText').textContent = n === 0 ? t('accessNone') : n === 1 ? t('accessOne') : t('accessMany', [String(n)]);
}

// "New version X": the service worker stores the answer of its daily check; the link only goes to
// this project's releases.
async function renderUpdate() {
  const got = await local.get('latestRelease');
  const rel = noticeFor(got && got.latestRelease, chrome.runtime.getManifest().version);
  $('newVersion').hidden = !rel;
  if (!rel) return;
  $('newVersion').textContent = t('newVersion', [rel.version]);
  $('newVersion').href = rel.url;
}

// While a code waits, the fields stay editable (a new submit replaces it), Cancel is always there,
// and a bridge the extension can't reach is said so, with the browser's reason.
async function renderPair() {
  const pairing = await loadPairing(sessionArea);
  const got = await sessionArea.get(['pairNotice', 'status']);
  const waiting = !!pairing.code;
  const notice = got && got.pairNotice;
  const st = got && got.status;
  $('pairWaiting').hidden = !waiting;
  $('pairCancel').hidden = !(waiting || (cfg && cfg.token));
  showFieldError('pairError', 'pairingCode', !waiting && notice && notice.reason ? pairErrorText(notice.reason) : '');
  const trouble = waiting && st && (st.state === 'error' || st.state === 'disconnected') && st.ts >= pairing.since;
  $('pairTrouble').hidden = !trouble;
  $('pairTroubleText').textContent = trouble ? t('pairUnreachable') : '';
  $('pairTroubleDetail').textContent = trouble && st.detail ? st.detail : '';
  if (waiting && !$('serverUrl').value) $('serverUrl').value = pairing.url;
}

function showFieldError(errId, inputId, text) {
  $(errId).textContent = text;
  $(errId).hidden = !text;
  $(inputId).setAttribute('aria-invalid', text ? 'true' : 'false');
}

async function renderView() {
  const paired = !!(cfg && cfg.token);
  const pairing = !paired || wantPair;
  $('pairView').hidden = !pairing;
  $('mainView').hidden = pairing;
  if (pairing) {
    if (!$('serverUrl').value) $('serverUrl').value = cfg.serverUrl || '';
    await renderPair();
  }
}

async function refreshStatus() {
  const got = await sessionArea.get('status');
  renderStatus(got && got.status);
}

async function init() {
  localize();
  cfg = await loadConfig(local);
  $('enabled').checked = !!cfg.enabled;
  renderSwitch();
  renderConnSummary(cfg.serverUrl);
  await renderView();
  await refreshStatus();
  await renderAccess();
  await renderUpdate();
  renderLog(await getLog(local));
  if (!$('pairView').hidden) $(cfg.serverUrl ? 'pairingCode' : 'serverUrl').focus();
}

$('pairForm').addEventListener('submit', async (ev) => {
  ev.preventDefault();
  showFieldError('urlError', 'serverUrl', '');
  showFieldError('pairError', 'pairingCode', '');
  const r = await submitPairing({ local, session: sessionArea }, {
    serverUrl: $('serverUrl').value, code: $('pairingCode').value,
  });
  if (r.error === 'bad_url') {
    showFieldError('urlError', 'serverUrl', pairErrorText('bad_url'));
    $('serverUrl').focus();
    return;
  }
  if (r.error) {
    showFieldError('pairError', 'pairingCode', pairErrorText('bad_format'));
    $('pairingCode').focus();
    return;
  }
  $('pairingCode').value = '';
  await renderPair();
});

// Stops trying the waiting code and its address; a working pairing (if any) takes over again.
$('pairCancel').addEventListener('click', async () => {
  wantPair = false;
  await cancelPairing(sessionArea);
  $('serverUrl').value = cfg.serverUrl || '';
  $('pairingCode').value = '';
  await renderView();
});

$('repair').addEventListener('click', async () => {
  wantPair = true;
  $('serverUrl').value = cfg.serverUrl || '';
  await renderView();
  $('pairingCode').focus();
});

$('openSettings').addEventListener('click', () => chrome.runtime.openOptionsPage());
$('accessLine').addEventListener('click', () => {
  chrome.tabs.create({ url: chrome.runtime.getURL('options.html#access') });
});

$('enabled').addEventListener('change', async () => {
  renderSwitch();
  await saveConfig(local, { enabled: $('enabled').checked });
  cfg = await loadConfig(local);
  await refreshStatus();
});

$('resume').addEventListener('click', async () => {
  await chrome.runtime.sendMessage({ type: 'resume' });
  await refreshStatus();
});

$('pause').addEventListener('click', async () => {
  await chrome.runtime.sendMessage({ type: 'pause' });
  await refreshStatus();
});

chrome.storage.onChanged.addListener(async (changes, area) => {
  if (area === 'local' && ('token' in changes || 'serverUrl' in changes || 'enabled' in changes)) {
    const hadToken = !!(cfg && cfg.token);
    cfg = await loadConfig(local);
    if ('token' in changes && cfg.token && (wantPair || !hadToken)) wantPair = false; // paired
    $('enabled').checked = !!cfg.enabled;
    renderSwitch();
    renderConnSummary(cfg.serverUrl);
    await renderView();
  }
  if (changes.status) renderStatus(changes.status.newValue);
  if (area === 'session' && ['pairingCode', 'pairingUrl', 'pairNotice', 'status'].some((k) => k in changes)) {
    if (!$('pairView').hidden) await renderPair();
  }
  if (area === 'session' && changes.grants) await renderAccess();
  if (area === 'local' && changes.latestRelease) await renderUpdate();
  if (area === 'local' && changes.log) renderLog(changes.log.newValue || []);
  if (area === 'local' && changes.paused) await refreshStatus();
});

init();

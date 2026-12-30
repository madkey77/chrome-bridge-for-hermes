// What the settings page and the popup change. These run in the extension's own pages only:
// nothing here is reachable from the bridge or from another extension.
import { updateRules, parseEntry, normalizeRules } from './policy.js';
import { normalizeCode } from './auth.js';

export const ASK_MODES = ['always', 'actions', 'never'];
const OPTIONS = {
  siteMode: (v) => v === 'blocklist' || v === 'allowlist',
  browserApproval: (v) => typeof v === 'boolean',
  allowUnattended: (v) => typeof v === 'boolean',
  updateCheck: (v) => typeof v === 'boolean',
};
const LEVELS = ['allow', 'ask', 'block'];
const keyOf = (e) => (e.port === undefined ? e.host : `${e.host}:${e.port}`);

// 'never' turns the approval off for allowed sites, so it needs an explicit yes from the user.
export async function setAskMode(area, mode, confirmNever) {
  if (!ASK_MODES.includes(mode)) return false;
  if (mode === 'never' && !(typeof confirmNever === 'function' && (await confirmNever()) === true)) return false;
  await updateRules(area, (r) => { r.askMode = mode; });
  return true;
}

export async function setOption(area, key, value) {
  if (!Object.prototype.hasOwnProperty.call(OPTIONS, key) || !OPTIONS[key](value)) {
    throw new Error(`bad option: ${key}`);
  }
  await updateRules(area, (r) => { r[key] = value; });
}

// One entry per host. 'allow' lists it for allowlist mode; 'ask' asks every time (and is listed,
// so it stays usable in allowlist mode); 'block' blocks it. Adding a host again changes its level.
export async function addSite(area, text, level) {
  if (!LEVELS.includes(level)) throw new Error(`bad level: ${level}`);
  const e = parseEntry(text);
  const k = keyOf(e);
  await updateRules(area, (r) => {
    r.sites = r.sites.filter((s) => keyOf(s) !== k);
    r.allowlist = r.allowlist.filter((s) => keyOf(s) !== k);
    if (level !== 'allow') r.sites.push({ ...e, level });
    if (level !== 'block') r.allowlist.push({ ...e });
  });
  return k;
}

export async function removeSite(area, key) {
  await updateRules(area, (r) => {
    r.sites = r.sites.filter((s) => keyOf(s) !== key);
    r.allowlist = r.allowlist.filter((s) => keyOf(s) !== key);
  });
}

// [{host: 'a.test' | 'a.test:8080', level}] for the settings page, sorted by host.
export function siteList(rules) {
  const r = normalizeRules(rules);
  const out = new Map();
  for (const s of r.allowlist) out.set(keyOf(s), 'allow');
  for (const s of r.sites) out.set(keyOf(s), s.level);
  return [...out].map(([host, level]) => ({ host, level })).sort((a, b) => a.host.localeCompare(b.host));
}

export function revokeGrant(grants, id) {
  return grants.revoke(id);
}

// The pairing screen: the code and the address it was typed with wait in storage.session. Nothing
// in local storage changes here: the worker writes the token, the address and "on" only when the
// bridge accepts the code, so a wrong code or address leaves a working pairing as it was.
// Submitting again replaces what was waiting.
export async function submitPairing({ local, session }, { serverUrl, code }, clock = Date.now) {
  const url = typeof serverUrl === 'string' ? serverUrl.trim() : '';
  let u;
  try { u = new URL(url); } catch { return { error: 'bad_url' }; }
  if ((u.protocol !== 'ws:' && u.protocol !== 'wss:') || !u.hostname) return { error: 'bad_url' };
  const c = normalizeCode(code);
  if (!c) return { error: 'bad_code' };
  await session.set({ pairingCode: c, pairingUrl: url, pairingSince: clock(), pairNotice: null });
  return { ok: true };
}

export async function cancelPairing(session) {
  await session.set({ pairingCode: '', pairingUrl: '', pairingSince: 0, pairNotice: null });
}

export async function loadPairing(session) {
  const got = (await session.get(['pairingCode', 'pairingUrl', 'pairingSince'])) || {};
  return {
    code: typeof got.pairingCode === 'string' ? got.pairingCode : '',
    url: typeof got.pairingUrl === 'string' ? got.pairingUrl : '',
    since: typeof got.pairingSince === 'number' ? got.pairingSince : 0,
  };
}

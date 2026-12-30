export const DEFAULTS = { serverUrl: '', token: '', enabled: false };
const LOG_MAX = 20;

export async function loadConfig(area) {
  const got = await area.get(Object.keys(DEFAULTS));
  return { ...DEFAULTS, ...(got || {}) };
}

export async function saveConfig(area, partial) {
  const clean = {};
  for (const k of Object.keys(DEFAULTS)) if (k in partial) clean[k] = partial[k];
  await area.set(clean);
}

export async function getLog(area) {
  const got = await area.get('log');
  return Array.isArray(got && got.log) ? got.log : [];
}

export async function appendLog(area, entry) {
  const log = await getLog(area);
  await area.set({ log: [entry, ...log].slice(0, LOG_MAX) });
}

const LIVE = new Set(['connected', 'connecting', 'authenticating']);

// True when re-applying `next` should leave the current connection alone: same
// endpoint/credentials and the socket is up or on its way up. A connection that
// is backing off ('disconnected'/'error') is replaced so the attempt happens now.
export function keepConnection(prev, next, connState) {
  if (!prev || !next || !LIVE.has(connState)) return false;
  return !!next.enabled && next.enabled === prev.enabled
    && next.token === prev.token && next.serverUrl === prev.serverUrl
    && (next.pairingCode || '') === (prev.pairingCode || '');
}

// A pairing code lives 10 minutes on the bridge; one still waiting after that can't work.
export const PAIRING_TTL_MS = 10 * 60 * 1000;

export function pairingExpired(p, now) {
  return !!(p && p.code) && !(now - (p.since || 0) < PAIRING_TTL_MS);
}

// What the worker connects with. A code waiting to be tried (typed in the popup, kept in
// storage.session with the address it was typed with) goes to that address, even while the
// extension is off: the user asked to pair. The stored address, token and switch stay as they
// are until the bridge accepts the code.
export function effectiveConfig(cfg, pairing, now) {
  const p = pairing && pairing.code && !pairingExpired(pairing, now) ? pairing : null;
  return {
    serverUrl: p ? p.url : cfg.serverUrl,
    token: cfg.token,
    enabled: p ? true : !!cfg.enabled,
    pairingCode: p ? p.code : '',
  };
}

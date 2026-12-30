// Site rules, enforced inside the extension (the bridge only relays).
//
// Each URL gets one access level, decided in this order:
//   1. fixed locks: anything that is not http(s) (file:, chrome:, view-source:, data:...), the
//      Chrome Web Store and loopback/unspecified IP literals (127.0.0.0/8, 0.0.0.0/8, ::1, ::, and
//      their ::ffff: mapped forms) are always blocked, whatever the rules say (about:blank is allowed);
//   2. a `block` entry matches                       -> 'block'
//   3. allowlist mode and the host is not listed     -> 'block'
//   4. an `ask` entry matches                        -> 'ask'
//   5. otherwise                                     -> 'allow'
// An entry matches its host and every subdomain; with a port it only matches that port.
// Rules can only grow through addBlock(): nothing here, and nothing reachable through the bridge
// protocol, removes or relaxes an entry. Changing the rules is a user action in the extension UI.

export const DEFAULT_RULES = Object.freeze({
  askMode: 'always', // 'always' | 'actions' | 'never': when a grant is needed for allowed sites
  siteMode: 'blocklist', // 'blocklist' | 'allowlist'
  sites: Object.freeze([
    { host: 'web.telegram.org', level: 'block' },
    { host: 'web.whatsapp.com', level: 'block' },
    // Web clients of the other chat apps Hermes can send approval cards to (each on a host of its
    // own, so nothing else is lost): with access to one, an agent could press Approve on its own
    // card. Gmail is not here (reading mail is a core use); setup offers "ask" for it.
    { host: 'discord.com', level: 'block' },
    { host: 'app.slack.com', level: 'block' },
    { host: 'teams.microsoft.com', level: 'block' },
    { host: 'teams.live.com', level: 'block' },
    { host: 'teams.cloud.microsoft', level: 'block' },
    { host: 'chat.google.com', level: 'block' },
    { host: 'app.element.io', level: 'block' },
    { host: 'messages.google.com', level: 'block' },
    { host: 'localhost', level: 'block' },
    { host: '127.0.0.1', level: 'block' },
    { host: '[::1]', level: 'block' },
    { host: 'accounts.google.com', level: 'ask' },
  ]),
  allowlist: Object.freeze([]),
  browserApproval: false,
  allowUnattended: false,
  updateCheck: true,
});

const ASK_MODES = ['always', 'actions', 'never'];
const SITE_MODES = ['blocklist', 'allowlist'];
const DEFAULT_PORTS = { 'http:': 80, 'https:': 443 };
const STORE_KEY = 'rules';

export const BLOCKED_TITLE = '[blocked]';
export const ASK_TITLE = '[approval required]';

// "Host", "host:port", "*.host" or "[::1]:port" -> {host, port?}. Throws on junk.
export function parseEntry(text) {
  if (typeof text !== 'string') throw new Error('site must be a string');
  let s = text.trim().toLowerCase();
  if (s.startsWith('*.')) s = s.slice(2);
  let host = s;
  let port;
  const m = /^(\[[0-9a-f:.]+\]|[^:\[\]]*)(?::(\d+))?$/.exec(s);
  if (!m) throw new Error(`bad site: ${text}`);
  host = m[1].replace(/\.+$/, '');
  if (m[2] !== undefined) {
    port = Number(m[2]);
    if (!(port > 0 && port < 65536)) throw new Error(`bad port: ${text}`);
  }
  if (!host || /[\s\/\\?#@]/.test(host)) throw new Error(`bad site: ${text}`);
  return port === undefined ? { host } : { host, port };
}

function cleanEntries(list, withLevel) {
  if (!Array.isArray(list)) return null;
  const out = [];
  for (const e of list) {
    if (!e || typeof e !== 'object' || typeof e.host !== 'string') continue;
    if (withLevel && e.level !== 'block' && e.level !== 'ask') continue;
    let p;
    try { p = parseEntry(e.port === undefined ? e.host : `${e.host}:${e.port}`); } catch { continue; }
    out.push(withLevel ? { ...p, level: e.level } : p);
  }
  return out;
}

const clone = (v) => JSON.parse(JSON.stringify(v));

// A fresh, validated copy. Any field that is missing or malformed falls back to the strict default.
export function normalizeRules(input) {
  const r = input && typeof input === 'object' ? input : {};
  const bool = (k) => (typeof r[k] === 'boolean' ? r[k] : DEFAULT_RULES[k]);
  return {
    askMode: ASK_MODES.includes(r.askMode) ? r.askMode : DEFAULT_RULES.askMode,
    siteMode: SITE_MODES.includes(r.siteMode) ? r.siteMode : DEFAULT_RULES.siteMode,
    sites: cleanEntries(r.sites, true) || clone(DEFAULT_RULES.sites),
    allowlist: cleanEntries(r.allowlist, false) || clone(DEFAULT_RULES.allowlist),
    browserApproval: bool('browserApproval'),
    allowUnattended: bool('allowUnattended'),
    updateCheck: bool('updateCheck'),
  };
}

export async function loadRules(area) {
  let got;
  try { got = await area.get(STORE_KEY); } catch { got = null; }
  return normalizeRules(got && got[STORE_KEY]);
}

export async function saveRules(area, rules) {
  await area.set({ [STORE_KEY]: normalizeRules(rules) });
}

// Runs `fn` on a fresh copy of the rules and saves the result, one change at a time. The lock is
// shared by the service worker and the extension pages (same origin), so a block added by the
// bridge and a change made on the settings page never overwrite each other.
export function withLock(name, fn) {
  const locks = globalThis.navigator && globalThis.navigator.locks;
  return locks ? locks.request(name, fn) : fn();
}

export function updateRules(area, fn) {
  return withLock('hermes-rules', async () => {
    const rules = await loadRules(area);
    const out = await fn(rules);
    await saveRules(area, rules);
    return out;
  });
}

function parseUrl(url) {
  if (typeof url !== 'string') return null;
  let u;
  try { u = new URL(url.trim()); } catch { return null; }
  if (!(u.protocol in DEFAULT_PORTS) || !u.hostname) return null;
  return {
    host: u.hostname.toLowerCase().replace(/\.+$/, ''),
    port: u.port ? Number(u.port) : DEFAULT_PORTS[u.protocol],
    protocol: u.protocol,
    path: u.pathname,
  };
}

// IPv6 literal (URL.hostname form, in brackets) -> 8 16-bit groups, or null.
function v6groups(host) {
  const m = /^\[([0-9a-f:.]+)\]$/.exec(host);
  if (!m) return null;
  let t = m[1];
  const dotted = /^(.*:)(\d+)\.(\d+)\.(\d+)\.(\d+)$/.exec(t);
  if (dotted) {
    const o = dotted.slice(2).map(Number);
    t = dotted[1] + ((o[0] << 8) | o[1]).toString(16) + ':' + ((o[2] << 8) | o[3]).toString(16);
  }
  const halves = t.split('::');
  if (halves.length > 2) return null;
  const part = (x) => (x ? x.split(':') : []);
  const head = part(halves[0]);
  const tail = halves.length === 2 ? part(halves[1]) : [];
  const fill = 8 - head.length - tail.length;
  if (halves.length === 2 ? fill < 1 : fill !== 0) return null;
  const g = [...head, ...Array(halves.length === 2 ? fill : 0).fill('0'), ...tail].map((x) => parseInt(x, 16));
  return g.length === 8 && g.every((n) => n >= 0 && n <= 0xffff) ? g : null;
}

const localV4 = (hi) => (hi >> 8) === 127 || (hi >> 8) === 0; // 127.0.0.0/8, 0.0.0.0/8

// True for IP literals that mean "this machine": a block on `localhost` must not be sidestepped
// by 127.0.0.2, [::ffff:127.0.0.1], 0.0.0.0 and the like.
export function isLocalAddress(host) {
  const v4 = /^(\d+)\.(\d+)\.(\d+)\.(\d+)$/.exec(host);
  if (v4) return localV4(Number(v4[1]) << 8);
  const g = v6groups(host);
  if (!g) return false;
  if (g.slice(0, 5).every((n) => n === 0)) {
    if (g[5] === 0) return (g[6] === 0 && (g[7] === 0 || g[7] === 1)) || localV4(g[6]); // ::, ::1, ::a.b.c.d
    if (g[5] === 0xffff) return localV4(g[6]); // ::ffff:a.b.c.d
  }
  return false;
}

const matches = (e, p) => (p.host === e.host || p.host.endsWith('.' + e.host))
  && (e.port === undefined || e.port === p.port);

const entryKey = (e) => (e.port === undefined ? e.host : `${e.host}:${e.port}`);

export class Policy {
  constructor(rules = DEFAULT_RULES) {
    this.rules = normalizeRules(rules);
  }

  access(url) {
    if (typeof url === 'string' && url.trim().toLowerCase() === 'about:blank') return 'allow';
    const p = parseUrl(url);
    if (!p) return 'block';
    if (p.host === 'chromewebstore.google.com' || p.host.endsWith('.chromewebstore.google.com')) return 'block';
    if (p.host === 'chrome.google.com' && /^\/webstore(\/|$)/.test(p.path)) return 'block';
    if (isLocalAddress(p.host)) return 'block';
    const { sites, siteMode, allowlist } = this.rules;
    if (sites.some((e) => e.level === 'block' && matches(e, p))) return 'block';
    if (siteMode === 'allowlist' && !allowlist.some((e) => matches(e, p))) return 'block';
    if (sites.some((e) => e.level === 'ask' && matches(e, p))) return 'ask';
    return 'allow';
  }

  // The hostname a grant is about, or null for about:blank and anything that is not http(s).
  siteKey(url) {
    const p = parseUrl(url);
    return p ? p.host : null;
  }

  // Add a block entry (the only way rules change through the protocol). Returns false if it was
  // already there. Throws on a malformed host.
  addBlock(site) {
    const e = parseEntry(site);
    if (this.rules.sites.some((s) => s.level === 'block' && entryKey(s) === entryKey(e))) return false;
    this.rules.sites.push({ ...e, level: 'block' });
    return true;
  }

  static redactUrl(url) {
    const p = parseUrl(url);
    if (!p) {
      const m = typeof url === 'string' ? /^([a-z][a-z0-9+.-]*):/i.exec(url.trim()) : null;
      return m ? `${m[1].toLowerCase()}:` : '';
    }
    const dflt = DEFAULT_PORTS[p.protocol];
    return `${p.protocol}//${p.host}${p.port === dflt ? '' : ':' + p.port}/`;
  }

  status() {
    const hosts = (level) => this.rules.sites.filter((s) => s.level === level).map(entryKey);
    const { askMode, siteMode, browserApproval, allowUnattended } = this.rules;
    return { askMode, siteMode, browserApproval, allowUnattended, blocked: hosts('block'), ask: hosts('ask') };
  }
}

import { withLock } from './policy.js';
import { cleanHost, grantHostProblem } from './hosts.js';

// Per-session grants: "this conversation may use these sites". They live in chrome.storage.session,
// so they survive the MV3 service worker restarting but not a browser restart, and they are
// written only here, from a grant message on the authenticated bridge connection.
//
// Each grant message is its own record; they add up.
//   scope 'task':    ends 20 minutes after the last use, and 4 hours after it was given at the latest
//   scope 'session': ends 24 hours after it was given (never for a scheduled task: see control.js)
// A grant covers only the sites listed in it and only the session (conversation) it was given to.
// A grant may not name a public suffix, a wildcard or a port (lib/hosts.js).
// A grant for a host also covers its subdomains, except for sites the rules mark `ask`: those
// accept a 'task' grant that names that exact host and never a 'session' one.

export const TASK_IDLE_MS = 20 * 60 * 1000;
export const TASK_CAP_MS = 4 * 3600 * 1000;
export const SESSION_CAP_MS = 24 * 3600 * 1000;
export const SCOPES = ['task', 'session'];
const KEY = 'grants';

const newId = () => Array.from(crypto.getRandomValues(new Uint8Array(12)), (b) => b.toString(16).padStart(2, '0')).join('');
const idOf = (g) => g.id || `${g.session}|${g.scope}|${g.start}`;

export function isUnattended(session) {
  return typeof session === 'string' && session.startsWith('cron-');
}

const until = (g) => (g.scope === 'task' ? Math.min(g.last + TASK_IDLE_MS, g.start + TASK_CAP_MS) : g.start + SESSION_CAP_MS);

export class Grants {
  constructor(area, clock = Date.now) {
    this.area = area;
    this.clock = clock;
    this._chain = Promise.resolve(); // read-modify-write on the storage area is serialized
  }

  async _load() {
    const got = await this.area.get(KEY);
    const list = got && got[KEY];
    return Array.isArray(list) ? list : [];
  }

  // Serialized in this context and, through a lock shared with the extension pages, across them
  // (the settings page revokes grants while the worker records their use).
  _update(fn) {
    const run = this._chain.then(() => withLock('hermes-grants', async () => {
      const now = this.clock();
      const live = (await this._load()).filter((g) => until(g) > now);
      const out = fn(live, now);
      await this.area.set({ [KEY]: live });
      return out;
    }));
    this._chain = run.catch(() => {});
    return run;
  }

  // Adds a record with its own timers: a new site asked for mid-task must not cut short what the
  // session already had. Older records of the same scope that the new one fully covers are dropped.
  async grant(session, sites, scope) {
    if (typeof session !== 'string' || !session) throw new Error('session required');
    if (!SCOPES.includes(scope)) throw new Error('scope must be task or session');
    if (!Array.isArray(sites) || !sites.length || !sites.every((s) => typeof s === 'string' && s.trim())) {
      throw new Error('sites must be a non-empty list of hosts');
    }
    const hosts = [...new Set(sites.map(cleanHost))];
    for (const h of hosts) {
      const why = grantHostProblem(h);
      if (why) throw new Error(`bad site ${JSON.stringify(h)}: ${why}`);
    }
    return this._update((live, now) => {
      const g = { id: newId(), session, sites: hosts, scope, start: now, last: now };
      const keep = live.filter((x) => !(x.session === session && x.scope === scope && x.sites.every((h) => hosts.includes(h))));
      live.splice(0, live.length, ...keep, g);
      return until(g);
    });
  }

  // requireScope 'task': the site is an `ask` one, so only a task grant naming exactly this host counts.
  async allows(session, siteKey, requireScope) {
    if (typeof session !== 'string' || !session || typeof siteKey !== 'string' || !siteKey) return false;
    const now = this.clock();
    return (await this._load()).some((g) => g.session === session && until(g) > now
      && (!requireScope || g.scope === requireScope)
      && g.sites.some((h) => (requireScope ? siteKey === h : siteKey === h || siteKey.endsWith('.' + h))));
  }

  // The session just used its grants: push the idle deadline of its live task grants forward.
  async touch(session) {
    await this._update((live, now) => {
      for (const g of live) if (g.session === session && g.scope === 'task') g.last = now;
    });
  }

  async active() {
    const now = this.clock();
    return (await this._load()).filter((g) => until(g) > now)
      .map((g) => ({ id: idOf(g), session: g.session, sites: [...g.sites], scope: g.scope, until: until(g) }));
  }

  // Ends one grant now (the user pressed Revoke on the settings page). True if it was live.
  async revoke(id) {
    if (typeof id !== 'string' || !id) return false;
    return this._update((live) => {
      const i = live.findIndex((g) => idOf(g) === id);
      if (i < 0) return false;
      live.splice(i, 1);
      return true;
    });
  }
}

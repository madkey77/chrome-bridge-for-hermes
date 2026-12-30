// "Approve in Chrome": with this mode on, access is given only by a click in a window the extension
// opens itself (approve.html). The bridge asks (approval.ask) and waits for the answer; the grant is
// written here, never taken from the bridge.
//
// Who can answer: only the approve.html page shown in the window opened for that request. The
// service worker routes approval.get / approval.answer only from the extension's own approve.html
// (sender.id and sender.url), and this module also checks that the sender's window is the one it
// opened. Pages can't open or frame approve.html (it is not web-accessible), and the agent can't
// drive it: the debugger commands refuse every non-http(s) page.
//
// The answer: 'task' ("only this time") or 'session' ("this session"), the same grants and timers
// as a grant from the bridge. 'deny', a closed window or no answer within 5 minutes deny.
import { CommandError, ERR } from './protocol.js';
import { Policy } from './policy.js';
import { isUnattended } from './grants.js';
import { cleanHost, grantHostProblem } from './hosts.js';

export const APPROVAL_TIMEOUT_MS = 5 * 60 * 1000;
export const MAX_PENDING = 3;
export const MAX_SITES = 5;
export const MAX_PLAN = 2000;

const bad = (msg) => new CommandError(ERR.BAD_REQUEST, msg);
const newId = () => Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16).padStart(2, '0')).join('');
// Window and notification calls are best effort: a window the user already closed is fine.
function quietly(fn) {
  try { Promise.resolve(fn()).catch(() => {}); } catch { /* ignore */ }
}

const realTimers = { set: (fn, ms) => setTimeout(fn, ms), clear: (h) => clearTimeout(h) };

function checkRequest({ session, sites, plan }) {
  if (typeof session !== 'string' || !session || session.length > 200) throw bad('session is required');
  if (!Array.isArray(sites) || !sites.length || sites.length > MAX_SITES) throw bad(`sites must list 1 to ${MAX_SITES} hosts`);
  const hosts = [];
  for (const s of sites) {
    const h = cleanHost(s);
    const why = grantHostProblem(h);
    if (why) throw bad(`bad site ${JSON.stringify(h)}: ${why}`);
    if (!hosts.includes(h)) hosts.push(h);
  }
  if (typeof plan !== 'string' || !plan.trim()) throw bad('plan is required');
  if (plan.length > MAX_PLAN) throw bad(`plan is longer than ${MAX_PLAN} characters`);
  return { session, sites: hosts, plan: plan.trim() };
}

export class Approvals {
  // ui: { open(id) -> windowId, close(windowId), notify(id, info), clearNotice(id) }
  // rules: async () => the current rules
  constructor({ grants, rules, ui, timers = realTimers, clock = Date.now, timeoutMs = APPROVAL_TIMEOUT_MS }) {
    Object.assign(this, { grants, rules, ui, timers, clock, timeoutMs });
    this._pending = new Map(); // id -> request
  }

  get size() { return this._pending.size; }

  async ask(msg) {
    const req = checkRequest(msg || {});
    const rules = await this.rules();
    if (!rules.browserApproval) throw new CommandError(ERR.DISABLED, '"approve in Chrome" is off in the extension');
    if (isUnattended(req.session) && !rules.allowUnattended) {
      throw new CommandError(ERR.DISABLED, 'scheduled tasks cannot be granted access: turn on "allow in scheduled tasks" in the extension');
    }
    if (this._pending.size >= MAX_PENDING) throw new CommandError(ERR.BUSY, 'too many approval requests are waiting in Chrome');
    const policy = new Policy(rules);
    const sites = req.sites.map((host) => ({ host, level: policy.access(`https://${host}/`) }));
    const id = newId();
    const p = {
      ...req, sites, id, windowId: null, expiresAt: this.clock() + this.timeoutMs, done: false,
      // "This session" (24 h) is not offered for ask-every-time sites, nor to a scheduled task:
      // like a grant from the bridge, an unattended run only gets "only this time".
      sessionAllowed: !sites.some((s) => s.level === 'ask') && !isUnattended(req.session),
    };
    const result = new Promise((resolve, reject) => { p.resolve = resolve; p.reject = reject; });
    this._pending.set(id, p);
    p.timer = this.timers.set(() => this._finish(p, null), this.timeoutMs);
    try {
      p.windowId = await this.ui.open(id);
    } catch (e) {
      this._finish(p, null);
      throw new CommandError(ERR.INTERNAL, `could not open the approval window: ${e && e.message || e}`);
    }
    if (p.done) this._closeUi(p); // denied while the window was opening
    else {
      try { await this.ui.notify(id, { session: p.session, sites: req.sites }); } catch { /* the window is enough */ }
    }
    return result;
  }

  _live(id, windowId) {
    const p = typeof id === 'string' ? this._pending.get(id) : undefined;
    if (!p || p.done || p.windowId === null || p.windowId !== windowId) return null;
    return p;
  }

  // What the approval page shows. Null unless asked from the request's own window.
  details(id, windowId) {
    const p = this._live(id, windowId);
    if (!p) return null;
    return {
      session: p.session, plan: p.plan, sites: p.sites.map((s) => ({ ...s })),
      sessionAllowed: p.sessionAllowed, scheduled: isUnattended(p.session), expiresAt: p.expiresAt,
    };
  }

  async answer(id, windowId, choice) {
    const p = this._live(id, windowId);
    if (!p) throw bad('no such approval request in this window');
    if (choice === 'deny') {
      this._finish(p, null);
      return { granted: null };
    }
    if (choice !== 'task' && choice !== 'session') throw bad('answer must be task, session or deny');
    if (choice === 'session' && !p.sessionAllowed) throw bad('only "this time" can be given here (an ask-every-time site or a scheduled task)');
    p.done = true; // no second answer while the grant is written
    let until;
    try {
      until = await this.grants.grant(p.session, p.sites.map((s) => s.host), choice);
    } catch (e) {
      p.done = false;
      this._finish(p, null);
      throw e;
    }
    p.done = false;
    this._finish(p, { granted: choice, until });
    return { granted: choice, until };
  }

  // The user closed the window: that is a no.
  windowClosed(windowId) {
    for (const p of this._pending.values()) if (p.windowId === windowId) this._finish(p, null, false);
  }

  windowOf(id) {
    const p = this._pending.get(id);
    return p ? p.windowId : null;
  }

  _finish(p, result, closeWindow = true) {
    if (p.done || !this._pending.has(p.id)) return;
    p.done = true;
    this._pending.delete(p.id);
    this.timers.clear(p.timer);
    if (closeWindow) this._closeUi(p);
    else this._clearNotice(p);
    if (result) p.resolve(result);
    else p.reject(new CommandError(ERR.DENIED, 'the user did not approve this in Chrome'));
  }

  _clearNotice(p) {
    quietly(() => this.ui.clearNotice(p.id));
  }

  _closeUi(p) {
    this._clearNotice(p);
    if (p.windowId !== null) quietly(() => this.ui.close(p.windowId));
  }
}

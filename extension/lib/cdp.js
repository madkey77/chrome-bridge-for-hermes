import { CommandError, ERR } from './protocol.js';

const msgOf = (e) => String((e && e.message) || e);

function mapError(e) {
  if (e instanceof CommandError) return e;
  const msg = msgOf(e);
  if (/No tab with given id/i.test(msg)) return new CommandError(ERR.TAB_NOT_FOUND, msg);
  return new CommandError(ERR.CDP_ERROR, msg);
}

// Lazy, per-tab chrome.debugger sessions with idle auto-detach.
export class CdpSessions {
  constructor(debuggerApi, { idleDetachMs = 30000 } = {}) {
    this.dbg = debuggerApi;
    this.idleDetachMs = idleDetachMs;
    this.attached = new Set();
    this.attaching = new Map();
    this.timers = new Map();
    this.eventFns = [];
    this.detachFns = [];
    debuggerApi.onDetach.addListener((source, reason) => this._dropped(source.tabId, reason));
    debuggerApi.onEvent.addListener((source, method, params) => {
      for (const fn of this.eventFns) {
        try { fn(source.tabId, method, params || {}); } catch (_) { /* listener errors must not break CDP */ }
      }
    });
  }

  isAttached(tabId) { return this.attached.has(tabId); }
  onEvent(fn) { this.eventFns.push(fn); }
  // fn(tabId, reason) when a session ends (reason is chrome's onDetach reason, if any; user cancel, tab closed, idle detach, detachAll).
  onDetach(fn) { this.detachFns.push(fn); }

  _dropped(tabId, reason) {
    const had = this.attached.delete(tabId);
    clearTimeout(this.timers.get(tabId));
    this.timers.delete(tabId);
    if (had) for (const fn of this.detachFns) { try { fn(tabId, reason); } catch (_) { /* ignore */ } }
  }

  _touch(tabId) {
    clearTimeout(this.timers.get(tabId));
    const t = setTimeout(() => { this.detach(tabId); }, this.idleDetachMs);
    this.timers.set(tabId, t);
  }

  async _attach(tabId) {
    if (this.attached.has(tabId)) return;
    if (this.attaching.has(tabId)) return this.attaching.get(tabId);
    const p = (async () => {
      try {
        try {
          await this.dbg.attach({ tabId }, '1.3');
        } catch (e) {
          if (!/already attached/i.test(msgOf(e))) throw e;
          // Attached by this extension (race / restarted worker) or by another debugger? Probe.
          await this.dbg.sendCommand({ tabId }, 'Runtime.evaluate', { expression: '1' });
        }
        this.attached.add(tabId);
        await this.dbg.sendCommand({ tabId }, 'Runtime.enable', {});
        await this.dbg.sendCommand({ tabId }, 'Page.enable', {});
      } catch (e) {
        if (this.attached.has(tabId)) { this.attached.delete(tabId); try { await this.dbg.detach({ tabId }); } catch (_) { /* ignore */ } }
        throw mapError(e);
      } finally {
        this.attaching.delete(tabId);
      }
    })();
    this.attaching.set(tabId, p);
    return p;
  }

  async send(tabId, method, params = {}) {
    await this._attach(tabId);
    this._touch(tabId);
    try {
      return await this.dbg.sendCommand({ tabId }, method, params);
    } catch (e) {
      if (/not attached/i.test(msgOf(e))) {
        // Detached behind our back (e.g. infobar Cancel): reattach once and retry.
        this._dropped(tabId);
        await this._attach(tabId);
        this._touch(tabId);
        try { return await this.dbg.sendCommand({ tabId }, method, params); } catch (e2) { throw mapError(e2); }
      }
      throw mapError(e);
    }
  }

  async detach(tabId) {
    if (!this.attached.has(tabId)) return;
    try { await this.dbg.detach({ tabId }); } catch (_) { /* already gone */ }
    this._dropped(tabId);
  }

  async detachAll() {
    await Promise.all([...this.attached].map((id) => this.detach(id)));
  }
}

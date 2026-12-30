import { OVERLAY_SOURCE, overlaySource } from './overlay.js';

const BADGE = {
  off: { text: '', color: null },
  connected: { text: 'ON', color: '#16a34a' },
  busy: { text: '…', color: '#d97706' },
  paused: { text: 'II', color: '#dc2626' },
  error: { text: '!', color: '#dc2626' },
};
const BINDING = '__hermesStop';
const SHOW = '__hermesOverlay.show()';
const HIDE = 'window.__hermesOverlay && window.__hermesOverlay.hide()';
export const HIDE_EXPR = HIDE;
export const SHOW_EXPR = `window.${SHOW}`;

export class Feedback {
  constructor({ chrome, cdp, storage, overlayIdleMs = 10000, overlayText = null }) {
    this.overlaySource = overlayText ? overlaySource(overlayText) : OVERLAY_SOURCE;
    this.chrome = chrome;
    this.cdp = cdp;
    this.storage = storage;
    this.overlayIdleMs = overlayIdleMs;
    this._paused = false;
    this._state = 'off';
    this.installed = new Set(); // tabs with binding + new-document script for the current attach
    this.idleTimers = new Map();
    cdp.onEvent((tabId, method, params) => {
      if (method === 'Runtime.bindingCalled' && params && params.name === BINDING) this.pause();
    });
    cdp.onDetach((tabId, reason) => {
      // The user pressed Cancel on the debugging infobar: stop, do not silently reattach.
      if (reason === 'canceled_by_user') this.pause().catch(() => {});
      this.installed.delete(tabId);
      clearTimeout(this.idleTimers.get(tabId));
      this.idleTimers.delete(tabId);
    });
  }

  get paused() { return this._paused; }

  // Restore the persisted pause flag (call once at startup).
  async load() {
    const got = await this.storage.get('paused');
    this._paused = !!(got && got.paused);
    await this._applyBadge();
  }

  async _applyBadge() {
    const b = BADGE[this._paused ? 'paused' : this._state];
    await this.chrome.action.setBadgeText({ text: b.text });
    if (b.color) await this.chrome.action.setBadgeBackgroundColor({ color: b.color });
  }

  async setState(state) {
    if (!BADGE[state]) throw new Error('unknown state ' + state);
    this._state = state;
    await this._applyBadge();
  }

  async pause() {
    this._paused = true;
    await this.storage.set({ paused: true });
    await this._applyBadge();
  }

  async resume() {
    this._paused = false;
    await this.storage.set({ paused: false });
    await this._applyBadge();
  }

  // Group membership lives in Chrome (survives service worker restarts).
  async hermesGroupIds() {
    const groups = await this.chrome.tabGroups.query({ title: 'Hermes' });
    return new Set(groups.map((g) => g.id));
  }

  async isHermesTab(tabId) {
    let tab;
    try { tab = await this.chrome.tabs.get(tabId); } catch (_) { return false; }
    return (await this.hermesGroupIds()).has(tab.groupId);
  }

  async addToGroup(tabId) {
    const tab = await this.chrome.tabs.get(tabId);
    const groups = (await this.chrome.tabGroups.query({ title: 'Hermes' }))
      .filter((g) => g.windowId === undefined || g.windowId === tab.windowId);
    let groupId;
    if (groups.length) {
      groupId = await this.chrome.tabs.group({ tabIds: [tabId], groupId: groups[0].id });
    } else {
      groupId = await this.chrome.tabs.group({ tabIds: [tabId] });
      await this.chrome.tabGroups.update(groupId, { title: 'Hermes', color: 'blue' });
    }
    return groupId;
  }

  async showOverlay(tabId) {
    if (!this.installed.has(tabId)) {
      await this.cdp.send(tabId, 'Runtime.addBinding', { name: BINDING });
      await this.cdp.send(tabId, 'Page.addScriptToEvaluateOnNewDocument', { source: this.overlaySource });
      this.installed.add(tabId);
    }
    await this.cdp.send(tabId, 'Runtime.evaluate', {
      expression: `${this.overlaySource}\nwindow.${SHOW}`,
      returnByValue: true,
    });
    this._scheduleHide(tabId);
  }

  async hideOverlay(tabId) {
    clearTimeout(this.idleTimers.get(tabId));
    this.idleTimers.delete(tabId);
    if (!this.cdp.isAttached(tabId)) return;
    try {
      await this.cdp.send(tabId, 'Runtime.evaluate', { expression: HIDE, returnByValue: true });
    } catch (_) { /* tab gone or page navigating: nothing to hide */ }
  }

  _scheduleHide(tabId) {
    clearTimeout(this.idleTimers.get(tabId));
    this.idleTimers.set(tabId, setTimeout(() => { this.hideOverlay(tabId); }, this.overlayIdleMs));
  }

  async withOverlayHidden(tabId, fn) {
    const wasInstalled = this.installed.has(tabId);
    if (wasInstalled) {
      try { await this.cdp.send(tabId, 'Runtime.evaluate', { expression: HIDE, returnByValue: true }); } catch (_) { /* ignore */ }
    }
    try {
      return await fn();
    } finally {
      if (wasInstalled) {
        try {
          await this.cdp.send(tabId, 'Runtime.evaluate', { expression: SHOW_EXPR, returnByValue: true });
          this._scheduleHide(tabId);
        } catch (_) { /* ignore */ }
      }
    }
  }
}

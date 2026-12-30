import { CommandError, ERR } from './protocol.js';
import { resolveTab as resolveTabIn, guardBefore, guardAfter, guardUrl } from './guard.js';

// Kept safely below the bridge's 30 s request timeout so tabs.open/page.navigate answer
// (result or their own TIMEOUT) before the bridge gives up.
export const NAV_TIMEOUT_MS = 25000;
const SCREENSHOT_TIMEOUT_MS = 5000;
const POLL_MS = 250;
const NAV_POLL_MS = 100;
const DEFAULT_MAX_CHARS = 50000;
const DEFAULT_WAIT_MS = 10000;

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const bad = (msg) => new CommandError(ERR.BAD_REQUEST, msg);
const J = (v) => JSON.stringify(v);

const REQUIRED = { 'tabs.open': ['url'], 'tabs.close': ['tabId'], 'page.type': ['text'] };

// Selector lookup snippets: user input is always embedded via JSON.stringify.
const q = (selector) => `document.querySelector(${J(selector)})`;

export function createCommands({ chrome, cdp, feedback, screenshotTimeoutMs = SCREENSHOT_TIMEOUT_MS }) {
  // Navigation evidence per tab: a new main-frame document or a same-document navigation.
  const navWaiters = new Map(); // tabId -> Set<fn>
  cdp.onEvent((tabId, method, params) => {
    const isNav = (method === 'Page.frameNavigated' && params.frame && !params.frame.parentId)
      || method === 'Page.navigatedWithinDocument';
    if (!isNav) return;
    for (const fn of [...(navWaiters.get(tabId) || [])]) fn();
  });
  // Register BEFORE issuing the navigation; returns {promise, cancel}.
  function expectNavigation(tabId, timeoutMs = NAV_TIMEOUT_MS) {
    let done, timer, fn;
    const set = navWaiters.get(tabId) || new Set();
    navWaiters.set(tabId, set);
    const cleanup = () => { clearTimeout(timer); set.delete(fn); };
    const promise = new Promise((resolve, reject) => {
      done = resolve;
      fn = () => { cleanup(); resolve(); };
      set.add(fn);
      timer = setTimeout(() => { cleanup(); reject(new CommandError(ERR.TIMEOUT, 'navigation did not start')); }, timeoutMs);
    });
    promise.catch(() => {});
    return { promise, cancel: cleanup };
  }

  const resolveTab = (args) => resolveTabIn(chrome, args);

  // Resolve the target tab and show the overlay on it (page.* commands).
  async function pageTab(args) {
    const tab = await resolveTab(args);
    await feedback.showOverlay(tab.id);
    return tab;
  }

  async function evalIn(tabId, expression) {
    const r = await cdp.send(tabId, 'Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true });
    if (r && r.exceptionDetails) {
      const d = r.exceptionDetails;
      throw new CommandError(ERR.CDP_ERROR, (d.exception && d.exception.description) || d.text || 'evaluation failed');
    }
    return r && r.result ? r.result.value : undefined;
  }

  async function waitComplete(tabId, timeoutMs = NAV_TIMEOUT_MS) {
    const start = Date.now();
    await sleep(Math.min(50, NAV_POLL_MS));
    for (;;) {
      let state;
      try { state = await evalIn(tabId, 'document.readyState'); } catch (e) {
        if (e.code === ERR.TAB_NOT_FOUND) throw e;
        state = null; // execution context may be swapping during navigation
      }
      if (state === 'complete') return;
      if (Date.now() - start >= timeoutMs) throw new CommandError(ERR.TIMEOUT, 'page did not finish loading');
      await sleep(NAV_POLL_MS);
    }
  }

  async function tabInfo(tabId) { return chrome.tabs.get(tabId); }

  async function centerOf(tabId, selector) {
    const v = await evalIn(tabId, `(() => {
      let el;
      try { el = ${q(selector)}; } catch (e) { return { badSelector: String(e.message) }; }
      if (!el) return null;
      el.scrollIntoView({ block: "center", inline: "center", behavior: "instant" });
      const r = el.getBoundingClientRect();
      if (!(r.width > 0 && r.height > 0)) return { notVisible: true };
      return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
    })()`);
    if (v && v.badSelector) throw bad('invalid selector: ' + v.badSelector);
    if (!v) throw new CommandError(ERR.ELEMENT_NOT_FOUND, `No element matches ${selector}`);
    if (v.notVisible) throw new CommandError(ERR.ELEMENT_NOT_FOUND, `element not visible: ${selector}`);
    return v;
  }

  return {
    async 'tabs.list'() {
      const tabs = await chrome.tabs.query({});
      const hg = await feedback.hermesGroupIds();
      return {
        tabs: tabs.map((t) => ({
          tabId: t.id, windowId: t.windowId, url: t.url || '', title: t.title || '',
          active: !!t.active, hermes: hg.has(t.groupId),
        })),
      };
    },

    async 'tabs.open'(args) {
      const tab = await chrome.tabs.create({ url: args.url, active: args.active !== false });
      await feedback.addToGroup(tab.id);
      const start = Date.now();
      for (;;) {
        const t = await tabInfo(tab.id);
        if (t.status === 'complete' || Date.now() - start >= NAV_TIMEOUT_MS) return { tabId: tab.id, url: t.url || args.url };
        await sleep(NAV_POLL_MS);
      }
    },

    async 'tabs.close'(args) {
      const tab = await resolveTab(args);
      await chrome.tabs.remove(tab.id);
      return { closed: true };
    },

    // guard.check(url): the site rules for a URL only known once the command runs (dispatch passes it).
    async 'page.navigate'(args, guard) {
      const { url, action } = args;
      if (url === undefined && action === undefined) throw bad('url or action required');
      if (url !== undefined && typeof url !== 'string') throw bad('url must be a string');
      if (action !== undefined && !['back', 'forward', 'reload'].includes(action)) throw bad('action must be back|forward|reload');
      const tab = await pageTab(args);
      const start = Date.now();
      const nav = expectNavigation(tab.id);
      try {
        if (url !== undefined) {
          const r = await cdp.send(tab.id, 'Page.navigate', { url });
          if (r && r.errorText) throw new CommandError(ERR.CDP_ERROR, r.errorText);
        } else if (action === 'reload') {
          await cdp.send(tab.id, 'Page.reload', {});
        } else {
          const h = await cdp.send(tab.id, 'Page.getNavigationHistory', {});
          const i = h.currentIndex + (action === 'back' ? -1 : 1);
          const entry = h.entries && h.entries[i];
          if (!entry) throw new CommandError(ERR.CDP_ERROR, `No ${action} history entry`);
          // Check the entry before loading it: going back is a request with the user's cookies.
          if (!guard || typeof guard.check !== 'function') throw new CommandError(ERR.INTERNAL, 'site rules are not available');
          await guard.check(entry.url);
          await cdp.send(tab.id, 'Page.navigateToHistoryEntry', { entryId: entry.id });
        }
        await nav.promise;
      } finally {
        nav.cancel();
      }
      await waitComplete(tab.id, Math.max(0, NAV_TIMEOUT_MS - (Date.now() - start)));
      const t = await tabInfo(tab.id);
      return { tabId: tab.id, url: t.url || '', title: t.title || '' };
    },

    async 'page.read'(args) {
      const format = args.format === undefined ? 'text' : args.format;
      if (!['text', 'html', 'ax'].includes(format)) throw bad('format must be text|html|ax');
      const maxChars = args.maxChars === undefined ? DEFAULT_MAX_CHARS : args.maxChars;
      if (!Number.isInteger(maxChars) || maxChars < 0) throw bad('maxChars must be a non-negative integer');
      const tab = await pageTab(args);
      let content;
      if (format === 'ax') {
        const r = await cdp.send(tab.id, 'Accessibility.getFullAXTree', {});
        content = flattenAx((r && r.nodes) || []);
      } else {
        const sel = args.selector;
        const root = sel === undefined
          ? (format === 'html' ? 'document.documentElement' : 'document.body')
          : q(sel);
        const prop = format === 'html' ? 'outerHTML' : 'innerText';
        content = await evalIn(tab.id, `(() => { let el; try { el = ${root}; } catch (e) { return { badSelector: String(e.message) }; } return el ? el.${prop} : null; })()`);
        if (content && typeof content === 'object' && content.badSelector) throw bad('invalid selector: ' + content.badSelector);
        if (content === null || content === undefined) throw new CommandError(ERR.ELEMENT_NOT_FOUND, `No element matches ${sel}`);
      }
      const truncated = content.length > maxChars;
      if (truncated) content = content.slice(0, maxChars);
      const t = await tabInfo(tab.id);
      return { tabId: tab.id, url: t.url || '', title: t.title || '', format, content, truncated };
    },

    async 'page.click'(args) {
      const hasXY = typeof args.x === 'number' && typeof args.y === 'number';
      if (typeof args.selector !== 'string' && !hasXY) throw bad('selector or x,y required');
      const button = args.button || 'left';
      if (!['left', 'middle', 'right'].includes(button)) throw bad('button must be left|middle|right');
      const clickCount = args.clickCount === undefined ? 1 : args.clickCount;
      const tab = await pageTab(args);
      const { x, y } = typeof args.selector === 'string' ? await centerOf(tab.id, args.selector) : { x: args.x, y: args.y };
      await cdp.send(tab.id, 'Input.dispatchMouseEvent', { type: 'mouseMoved', x, y });
      await cdp.send(tab.id, 'Input.dispatchMouseEvent', { type: 'mousePressed', x, y, button, clickCount });
      await cdp.send(tab.id, 'Input.dispatchMouseEvent', { type: 'mouseReleased', x, y, button, clickCount });
      return { x, y };
    },

    async 'page.type'(args) {
      if (typeof args.text !== 'string') throw bad('text must be a string');
      const tab = await pageTab(args);
      if (typeof args.selector === 'string') {
        const st = await evalIn(tab.id, `(() => {
          let el;
          try { el = ${q(args.selector)}; } catch (e) { return "missing"; }
          if (!el) return "missing";
          el.scrollIntoView({ block: "center" });
          el.focus();
          const on = () => el === document.activeElement || el.contains(document.activeElement);
          if (!on()) {
            const inner = el.querySelector('input, textarea, select, [contenteditable]:not([contenteditable="false"]), [tabindex]');
            if (inner) inner.focus();
          }
          return on() ? "ok" : "nofocus";
        })()`);
        if (st === 'nofocus') throw new CommandError(ERR.ELEMENT_NOT_FOUND, `element not focusable: ${args.selector}`);
        if (st !== 'ok') throw new CommandError(ERR.ELEMENT_NOT_FOUND, `No element matches ${args.selector}`);
      }
      if (args.clear) {
        await evalIn(tab.id, `(() => {
          const el = document.activeElement;
          if (!el) return false;
          if ("value" in el) { el.value = ""; el.dispatchEvent(new Event("input", { bubbles: true })); }
          else if (el.isContentEditable) { document.execCommand("selectAll"); document.execCommand("delete"); }
          return true;
        })()`);
      }
      await cdp.send(tab.id, 'Input.insertText', { text: args.text });
      if (args.submit) {
        await cdp.send(tab.id, 'Input.dispatchKeyEvent', { type: 'keyDown', key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13, text: '\r' });
        await cdp.send(tab.id, 'Input.dispatchKeyEvent', { type: 'keyUp', key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13 });
      }
      return { typed: args.text.length };
    },

    async 'page.screenshot'(args) {
      const format = args.format === undefined ? 'png' : args.format;
      if (!['png', 'jpeg'].includes(format)) throw bad('format must be png|jpeg');
      const tab = await pageTab(args);
      if (args.activate) await chrome.tabs.update(tab.id, { active: true });
      // Capture in CSS px (scale 1/DPR) so image pixels match page.click {x,y}. Clip x/y are
      // document coordinates, so anchor at the current scroll offset to get what is on screen.
      const m = await evalIn(tab.id, '({ w: innerWidth, h: innerHeight, dpr: devicePixelRatio, x: scrollX, y: scrollY })');
      if (!m || !(m.w > 0 && m.h > 0 && m.dpr > 0)) throw new CommandError(ERR.CDP_ERROR, 'cannot read viewport size');
      const params = { format, clip: { x: m.x || 0, y: m.y || 0, width: m.w, height: m.h, scale: 1 / m.dpr } };
      if (format === 'jpeg' && args.quality !== undefined) params.quality = args.quality;
      const r = await feedback.withOverlayHidden(tab.id, () => withTimeout(
        cdp.send(tab.id, 'Page.captureScreenshot', params), screenshotTimeoutMs,
        `screenshot timed out after ${screenshotTimeoutMs / 1000}s: the tab is probably not visible `
        + '(background tab, minimized or covered window); switch to it or pass activate:true'));
      return { mime: `image/${format}`, data: r.data, width: Math.round(m.w), height: Math.round(m.h) };
    },

    async 'page.wait'(args) {
      const { selector, text, urlIncludes } = args;
      if (selector === undefined && text === undefined && urlIncludes === undefined) {
        throw bad('one of selector, text, urlIncludes required');
      }
      const timeoutMs = args.timeoutMs === undefined ? DEFAULT_WAIT_MS : args.timeoutMs;
      if (typeof timeoutMs !== 'number' || timeoutMs < 0) throw bad('timeoutMs must be a non-negative number');
      const tab = await pageTab(args);
      const checks = [];
      if (selector !== undefined) {
        checks.push(args.visible
          ? `(() => { const el = ${q(selector)}; if (!el) return false; const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; })()`
          : `!!${q(selector)}`);
      }
      if (text !== undefined) checks.push(`(document.body ? document.body.innerText : "").includes(${J(text)})`);
      if (urlIncludes !== undefined) checks.push(`location.href.includes(${J(urlIncludes)})`);
      const expr = `(() => { try { return ${checks.map((c) => `(${c})`).join(' && ')}; } catch (e) { return false; } })()`;
      const start = Date.now();
      for (;;) {
        let ok = false;
        try { ok = (await evalIn(tab.id, expr)) === true; } catch (e) {
          if (e.code === ERR.TAB_NOT_FOUND) throw e;
        }
        const elapsedMs = Date.now() - start;
        if (ok) return { matched: true, elapsedMs };
        if (elapsedMs >= timeoutMs) throw new CommandError(ERR.TIMEOUT, `condition not met within ${timeoutMs}ms`);
        await sleep(Math.min(POLL_MS, timeoutMs - elapsedMs));
      }
    },
  };
}

function withTimeout(promise, ms, message) {
  promise.catch(() => {}); // a late failure after the timeout must not be unhandled
  let timer;
  const timeout = new Promise((_, reject) => {
    timer = setTimeout(() => reject(new CommandError(ERR.CDP_ERROR, message)), ms);
  });
  return Promise.race([promise, timeout]).finally(() => clearTimeout(timer));
}

function flattenAx(nodes) {
  const byId = new Map(nodes.map((n) => [n.nodeId, n]));
  const lines = [];
  const seen = new Set();
  const walk = (n, depth) => {
    if (seen.has(n.nodeId)) return;
    seen.add(n.nodeId);
    let d = depth;
    if (!n.ignored) {
      const role = (n.role && n.role.value) || '';
      const name = (n.name && n.name.value) || '';
      lines.push('  '.repeat(depth) + role + (name ? ` "${name}"` : ''));
      d = depth + 1;
    }
    for (const id of n.childIds || []) { const c = byId.get(id); if (c) walk(c, d); }
  };
  for (const n of nodes) if (!n.parentId || !byId.has(n.parentId)) walk(n, 0);
  return lines.join('\n');
}

// ctx = { chrome, policy, grants, session }: the site rules and the session's grants are enforced
// here, so no command reaches a page without passing them. A missing ctx fails closed.
export async function dispatch(commands, feedback, cmd, args, ctx) {
  if (typeof cmd !== 'string' || !Object.prototype.hasOwnProperty.call(commands, cmd)) {
    throw new CommandError(ERR.UNKNOWN_COMMAND, `Unknown command: ${cmd}`);
  }
  if (args === undefined) args = {};
  if (args === null || typeof args !== 'object' || Array.isArray(args)) throw bad('args must be an object');
  if (!ctx || !ctx.policy || !ctx.chrome) throw new CommandError(ERR.INTERNAL, 'site rules are not available');
  if (feedback.paused) throw new CommandError(ERR.PAUSED, 'Hermes is paused; resume it from the extension popup');
  for (const k of REQUIRED[cmd] || []) {
    if (args[k] === undefined || args[k] === null) throw bad(`missing required field: ${k}`);
  }
  if (typeof ctx.session !== 'string' || !ctx.session) throw bad('session is required');
  const { args: checked, trace } = await guardBefore(ctx, cmd, args);
  await feedback.setState('busy');
  try {
    const guard = { check: (url) => guardUrl(ctx, cmd, url, trace) };
    const result = await commands[cmd](checked, guard);
    const out = await guardAfter(ctx, cmd, checked, result, trace);
    if (trace.used) await ctx.grants.touch(ctx.session);
    return out;
  } finally {
    await feedback.setState('connected');
  }
}

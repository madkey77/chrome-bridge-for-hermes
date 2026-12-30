// Enforces the site rules around a command: before it runs (target tab / URL) and after it
// ran (the tab may have been redirected while the command was working).
import { CommandError, ERR } from './protocol.js';
import { Policy, BLOCKED_TITLE, ASK_TITLE } from './policy.js';
import { isUnattended } from './grants.js';

// Commands that target an existing tab (tabId, or the active tab when omitted).
const TAB_CMDS = new Set(['page.read', 'page.screenshot', 'page.wait', 'page.click', 'page.type', 'page.navigate', 'tabs.close']);
// Commands that load the URL given in args.
const URL_CMDS = new Set(['tabs.open', 'page.navigate']);
// Commands whose result reflects page content: dropped if the tab ended up somewhere it may not be.
const CONTENT_CMDS = new Set(['page.read', 'page.screenshot', 'page.wait']);
// Commands that only look. Under askMode 'actions' they run on allowed sites without a grant.
export const READ_CMDS = new Set(['tabs.list', 'page.read', 'page.screenshot', 'page.wait']);

export async function resolveTab(chrome, args) {
  if (args.tabId !== undefined) {
    if (typeof args.tabId !== 'number') throw new CommandError(ERR.BAD_REQUEST, 'tabId must be a number');
    try { return await chrome.tabs.get(args.tabId); } catch {
      throw new CommandError(ERR.TAB_NOT_FOUND, `No tab with id ${args.tabId}`);
    }
  }
  const [tab] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
  if (!tab) throw new CommandError(ERR.TAB_NOT_FOUND, 'No active tab');
  return tab;
}

// URLs a tab is at or is about to be at: a pending navigation counts too.
const tabUrls = (tab) => [tab.url || '', ...(tab.pendingUrl ? [tab.pendingUrl] : [])];

// Grants are consulted only when the session may have them: a scheduled (unattended) session
// gets none unless the user turned allowUnattended on.
const unattendedOff = (ctx) => isUnattended(ctx.session) && !ctx.policy.rules.allowUnattended;

async function granted(ctx, siteKey, requireScope) {
  if (!ctx.grants || !siteKey) return false;
  if (unattendedOff(ctx)) return false;
  return ctx.grants.allows(ctx.session, siteKey, requireScope);
}

// Throws unless `cmd` may use `url`. Never puts more than the site's host in the message.
//   block                 -> BLOCKED_SITE
//   ask site              -> needs a task grant naming that site, whatever askMode says
//   scheduled session     -> DISABLED unless allowUnattended is on, whatever askMode says
//   allowed site          -> askMode 'never' runs; 'actions' lets reads run; otherwise a grant is needed
// trace.used is set when a grant was what let it through (so the caller can keep the grant alive).
async function check(ctx, cmd, url, trace) {
  const { policy } = ctx;
  const level = policy.access(url);
  if (level === 'block') throw new CommandError(ERR.BLOCKED_SITE, `${Policy.redactUrl(url) || 'this URL'} is blocked`);
  if (unattendedOff(ctx)) {
    throw new CommandError(ERR.DISABLED, 'scheduled tasks are turned off: enable "allow in scheduled tasks" in the extension settings');
  }
  const key = policy.siteKey(url);
  if (level === 'allow') {
    const { askMode } = policy.rules;
    if (key === null || askMode === 'never' || (askMode === 'actions' && READ_CMDS.has(cmd))) return;
  }
  if (await granted(ctx, key, level === 'ask' ? 'task' : undefined)) {
    trace.used = true;
    return;
  }
  throw new CommandError(ERR.APPROVAL_REQUIRED, `approval required: ${JSON.stringify({ site: key })}`);
}

// For a command that finds out where it is going while it runs (page.navigate back/forward reads
// the history entry): check that URL before loading it. Throws like check().
export async function guardUrl(ctx, cmd, url, trace) {
  await check(ctx, cmd, url, trace);
}

// Runs before the command. Returns { args, trace }: the args to run it with (when the command
// targets a tab, tabId is pinned to the tab that was checked, so it cannot change between check
// and use) and whether a grant was used.
export async function guardBefore(ctx, cmd, args) {
  const out = { ...args };
  const trace = { used: false };
  if (TAB_CMDS.has(cmd)) {
    const tab = await resolveTab(ctx.chrome, args);
    for (const u of tabUrls(tab)) await check(ctx, cmd, u, trace);
    out.tabId = tab.id;
  }
  if (URL_CMDS.has(cmd) && args.url !== undefined) await check(ctx, cmd, args.url, trace);
  return { args: out, trace };
}

// Runs after the command succeeded. Returns the result to hand back (possibly redacted) or throws.
export async function guardAfter(ctx, cmd, args, result, trace) {
  if (CONTENT_CMDS.has(cmd)) {
    let tab;
    try { tab = await ctx.chrome.tabs.get(args.tabId); } catch {
      throw new CommandError(ERR.TAB_NOT_FOUND, `No tab with id ${args.tabId}`);
    }
    for (const u of tabUrls(tab)) await check(ctx, cmd, u, trace); // throws: the result is dropped
    return result;
  }
  if (cmd === 'tabs.list') return redactTabs(ctx, result);
  if (URL_CMDS.has(cmd) && result && typeof result.url === 'string') {
    try {
      await check(ctx, cmd, result.url, trace);
    } catch {
      const { title, ...rest } = result; // landed somewhere it may not see (redirect)
      return { ...rest, url: Policy.redactUrl(result.url), blocked: true };
    }
  }
  return result;
}

// Tabs the session may not see are reduced to their origin: block tabs, ask tabs without a task
// grant, and (when reading needs a grant, or the session is a scheduled one that is switched off)
// allowed tabs without a grant for their site.
export async function redactTabs(ctx, result) {
  if (!result || !Array.isArray(result.tabs)) return result;
  const needGrant = ctx.policy.rules.askMode === 'always' || unattendedOff(ctx);
  const hide = (t, key) => ({ ...t, url: Policy.redactUrl(t.url), title: ASK_TITLE, approvalRequired: true, site: key });
  const tabs = [];
  for (const t of result.tabs) {
    const level = t && typeof t === 'object' ? ctx.policy.access(t.url) : 'allow';
    const key = level === 'block' ? null : ctx.policy.siteKey(t && t.url);
    if (level === 'block') {
      tabs.push({ ...t, url: Policy.redactUrl(t.url), title: BLOCKED_TITLE, blocked: true });
    } else if (level === 'ask' && !(await granted(ctx, key, 'task'))) {
      tabs.push(hide(t, key));
    } else if (level === 'allow' && needGrant && key && !(await granted(ctx, key))) {
      tabs.push(hide(t, key));
    } else {
      tabs.push(t);
    }
  }
  return { ...result, tabs };
}

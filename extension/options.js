// The settings page. It writes the rules and revokes grants itself (an extension page); the
// service worker exposes no message for that, so nothing outside the extension can.
import { loadRules } from './lib/policy.js';
import { Grants } from './lib/grants.js';
import { setAskMode, setOption, addSite, removeSite, siteList, revokeGrant } from './lib/settings.js';
import { t, localize, uiLanguage } from './lib/i18n.js';

const local = chrome.storage.local;
const grants = new Grants(chrome.storage.session);
const $ = (id) => document.getElementById(id);
let rules = null;
let toastTimer = null;

function toast(text) {
  const el = $('toast');
  el.textContent = text;
  el.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove('show'), 1600);
}

function levelLabel(level) {
  switch (level) {
    case 'allow': return t('levelAllow');
    case 'ask': return t('levelAsk');
    default: return t('levelBlock');
  }
}

function levelsFor(mode, current) {
  // "Allowed" only means something in allowlist mode; keep it visible for an existing entry.
  const out = mode === 'allowlist' ? ['allow', 'ask', 'block'] : ['ask', 'block'];
  if (current && !out.includes(current)) out.unshift(current);
  return out;
}

function fillSelect(select, levels, value) {
  select.textContent = '';
  for (const l of levels) {
    const o = document.createElement('option');
    o.value = l;
    o.textContent = levelLabel(l);
    select.append(o);
  }
  select.value = value;
}

function confirmNever() {
  const dlg = $('neverDialog');
  return new Promise((resolve) => {
    dlg.returnValue = 'cancel';
    dlg.addEventListener('close', () => resolve(dlg.returnValue === 'confirm'), { once: true });
    dlg.showModal();
  });
}

function renderRules() {
  for (const r of document.querySelectorAll('input[name="askMode"]')) r.checked = r.value === rules.askMode;
  for (const r of document.querySelectorAll('input[name="siteMode"]')) r.checked = r.value === rules.siteMode;
  for (const k of ['browserApproval', 'allowUnattended', 'updateCheck']) $(k).checked = !!rules[k];
  $('modeHint').textContent = rules.siteMode === 'allowlist' ? t('modeAllowlistHint') : t('modeBlocklistHint');

  const body = $('sites');
  body.textContent = '';
  const list = siteList(rules);
  if (!list.length) {
    const tr = document.createElement('tr');
    tr.className = 'empty';
    const td = document.createElement('td');
    td.colSpan = 3;
    td.textContent = t('noSites');
    tr.append(td);
    body.append(tr);
  }
  for (const e of list) {
    const tr = document.createElement('tr');
    tr.dataset.level = e.level;
    const host = document.createElement('td');
    host.textContent = e.host;
    const rule = document.createElement('td');
    const sel = document.createElement('select');
    sel.setAttribute('aria-label', t('ruleFor', [e.host]));
    fillSelect(sel, levelsFor(rules.siteMode, e.level), e.level);
    sel.addEventListener('change', () => change(() => addSite(local, e.host, sel.value)));
    rule.append(sel);
    const act = document.createElement('td');
    const rm = document.createElement('button');
    rm.type = 'button';
    rm.className = 'btn quiet';
    rm.textContent = t('remove');
    rm.setAttribute('aria-label', t('removeSite', [e.host]));
    rm.addEventListener('click', () => change(() => removeSite(local, e.host), t('removed')));
    act.append(rm);
    tr.append(host, rule, act);
    body.append(tr);
  }
  const keep = $('newLevel').value;
  const levels = levelsFor(rules.siteMode);
  fillSelect($('newLevel'), levels, levels.includes(keep) ? keep : 'block');
}

function scopeLabel(scope) {
  return scope === 'session' ? t('scopeSession') : t('scopeTask');
}

async function renderGrants() {
  const ul = $('grants');
  ul.textContent = '';
  let list = [];
  try { list = await grants.active(); } catch { /* unavailable */ }
  if (!list.length) {
    const li = document.createElement('li');
    li.className = 'empty';
    li.textContent = t('noGrants');
    ul.append(li);
    return;
  }
  const time = new Intl.DateTimeFormat(uiLanguage(), { hour: '2-digit', minute: '2-digit' });
  const dayTime = new Intl.DateTimeFormat(uiLanguage(), { weekday: 'short', hour: '2-digit', minute: '2-digit' });
  const today = new Date().toDateString();
  const fmt = { format: (d) => (d.toDateString() === today ? time : dayTime).format(d) };
  for (const g of list.sort((a, b) => a.session.localeCompare(b.session) || a.until - b.until)) {
    const li = document.createElement('li');
    const who = document.createElement('span');
    who.className = 'who';
    who.textContent = g.session;
    const what = document.createElement('span');
    what.className = 'what';
    const sites = document.createElement('b');
    sites.textContent = g.sites.join(', ');
    what.append(sites, ` · ${scopeLabel(g.scope)} · ${t('until', [fmt.format(new Date(g.until))])}`);
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'btn secondary';
    btn.textContent = t('revoke');
    btn.setAttribute('aria-label', t('revokeFor', [g.session]));
    btn.addEventListener('click', async () => {
      btn.disabled = true;
      await revokeGrant(grants, g.id);
      await renderGrants();
      toast(t('revoked'));
    });
    li.append(who, what, btn);
    ul.append(li);
  }
}

async function change(fn, message = t('saved')) {
  try {
    await fn();
    toast(message);
  } finally {
    rules = await loadRules(local);
    renderRules();
  }
}

for (const r of document.querySelectorAll('input[name="askMode"]')) {
  r.addEventListener('change', () => change(async () => {
    if (!(await setAskMode(local, r.value, confirmNever))) throw new Error('cancelled');
  }).catch(() => {}));
}
for (const r of document.querySelectorAll('input[name="siteMode"]')) {
  r.addEventListener('change', () => change(() => setOption(local, 'siteMode', r.value)));
}
for (const k of ['browserApproval', 'allowUnattended', 'updateCheck']) {
  $(k).addEventListener('change', () => change(() => setOption(local, k, $(k).checked)));
}

$('addForm').addEventListener('submit', async (ev) => {
  ev.preventDefault();
  const host = $('newHost').value.trim();
  const showError = (text) => {
    $('addError').textContent = text;
    $('addError').hidden = !text;
    $('newHost').setAttribute('aria-invalid', text ? 'true' : 'false');
  };
  showError('');
  if (!host) { showError(t('addEmpty')); $('newHost').focus(); return; }
  try {
    await change(() => addSite(local, host.replace(/^[a-z]+:\/\//i, '').split('/')[0], $('newLevel').value), t('added'));
    $('newHost').value = '';
  } catch {
    showError(t('addBad'));
    $('newHost').focus();
  }
});

chrome.storage.onChanged.addListener(async (changes, area) => {
  if (area === 'local' && changes.rules) {
    rules = await loadRules(local); // e.g. a block Hermes added: shown at once
    renderRules();
  }
  if (area === 'session' && changes.grants) await renderGrants();
});

async function init() {
  localize();
  $('version').textContent = t('versionLine', [chrome.runtime.getManifest().version]);
  rules = await loadRules(local);
  renderRules();
  await renderGrants();
  if (location.hash === '#access') $('access').scrollIntoView();
}

init();

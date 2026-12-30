// The approval window. It shows what the service worker holds for this request (the page content
// of a tab can't reach this window, and no other extension can message the worker), and answers
// only on real clicks, after a short delay so a click meant for something else can't land here.
import { t, localize } from './lib/i18n.js';

const $ = (id) => document.getElementById(id);
const id = new URLSearchParams(location.search).get('id') || '';
const ARM_MS = 700;
let timer = null;

function gone() {
  clearInterval(timer);
  $('ask').hidden = true;
  $('gone').hidden = false;
  $('close').focus();
}

function tagFor(level) {
  if (level === 'ask') return { cls: 'ask', text: t('tagAsk') };
  if (level === 'block') return { cls: 'block', text: t('tagBlocked') };
  return null;
}

function showExpiry(expiresAt) {
  const left = Math.max(0, Math.round((expiresAt - Date.now()) / 1000));
  const mm = String(Math.floor(left / 60));
  const ss = String(left % 60).padStart(2, '0');
  $('expires').textContent = t('approveExpires', [`${mm}:${ss}`]);
  if (left === 0) gone();
}

async function answer(choice, ev) {
  if (!ev.isTrusted) return; // only a real click by the user
  for (const b of document.querySelectorAll('.actions .btn')) b.disabled = true;
  let r = null;
  try { r = await chrome.runtime.sendMessage({ type: 'approval.answer', id, answer: choice }); } catch { r = null; }
  if (!r || !r.ok) gone();
  // On success the worker closes this window.
}

async function init() {
  localize();
  let r = null;
  try { r = await chrome.runtime.sendMessage({ type: 'approval.get', id }); } catch { r = null; }
  if (!r || !r.ok || !r.details) { gone(); return; }
  const d = r.details;
  $('sessionId').textContent = d.session;
  const ul = $('sites');
  for (const s of d.sites) {
    const li = document.createElement('li');
    const host = document.createElement('span');
    host.className = 'host';
    host.textContent = s.host;
    // A grant for a host covers its subdomains too: say so next to each one.
    const cover = document.createElement('span');
    cover.className = 'cover';
    cover.textContent = t('approveSubdomains');
    host.append(' ', cover);
    li.append(host);
    const tag = tagFor(s.level);
    if (tag) {
      const span = document.createElement('span');
      span.className = `tag ${tag.cls}`;
      span.textContent = tag.text;
      li.append(span);
    }
    ul.append(li);
  }
  $('plan').textContent = d.plan;
  if (!d.sessionAllowed) {
    $('sessionHint').textContent = d.scheduled ? t('sessionNotForScheduled') : t('sessionNotForAsk');
    $('session').hidden = true;
  }
  $('ask').hidden = false;
  showExpiry(d.expiresAt);
  timer = setInterval(() => showExpiry(d.expiresAt), 1000);
  const buttons = [...document.querySelectorAll('.actions .btn')];
  for (const b of buttons) b.disabled = true;
  // No button gets the focus: a keystroke meant for another window must not answer this one.
  $('title').focus();
  setTimeout(() => { for (const b of buttons) b.disabled = false; }, ARM_MS);
  $('deny').addEventListener('click', (ev) => answer('deny', ev));
  $('task').addEventListener('click', (ev) => answer('task', ev));
  $('session').addEventListener('click', (ev) => answer('session', ev));
}

$('close').addEventListener('click', () => window.close());
init();

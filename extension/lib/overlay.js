// Source of the in-page overlay installer, injected through CDP (no chrome.scripting).
// Host element hangs off documentElement with a closed shadow root so body.innerText excludes it.
// Styling is applied through the CSSOM (element.style) so page CSP cannot block it.
export const OVERLAY_TEXT = Object.freeze({ label: 'Hermes is using this tab', stop: 'Stop' });

// The installer with the label and button text of the user's language (JSON-quoted into the source).
export function overlaySource(text = OVERLAY_TEXT) {
  const label = JSON.stringify(String((text && text.label) || OVERLAY_TEXT.label));
  const stop = JSON.stringify(String((text && text.stop) || OVERLAY_TEXT.stop));
  return `(() => {
  if (window.__hermesOverlay) return;
  const host = document.createElement('hermes-overlay');
  host.style.cssText = 'all:initial;position:fixed;inset:0;z-index:2147483647;pointer-events:none;display:none;';
  const root = host.attachShadow({ mode: 'closed' });
  const glow = document.createElement('div');
  glow.style.cssText = 'position:fixed;inset:0;pointer-events:none;box-shadow:inset 0 0 0 3px rgba(59,130,246,.9),inset 0 0 28px 6px rgba(59,130,246,.55);';
  const pill = document.createElement('div');
  pill.style.cssText = 'position:fixed;left:50%;bottom:18px;transform:translateX(-50%);display:flex;align-items:center;gap:12px;padding:8px 10px 8px 16px;border-radius:999px;background:#141414;color:#fbfaf7;font:14px/1.2 system-ui,sans-serif;box-shadow:0 4px 18px rgba(0,0,0,.4);pointer-events:none;';
  const label = document.createElement('span');
  label.style.cssText = 'pointer-events:none;';
  label.textContent = ${label};
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.textContent = ${stop};
  btn.style.cssText = 'all:unset;cursor:pointer;padding:6px 14px;border-radius:999px;background:#dc2626;color:#fff;font:600 13px/1 system-ui,sans-serif;pointer-events:auto;';
  btn.addEventListener('click', (ev) => {
    ev.preventDefault();
    ev.stopPropagation();
    if (typeof window.__hermesStop === 'function') window.__hermesStop('stop');
  });
  pill.append(label, btn);
  root.append(glow, pill);
  // At document start (addScriptToEvaluateOnNewDocument) <html> does not exist yet:
  // attach as soon as the parser creates it.
  const attach = () => {
    const de = document.documentElement;
    if (de && !host.isConnected) de.appendChild(host);
    return host.isConnected;
  };
  if (!attach()) {
    const mo = new MutationObserver(() => { if (attach()) mo.disconnect(); });
    mo.observe(document, { childList: true });
  }
  window.__hermesOverlay = {
    show() { host.style.display = 'block'; attach(); },
    hide() { host.style.display = 'none'; },
  };
})();`;
}

export const OVERLAY_SOURCE = overlaySource();

// New-version notice. Once a day (and only while "Check for new versions" is on) the extension asks
// GitHub for the latest release of this project and, if it is newer than the running version, the
// popup says so with a link. Nothing is downloaded or installed: the person updates by hand.
// The request carries no cookies and nothing about the user; any failure is silent.

const REPO = 'madkey77/chrome-bridge-for-hermes';
export const RELEASES_API = `https://api.github.com/repos/${REPO}/releases/latest`;
export const RELEASES_PAGE = `https://github.com/${REPO}/releases/latest`;
export const CHECK_INTERVAL_MS = 24 * 3600 * 1000;
const FETCH_TIMEOUT_MS = 10000;

// "v1.2.3" or "1.2.3" -> [1, 2, 3]; anything else (pre-release suffixes included) -> null.
function parse(v) {
  const m = /^v?(\d{1,6})\.(\d{1,6})\.(\d{1,6})$/.exec(typeof v === 'string' ? v.trim() : '');
  return m ? [Number(m[1]), Number(m[2]), Number(m[3])] : null;
}

export function compareVersions(a, b) {
  const x = parse(a);
  const y = parse(b);
  if (!x || !y) return 0;
  for (let i = 0; i < 3; i++) if (x[i] !== y[i]) return x[i] < y[i] ? -1 : 1;
  return 0;
}

// True when a check is due. A last-check time in the future (clock moved back) counts as due.
export function checkDue(now, lastCheck) {
  if (typeof lastCheck !== 'number' || !Number.isFinite(lastCheck)) return true;
  const age = now - lastCheck;
  return age < 0 || age >= CHECK_INTERVAL_MS;
}

// -> { newer, version, url } when GitHub answered, null when no check was made or it failed.
export async function checkLatest({ fetchFn, now, lastCheck, runningVersion, enabled }) {
  if (enabled !== true || !checkDue(now, lastCheck)) return null;
  try {
    const init = { credentials: 'omit', cache: 'no-store', headers: { Accept: 'application/vnd.github+json' } };
    if (typeof AbortSignal !== 'undefined' && AbortSignal.timeout) init.signal = AbortSignal.timeout(FETCH_TIMEOUT_MS);
    const r = await fetchFn(RELEASES_API, init);
    if (!r || !r.ok) return null;
    const body = await r.json();
    const tag = body && typeof body.tag_name === 'string' ? body.tag_name : '';
    if (!parse(tag) || !parse(runningVersion)) return null;
    const version = tag.trim().replace(/^v/, '');
    // Only a link inside this project's releases is passed on; anything else falls back to the page.
    const link = body && typeof body.html_url === 'string' ? body.html_url : '';
    const url = link.startsWith(`https://github.com/${REPO}/releases`) ? link : RELEASES_PAGE;
    return { newer: compareVersions(version, runningVersion) > 0, version, url };
  } catch {
    return null;
  }
}

// What the popup shows from the stored answer of the last check: the release, only if it is newer
// than the version running now (the stored answer can outlive an update) and its link is the project's.
export function noticeFor(rel, runningVersion) {
  if (!rel || typeof rel.version !== 'string' || typeof rel.url !== 'string') return null;
  if (!parse(rel.version) || !parse(runningVersion) || compareVersions(rel.version, runningVersion) <= 0) return null;
  return rel.url.startsWith(`https://github.com/${REPO}/releases`) ? rel : null;
}

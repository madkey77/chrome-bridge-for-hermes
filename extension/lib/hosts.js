// Which host names a grant may name. A grant for a host also covers its subdomains, so a grant for
// a public suffix (`com`, `com.br`, `co.uk`) would open every site under it. Without shipping a
// public-suffix list, refuse:
//   - anything that is not a plain host name: wildcards (`*`), ports, IPv6 literals, URLs, paths;
//   - a single label (`com`, `localhost`);
//   - a host whose last label is all digits, unless it is a full IPv4 address (no `192.168`);
//   - two labels where the first is a generic second-level label and the last is a two-letter
//     country code (`com.br`, `co.uk`, `gov.br`, `ac.jp`).
// The same check runs in the plugin (plugin/approval_hook.py); the extension does not rely on it.
const LABEL = '[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?';
const HOST_RE = new RegExp(`^(?=.{1,253}$)${LABEL}(?:\\.${LABEL})+$`);
const IPV4_RE = /^(25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(\.(25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)){3}$/;
export const GENERIC_SLDS = Object.freeze([
  'ac', 'adm', 'adv', 'art', 'blog', 'co', 'com', 'ed', 'edu', 'eng', 'go', 'gob', 'gouv', 'gov', 'govt',
  'gv', 'ind', 'int', 'jus', 'leg', 'lg', 'ltd', 'me', 'med', 'mil', 'mp', 'ne', 'net', 'nhs', 'nom', 'or',
  'org', 'plc', 'sch', 'tur',
]);

// Lower case, trailing dots dropped. Not validated.
export const cleanHost = (s) => (typeof s === 'string' ? s.trim().toLowerCase().replace(/\.+$/, '') : '');

// Null if `host` (already cleaned) may be granted, else why not.
export function grantHostProblem(host) {
  if (!HOST_RE.test(host)) {
    return 'give one host name with at least two labels, such as mail.example.com (no *, port, scheme or path)';
  }
  const labels = host.split('.');
  const last = labels[labels.length - 1];
  if (/^\d+$/.test(last) && !IPV4_RE.test(host)) return 'an IP address must be a full IPv4 address';
  if (labels.length === 2 && /^[a-z]{2}$/.test(last) && GENERIC_SLDS.includes(labels[0])) {
    return `${host} is a public suffix: it would cover every site under it; name the site, such as example.${host}`;
  }
  return null;
}

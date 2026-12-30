const enc = new TextEncoder();

export async function hmacHex(token, msg) {
  const key = await crypto.subtle.importKey(
    'raw', enc.encode(token), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
  const sig = new Uint8Array(await crypto.subtle.sign('HMAC', key, enc.encode(msg)));
  return Array.from(sig, (b) => b.toString(16).padStart(2, '0')).join('');
}

export function extProof(token, n1, n2) {
  return hmacHex(token, 'ext|' + n1 + '|' + n2);
}

export function srvProof(token, n1, n2) {
  return hmacHex(token, 'srv|' + n2 + '|' + n1);
}

export function pairExtProof(code, n1, n2) {
  return hmacHex(code, 'pair-ext|' + n1 + '|' + n2);
}

export function pairSrvProof(code, n1, n2) {
  return hmacHex(code, 'pair-srv|' + n2 + '|' + n1);
}

export function derivePairToken(code, n1, n2) {
  return hmacHex(code, 'token|' + n1 + '|' + n2);
}

const CODE_ALPHABET = '0123456789ABCDEFGHJKMNPQRSTVWXYZ';

// Crockford base32, 12 symbols: upper-case, drop spaces/hyphens, I and L read as 1, O as 0.
// Returns null when the input is not a valid code.
export function normalizeCode(input) {
  if (typeof input !== 'string') return null;
  const out = input.replace(/[\s-]+/g, '').toUpperCase().replace(/[IL]/g, '1').replace(/O/g, '0');
  if (out.length !== 12) return null;
  for (const ch of out) if (!CODE_ALPHABET.includes(ch)) return null;
  return out;
}

export function randomNonce() {
  const b = crypto.getRandomValues(new Uint8Array(16));
  return Array.from(b, (x) => x.toString(16).padStart(2, '0')).join('');
}

export function safeEqual(a, b) {
  if (typeof a !== 'string' || typeof b !== 'string' || a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
}

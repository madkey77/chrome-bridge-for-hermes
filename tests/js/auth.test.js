import { test, assert, assertEqual } from './harness.js';
import { extProof, srvProof, hmacHex, randomNonce, safeEqual, pairExtProof, pairSrvProof, derivePairToken, normalizeCode } from '../../extension/lib/auth.js';

test('auth: extProof vector', async () => {
  assertEqual(await extProof('test-token', 'n1', 'n2'),
    '97f45cca2a8f98228f94a4a28259ab4e975b11f41baf45d0a38720753f286a93');
});
test('auth: srvProof vector', async () => {
  assertEqual(await srvProof('test-token', 'n1', 'n2'),
    '6ff9d6005b0787f1d3f2bd688689a9b67d9d99714a6ea17ded36b24f9f272b6a');
});
test('auth: hmacHex consistent', async () => {
  assertEqual(await hmacHex('test-token', 'ext|n1|n2'), await extProof('test-token', 'n1', 'n2'));
});
test('auth: randomNonce is 32 hex and varies', () => {
  const a = randomNonce();
  assert(/^[0-9a-f]{32}$/.test(a), a);
  assert(a !== randomNonce());
});
test('auth: safeEqual', () => {
  assert(safeEqual('abc', 'abc'));
  assert(!safeEqual('abc', 'abd'));
  assert(!safeEqual('abc', 'abcd'));
});

// Same vectors as tests/python/test_pairing.py::test_token_derivation_matches_js_vector
test('auth: derivePairToken vector', async () => {
  assertEqual(await derivePairToken('K7QM2XPA9ZZZ', 'aa', 'bb'),
    'f1720da82d0c9d8ca15141a25a61df4a2c50ccaadda9b04f9496479fd1cffdc1');
});
test('auth: pair proof vectors', async () => {
  assertEqual(await pairExtProof('K7QM2XPA9ZZZ', 'aa', 'bb'),
    '38d35da3202d6588a03816b9c0cdefc0f72f2a0e8a59989a22358cc7218a6c74');
  assertEqual(await pairSrvProof('K7QM2XPA9ZZZ', 'aa', 'bb'),
    '0b234153d931cae7240f538b0ae3ca8be1270248400e0f3aa7c134a04d49a3f4');
});
test('auth: normalizeCode accepts messy input', () => {
  assertEqual(normalizeCode(' k7qm 2xpa-9zzz '), 'K7QM2XPA9ZZZ');
  assertEqual(normalizeCode('oOiIlL000000'), '001111000000');
  assertEqual(normalizeCode('K7QM2XPA9ZZ'), null);
  assertEqual(normalizeCode('K7QM2XPA9ZZU'), null);
  assertEqual(normalizeCode(null), null);
});

import {
  extProof, srvProof, pairExtProof, pairSrvProof, derivePairToken, normalizeCode, randomNonce, safeEqual,
} from './auth.js';
import { PROTOCOL, toErrorPayload } from './protocol.js';

const AUTH_TIMEOUT_MS = 10000;

// Bridge-to-extension messages that are not browser commands (rules and grants).
const CONTROL_TYPES = new Set(['grant', 'policy.block', 'policy.status', 'approval.ask']);

const PAIR_ERRORS = {
  bad_code: 'That pairing code is not right. Check it and try again.',
  expired: 'The pairing code has expired. Ask for a new one.',
  locked: 'Too many wrong attempts, so that code no longer works. Ask for a new one.',
};

export class Connection {
  constructor({
    url, token, pairingCode = '', WebSocketImpl = globalThis.WebSocket, onRequest, onState,
    onPaired, onPairFailed, onControl,
    keepaliveMs = 20000, backoff = { initial: 1000, max: 30000 }, clientInfo = {},
  }) {
    Object.assign(this, {
      url, token, pairingCode, WebSocketImpl, onRequest, onState, onPaired, onPairFailed, onControl,
      keepaliveMs, clientInfo,
    });
    this.backoff = backoff;
    this.state = 'disconnected';
    this._ws = null;
    this._stopped = true;
    this._noRetry = false; // a refused pairing code must not be retried: attempts are limited
    this._delay = backoff.initial;
    this._timers = { reconnect: null, keepalive: null, auth: null };
  }

  start() {
    if (!this._stopped) return;
    this._stopped = false;
    this._noRetry = false;
    this._delay = this.backoff.initial;
    this._connect();
  }

  stop() {
    this._stopped = true;
    this._clearTimers();
    const ws = this._ws;
    this._ws = null;
    if (ws) {
      try { ws.close(); } catch { /* ignore */ }
    }
    this._setState('disconnected');
  }

  _setState(state, detail) {
    this.state = state;
    if (this.onState) {
      try { this.onState(state, detail); } catch { /* ignore */ }
    }
  }

  _clearTimers() {
    clearTimeout(this._timers.reconnect);
    clearTimeout(this._timers.auth);
    clearInterval(this._timers.keepalive);
    this._timers = { reconnect: null, keepalive: null, auth: null };
  }

  _send(obj) {
    this._ws.send(JSON.stringify(obj));
  }

  _connect() {
    if (this._stopped) return;
    this._setState('connecting');
    let ws;
    try {
      ws = new this.WebSocketImpl(this.url);
    } catch (e) {
      this._setState('error', String(e && e.message || e));
      this._scheduleReconnect();
      return;
    }
    this._ws = ws;
    let nonce2 = null;
    let n1 = null;
    let pairing = null; // normalized code while a pairing handshake is in flight
    const live = () => this._ws === ws && !this._stopped;

    ws.onopen = () => {
      if (!live()) return;
      this._setState('authenticating');
      this._timers.auth = setTimeout(() => {
        if (live() && this.state !== 'connected') this._fail(ws, 'auth timeout');
      }, AUTH_TIMEOUT_MS);
    };
    ws.onerror = () => {};
    ws.onmessage = async (ev) => {
      if (!live()) return;
      let msg;
      try { msg = JSON.parse(ev.data); } catch { return; }
      if (!msg || typeof msg !== 'object') return;
      try {
        if (msg.type === 'hello' && this.state === 'authenticating') {
          if (msg.protocol !== PROTOCOL) {
            this._fail(ws, `protocol mismatch (bridge ${msg.protocol}, extension ${PROTOCOL}): update both`);
            return;
          }
          n1 = String(msg.nonce);
          nonce2 = randomNonce();
          // A code the user just entered goes first; the stored token stays untouched until the
          // bridge accepts the code, so a mistyped code never leaves the extension unpaired.
          if (normalizeCode(this.pairingCode)) {
            pairing = normalizeCode(this.pairingCode);
            const mac = await pairExtProof(pairing, n1, nonce2);
            if (!live()) return;
            this._send({ type: 'pair', nonce: nonce2, mac, client: this.clientInfo });
          } else if (this.token) {
            const mac = await extProof(this.token, n1, nonce2);
            if (!live()) return;
            this._send({ type: 'auth', nonce: nonce2, mac, client: this.clientInfo });
          } else {
            this._fail(ws, 'Not paired: enter the pairing code shown by the bridge.');
          }
        } else if (msg.type === 'pair_ok' && this.state === 'authenticating' && pairing) {
          const expected = await pairSrvProof(pairing, n1, nonce2);
          if (!live()) return;
          if (!safeEqual(expected, String(msg.mac))) {
            this._fail(ws, 'server proof mismatch');
            return;
          }
          const token = await derivePairToken(pairing, n1, nonce2);
          if (!live()) return;
          this.token = token;
          this.pairingCode = '';
          if (this.onPaired) await this.onPaired(token);
          if (!live()) return;
          this._markConnected();
        } else if (msg.type === 'pair_error') {
          this._noRetry = true;
          const reason = String(msg.reason);
          const message = PAIR_ERRORS[reason] || 'Pairing was refused.';
          this._fail(ws, message);
          if (this.onPairFailed) {
            try { await this.onPairFailed(reason, message); } catch { /* ignore */ }
          }
        } else if (msg.type === 'auth_ok' && this.state === 'authenticating' && nonce2 && !pairing) {
          const expected = await srvProof(this.token, n1, nonce2);
          if (!live()) return;
          if (!safeEqual(expected, String(msg.mac))) {
            this._fail(ws, 'server proof mismatch');
            return;
          }
          this._markConnected();
        } else if (msg.type === 'auth_error') {
          this._fail(ws, String(msg.message || 'auth error'));
        } else if (msg.type === 'request' && this.state === 'connected') {
          this._handleRequest(ws, msg);
        } else if (CONTROL_TYPES.has(msg.type) && this.state === 'connected') {
          this._handleControl(ws, msg);
        }
      } catch (e) {
        this._fail(ws, String(e && e.message || e));
      }
    };
    ws.onclose = () => {
      if (this._ws !== ws) return;
      this._ws = null;
      this._clearTimers();
      if (this._stopped) return;
      if (this.state !== 'error') this._setState('disconnected');
      if (!this._noRetry) this._scheduleReconnect();
    };
  }

  _markConnected() {
    clearTimeout(this._timers.auth);
    this._delay = this.backoff.initial;
    this._timers.keepalive = setInterval(() => {
      try { this._send({ type: 'ping' }); } catch { /* ignore */ }
    }, this.keepaliveMs);
    this._setState('connected');
  }

  _fail(ws, detail) {
    this._setState('error', detail);
    try { ws.close(); } catch { /* ignore */ }
  }

  async _handleRequest(ws, msg) {
    let reply;
    try {
      const result = await this.onRequest(msg.cmd, msg.args || {}, msg.session);
      reply = { type: 'response', id: msg.id, ok: true, result };
    } catch (e) {
      reply = { type: 'response', id: msg.id, ok: false, error: toErrorPayload(e) };
    }
    if (this._ws === ws) {
      try { this._send(reply); } catch { /* socket gone */ }
    }
  }

  async _handleControl(ws, msg) {
    let reply;
    try {
      if (!this.onControl) throw new Error('control messages are not supported');
      const result = await this.onControl(msg);
      reply = { type: 'response', id: msg.id, ok: true, ...(result === undefined ? {} : { result }) };
    } catch (e) {
      reply = { type: 'response', id: msg.id, ok: false, error: toErrorPayload(e) };
    }
    if (this._ws === ws) {
      try { this._send(reply); } catch { /* socket gone */ }
    }
  }

  _scheduleReconnect() {
    clearTimeout(this._timers.reconnect);
    const d = this._delay;
    this._delay = Math.min(this._delay * 2, this.backoff.max);
    this._timers.reconnect = setTimeout(() => this._connect(), d);
  }
}

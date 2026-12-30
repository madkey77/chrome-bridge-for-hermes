export const PROTOCOL = 2;

export const ERR = {
  BAD_REQUEST: 'BAD_REQUEST',
  UNKNOWN_COMMAND: 'UNKNOWN_COMMAND',
  NO_EXTENSION: 'NO_EXTENSION',
  TIMEOUT: 'TIMEOUT',
  TAB_NOT_FOUND: 'TAB_NOT_FOUND',
  ELEMENT_NOT_FOUND: 'ELEMENT_NOT_FOUND',
  PAUSED: 'PAUSED',
  BLOCKED_SITE: 'BLOCKED_SITE',
  APPROVAL_REQUIRED: 'APPROVAL_REQUIRED',
  DISABLED: 'DISABLED',
  DENIED: 'DENIED',
  BUSY: 'BUSY',
  BROWSER_APPROVAL_ON: 'BROWSER_APPROVAL_ON',
  CDP_ERROR: 'CDP_ERROR',
  INTERNAL: 'INTERNAL',
};

export class CommandError extends Error {
  constructor(code, message) {
    super(message);
    this.name = 'CommandError';
    this.code = code;
  }
}

export function toErrorPayload(err) {
  if (err instanceof CommandError) return { code: err.code, message: err.message };
  return { code: ERR.INTERNAL, message: String((err && err.message) || err) };
}

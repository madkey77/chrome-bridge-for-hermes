// Routing of chrome.runtime messages in the service worker. Only the extension's own pages can
// send them, and each message type only from the pages listed for it: a message from another
// extension, a web page or the wrong page is ignored (no answer at all). There is no message that
// changes rules or grants: the settings page writes those itself.

// handlers: { type: { pages: ['popup.html', ...], fn: async (msg, sender) => result } }
export function createRouter({ runtimeId, baseUrl, handlers }) {
  return function route(msg, sender) {
    if (!msg || typeof msg !== 'object' || typeof msg.type !== 'string') return null;
    if (!Object.prototype.hasOwnProperty.call(handlers, msg.type)) return null;
    if (!sender || sender.id !== runtimeId || typeof sender.url !== 'string') return null;
    if (!sender.url.startsWith(baseUrl)) return null;
    const page = sender.url.slice(baseUrl.length).split(/[?#]/)[0];
    const h = handlers[msg.type];
    if (!h.pages.includes(page)) return null;
    return Promise.resolve().then(() => h.fn(msg, sender));
  };
}

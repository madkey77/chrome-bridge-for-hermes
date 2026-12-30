// In-memory chrome.storage area (values are copied, like the real thing).
export function makeFakeStorage() {
  const m = new Map();
  return {
    async get(keys) {
      const ks = Array.isArray(keys) ? keys : [keys];
      const out = {};
      for (const k of ks) if (m.has(k)) out[k] = JSON.parse(JSON.stringify(m.get(k)));
      return out;
    },
    async set(obj) { for (const [k, v] of Object.entries(obj)) m.set(k, JSON.parse(JSON.stringify(v))); },
  };
}

// Generic in-memory fake of the chrome.* APIs used by the extension modules.
export function makeFakeChrome() {
  const tabs = new Map();
  const groups = new Map();
  const store = new Map();
  const attached = new Set();
  const detachListeners = [];
  const eventListeners = [];
  let nextTabId = 100;
  let nextGroupId = 1;
  const noTab = (id) => new Error(`No tab with given id ${id}.`);

  const fake = {
    cdpHandlers: {}, // method -> (params, tabId) => result
    cdpCalls: [], // [{tabId, method, params}]
    attachCalls: [], // [tabId]
    detachCalls: [],
    badge: { text: '', color: '' },
    tabsState: tabs,
    groupsState: groups,

    addTab(props = {}) {
      const id = props.id ?? nextTabId++;
      const tab = { id, windowId: 1, url: 'about:blank', title: '', active: false, status: 'complete', groupId: -1, ...props };
      tabs.set(id, tab);
      return tab;
    },
    emitDetach(tabId, reason = 'canceled_by_user') {
      attached.delete(tabId);
      for (const fn of detachListeners) fn({ tabId }, reason);
    },
    emitEvent(tabId, method, params = {}) {
      for (const fn of eventListeners) fn({ tabId }, method, params);
    },

    tabs: {
      async query(f = {}) {
        return [...tabs.values()].filter((t) => ('active' in f ? t.active === f.active : true)
          && ('windowId' in f ? t.windowId === f.windowId : true));
      },
      async get(id) {
        if (!tabs.has(id)) throw noTab(id);
        return { ...tabs.get(id) };
      },
      async create({ url = 'about:blank', active = true } = {}) {
        return { ...fake.addTab({ url, active }) };
      },
      async remove(id) {
        if (!tabs.has(id)) throw noTab(id);
        tabs.delete(id);
        fake.emitDetach(id, 'target_closed');
      },
      async update(id, props) {
        if (!tabs.has(id)) throw noTab(id);
        Object.assign(tabs.get(id), props);
        return { ...tabs.get(id) };
      },
      async group({ tabIds, groupId }) {
        const ids = Array.isArray(tabIds) ? tabIds : [tabIds];
        let gid = groupId;
        if (gid === undefined) {
          gid = nextGroupId++;
          groups.set(gid, { id: gid, title: '', color: 'grey', windowId: 1 });
        }
        for (const id of ids) {
          if (!tabs.has(id)) throw noTab(id);
          tabs.get(id).groupId = gid;
        }
        return gid;
      },
    },
    tabGroups: {
      async query(f = {}) {
        return [...groups.values()].filter((g) => ('title' in f ? g.title === f.title : true));
      },
      async update(id, props) {
        Object.assign(groups.get(id), props);
        return { ...groups.get(id) };
      },
    },
    action: {
      async setBadgeText({ text }) { fake.badge.text = text; },
      async setBadgeBackgroundColor({ color }) { fake.badge.color = color; },
    },
    debugger: {
      async attach({ tabId }, version) {
        fake.attachCalls.push(tabId);
        if (!tabs.has(tabId)) throw noTab(tabId);
        if (attached.has(tabId)) throw new Error(`Another debugger is already attached to the tab with id: ${tabId}.`);
        attached.add(tabId);
      },
      async detach({ tabId }) {
        fake.detachCalls.push(tabId);
        if (!attached.has(tabId)) throw new Error(`Debugger is not attached to the tab with id: ${tabId}.`);
        attached.delete(tabId);
      },
      async sendCommand({ tabId }, method, params = {}) {
        if (!tabs.has(tabId)) throw noTab(tabId);
        if (!attached.has(tabId)) throw new Error(`Debugger is not attached to the tab with id: ${tabId}.`);
        fake.cdpCalls.push({ tabId, method, params });
        const h = fake.cdpHandlers[method];
        return h ? h(params, tabId) : {};
      },
      onDetach: { addListener: (fn) => detachListeners.push(fn) },
      onEvent: { addListener: (fn) => eventListeners.push(fn) },
    },
    storage: {
      local: {
        async get(keys) {
          const ks = Array.isArray(keys) ? keys : [keys];
          const out = {};
          for (const k of ks) if (store.has(k)) out[k] = store.get(k);
          return out;
        },
        async set(obj) { for (const [k, v] of Object.entries(obj)) store.set(k, v); },
      },
    },
  };
  return fake;
}

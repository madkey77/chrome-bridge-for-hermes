// chrome.i18n for the extension pages: English by default, Brazilian Portuguese when Chrome's UI
// language is Portuguese. Markup names its strings with data-i18n attributes.
export function t(key, subs) {
  const g = globalThis.chrome && chrome.i18n && chrome.i18n.getMessage;
  return (g && chrome.i18n.getMessage(key, subs)) || key;
}

export function uiLanguage() {
  const g = globalThis.chrome && chrome.i18n && chrome.i18n.getUILanguage;
  return g ? chrome.i18n.getUILanguage() : 'en';
}

// data-i18n -> textContent; data-i18n-placeholder / -aria-label / -title -> that attribute.
export function localize(root = document) {
  document.documentElement.lang = uiLanguage();
  for (const el of root.querySelectorAll('[data-i18n]')) el.textContent = t(el.dataset.i18n);
  for (const [attr, data] of [['placeholder', 'i18nPlaceholder'], ['aria-label', 'i18nAriaLabel'], ['title', 'i18nTitle']]) {
    for (const el of root.querySelectorAll(`[data-i18n-${attr}]`)) el.setAttribute(attr, t(el.dataset[data]));
  }
}

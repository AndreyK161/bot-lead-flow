export type Theme = 'light' | 'dark';
const STORAGE_KEY = 'planner_theme';
const CHANGE_EVENT = 'planner-theme-change';
let preference: Theme | undefined;
const valid = (value: unknown): value is Theme => value === 'light' || value === 'dark';

function readPreference(): Theme | undefined {
  try { const value = localStorage.getItem(STORAGE_KEY); return valid(value) ? value : undefined; }
  catch { return undefined; }
}
function applyTheme(theme: Theme) {
  document.documentElement.dataset.theme = theme;
  const meta = document.querySelector('meta[name="theme-color"]');
  meta?.setAttribute('content', theme === 'dark' ? '#0b1423' : '#f2f5fb');
  window.dispatchEvent(new Event(CHANGE_EVENT));
}
export function currentTheme(): Theme {
  return document.documentElement.dataset.theme === 'dark' ? 'dark' : 'light';
}
export function chooseTheme(theme: Theme) {
  preference = theme;
  try { localStorage.setItem(STORAGE_KEY, theme); } catch { /* Still works for this page when storage is unavailable. */ }
  applyTheme(theme);
}
export function watchTheme(callback: () => void) {
  window.addEventListener(CHANGE_EVENT, callback);
  return () => window.removeEventListener(CHANGE_EVENT, callback);
}
export function initializeTheme() {
  preference = readPreference();
  const system = matchMedia('(prefers-color-scheme: dark)');
  const automatic = () => {
    const telegram = window.Telegram?.WebApp?.colorScheme;
    applyTheme(preference || (valid(telegram) ? telegram : system.matches ? 'dark' : 'light'));
  };
  automatic();
  system.addEventListener('change', automatic);
  window.Telegram?.WebApp?.onEvent('themeChanged', automatic);
  window.addEventListener('storage', event => {
    if (event.key === STORAGE_KEY || event.key === null) {
      preference = readPreference();
      automatic();
    }
  });
}

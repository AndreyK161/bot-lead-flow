import { useEffect, useState } from 'react';
import { chooseTheme, currentTheme, watchTheme } from './theme';

export default function ThemeToggle() {
  const [theme, setTheme] = useState(currentTheme);
  useEffect(() => watchTheme(() => setTheme(currentTheme())), []);
  const dark = theme === 'dark';
  const label = dark ? 'Включить светлую тему' : 'Включить тёмную тему';
  return <button className="theme-toggle secondary" type="button" aria-label={label} title={label} onClick={() => chooseTheme(dark ? 'light' : 'dark')}>
    <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      {dark ? <><circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5"/></> : <path d="M20.8 13A9 9 0 0 1 11 3.2 9 9 0 1 0 20.8 13Z"/>}
    </svg><span>{dark ? 'Светлая тема' : 'Тёмная тема'}</span>
  </button>;
}

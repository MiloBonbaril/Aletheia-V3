// The theme of the console: "system", "light" or "dark".
//
// The inline script of index.html sets data-theme before the first paint. This
// module changes it later: a click in the console, or a change of the system.
import { useState, useEffect } from "/web/vendor/htm-preact.module.js";

const KEY = "terminal.theme";
const system = window.matchMedia("(prefers-color-scheme: dark)");
const calm = window.matchMedia("(prefers-reduced-motion: reduce)");
const listeners = new Set();

const read = () => {
  try {
    const value = localStorage.getItem(KEY);
    return value === "light" || value === "dark" ? value : "system";
  } catch {
    return "system";
  }
};
let pref = read();

const paint = () => {
  const dark = pref === "dark" || (pref === "system" && system.matches);
  document.documentElement.dataset.theme = dark ? "dark" : "light";
  document.querySelector('meta[name="theme-color"]').content = dark ? "#1e1b24" : "#fff7ec";
};
paint();
system.addEventListener("change", paint);

export function setTheme(value) {
  if (value === pref) return;
  pref = value;
  try { localStorage.setItem(KEY, value); } catch { /* not important */ }
  if (document.startViewTransition && !calm.matches) document.startViewTransition(paint);
  else paint();
  listeners.forEach((tell) => tell(value));
}

export function useTheme() {
  const [value, setValue] = useState(pref);
  useEffect(() => {
    listeners.add(setValue);
    return () => listeners.delete(setValue);
  }, []);
  return value;
}

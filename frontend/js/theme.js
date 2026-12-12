/*
 * theme.js - The light / dark theme button.
 *
 * Without a choice the page follows the computer's light or dark setting. When the person presses the button
 * we remember the choice in a cookie (theme-init.js reads it before the next page is drawn) and tell the rest of
 * the page, so things drawn by script (the analytics charts) can change colours too.
 */

import { el } from "/js/ui.js";
import { icon } from "/js/icons.js";

const COOKIE = "novamind_theme";
const EVENT = "novamind-theme";
const darkQuery = window.matchMedia("(prefers-color-scheme: dark)");

/** "light" or "dark": what the page really looks like right now. */
export function currentTheme() {
  const chosen = document.documentElement.getAttribute("data-theme");
  if (chosen === "light" || chosen === "dark") return chosen;
  return darkQuery.matches ? "dark" : "light";
}

export function setTheme(mode) {
  if (mode !== "light" && mode !== "dark") return;
  document.documentElement.setAttribute("data-theme", mode);
  document.cookie = `${COOKIE}=${mode}; path=/; max-age=31536000; SameSite=Lax`;
  window.dispatchEvent(new CustomEvent(EVENT, { detail: mode }));
}

/** Call fn when the theme changes, by the button or by the computer's own setting. */
export function onThemeChange(fn) {
  window.addEventListener(EVENT, fn);
  darkQuery.addEventListener("change", fn);
}

/** A button that switches between light and dark and always shows what pressing it will do. */
export function themeButton({ label = true, extraClass = "" } = {}) {
  const button = el("button", { type: "button", class: `btn btn-sm ${extraClass}`.trim() });
  const refresh = () => {
    const dark = currentTheme() === "dark";
    button.replaceChildren(icon(dark ? "sun" : "moon", 16), ...(label ? [dark ? "Light" : "Dark"] : []));
    button.setAttribute("aria-label", dark ? "Switch to the light theme" : "Switch to the dark theme");
    button.title = dark ? "Switch to the light theme" : "Switch to the dark theme";
  };
  button.addEventListener("click", () => setTheme(currentTheme() === "dark" ? "light" : "dark"));
  onThemeChange(refresh);
  refresh();
  return button;
}

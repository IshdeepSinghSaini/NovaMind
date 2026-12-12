/*
 * login.js - The sign-in form.
 * Sends the email and password to POST /api/auth/login. If the password is right, the server puts
 * a secure cookie in the browser (JavaScript cannot read it) and we go to the dashboard.
 * The server's error messages are generic on purpose ("Invalid email or password").
 */

import { api, ApiError } from "/js/api.js";
import { busy, el } from "/js/ui.js";
import { themeButton } from "/js/theme.js";

const form = document.getElementById("login-form");
const emailInput = document.getElementById("email");
const passwordInput = document.getElementById("password");
const errorBox = document.getElementById("form-error");
const notice = document.getElementById("notice");
const submit = document.getElementById("submit");
const params = new URLSearchParams(location.search);
document.body.append(el("div", { class: "theme-corner" }, themeButton()));      // light / dark, also before signing in

/** Where to go after signing in. Only addresses on this site are accepted. */
function destination() {
  const next = params.get("next") || "";
  const ok = next.startsWith("/") && !next.startsWith("//") && !next.includes("\\") && !next.startsWith("/login.html");
  return ok ? next : "/dashboard.html";
}

if (params.get("expired")) {
  notice.textContent = "Your session has ended. Please sign in again.";
  notice.hidden = false;
}

// Already signed in? Skip the form.
api.get("/api/auth/me", { stayOn401: true }).then(() => location.replace(destination())).catch(() => {});

document.getElementById("show-password").addEventListener("change", (event) => {
  passwordInput.type = event.target.checked ? "text" : "password";
});

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  errorBox.textContent = "";

  const email = emailInput.value.trim();
  const password = passwordInput.value;
  if (!email || !password) {
    errorBox.textContent = "Please enter your email and password.";
    (email ? passwordInput : emailInput).focus();
    return;
  }

  busy(submit, true, "Signing in...");
  try {
    await api.post("/api/auth/login", { email, password }, { stayOn401: true });
    location.replace(destination());
  } catch (error) {
    errorBox.textContent = error instanceof ApiError ? error.message : "Something went wrong. Please try again.";
    passwordInput.value = "";
    passwordInput.focus();
    busy(submit, false);
  }
});

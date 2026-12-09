/*
 * api.js - The ONE place that talks to the backend.
 *
 * What it takes care of, so no page has to:
 * - sends the login cookie (credentials: "same-origin")
 * - adds the CSRF header to every request that changes data (POST, PATCH, DELETE)
 * - turns errors into one ApiError with a message that is safe to show to the user
 * - when the session has expired (HTTP 401) it sends the user back to the login page
 *
 * IMPORTANT: this file only asks. Every decision (who may do what) is made by the backend.
 */

const CSRF_COOKIE = "csrf_access_token";

const FRIENDLY = {
  0: "Cannot reach the server. Please check your connection and try again.",
  400: "The request was not valid.",
  401: "Your session has ended. Please sign in again.",
  403: "You do not have permission to do this.",
  404: "That could not be found.",
  409: "That conflicts with something that already exists.",
  413: "That file is too large.",
  415: "That file type is not supported.",
  429: "Too many requests. Please wait a moment and try again.",
};

export class ApiError extends Error {
  constructor(message, status, data = null) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.data = data;       // the JSON the server sent (some errors carry extra details)
  }
}

export function csrfToken() {
  const part = document.cookie.split("; ").find((row) => row.startsWith(CSRF_COOKIE + "="));
  return part ? decodeURIComponent(part.split("=")[1]) : "";
}

/** Builds "?a=1&b=2" from an object and leaves out empty values. */
export function query(params) {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params || {})) {
    if (value !== undefined && value !== null && value !== "") search.set(key, String(value));
  }
  const text = search.toString();
  return text ? "?" + text : "";
}

function messageFor(status, data) {
  if (data && typeof data.error === "string" && data.error) return data.error;
  if (FRIENDLY[status]) return FRIENDLY[status];
  return status >= 500 ? "The server had a problem. Please try again in a moment." : "Something went wrong.";
}

/**
 * Sends the user to the login page and comes back afterwards. "expired" is only true when the user
 * WAS signed in and the session ended while they were using the page; the very first check
 * on a page ("who am I?") must not claim that a session ended.
 */
function goToLogin(expired) {
  const here = location.pathname + location.search + location.hash;
  if (!location.pathname.endsWith("/login.html")) {
    location.href = "/login.html?" + (expired ? "expired=1&" : "") + "next=" + encodeURIComponent(here);
  }
  return new Promise(() => {});      // the page is leaving: never continue
}

/**
 * options: { json, formData, signal, stayOn401 }
 * stayOn401: do not redirect to the login page on 401 (used by the login page itself).
 */
export async function request(method, url, options = {}) {
  const headers = { Accept: "application/json" };
  if (method !== "GET") headers["X-CSRF-TOKEN"] = csrfToken();

  let body;
  if (options.json !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(options.json);
  } else if (options.formData) {
    body = options.formData;           // the browser sets the multipart header itself
  }

  let response;
  try {
    response = await fetch(url, { method, headers, body, credentials: "same-origin", signal: options.signal });
  } catch (error) {
    if (error.name === "AbortError") throw error;
    throw new ApiError(FRIENDLY[0], 0);
  }

  let data = null;
  if ((response.headers.get("content-type") || "").includes("application/json")) {
    data = await response.json().catch(() => null);
  }
  if (response.ok) return data;

  if (response.status === 401 && !options.stayOn401) return goToLogin(url !== "/api/auth/me");
  throw new ApiError(messageFor(response.status, data), response.status, data);
}

export const api = {
  get: (url, options) => request("GET", url, options),
  post: (url, json, options) => request("POST", url, { ...options, json }),
  patch: (url, json, options) => request("PATCH", url, { ...options, json }),
  del: (url, options) => request("DELETE", url, options),
  postForm: (url, formData, options) => request("POST", url, { ...options, formData }),

  /** Like postForm, but reports upload progress (fetch cannot do that). onProgress gets 0..1. */
  upload(url, formData, onProgress) {
    return new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open("POST", url);
      xhr.setRequestHeader("Accept", "application/json");
      xhr.setRequestHeader("X-CSRF-TOKEN", csrfToken());
      xhr.upload.onprogress = (event) => {
        if (event.lengthComputable && onProgress) onProgress(event.loaded / event.total);
      };
      xhr.onerror = () => reject(new ApiError(FRIENDLY[0], 0));
      xhr.onload = () => {
        let data = null;
        try { data = JSON.parse(xhr.responseText); } catch { /* not JSON */ }
        if (xhr.status >= 200 && xhr.status < 300) return resolve(data);
        if (xhr.status === 401) return resolve(goToLogin(true));
        reject(new ApiError(messageFor(xhr.status, data), xhr.status, data));
      };
      xhr.send(formData);
    });
  },
};

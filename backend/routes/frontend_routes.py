"""
frontend_routes.py - Serves the website (the files in the "frontend" folder) from the SAME address
as the API, so the browser sends the login cookie without any cross-site settings.

    GET /                      -> redirects to /dashboard.html
    GET /<page>.html           -> the pages
    GET /css/..., /js/..., /assets/...

Safety rules:
- Only a short list of file types is served (.html .css .js .svg .png .ico). A request for anything
  else (.py, .env, .md ...) is a 404, even if such a file existed in that folder.
- Hidden files and folders (names starting with ".") are never served.
- Path tricks like "/js/../../backend/config.py" are refused (send_from_directory does the check).
- The type of every file is set by us, not guessed (on Windows a wrong guess for .js would make
  the browser refuse to run the script).
- These routes never answer for /api/...: an unknown API address stays a JSON 404.
- The pages are only the SHELL. All data comes from the API, which checks permissions on every request.
"""

from pathlib import PurePosixPath

from flask import Blueprint, jsonify, make_response, redirect, send_from_directory
from werkzeug.exceptions import NotFound

from config import Config

frontend_bp = Blueprint("frontend", __name__)

SERVED_TYPES = {
    ".html": "text/html",
    ".css": "text/css",
    ".js": "text/javascript",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
}

_NOT_FOUND_PAGE = (
    "<!doctype html><html lang='en'><head><meta charset='utf-8'><title>Page not found - NovaMind</title>"
    "<link rel='stylesheet' href='/css/main.css'></head><body><main class='boot'>"
    "<h1>Page not found</h1><p><a href='/dashboard.html'>Go to the dashboard</a></p></main></body></html>"
)


@frontend_bp.get("/")
def home():
    return redirect("/dashboard.html")


@frontend_bp.get("/<path:filename>")
def website_file(filename):
    if filename.startswith("api/"):                       # never answer for the API with a web page
        return jsonify({"error": "Not found."}), 404

    path = PurePosixPath(filename)
    mimetype = SERVED_TYPES.get(path.suffix.lower())
    hidden = any(part.startswith(".") for part in path.parts)
    if mimetype is None or hidden:
        return _page_not_found()

    try:
        response = send_from_directory(Config.FRONTEND_DIR, filename, mimetype=mimetype)
    except NotFound:
        return _page_not_found()
    response.headers["Cache-Control"] = "no-cache"        # the browser asks "changed?" every time
    return response


def _page_not_found():
    response = make_response(_NOT_FOUND_PAGE, 404)
    response.headers["Content-Type"] = "text/html; charset=utf-8"
    return response

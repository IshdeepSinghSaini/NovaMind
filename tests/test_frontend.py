"""
test_frontend.py - Automatic checks of the website (the 'frontend' folder) and how Flask serves it.

These tests do not need a browser. They look at the files and the server's answers, and prove:
- only the right files are served, and secrets or source code never are
- the security headers are present
- no page uses innerHTML or inline scripts/styles (so injected code cannot run)
- every API address called by the JavaScript really exists in the backend, with the right method
"""

import re
from html.parser import HTMLParser
from pathlib import Path

import pytest
from werkzeug.exceptions import MethodNotAllowed, NotFound

from app import create_app

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"
PAGES = sorted(p.name for p in FRONTEND.glob("*.html"))
JS_FILES = sorted(FRONTEND.glob("js/**/*.js"))
EXPECTED_PAGES = {"login.html", "dashboard.html", "chat.html", "documents.html", "upload.html", "profile.html", "analytics.html",
                  "users.html", "history.html", "audit.html"}


@pytest.fixture(scope="module")
def app():
    return create_app({"TESTING": True})


@pytest.fixture
def client(app):
    return app.test_client()


# ================================================================ serving files ==

def test_the_expected_pages_exist():
    assert EXPECTED_PAGES <= set(PAGES)


def test_the_home_address_leads_to_the_dashboard(client):
    r = client.get("/")
    assert r.status_code == 302 and r.headers["Location"].endswith("/dashboard.html")


@pytest.mark.parametrize("page", PAGES)
def test_every_page_is_served_as_html_with_security_headers(client, page):
    r = client.get(f"/{page}")
    assert r.status_code == 200 and r.mimetype == "text/html"
    csp = r.headers["Content-Security-Policy"]
    assert "script-src 'self'" in csp and "style-src 'self'" in csp
    assert "frame-ancestors 'none'" in csp and "object-src 'none'" in csp
    assert "unsafe-inline" not in csp and "unsafe-eval" not in csp and "http" not in csp
    assert r.headers["X-Frame-Options"] == "DENY"
    assert r.headers["X-Content-Type-Options"] == "nosniff"
    assert r.headers["Referrer-Policy"] == "same-origin"
    assert r.headers["Cache-Control"] == "no-cache"


def test_scripts_styles_and_images_are_served_with_the_right_type(client):
    assert client.get("/js/api.js").mimetype == "text/javascript"       # a wrong type would stop the page from working
    assert client.get("/js/pages/chat.js").mimetype == "text/javascript"
    assert client.get("/css/main.css").mimetype == "text/css"
    assert client.get("/assets/logo.svg").mimetype == "image/svg+xml"


@pytest.mark.parametrize("path", [
    "/backend/config.py", "/js/../../backend/config.py", "/js/pages/../../../.env", "/.env", "/..%2f.env",
    "/%2e%2e/backend/config.py", "/js/api.js.map", "/data/knowledge_base/index.csv", "/css/.gitkeep",
    "/js/.hidden.js", "/.git/config", "/README.md", "/requirements.txt", "/js/%2e%2e/%2e%2e/.env",
])
def test_nothing_but_website_files_can_be_downloaded(client, path):
    r = client.get(path)
    body = r.get_data(as_text=True)
    assert r.status_code in (404, 308, 301) and "SECRET_KEY" not in body and "DB_PASSWORD" not in body
    assert "import " not in body and "from flask" not in body


def test_a_missing_page_gives_a_friendly_html_404(client):
    r = client.get("/nothing-here.html")
    assert r.status_code == 404 and r.mimetype == "text/html" and "Page not found" in r.get_data(as_text=True)


def test_an_unknown_api_address_stays_a_json_404(client):
    r = client.get("/api/does-not-exist")
    assert r.status_code == 404 and r.get_json() == {"error": "Not found."}
    assert "Content-Security-Policy" not in r.headers          # the policy is only for web pages
    assert r.headers["Cache-Control"] == "no-store" and r.headers["X-Content-Type-Options"] == "nosniff"


def test_the_pages_are_only_a_shell_the_api_still_protects_the_data(client):
    for path in ("/api/users", "/api/documents", "/api/chat/conversations", "/api/auth/me"):
        assert client.get(path).status_code == 401


def test_api_answers_are_never_cached(client):
    assert client.get("/api/health").headers["Cache-Control"] == "no-store"


def test_health_tells_the_website_whether_the_ai_models_are_loaded(client, monkeypatch):
    from services import retrieval_service

    monkeypatch.setattr(retrieval_service, "_models_ready", False)
    assert client.get("/api/health").get_json()["search_models"] == "loading"
    monkeypatch.setattr(retrieval_service, "_models_ready", True)
    assert client.get("/api/health").get_json()["search_models"] == "ready"


# =============================================================== HTML hygiene ==

class PageScan(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags, self.scripts, self.links, self.images, self.inputs, self.label_for = [], [], [], [], [], set()
        self.title, self._in_title, self._script_has_code = "", False, False
        self.in_script = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        self.tags.append((tag, a))
        if tag == "script":
            self.scripts.append(a)
            self.in_script = True
        if tag == "link":
            self.links.append(a)
        if tag == "img":
            self.images.append(a)
        if tag == "input":
            self.inputs.append(a)
        if tag == "label" and "for" in a:
            self.label_for.add(a["for"])
        if tag == "title":
            self._in_title = True

    def handle_endtag(self, tag):
        if tag == "script":
            self.in_script = False
        if tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        if self.in_script and data.strip():
            self._script_has_code = True


def scan(page):
    parser = PageScan()
    parser.feed((FRONTEND / page).read_text(encoding="utf-8"))
    return parser


@pytest.mark.parametrize("page", PAGES)
def test_pages_have_no_inline_code_or_styles(page):
    s = scan(page)
    assert not s._script_has_code, "inline <script> code is blocked by the Content-Security-Policy"
    for tag, attrs in s.tags:
        for name in attrs:
            assert not name.startswith("on"), f"inline event handler {name} on <{tag}>"
            assert name != "style", f"inline style on <{tag}>"
    modules = [a for a in s.scripts if a.get("type") == "module"]
    assert len(modules) == 1 and modules[0].get("src", "").startswith("/js/pages/")
    for other in (a for a in s.scripts if a.get("type") != "module"):
        # the only other scripts allowed: the tiny theme script (our own file) and our own copy of a library from /vendor/
        assert other.get("src") == "/js/theme-init.js" or other.get("src", "").startswith("/vendor/"), other
        assert "integrity" not in other and "type" not in other


@pytest.mark.parametrize("page", PAGES)
def test_pages_load_only_files_that_exist_on_our_own_server(page):
    s = scan(page)
    refs = [a["src"] for a in s.scripts] + [a["href"] for a in s.links] + [a["src"] for a in s.images if "src" in a]
    assert refs
    for ref in refs:
        assert ref.startswith("/") and not ref.startswith("//"), ref            # no other websites
        assert (FRONTEND / ref.lstrip("/")).is_file(), f"{page} refers to missing {ref}"


@pytest.mark.parametrize("page", PAGES)
def test_pages_have_the_basics(page):
    s = scan(page)
    html = (FRONTEND / page).read_text(encoding="utf-8")
    assert re.search(r"<html lang=\"[a-z]+\"", html) and "<!doctype html>" in html.lower()
    assert any(t == "meta" and a.get("name") == "viewport" for t, a in s.tags)
    assert s.title.strip().endswith("NovaMind")
    assert all("alt" in a for a in s.images), "every image needs an alt attribute"
    for field in s.inputs:
        if field.get("type") not in ("hidden", "checkbox") and field.get("id"):
            assert field["id"] in s.label_for, f"input #{field['id']} has no <label for>"


# ================================================================ JavaScript hygiene ==

FORBIDDEN_JS = {
    r"\.innerHTML": "innerHTML can run injected code (use textContent / el())",
    r"\.outerHTML": "outerHTML can run injected code",
    r"insertAdjacentHTML": "insertAdjacentHTML can run injected code",
    r"document\.write": "document.write can run injected code",
    r"\beval\s*\(": "eval is blocked by the Content-Security-Policy",
    r"new\s+Function\s*\(": "new Function is blocked by the Content-Security-Policy",
    r"setTimeout\s*\(\s*[\"'`]": "setTimeout with a string is eval in disguise",
    r"javascript:": "javascript: links run code",
    r"localStorage|sessionStorage": "login data must never be stored where scripts can read it",
    r"https?://(?!www\.w3\.org/2000/svg)": "the pages may only talk to our own server",
}


@pytest.mark.parametrize("path", JS_FILES, ids=lambda p: str(p.relative_to(FRONTEND)))
def test_javascript_never_inserts_html_or_calls_other_sites(path):
    code = path.read_text(encoding="utf-8")
    code = re.sub(r"/\*.*?\*/", "", code, flags=re.S)                         # comments may mention the words
    code = re.sub(r"(?m)^\s*//.*$", "", code)
    for pattern, reason in FORBIDDEN_JS.items():
        assert not re.search(pattern, code), f"{path.name}: {reason}"


def _call_arguments(code, open_paren):
    """The top-level arguments of the call whose '(' is at index open_paren (strings are skipped)."""
    depth, args, current, i, quote = 0, [], [], open_paren, None
    while i < len(code):
        ch = code[i]
        if quote:
            current.append(ch)
            if ch == "\\":
                current.append(code[i + 1])
                i += 1
            elif ch == quote:
                quote = None
        elif ch in "\"'`":
            quote = ch
            current.append(ch)
        elif ch in "([{":
            depth += 1
            if depth > 1:
                current.append(ch)
        elif ch in ")]}":
            depth -= 1
            if depth == 0:
                args.append("".join(current).strip())
                return args
            current.append(ch)
        elif ch == "," and depth == 1:
            args.append("".join(current).strip())
            current = []
        elif depth >= 1:
            current.append(ch)
        i += 1
    return args


def _top_level_text(arg):
    """The argument with everything inside brackets and strings blanked out (only its top level is left)."""
    depth, quote, out, i = 0, None, [], 0
    while i < len(arg):
        ch = arg[i]
        if quote:
            if ch == "\\":
                i += 1
            elif ch == quote:
                quote = None
        elif ch in "\"'`":
            quote = ch
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        elif depth == 0:
            out.append(ch)
        i += 1
    return "".join(out)


def _risky_append_arguments(code):
    """Arguments of .append(...) calls that can turn into null/undefined/false (written as text by the browser)."""
    risky = []
    for match in re.finditer(r"\.append\(", code):
        for arg in _call_arguments(code, match.end() - 1):
            top = _top_level_text(arg)
            if re.search(r"\?.*:\s*(null|undefined|false)\s*$", top) or re.search(r"&&|\|\|\s*(null|undefined)", top) \
                    and not top.strip().startswith("..."):
                risky.append(arg[:70])
            # A plain array is written as "[object HTMLDivElement]" (the chunks dialog bug): it must be spread with "...".
            elif re.search(r"\.(map|filter)\b", top) and not top.strip().startswith("..."):
                risky.append(arg[:70])
    return risky


@pytest.mark.parametrize("path", JS_FILES, ids=lambda p: str(p.relative_to(FRONTEND)))
def test_append_is_never_given_a_value_that_can_be_null_or_false(path):
    """
    Element.append(null) writes the TEXT "null" into the page (a bug that showed up in a dialog).
    Our el() helper skips empty children, but a direct .append(cond ? node : null) does not.
    """
    assert _risky_append_arguments(path.read_text(encoding="utf-8")) == []


def test_the_null_check_really_catches_the_bug():
    assert _risky_append_arguments('box.append(cond ? el("p", {}, "x") : null, el("b"));')
    assert _risky_append_arguments('box.append(a && el("p"));')
    assert _risky_append_arguments('box.append(el("a"), ok ? el("p") : false);')
    assert not _risky_append_arguments('box.append(el("div", {}, cond ? el("p") : null), ...(x ? [el("b")] : []));')
    assert not _risky_append_arguments('box.append(el("a"), ...items.filter(Boolean));')
    assert _risky_append_arguments('box.append(el("p"), items.map((i) => el("b")));')
    assert _risky_append_arguments('box.append(ok ? items.map((i) => el("b")) : el("i"));')
    assert not _risky_append_arguments('box.append(el("p"), ...items.map((i) => el("b")));')


@pytest.mark.parametrize("path", JS_FILES, ids=lambda p: str(p.relative_to(FRONTEND)))
def test_javascript_imports_only_files_that_exist(path):
    for target in re.findall(r"from\s+\"(/[^\"]+)\"", path.read_text(encoding="utf-8")):
        assert (FRONTEND / target.lstrip("/")).is_file(), f"{path.name} imports missing {target}"


def test_every_page_runs_its_own_script():
    for page in PAGES:
        module = [a for a in scan(page).scripts if a.get("type") == "module"][0]["src"]
        assert (FRONTEND / module.lstrip("/")).is_file()


@pytest.mark.parametrize("page", PAGES)
def test_every_page_sets_its_theme_before_anything_is_drawn(page):
    """theme-init.js must run in the <head> before the stylesheet, or the page would flash the wrong colours."""
    html = (FRONTEND / page).read_text(encoding="utf-8")
    head = html.split("</head>")[0]
    assert "/js/theme-init.js" in head and head.index("/js/theme-init.js") < head.index("/css/main.css"), page


def test_the_theme_script_only_reads_the_theme_cookie_and_touches_nothing_else():
    code = (FRONTEND / "js" / "theme-init.js").read_text(encoding="utf-8")
    code = re.sub(r"/\*.*?\*/", "", code, flags=re.S)
    assert "novamind_theme" in code and "data-theme" in code
    for forbidden in ("fetch(", "XMLHttpRequest", "localStorage", "innerHTML", "eval(", "access_token", "csrf"):
        assert forbidden not in code
    assert code.count("document.cookie") == 1                                    # it reads the cookies once ...
    assert "novamind_theme=(light|dark)" in code                                # ... and only takes this one, with only these two values


def test_the_theme_choice_is_a_harmless_cookie_and_both_themes_are_defined_in_the_stylesheet():
    code = (FRONTEND / "js" / "theme.js").read_text(encoding="utf-8")
    assert 'const COOKIE = "novamind_theme"' in code and "${COOKIE}=${mode}" in code and "SameSite=Lax" in code and "max-age" in code
    assert re.search(r"mode !== \"light\" && mode !== \"dark\"", code)               # nothing but "light" or "dark" is ever saved
    css = (FRONTEND / "css" / "main.css").read_text(encoding="utf-8")
    assert ':root[data-theme="dark"]' in css and ':root:not([data-theme="light"])' in css and "prefers-color-scheme: dark" in css
    dark_a = css.split(':root:not([data-theme="light"]) {')[1].split("}")[0]
    dark_b = css.split(':root[data-theme="dark"] {')[1].split("}")[0]
    tokens = lambda block: sorted(re.findall(r"(--[a-z0-9-]+):\s*([^;]+);", block))
    assert tokens(dark_a) == tokens(dark_b), "the two dark blocks must hold exactly the same colours"


@pytest.mark.parametrize("name", ["--bg", "--surface", "--surface-2", "--border", "--text", "--muted", "--primary", "--primary-hover",
                                  "--primary-soft", "--on-primary", "--success", "--warning", "--danger", "--info"])
def test_every_colour_exists_in_both_themes(name):
    css = (FRONTEND / "css" / "main.css").read_text(encoding="utf-8")
    light = css.split(":root {")[1].split("}")[0]
    dark = css.split(':root[data-theme="dark"] {')[1].split("}")[0]
    assert name + ":" in light and name + ":" in dark


def _contrast(foreground, background):
    def luminance(hex_color):
        channels = [int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        linear = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]
    high, low = sorted([luminance(foreground), luminance(background)], reverse=True)
    return (high + 0.05) / (low + 0.05)


@pytest.mark.parametrize("theme_block", ["light", "dark"])
def test_the_colours_are_readable_in_both_themes(theme_block):
    """WCAG AA: 4.5 to 1 for normal text. Checks the pairs people actually read."""
    css = (FRONTEND / "css" / "main.css").read_text(encoding="utf-8")
    block = css.split(":root {")[1].split("}")[0] if theme_block == "light" else css.split(':root[data-theme="dark"] {')[1].split("}")[0]
    c = dict(re.findall(r"(--[a-z0-9-]+):\s*(#[0-9a-fA-F]{6});", block))
    pairs = [("--text", "--bg"), ("--text", "--surface"), ("--muted", "--surface"), ("--muted", "--bg"), ("--muted", "--surface-2"),
             ("--on-primary", "--primary"), ("--on-primary", "--primary-hover"), ("--primary", "--surface"), ("--primary", "--primary-soft"),
             ("--success", "--success-soft"), ("--warning", "--warning-soft"), ("--danger", "--danger-soft"), ("--info", "--info-soft")]
    for foreground, background in pairs:
        assert _contrast(c[foreground], c[background]) >= 4.5, f"{theme_block}: {foreground} on {background} is {_contrast(c[foreground], c[background]):.2f}"


# ======================================== the contract between the pages and the API ==

API_CALL = re.compile(r"api\.(get|post|patch|del|postForm|upload)\(\s*(`[^`]*`|\"[^\"]*\"|'[^']*')")
METHOD = {"get": "GET", "post": "POST", "patch": "PATCH", "del": "DELETE", "postForm": "POST", "upload": "POST"}


def api_calls():
    calls = []
    for path in JS_FILES:
        for name, literal in API_CALL.findall(path.read_text(encoding="utf-8")):
            url = re.sub(r"\$\{[^}]*\}", "1", literal[1:-1]).split("?")[0]
            if url.startswith("/api/"):
                calls.append((path.name, METHOD[name], url))
    return calls


def test_the_scan_really_finds_the_api_calls():
    calls = api_calls()
    assert len(calls) >= 20
    urls = {u for _, _, u in calls}
    assert {"/api/auth/login", "/api/auth/me", "/api/chat/ask", "/api/documents/upload", "/api/documents/options"} <= urls


@pytest.mark.parametrize("file, method, url", sorted(set(api_calls())), ids=lambda v: str(v))
def test_every_api_call_in_the_javascript_exists_in_the_backend(app, file, method, url):
    adapter = app.url_map.bind("localhost")
    try:
        endpoint, _ = adapter.match(url, method=method)
    except MethodNotAllowed:
        pytest.fail(f"{file} calls {method} {url}, but the backend has no {method} for it")
    except NotFound:
        pytest.fail(f"{file} calls {method} {url}, but the backend has no such address")
    assert endpoint != "frontend.website_file", f"{url} fell through to the website catch-all"


def test_links_between_pages_point_to_pages_that_exist():
    found = set()
    for path in JS_FILES + [FRONTEND / p for p in PAGES]:
        found |= set(re.findall(r"[\"'`](/[a-z]+\.html)(?:[?#][^\"'`]*)?[\"'`]", path.read_text(encoding="utf-8")))
    assert {"/chat.html", "/documents.html", "/upload.html", "/login.html"} <= found
    for page in found:
        assert (FRONTEND / page.lstrip("/")).is_file(), f"a link points to missing {page}"


def test_the_menu_only_lists_pages_that_exist_and_admin_pages_are_marked():
    layout = (FRONTEND / "js" / "layout.js").read_text(encoding="utf-8")
    entries = re.findall(r"\{\s*href:\s*\"(/[a-z]+\.html)\"[^}]*\}", layout)
    assert len(entries) >= 5 and all((FRONTEND / e.lstrip("/")).is_file() for e in entries)
    assert re.search(r"/upload\.html\"[^}]*roles:\s*\[\"Admin\"\]", layout)     # the upload page is for Admin only
    assert "adminOnly: true" in (FRONTEND / "js" / "pages" / "upload.js").read_text(encoding="utf-8")
    assert re.search(r"/analytics\.html\"[^}]*roles:\s*\[\"Admin\"\]", layout)            # so is the analytics page
    assert "adminOnly: true" in (FRONTEND / "js" / "pages" / "analytics.js").read_text(encoding="utf-8")
    for page in ("users", "history", "audit"):                                                # and the Phase 13 pages
        assert re.search(rf"/{page}\.html\"[^}}]*roles:\s*\[\"Admin\"\]", layout), page
        assert "adminOnly: true" in (FRONTEND / "js" / "pages" / f"{page}.js").read_text(encoding="utf-8"), page


def test_the_chart_library_is_our_own_copy_and_is_served_correctly(client):
    r = client.get("/vendor/chart.umd.min.js")
    assert r.status_code == 200 and r.mimetype == "text/javascript"
    assert b"Chart.js v4" in r.data[:200] and b"MIT License" in r.data[:300]
    assert (FRONTEND / "vendor" / "chartjs-LICENSE.txt").is_file()
    assert client.get("/vendor/chartjs-LICENSE.txt").status_code == 404           # .txt is not a served type: it is only for humans on disk

"""
app.py - The starting point of the NovaMind backend.

Run it from the "backend" folder:
    python app.py
Then open: http://localhost:5000/api/health
"""

from flask import Flask, jsonify

from config import Config
from database import check_connection, close_db, get_db
from extensions import jwt, limiter


def create_app(overrides=None):
    """Build and return the Flask app (called the 'app factory' pattern)."""
    app = Flask(__name__)
    app.config.from_object(Config)
    if overrides:
        app.config.update(overrides)  # used by tests

    # ---- Connect add-ons ----
    jwt.init_app(app)
    limiter.init_app(app)
    app.teardown_appcontext(close_db)  # close the DB session after every request

    # ---- Routes ----
    from routes.admin_routes import admin_bp
    from routes.analytics_routes import analytics_bp
    from routes.auth_routes import auth_bp
    from routes.chat_routes import chat_bp
    from routes.document_routes import document_bp
    from routes.frontend_routes import frontend_bp
    from routes.search_routes import search_bp
    from routes.user_routes import user_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(user_bp)
    app.register_blueprint(document_bp)
    app.register_blueprint(search_bp)
    app.register_blueprint(chat_bp)
    app.register_blueprint(analytics_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(frontend_bp)    # the website; its catch-all route is registered last

    app.after_request(add_security_headers)

    register_error_handlers(app)

    @app.get("/api/health")
    def health():
        """A simple 'are you alive?' check for the server and the database."""
        from services.retrieval_service import models_ready

        db_ok, db_info = check_connection()
        return jsonify({
            "app": "NovaMind",
            "server": "running",
            "database": "connected" if db_ok else "not connected",
            "database_info": db_info,
            # "loading" for the first minute or two after the server starts (the AI models load)
            "search_models": "ready" if models_ready() else "loading",
        }), (200 if db_ok else 500)

    return app


# What a page is allowed to load. Everything must come from our own server:
# no inline scripts or styles (so injected code cannot run), no other websites, no plugins,
# and the page cannot be placed inside another site's frame (clickjacking).
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; "
    "connect-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'"
)


def add_security_headers(response):
    """Safe browser defaults on every response."""
    from flask import request

    response.headers.setdefault("X-Content-Type-Options", "nosniff")          # do not guess file types
    response.headers.setdefault("X-Frame-Options", "DENY")                    # no framing by other sites
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    if response.mimetype == "text/html":
        response.headers.setdefault("Content-Security-Policy", CONTENT_SECURITY_POLICY)
    if request.path.startswith("/api/"):
        response.headers.setdefault("Cache-Control", "no-store")              # private data is never cached
    return response


def register_error_handlers(app):
    """Always answer with clear JSON errors (never an HTML error page or a stack trace)."""

    # ---- Login token problems -> 401 ----
    @jwt.unauthorized_loader
    def missing_token(reason):
        # Also used when the CSRF header is missing on POST/PUT/PATCH/DELETE
        return jsonify({"error": "Please log in to continue."}), 401

    @jwt.invalid_token_loader
    def invalid_token(reason):
        return jsonify({"error": "Your session is not valid. Please log in again."}), 401

    @jwt.expired_token_loader
    def expired_token(_header, _payload):
        return jsonify({"error": "Your session has expired. Please log in again."}), 401

    # ---- General errors ----
    @app.errorhandler(404)
    def not_found(_e):
        return jsonify({"error": "Not found."}), 404

    @app.errorhandler(405)
    def method_not_allowed(_e):
        return jsonify({"error": "Method not allowed."}), 405

    @app.errorhandler(413)
    def payload_too_large(_e):
        return jsonify({"error": f"The upload is too large. Maximum file size is {Config.MAX_UPLOAD_MB} MB."}), 413

    @app.errorhandler(429)
    def too_many_requests(e):
        from services.audit_service import RATE_LIMITED, log_action
        from flask import request

        log_action(get_db(), RATE_LIMITED, details={"path": request.path, "limit": str(e.description)})
        return jsonify({"error": "Too many attempts. Please wait a minute and try again."}), 429

    @app.errorhandler(500)
    def server_error(_e):
        return jsonify({"error": "Something went wrong on the server."}), 500


if __name__ == "__main__":
    import os
    import threading

    app = create_app()
    # Load the AI models in the background so the first question is not slow. The server
    # accepts requests immediately. (With the auto-reloader, only the real server process
    # does this, not its parent.)
    if not Config.DEBUG or os.environ.get("WERKZEUG_RUN_MAIN") == "true":
        from services.retrieval_service import warm_up_models

        threading.Thread(target=warm_up_models, daemon=True).start()
    # PORT in .env or the environment changes the port (default 5000), so two copies can run side by side.
    # The server only listens on this computer (127.0.0.1): nobody else on the network can reach it.
    app.run(host="127.0.0.1", port=int(os.getenv("PORT", "5000")), debug=Config.DEBUG)

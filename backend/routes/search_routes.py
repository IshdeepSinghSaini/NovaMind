"""
search_routes.py - Search the documents the logged-in user may read.

    POST /api/search   {"query": "how do I claim travel expenses?", "top_k": 5}

It returns the most relevant chunks with their source (document, page or section) and
scores. It does NOT write an answer: the AI answer comes from the chat API (Phase 9).
Useful for a "search documents" feature, for demos and for testing retrieval with Postman.

Security:
- Login required; for POST the CSRF header is required too.
- The role and the allowed access levels are taken from the LOGGED-IN user in the database.
  Anything the client sends about roles or levels is ignored.
- Rate limited, because every search runs the AI models on the server.
"""

from flask import Blueprint, g, jsonify, request

from database import get_db
from extensions import limiter
from services.permission_service import is_admin
from services.retrieval_service import InvalidQuery, retrieve
from utils.auth import login_required

search_bp = Blueprint("search", __name__, url_prefix="/api/search")

API_MAX_TOP_K = 10


@search_bp.post("")
@limiter.limit("30 per minute")
@login_required
def search():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Request body must be JSON."}), 400

    top_k = data.get("top_k")
    if top_k is not None:
        if isinstance(top_k, bool) or not isinstance(top_k, int) or not 1 <= top_k <= API_MAX_TOP_K:
            return jsonify({"error": f"'top_k' must be a whole number from 1 to {API_MAX_TOP_K}."}), 400

    try:
        result = retrieve(get_db(), g.current_user, data.get("query"), top_k=top_k)
    except InvalidQuery as problem:
        return jsonify({"error": str(problem)}), 400

    return jsonify(result.to_dict(detailed=is_admin(g.current_user))), 200

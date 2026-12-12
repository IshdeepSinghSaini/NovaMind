"""
admin_routes.py - The audit log and the question history (Admin only, read-only).

    GET /api/admin/audit     ?action=&resource_type=&user=&from=&to=&page=&page_size=
    GET /api/admin/queries   ?status=&role=&user=&q=&from=&to=&page=&page_size=

(from / to are dates like 2026-03-05, counted in UTC, both included.)

Security:
- Administrators only: anyone else gets 403 and the attempt is written to the audit log.
- GET only. There is no way to edit or delete a log through the API (405 for anything else).
- The question history shows what people ASKED, never the AI's answers. An Admin can see everyone's
  questions here because it is how misuse and gaps in the knowledge base are found; the chat
  conversations themselves stay private to their owner.
"""

from flask import Blueprint, jsonify, request

from database import get_db
from services import admin_log_service as logs
from utils.auth import role_required

admin_bp = Blueprint("admin", __name__, url_prefix="/api/admin")


def _run(function):
    try:
        return jsonify(function(get_db(), request.args)), 200
    except logs.FilterError as problem:
        return jsonify({"error": str(problem)}), 400


@admin_bp.get("/audit")
@role_required("Admin")
def audit_log():
    return _run(logs.list_audit)


@admin_bp.get("/queries")
@role_required("Admin")
def question_history():
    return _run(logs.list_queries)

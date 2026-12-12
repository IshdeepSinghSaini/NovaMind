"""
analytics_routes.py - The numbers behind the Admin analytics page.

    GET /api/admin/analytics?days=30        (days: a whole number from 1 to 365, default 30)

Security: Administrators only. Anyone else gets 403 and the attempt is written to the audit log
(role_required does that). The reply contains counts and the text of questions nobody could answer,
never passwords, tokens or the AI's answers.
"""

from flask import Blueprint, jsonify, request

from database import get_db
from services import analytics_service
from utils.auth import role_required

analytics_bp = Blueprint("analytics", __name__, url_prefix="/api/admin")


@analytics_bp.get("/analytics")
@role_required("Admin")
def analytics():
    raw = request.args.get("days")
    days = analytics_service.DEFAULT_DAYS
    if raw is not None:
        try:
            days = int(raw)
        except ValueError:
            return jsonify({"error": "'days' must be a whole number."}), 400
    if not analytics_service.MIN_DAYS <= days <= analytics_service.MAX_DAYS:
        return jsonify({"error": f"'days' must be between {analytics_service.MIN_DAYS} and {analytics_service.MAX_DAYS}."}), 400
    return jsonify(analytics_service.build_report(get_db(), days)), 200

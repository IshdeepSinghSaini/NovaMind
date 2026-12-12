"""
user_routes.py - User management (Admin only).

    GET   /api/users                      list users  (?q=&role=&status=active|inactive&page=&page_size=)
    GET   /api/users/options              the roles an account can have
    POST  /api/users                      create a user: {"full_name", "email", "role", "username"?}
                                          -> 201 and a temporary password, shown ONCE
    PATCH /api/users/<id>                 change role / is_active / full_name
    POST  /api/users/<id>/reset-password  give someone a new temporary password (shown ONCE)

There is no DELETE: accounts are switched off (is_active=false), never removed, so the audit log and the
question log always point at a real person. See services/user_service.py for the safety rules.

Security: Admin role only (403 for everyone else, and the attempt is audit-logged). Password hashes are
never returned. A temporary password is only in the reply to the request that made it
(Cache-Control: no-store) and is never logged.
"""

import math

from flask import Blueprint, g, jsonify, request
from sqlalchemy import func, or_, select

from database import get_db
from extensions import limiter
from models import Role, User
from services import user_service
from utils.auth import role_required
from utils.validators import like_pattern, validate_new_user, validate_user_update

user_bp = Blueprint("users", __name__, url_prefix="/api/users")


def _error(message, status):
    return jsonify({"error": message}), status


def _no_store(response):
    response.headers["Cache-Control"] = "no-store"       # a temporary password must not be kept by the browser
    return response


@user_bp.get("")
@role_required("Admin")
def list_users():
    db = get_db()
    try:
        page = int(request.args.get("page", 1))
        page_size = int(request.args.get("page_size", 25))
    except ValueError:
        return _error("'page' and 'page_size' must be whole numbers.", 400)
    if page < 1 or not 1 <= page_size <= 100:
        return _error("'page' must be 1 or more and 'page_size' from 1 to 100.", 400)

    conditions = []
    text = request.args.get("q", "").strip()[:100]
    if text:
        pattern = like_pattern(text)
        conditions.append(or_(User.full_name.ilike(pattern, escape="\\"), User.email.ilike(pattern, escape="\\"),
                              User.username.ilike(pattern, escape="\\")))
    role = request.args.get("role", "").strip()
    if role:
        conditions.append(User.role.has(Role.name == role))
    status = request.args.get("status", "").strip()
    if status not in ("", "active", "inactive"):
        return _error("'status' must be 'active' or 'inactive'.", 400)
    if status:
        conditions.append(User.is_active.is_(status == "active"))

    total = db.scalar(select(func.count()).select_from(User).where(*conditions))
    users = db.scalars(select(User).where(*conditions).order_by(User.id)
                       .offset((page - 1) * page_size).limit(page_size)).all()
    return jsonify({"users": [u.to_dict() for u in users], "total": total, "page": page, "page_size": page_size,
                    "total_pages": max(1, math.ceil(total / page_size))}), 200


@user_bp.get("/options")
@role_required("Admin")
def user_options():
    roles = get_db().scalars(select(Role).order_by(Role.id)).all()
    return jsonify({"roles": [{"name": r.name, "description": r.description} for r in roles]}), 200


@user_bp.post("")
@limiter.limit("30 per hour")
@role_required("Admin")
def create_user():
    values, error = validate_new_user(request.get_json(silent=True))
    if error:
        return _error(error, 400)
    try:
        user, temporary = user_service.create_user(get_db(), g.current_user, values)
    except user_service.UserError as problem:
        return _error(str(problem), problem.status)
    return _no_store(jsonify({"user": user.to_dict(), "temporary_password": temporary})), 201


@user_bp.patch("/<int:user_id>")
@role_required("Admin")
def update_user(user_id):
    changes, error = validate_user_update(request.get_json(silent=True))
    if error:
        return _error(error, 400)
    db = get_db()
    target = db.get(User, user_id)
    if target is None:
        return _error("User not found.", 404)
    try:
        user_service.update_user(db, g.current_user, target, changes)
    except user_service.UserError as problem:
        db.rollback()
        return _error(str(problem), problem.status)
    return jsonify({"user": target.to_dict()}), 200


@user_bp.post("/<int:user_id>/reset-password")
@limiter.limit("30 per hour")
@role_required("Admin")
def reset_password(user_id):
    db = get_db()
    target = db.get(User, user_id)
    if target is None:
        return _error("User not found.", 404)
    try:
        temporary = user_service.reset_password(db, g.current_user, target)
    except user_service.UserError as problem:
        return _error(str(problem), problem.status)
    return _no_store(jsonify({"user": target.to_dict(), "temporary_password": temporary})), 200

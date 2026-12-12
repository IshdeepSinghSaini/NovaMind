"""
admin_log_service.py - Reading the audit log and the question history (Phase 13, Admin only).

Both are READ-ONLY views of rows that other code writes. Nothing here can change or delete a log,
and there is no API that can: a log you can edit is not evidence.

What is shown:
  audit log      who did what and when (action, person, thing, IP address, small details)
  question log   what was asked, by whom, the outcome and how long it took

What is NOT shown: the AI's answers, passwords, tokens or API keys (they are never stored in these tables).
"""

import math
from datetime import datetime, time, timedelta, timezone

from sqlalchemy import func, or_, select

from models import AuditLog, QueryLog, Role, User
from models.logs import QUERY_STATUSES
from utils.validators import like_pattern, parse_day

MAX_PAGE_SIZE = 100


class FilterError(ValueError):
    """A filter value the API can not use (answered with 400)."""


def _paging(args):
    try:
        page, page_size = int(args.get("page", 1)), int(args.get("page_size", 25))
    except ValueError:
        raise FilterError("'page' and 'page_size' must be whole numbers.")
    if page < 1 or not 1 <= page_size <= MAX_PAGE_SIZE:
        raise FilterError(f"'page' must be 1 or more and 'page_size' from 1 to {MAX_PAGE_SIZE}.")
    return page, page_size


def _day_range(args, column):
    """?from=2026-03-01&to=2026-03-05 (UTC days, both included) -> a list of conditions."""
    start, error = parse_day(args.get("from"), "from")
    if error:
        raise FilterError(error)
    end, error = parse_day(args.get("to"), "to")
    if error:
        raise FilterError(error)
    if start and end and start > end:
        raise FilterError("'from' must not be after 'to'.")
    conditions = []
    if start:
        conditions.append(column >= datetime.combine(start, time.min, tzinfo=timezone.utc))
    if end:
        conditions.append(column < datetime.combine(end + timedelta(days=1), time.min, tzinfo=timezone.utc))
    return conditions


def _utc(moment):
    """Times are always sent in UTC (the same instant, whatever timezone the database runs in)."""
    return moment.astimezone(timezone.utc).isoformat()


def _person(user, role_name):
    if user is None:
        return None
    return {"id": user.id, "username": user.username, "full_name": user.full_name, "role": role_name}


def _result(rows, total, page, page_size, key, extra=None):
    return {key: rows, "total": total, "page": page, "page_size": page_size,
            "total_pages": max(1, math.ceil(total / page_size)), **(extra or {})}


def _user_filter(text):
    pattern = like_pattern(text[:100])
    return or_(User.username.ilike(pattern, escape="\\"), User.full_name.ilike(pattern, escape="\\"),
               User.email.ilike(pattern, escape="\\"))


# ---------------------------------------------------------------- audit log --

def list_audit(db, args):
    page, page_size = _paging(args)
    conditions = _day_range(args, AuditLog.created_at)
    action = args.get("action", "").strip()
    if action:
        conditions.append(AuditLog.action == action[:50])
    resource_type = args.get("resource_type", "").strip()
    if resource_type:
        conditions.append(AuditLog.resource_type == resource_type[:50])
    person = args.get("user", "").strip()
    if person:
        conditions.append(_user_filter(person))

    base = select(AuditLog).outerjoin(User, User.id == AuditLog.user_id).where(*conditions)
    total = db.scalar(select(func.count()).select_from(base.subquery()))
    rows = db.execute(
        select(AuditLog, User, Role.name).outerjoin(User, User.id == AuditLog.user_id)
        .outerjoin(Role, Role.id == User.role_id).where(*conditions)
        .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
        .offset((page - 1) * page_size).limit(page_size)).all()

    entries = [{
        "id": log.id, "created_at": _utc(log.created_at), "action": log.action,
        "user": _person(user, role_name), "resource_type": log.resource_type, "resource_id": log.resource_id,
        "details": log.details, "ip_address": log.ip_address,
    } for log, user, role_name in rows]
    actions = db.scalars(select(AuditLog.action).distinct().order_by(AuditLog.action)).all()
    return _result(entries, total, page, page_size, "entries", {"actions": actions})


# ------------------------------------------------------------ question log --

def list_queries(db, args):
    page, page_size = _paging(args)
    conditions = _day_range(args, QueryLog.created_at)
    status = args.get("status", "").strip()
    if status:
        if status not in QUERY_STATUSES:
            raise FilterError("'status' must be one of: " + ", ".join(QUERY_STATUSES) + ".")
        conditions.append(QueryLog.response_status == status)
    role = args.get("role", "").strip()
    if role:
        conditions.append(Role.name == role[:50])
    person = args.get("user", "").strip()
    if person:
        conditions.append(_user_filter(person))
    text = args.get("q", "").strip()
    if text:
        conditions.append(QueryLog.query_text.ilike(like_pattern(text[:200]), escape="\\"))

    joined = (QueryLog, User, Role.name)
    source = select(*joined).select_from(QueryLog).outerjoin(User, User.id == QueryLog.user_id) \
        .outerjoin(Role, Role.id == User.role_id).where(*conditions)
    total = db.scalar(select(func.count()).select_from(source.subquery()))
    rows = db.execute(source.order_by(QueryLog.created_at.desc(), QueryLog.id.desc())
                      .offset((page - 1) * page_size).limit(page_size)).all()

    entries = [{
        "id": q.id, "created_at": _utc(q.created_at), "user": _person(user, role_name),
        "question": q.query_text, "searched_as": q.search_text, "status": q.response_status, "chunks_found": q.retrieval_count,
        "top_score": round(q.top_score, 3) if q.top_score is not None else None,
        "response_time_ms": q.response_time_ms,
    } for q, user, role_name in rows]
    return _result(entries, total, page, page_size, "queries", {"statuses": list(QUERY_STATUSES)})

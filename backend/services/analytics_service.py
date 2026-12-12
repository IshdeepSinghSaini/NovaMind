"""
analytics_service.py - Numbers for the Admin analytics page (Phase 12).

Everything here is COUNTING rows that already exist:
    query_logs        every question: status, how long it took, who asked
    message_citations the documents that answers were built from
    audit_logs        security events (blocked questions, denied access, failed logins ...)
    documents         what the knowledge base contains

Nothing is stored twice and nothing is guessed. The numbers are always read from the database
when the page asks, so they can never be out of date.

Time: all days are UTC days. The period is "the last N days, today included".
Only an Admin may call the API that uses this file (the route checks the role).
"""

from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import Date, case, cast, distinct, func, select

from models import (
    AccessLevel, AuditLog, Department, Document, Message, MessageCitation, QueryLog, Role, User,
)
from models.logs import QUERY_STATUSES

MIN_DAYS, MAX_DAYS, DEFAULT_DAYS = 1, 365, 30

# audit actions that matter for the "security" chart, with a plain-English label
SECURITY_EVENTS = {
    "QUESTION_BLOCKED": "Questions blocked (prompt attack)",
    "DOCUMENT_INJECTION_QUARANTINED": "Poisoned document text left out",
    "ANSWER_BLOCKED": "AI answers discarded",
    "ANSWER_REDACTED": "Secrets removed from answers",
    "ACCESS_DENIED": "Access denied",
    "LOGIN_FAILED": "Failed logins",
    "RATE_LIMITED": "Rate limit hits",
}


def _day(column):
    """The UTC calendar day of a timestamp column."""
    return cast(func.timezone("UTC", column), Date)


def period_start(days, today=None):
    """Midnight (UTC) of the first day of the period. days=1 means 'today only'."""
    today = today or datetime.now(timezone.utc).date()
    return datetime.combine(today - timedelta(days=days - 1), time.min, tzinfo=timezone.utc)


def period_end(today=None):
    """Midnight (UTC) AFTER the last day of the period: rows from later than this are not counted."""
    return period_start(1, today) + timedelta(days=1)


def _percent(part, whole):
    return round(100.0 * part / whole, 1) if whole else None


def _overview(db, since, until):
    """Totals for the period."""
    per_status = dict(db.execute(
        select(QueryLog.response_status, func.count()).where(QueryLog.created_at >= since, QueryLog.created_at < until)
        .group_by(QueryLog.response_status)).all())
    counts = {status: int(per_status.get(status, 0)) for status in QUERY_STATUSES}
    total = sum(counts.values())

    # speed is measured on ANSWERED questions only (the others are fast refusals and would hide the real speed)
    answered_time = (QueryLog.response_status == "answered", QueryLog.response_time_ms.is_not(None))
    average, median, p95 = db.execute(
        select(func.avg(QueryLog.response_time_ms),
               func.percentile_cont(0.5).within_group(QueryLog.response_time_ms),
               func.percentile_cont(0.95).within_group(QueryLog.response_time_ms))
        .where(QueryLog.created_at >= since, QueryLog.created_at < until, *answered_time)).one()

    return {
        "questions": total,
        "answered": counts["answered"],
        "no_context": counts["no_context"],
        "blocked": counts["blocked"],
        "error": counts["error"],
        "answer_rate": _percent(counts["answered"], total),          # % of questions that got a real answer
        "no_answer_rate": _percent(counts["no_context"], total),     # % where the documents had no answer
        "avg_response_ms": int(round(average)) if average is not None else None,
        "median_response_ms": int(round(median)) if median is not None else None,
        "p95_response_ms": int(round(p95)) if p95 is not None else None,
        "active_users": db.scalar(select(func.count(distinct(QueryLog.user_id)))
                                  .where(QueryLog.created_at >= since, QueryLog.created_at < until)) or 0,
    }


def _per_day(db, since, until, days, today):
    """One entry for EVERY day of the period (days without questions are 0, so the chart has no gaps)."""
    rows = db.execute(
        select(_day(QueryLog.created_at).label("day"), QueryLog.response_status, func.count(),
               func.avg(case((QueryLog.response_status == "answered", QueryLog.response_time_ms))))
        .where(QueryLog.created_at >= since, QueryLog.created_at < until)
        .group_by("day", QueryLog.response_status)).all()

    by_day = {}
    for day, status, count, average in rows:
        entry = by_day.setdefault(day, {"counts": {}, "avg": None})
        entry["counts"][status] = int(count)
        if status == "answered" and average is not None:
            entry["avg"] = int(round(average))

    first = today - timedelta(days=days - 1)
    result = []
    for offset in range(days):
        day = first + timedelta(days=offset)
        counts = by_day.get(day, {}).get("counts", {})
        result.append({
            "date": day.isoformat(),
            **{status: counts.get(status, 0) for status in QUERY_STATUSES},
            "total": sum(counts.values()),
            "avg_response_ms": by_day.get(day, {}).get("avg"),
        })
    return result


def _by_role(db, since, until):
    rows = db.execute(
        select(Role.name, func.count(), func.count(case((QueryLog.response_status == "answered", 1))))
        .select_from(QueryLog).join(User, User.id == QueryLog.user_id).join(Role, Role.id == User.role_id)
        .where(QueryLog.created_at >= since, QueryLog.created_at < until).group_by(Role.name).order_by(func.count().desc(), Role.name)).all()
    return [{"role": name, "questions": int(total), "answered": int(answered)} for name, total, answered in rows]


def _top_documents(db, since, until, limit):
    """Documents most used as sources of answers (one point per answer that cites the document)."""
    uses = func.count(distinct(MessageCitation.message_id))
    rows = db.execute(
        select(MessageCitation.document_title, uses)
        .join(Message, Message.id == MessageCitation.message_id)
        .where(Message.created_at >= since, Message.created_at < until, Message.sender == "assistant")
        .group_by(MessageCitation.document_title).order_by(uses.desc(), MessageCitation.document_title)
        .limit(limit)).all()
    return [{"title": title, "answers": int(n)} for title, n in rows]


def _unanswered(db, since, until, limit):
    """Questions the documents could not answer: the most useful list for deciding what to write next."""
    key = func.lower(func.trim(QueryLog.query_text))
    asked = func.count()
    rows = db.execute(
        select(func.min(QueryLog.query_text), asked, func.max(QueryLog.created_at))
        .where(QueryLog.created_at >= since, QueryLog.created_at < until, QueryLog.response_status == "no_context")
        .group_by(key).order_by(asked.desc(), func.max(QueryLog.created_at).desc()).limit(limit)).all()
    return [{"question": text[:300], "times": int(n), "last_asked": last.astimezone(timezone.utc).isoformat()} for text, n, last in rows]


def _security(db, since, until):
    rows = dict(db.execute(
        select(AuditLog.action, func.count())
        .where(AuditLog.created_at >= since, AuditLog.created_at < until, AuditLog.action.in_(list(SECURITY_EVENTS)))
        .group_by(AuditLog.action)).all())
    return [{"action": action, "label": label, "count": int(rows.get(action, 0))}
            for action, label in SECURITY_EVENTS.items()]


def _documents(db):
    """The knowledge base as it is right now (not limited to the period)."""
    active = Document.is_active.is_(True)
    by_department = db.execute(
        select(Department.name, func.count()).select_from(Document).join(Department, Department.id == Document.department_id)
        .where(active).group_by(Department.name).order_by(func.count().desc(), Department.name)).all()
    by_level = db.execute(
        select(AccessLevel.name, func.count()).select_from(Document).join(AccessLevel, AccessLevel.id == Document.access_level_id)
        .where(active).group_by(AccessLevel.name).order_by(func.count().desc(), AccessLevel.name)).all()
    statuses = dict(db.execute(
        select(Document.processing_status, func.count()).where(active).group_by(Document.processing_status)).all())
    return {
        "total": sum(statuses.values()),
        "processed": int(statuses.get("processed", 0)),
        "failed": int(statuses.get("failed", 0)),
        "chunks": int(db.scalar(select(func.coalesce(func.sum(Document.chunk_count), 0)).where(active)) or 0),
        "by_department": [{"name": n, "count": int(c)} for n, c in by_department],
        "by_access_level": [{"name": n, "count": int(c)} for n, c in by_level],
    }


def build_report(db, days=DEFAULT_DAYS, today=None):
    """Everything the analytics page shows, as plain data (JSON-ready)."""
    if isinstance(days, bool) or not isinstance(days, int) or not MIN_DAYS <= days <= MAX_DAYS:
        raise ValueError(f"days must be a whole number from {MIN_DAYS} to {MAX_DAYS}")
    today = today or datetime.now(timezone.utc).date()
    since, until = period_start(days, today), period_end(today)
    return {
        "days": days,
        "from": (today - timedelta(days=days - 1)).isoformat(),
        "to": today.isoformat(),
        "overview": _overview(db, since, until),
        "per_day": _per_day(db, since, until, days, today),
        "by_role": _by_role(db, since, until),
        "top_documents": _top_documents(db, since, until, 8),
        "unanswered": _unanswered(db, since, until, 10),
        "security": _security(db, since, until),
        "documents": _documents(db),
    }

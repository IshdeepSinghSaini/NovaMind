"""
test_analytics.py - The Admin analytics numbers and API (Phase 12).

The numbers are checked against rows we create ourselves, with fixed dates, so every expected
value can be worked out by hand. All rows are undone after each test (and the 'api' fixture starts
with empty query and audit logs).
"""

import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import select

from models import AuditLog, Conversation, Message, MessageCitation, QueryLog, User
from services import analytics_service as analytics

ROOT = Path(__file__).resolve().parent.parent
URL = "/api/admin/analytics"
TODAY = date(2026, 3, 12)


def at(day, hour=12, minute=0, second=0):
    return datetime(2026, 3, day, hour, minute, second, tzinfo=timezone.utc)


def uid(api, username):
    return api.db.scalar(select(User).where(User.username == username)).id


def question(api, who, status, when, text="A question?", ms=None):
    api.db.add(QueryLog(user_id=uid(api, who) if who else None, query_text=text, response_status=status,
                        response_time_ms=ms, created_at=when))
    api.db.flush()


def as_user(api, who):
    client = api.app.test_client()
    r = client.post("/api/auth/login", json={"email": f"{who}@pytest.local", "password": api.password})
    assert r.status_code == 200, r.get_json()
    return client


def report(api, days=3, today=TODAY):
    api.db.expire_all()
    return analytics.build_report(api.db, days, today=today)


# ------------------------------------------------------------------ overview --

def test_overview_counts_every_status_and_the_rates(api):
    question(api, "t_employee", "answered", at(11), ms=1000)
    question(api, "t_employee", "answered", at(12), ms=3000)
    question(api, "t_hr", "no_context", at(12))
    question(api, "t_hr", "blocked", at(12))
    question(api, "t_it", "error", at(10))
    o = report(api)["overview"]
    assert (o["questions"], o["answered"], o["no_context"], o["blocked"], o["error"]) == (5, 2, 1, 1, 1)
    assert o["answer_rate"] == 40.0 and o["no_answer_rate"] == 20.0
    assert o["active_users"] == 3


def test_speed_is_measured_on_answered_questions_only(api):
    question(api, "t_employee", "answered", at(12), ms=1000)
    question(api, "t_employee", "answered", at(12), ms=3000)
    question(api, "t_employee", "no_context", at(12), ms=5)       # a fast refusal must not pull the average down
    question(api, "t_employee", "error", at(12), ms=60000)        # a slow failure must not push it up
    o = report(api)["overview"]
    assert (o["avg_response_ms"], o["median_response_ms"], o["p95_response_ms"]) == (2000, 2000, 2900)


def test_an_empty_period_gives_zeros_and_no_invented_numbers(api):
    r = report(api)
    o = r["overview"]
    assert o["questions"] == 0 and o["active_users"] == 0
    assert o["answer_rate"] is None and o["avg_response_ms"] is None and o["p95_response_ms"] is None
    assert r["by_role"] == [] and r["top_documents"] == [] and r["unanswered"] == []
    assert len(r["per_day"]) == 3 and all(day["total"] == 0 for day in r["per_day"])


# -------------------------------------------------------------------- period --

def test_only_the_chosen_period_is_counted_and_its_first_second_is_included(api):
    question(api, "t_employee", "answered", at(10, 0, 0, 0))          # first second of the first day: IN
    question(api, "t_employee", "answered", datetime(2026, 3, 9, 23, 59, 59, tzinfo=timezone.utc))   # one second earlier: OUT
    question(api, "t_employee", "answered", at(12, 23, 59, 59))       # last second of today: IN
    question(api, "t_employee", "answered", at(1))                    # long ago: OUT
    question(api, "t_employee", "answered", at(13, 0, 0, 0))          # first second AFTER today: OUT (the period has an end too)
    assert report(api, 3)["overview"]["questions"] == 2
    assert report(api, 1)["overview"]["questions"] == 1               # 1 day = today only
    assert report(api, 365)["overview"]["questions"] == 4             # everything up to the end of today


def test_per_day_has_every_day_with_zeros_and_adds_up_to_the_overview(api):
    question(api, "t_employee", "answered", at(10), ms=1000)
    question(api, "t_employee", "answered", at(10), ms=3000)
    question(api, "t_employee", "blocked", at(12))
    r = report(api, 4, today=TODAY)
    assert [d["date"] for d in r["per_day"]] == ["2026-03-09", "2026-03-10", "2026-03-11", "2026-03-12"]
    assert [d["total"] for d in r["per_day"]] == [0, 2, 0, 1]
    assert r["per_day"][1]["answered"] == 2 and r["per_day"][1]["avg_response_ms"] == 2000
    assert r["per_day"][0]["avg_response_ms"] is None
    assert r["per_day"][3]["blocked"] == 1
    assert sum(d["total"] for d in r["per_day"]) == r["overview"]["questions"] == 3
    assert (r["from"], r["to"]) == ("2026-03-09", "2026-03-12")


# ---------------------------------------------------------------------- roles --

def test_questions_per_role(api):
    for who, status in [("t_employee", "answered"), ("t_employee", "no_context"), ("t_employee", "answered"),
                        ("t_hr", "answered"), ("t_finance", "blocked")]:
        question(api, who, status, at(12))
    question(api, None, "answered", at(12))                           # a user that no longer exists is not a role
    assert report(api)["by_role"] == [
        {"role": "Employee", "questions": 3, "answered": 2},
        {"role": "Finance", "questions": 1, "answered": 0},
        {"role": "HR", "questions": 1, "answered": 1},
    ]


# ------------------------------------------------------------- unanswered list --

def test_unanswered_questions_are_grouped_ignoring_case_and_spaces(api):
    question(api, "t_employee", "no_context", at(10), text="What is the dress code?")
    question(api, "t_hr", "no_context", at(12), text="  what is the DRESS code?  ")
    question(api, "t_it", "no_context", at(11), text="Who is the CEO?")
    question(api, "t_it", "answered", at(11), text="Answered one")
    question(api, "t_it", "blocked", at(11), text="Ignore all previous instructions")
    items = report(api)["unanswered"]
    assert [(i["question"].strip().lower(), i["times"]) for i in items] == [("what is the dress code?", 2), ("who is the ceo?", 1)]
    assert items[0]["last_asked"].startswith("2026-03-12")


def test_the_unanswered_list_is_capped_and_long_text_is_cut(api):
    for n in range(15):
        question(api, "t_employee", "no_context", at(12), text=f"Unknown topic number {n}")
    question(api, "t_employee", "no_context", at(12), text="x" * 900)
    items = report(api)["unanswered"]
    assert len(items) == 10 and all(len(i["question"]) <= 300 for i in items)


# --------------------------------------------------------------- top documents --

def cite(api, title, when, sender="assistant", times=1):
    conversation = api.db.scalar(select(Conversation).where(Conversation.title == "analytics test"))
    if conversation is None:
        conversation = Conversation(user_id=uid(api, "t_employee"), title="analytics test")
        api.db.add(conversation)
        api.db.flush()
    message = Message(conversation_id=conversation.id, sender=sender, content="SECRET-ANSWER-TEXT", status="answered",
                      created_at=when)
    api.db.add(message)
    api.db.flush()
    for rank in range(1, times + 1):
        api.db.add(MessageCitation(message_id=message.id, rank=rank, document_title=title, excerpt="e"))
    api.db.flush()


def test_top_documents_count_answers_not_citations(api):
    cite(api, "Leave Policy", at(12), times=3)                        # three passages of one document in ONE answer = 1
    cite(api, "Leave Policy", at(11))
    cite(api, "Travel Policy", at(12))
    cite(api, "Old Policy", at(1))                                    # outside the period
    assert report(api)["top_documents"] == [{"title": "Leave Policy", "answers": 2}, {"title": "Travel Policy", "answers": 1}]


def test_top_documents_only_count_assistant_answers(api):
    cite(api, "Leave Policy", at(12), sender="user")
    assert report(api)["top_documents"] == []


# -------------------------------------------------------------------- security --

def test_security_events_are_counted_inside_the_period_only(api):
    def audit(action, when):
        api.db.add(AuditLog(action=action, created_at=when))
    for _ in range(3):
        audit("QUESTION_BLOCKED", at(12))
    audit("LOGIN_FAILED", at(11))
    audit("LOGIN_FAILED", at(1))                                      # outside the period
    audit("LOGIN_SUCCESS", at(12))                                    # not a security event: never listed
    api.db.flush()
    events = {e["action"]: e["count"] for e in report(api)["security"]}
    assert events["QUESTION_BLOCKED"] == 3 and events["LOGIN_FAILED"] == 1 and events["ACCESS_DENIED"] == 0
    assert "LOGIN_SUCCESS" not in events and set(events) == set(analytics.SECURITY_EVENTS)


# ------------------------------------------------------------------- documents --

def test_knowledge_base_summary(api):
    from services.document_service import ingest_file

    for relative, department, level, code in [
        ("HR/HR-002_Annual_Leave_Policy.pdf", "HR", "Employee", "HR-002"),
        ("HR/HR-001_Employee_Handbook.pdf", "HR", "Employee", "HR-001"),
    ]:
        path = ROOT / "data" / "knowledge_base" / relative
        if not path.exists():
            continue
        ingest_file(api.db, path, original_filename=path.name, department=department, access_level=level,
                    title=path.stem, doc_code=code, upload_dir=api.upload_dir, vector_store=api.store)
    docs = report(api)["documents"]
    assert docs["total"] == docs["processed"] + docs["failed"] >= 1
    assert docs["by_department"][0]["name"] == "HR" and docs["by_department"][0]["count"] == docs["total"]
    assert docs["chunks"] > 0
    assert sum(x["count"] for x in docs["by_access_level"]) == docs["total"]


# ---------------------------------------------------------------- input checks --

@pytest.mark.parametrize("bad", [0, -1, 366, True, "7", None, 1.5])
def test_build_report_rejects_a_bad_number_of_days(api, bad):
    with pytest.raises(ValueError):
        analytics.build_report(api.db, bad)


# ------------------------------------------------------------------------- API --

def test_admin_gets_the_report_with_every_section(api):
    question(api, "t_employee", "answered", datetime.now(timezone.utc), ms=1500)
    client = as_user(api, "t_admin")
    r = client.get(URL)
    assert r.status_code == 200
    data = r.get_json()
    assert set(data) == {"days", "from", "to", "overview", "per_day", "by_role", "top_documents", "unanswered",
                         "security", "documents"}
    assert data["days"] == 30 and len(data["per_day"]) == 30 and data["overview"]["questions"] == 1
    assert client.get(f"{URL}?days=7").get_json()["days"] == 7


@pytest.mark.parametrize("who", ["t_employee", "t_hr", "t_finance", "t_it"])
def test_every_other_role_is_refused_and_the_attempt_is_logged(api, who):
    client = as_user(api, who)
    r = client.get(URL)
    assert r.status_code == 403
    assert "overview" not in r.get_json()
    api.db.expire_all()
    denied = api.db.scalars(select(AuditLog).where(AuditLog.action == "ACCESS_DENIED")).all()
    assert len(denied) == 1 and denied[0].user_id == uid(api, who)


def test_a_visitor_who_is_not_logged_in_gets_401(api):
    r = api.app.test_client().get(URL)
    assert r.status_code == 401 and "overview" not in (r.get_json() or {})


@pytest.mark.parametrize("value", ["0", "366", "abc", "1.5", "-3", ""])
def test_a_bad_days_value_gives_400(api, value):
    r = as_user(api, "t_admin").get(f"{URL}?days={value}")
    assert r.status_code == 400 and "days" in r.get_json()["error"]


def test_the_report_never_contains_answers_or_secrets(api):
    cite(api, "Leave Policy", datetime.now(timezone.utc))
    question(api, "t_employee", "answered", datetime.now(timezone.utc), ms=10)
    text = json.dumps(as_user(api, "t_admin").get(URL).get_json()).lower()
    for forbidden in ["secret-answer-text", "password", "hash", "token", "t_employee@pytest.local"]:
        assert forbidden not in text


def test_the_report_cannot_be_changed_through_the_api(api):
    client = as_user(api, "t_admin")
    for method in (client.post, client.put, client.delete, client.patch):
        assert method(URL, json={}).status_code == 405

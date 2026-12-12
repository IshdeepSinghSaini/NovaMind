"""
test_user_management.py - Creating, changing and protecting user accounts (Phase 13).

Uses the 'api' fixture (5 temporary users t_admin / t_employee / t_hr / t_finance / t_it, everything
undone after each test). The most important checks are the safety rules: nobody locks themselves out,
the last administrator is protected, passwords are shown once and never logged, and a password change
ends the older login sessions.
"""

import json
import re
import time

import pytest
from sqlalchemy import select

from models import AuditLog, User
from services import user_service
from services.user_service import UserError

URL = "/api/users"


# ---------------------------------------------------------------- helpers --

def login(api, who, password=None):
    client = api.app.test_client()
    r = client.post("/api/auth/login", json={"email": f"{who}@pytest.local", "password": password or api.password})
    assert r.status_code == 200, r.get_json()
    client.h = {"X-CSRF-TOKEN": client.get_cookie("csrf_access_token").value}
    return client


def user_of(api, username):
    api.db.expire_all()
    return api.db.scalar(select(User).where(User.username == username))


def audits(api, action):
    api.db.expire_all()
    return api.db.scalars(select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.id)).all()


def create(admin, **values):
    body = {"full_name": "New Person", "email": "new.person@pytest.local", "role": "Employee", **values}
    return admin.post(URL, json=body, headers=admin.h)


def patch(admin, user_id, **changes):
    return admin.patch(f"{URL}/{user_id}", json=changes, headers=admin.h)


# ------------------------------------------------------------------ listing --

def test_admin_lists_users_without_any_secret(api):
    r = login(api, "t_admin").get(URL)
    assert r.status_code == 200
    data = r.get_json()
    assert {u["username"] for u in data["users"]} >= {"t_admin", "t_employee", "t_hr", "t_finance", "t_it"}
    text = json.dumps(data).lower()
    assert "hash" not in text and "password" not in text and "scrypt" not in text
    assert set(data) == {"users", "total", "page", "page_size", "total_pages"}


def test_list_filters_search_role_status_and_paging(api):
    admin = login(api, "t_admin")
    employee = user_of(api, "t_employee")
    employee.is_active = False
    api.db.commit()

    names = lambda r: sorted(u["username"] for u in r.get_json()["users"] if u["username"].startswith("t_"))
    assert names(admin.get(f"{URL}?q=T_HR")) == ["t_hr"]                           # search ignores capitals
    assert names(admin.get(f"{URL}?role=Finance")) == ["t_finance"]
    assert names(admin.get(f"{URL}?status=inactive")) == ["t_employee"]
    assert "t_employee" not in names(admin.get(f"{URL}?status=active"))
    assert admin.get(f"{URL}?q=%25").get_json()["total"] == 0                       # '%' means a real percent sign, not 'anything'
    page = admin.get(f"{URL}?page_size=2&page=2").get_json()
    assert len(page["users"]) == 2 and page["page"] == 2 and page["total_pages"] >= 3


@pytest.mark.parametrize("query", ["page=0", "page=x", "page_size=0", "page_size=101", "status=maybe"])
def test_list_rejects_bad_parameters(api, query):
    assert login(api, "t_admin").get(f"{URL}?{query}").status_code == 400


# ------------------------------------------------------ who may use it at all --

ENDPOINTS = [("get", URL), ("get", f"{URL}/options"), ("post", URL), ("patch", f"{URL}/1"), ("post", f"{URL}/1/reset-password")]


@pytest.mark.parametrize("who", ["t_employee", "t_hr", "t_finance", "t_it"])
@pytest.mark.parametrize("method, url", ENDPOINTS)
def test_every_user_endpoint_refuses_every_other_role(api, who, method, url):
    client = login(api, who)
    r = getattr(client, method)(url, json={"role": "Admin"}, headers=client.h) if method != "get" else client.get(url)
    assert r.status_code == 403 and "temporary_password" not in r.get_data(as_text=True)
    assert audits(api, "ACCESS_DENIED")


@pytest.mark.parametrize("method, url", ENDPOINTS)
def test_every_user_endpoint_needs_a_login(api, method, url):
    assert getattr(api.app.test_client(), method)(url).status_code == 401


def test_changing_data_needs_the_csrf_header(api):
    admin = login(api, "t_admin")
    assert admin.post(URL, json={"full_name": "X Y", "email": "xy@pytest.local", "role": "Employee"}).status_code == 401
    assert user_of(api, "xy") is None


def test_there_is_no_delete_accounts_are_only_switched_off(api):
    admin = login(api, "t_admin")
    target = user_of(api, "t_employee")
    assert admin.delete(f"{URL}/{target.id}", headers=admin.h).status_code == 405
    assert user_of(api, "t_employee") is not None


def test_options_lists_the_five_roles(api):
    roles = login(api, "t_admin").get(f"{URL}/options").get_json()["roles"]
    assert [r["name"] for r in roles] == ["Admin", "Employee", "HR", "Finance", "IT"]


# ------------------------------------------------------------------- create --

def test_create_user_returns_a_temporary_password_once_and_it_works(api):
    admin = login(api, "t_admin")
    r = create(admin)
    assert r.status_code == 201
    assert r.headers["Cache-Control"] == "no-store"
    data = r.get_json()
    temporary = data["temporary_password"]
    assert len(temporary) == 14 and re.search(r"[a-z]", temporary) and re.search(r"[A-Z]", temporary) and re.search(r"\d", temporary)
    assert data["user"]["role"] == "Employee" and data["user"]["is_active"] is True
    assert "password" not in json.dumps(data["user"]).lower()

    fresh = api.app.test_client().post("/api/auth/login", json={"email": "new.person@pytest.local", "password": temporary})
    assert fresh.status_code == 200
    assert user_of(api, "new.person").password_hash != temporary                       # only a hash is stored


def test_the_temporary_password_is_never_written_to_the_audit_log(api):
    admin = login(api, "t_admin")
    temporary = create(admin).get_json()["temporary_password"]
    entries = audits(api, "USER_CREATED")
    assert len(entries) == 1 and entries[0].details == {"email": "new.person@pytest.local", "username": "new.person", "role": "Employee"}
    everything = json.dumps([(a.action, a.details) for a in api.db.scalars(select(AuditLog))])
    assert temporary not in everything


def test_every_temporary_password_is_different(api):
    admin = login(api, "t_admin")
    first = create(admin, email="a1@pytest.local").get_json()["temporary_password"]
    second = create(admin, email="a2@pytest.local").get_json()["temporary_password"]
    assert first != second


def test_the_username_comes_from_the_email_and_stays_unique(api):
    admin = login(api, "t_admin")
    assert create(admin, email="Sam.Lee@pytest.local").get_json()["user"]["username"] == "sam.lee"
    assert create(admin, email="sam.lee@other.local").get_json()["user"]["username"] == "sam.lee2"
    assert create(admin, email="x@pytest.local").get_json()["user"]["username"] == "x00"        # at least 3 characters
    assert create(admin, email="chosen@pytest.local", username="  Custom_Name ").get_json()["user"]["username"] == "custom_name"


def test_duplicates_are_refused(api):
    admin = login(api, "t_admin")
    assert create(admin).status_code == 201
    assert create(admin, email="NEW.PERSON@pytest.local").status_code == 409           # same email, other capitals
    assert create(admin, email="t_hr@pytest.local").status_code == 409
    assert create(admin, email="other@pytest.local", username="t_hr").status_code == 409
    assert api.db.scalar(select(User).where(User.email == "other@pytest.local")) is None


@pytest.mark.parametrize("values, fragment", [
    ({"full_name": ""}, "Full name"),
    ({"full_name": "x" * 101}, "too long"),
    ({"email": "not-an-email"}, "valid email"),
    ({"email": ""}, "Email is required"),
    ({"email": 5}, "Email is required"),
    ({"role": "Superuser"}, "does not exist"),
    ({"role": ""}, "Role"),
    ({"username": "A B"}, "Username may use"),
    ({"username": 7}, "Username must be text"),
    ({"is_active": False}, "not allowed"),
    ({"password": "Chosen-by-admin-1"}, "not allowed"),        # nobody may choose the password: the server makes it
    ({"role_id": 1}, "not allowed"),
])
def test_create_rejects_bad_input(api, values, fragment):
    r = create(login(api, "t_admin"), **values)
    assert r.status_code == 400 and fragment in r.get_json()["error"]


def test_create_rejects_a_body_that_is_not_json_object(api):
    admin = login(api, "t_admin")
    assert admin.post(URL, data="nope", headers=admin.h).status_code == 400
    assert admin.post(URL, json=["a"], headers=admin.h).status_code == 400


def test_a_new_employee_has_no_admin_powers(api):
    admin = login(api, "t_admin")
    temporary = create(admin).get_json()["temporary_password"]
    newcomer = login(api, "new.person", temporary)
    assert newcomer.get("/api/auth/me").status_code == 200
    assert newcomer.get(URL).status_code == 403


# ------------------------------------------------------------------- update --

def test_changing_a_role_works_at_once_and_is_audited(api):
    admin, employee = login(api, "t_admin"), login(api, "t_employee")
    assert "HR" not in employee.get("/api/auth/me").get_json()["user"]["access_levels"]
    target = user_of(api, "t_employee")

    r = patch(admin, target.id, role="HR")
    assert r.status_code == 200 and r.get_json()["user"]["role"] == "HR"
    assert "HR" in employee.get("/api/auth/me").get_json()["user"]["access_levels"]         # the old session sees the new role
    entry = audits(api, "USER_ROLE_CHANGED")[0]
    assert entry.details == {"username": "t_employee", "from": "Employee", "to": "HR"} and entry.resource_id == str(target.id)


def test_switching_an_account_off_blocks_it_immediately_and_on_again_restores_it(api):
    admin, employee = login(api, "t_admin"), login(api, "t_employee")
    target = user_of(api, "t_employee")

    assert patch(admin, target.id, is_active=False).status_code == 200
    assert employee.get("/api/auth/me").status_code == 401                                    # the open session stops at once
    blocked = api.app.test_client().post("/api/auth/login", json={"email": "t_employee@pytest.local", "password": api.password})
    assert blocked.status_code == 403
    assert len(audits(api, "USER_DEACTIVATED")) == 1

    assert patch(admin, target.id, is_active=True).status_code == 200
    assert login(api, "t_employee").get("/api/auth/me").status_code == 200
    assert len(audits(api, "USER_ACTIVATED")) == 1


def test_rename_is_audited_and_an_unchanged_value_is_not(api):
    admin = login(api, "t_admin")
    target = user_of(api, "t_hr")
    assert patch(admin, target.id, full_name="  Hira   Rao ").get_json()["user"]["full_name"] == "Hira Rao"
    assert len(audits(api, "USER_UPDATED")) == 1
    patch(admin, target.id, full_name="Hira Rao", role="HR", is_active=True)                  # nothing really changes
    assert len(audits(api, "USER_UPDATED")) == 1 and not audits(api, "USER_ROLE_CHANGED")


def test_you_cannot_change_your_own_role_or_switch_yourself_off(api):
    admin = login(api, "t_admin")
    me = user_of(api, "t_admin")
    assert patch(admin, me.id, role="Employee").status_code == 400
    assert patch(admin, me.id, is_active=False).status_code == 400
    assert user_of(api, "t_admin").role.name == "Admin" and user_of(api, "t_admin").is_active
    assert patch(admin, me.id, role="Admin", is_active=True, full_name="Admin Renamed").status_code == 200    # harmless edits are fine


def test_an_administrator_can_demote_another_administrator_while_one_remains(api):
    admin = login(api, "t_admin")
    other = user_of(api, "t_it")
    assert patch(admin, other.id, role="Admin").status_code == 200
    assert patch(admin, other.id, role="Employee").status_code == 200
    assert patch(admin, other.id, role="Admin").status_code == 200
    assert patch(admin, other.id, is_active=False).status_code == 200


def make_t_admin_the_only_admin(api):
    """The real database has its own administrator too: switch every other one off (undone after the test)."""
    for user in api.db.scalars(select(User)).all():
        if user.role.name == "Admin" and user.username != "t_admin":
            user.is_active = False
    api.db.commit()


def test_the_last_active_administrator_is_always_protected(api):
    """Only an admin can call the API, so this rule is checked where it lives: in the service."""
    make_t_admin_the_only_admin(api)
    only_admin, employee = user_of(api, "t_admin"), user_of(api, "t_employee")
    for changes in ({"role": "Employee"}, {"is_active": False}):
        with pytest.raises(UserError) as problem:
            user_service.update_user(api.db, employee, only_admin, changes)
        assert problem.value.status == 409 and "last active administrator" in str(problem.value)
    assert user_of(api, "t_admin").role.name == "Admin" and user_of(api, "t_admin").is_active


def test_a_switched_off_administrator_does_not_count_as_a_spare(api):
    make_t_admin_the_only_admin(api)
    other = user_of(api, "t_it")
    other_admin = user_service.update_user(api.db, user_of(api, "t_admin"), other, {"role": "Admin"})
    user_service.update_user(api.db, user_of(api, "t_admin"), other_admin, {"is_active": False})   # t_admin stays: allowed
    employee = user_of(api, "t_employee")
    with pytest.raises(UserError):                                                                    # now t_admin is the only active admin
        user_service.update_user(api.db, employee, user_of(api, "t_admin"), {"role": "HR"})


@pytest.mark.parametrize("body, status, fragment", [
    ({}, 400, "No changes"),
    ({"password_hash": "x"}, 400, "cannot be changed"),
    ({"email": "x@y.zz"}, 400, "cannot be changed"),
    ({"username": "other"}, 400, "cannot be changed"),
    ({"role": "Superuser"}, 400, "does not exist"),
    ({"is_active": "no"}, 400, "true or false"),
    ({"is_active": 1}, 400, "true or false"),
    ({"full_name": ""}, 400, "Full name"),
])
def test_update_rejects_bad_input(api, body, status, fragment):
    admin = login(api, "t_admin")
    r = admin.patch(f"{URL}/{user_of(api, 't_hr').id}", json=body, headers=admin.h)
    assert r.status_code == status and fragment in r.get_json()["error"]
    assert user_of(api, "t_hr").role.name == "HR"


def test_update_of_a_missing_user_is_404(api):
    admin = login(api, "t_admin")
    assert patch(admin, 99999999, role="HR").status_code == 404
    assert admin.post(f"{URL}/99999999/reset-password", headers=admin.h).status_code == 404


# ------------------------------------------------------------ reset password --

def test_reset_password_gives_a_new_one_shown_once_and_ends_old_sessions(api):
    admin, employee = login(api, "t_admin"), login(api, "t_employee")
    assert employee.get("/api/auth/me").status_code == 200
    time.sleep(1.1)                                                  # login tokens carry whole seconds
    target = user_of(api, "t_employee")

    r = admin.post(f"{URL}/{target.id}/reset-password", headers=admin.h)
    assert r.status_code == 200 and r.headers["Cache-Control"] == "no-store"
    temporary = r.get_json()["temporary_password"]
    assert len(temporary) == 14

    assert employee.get("/api/auth/me").status_code == 401           # the old session ended
    wrong = api.app.test_client().post("/api/auth/login", json={"email": "t_employee@pytest.local", "password": api.password})
    assert wrong.status_code == 401                                  # and the old password is dead
    assert login(api, "t_employee", temporary).get("/api/auth/me").status_code == 200

    entry = audits(api, "USER_PASSWORD_RESET")[0]
    assert entry.details == {"username": "t_employee"}
    assert temporary not in json.dumps([(a.action, a.details) for a in api.db.scalars(select(AuditLog))])


def test_you_cannot_reset_your_own_password_here(api):
    admin = login(api, "t_admin")
    r = admin.post(f"{URL}/{user_of(api, 't_admin').id}/reset-password", headers=admin.h)
    assert r.status_code == 400 and "Profile" in r.get_json()["error"]


def test_the_reset_does_not_touch_other_people(api):
    admin = login(api, "t_admin")
    other = login(api, "t_hr")
    time.sleep(1.1)
    admin.post(f"{URL}/{user_of(api, 't_employee').id}/reset-password", headers=admin.h)
    assert other.get("/api/auth/me").status_code == 200


# ------------------------------------------------------ change my own password --

CHANGE = "/api/auth/change-password"


def change(client, current, new):
    return client.post(CHANGE, json={"current_password": current, "new_password": new}, headers=client.h)


def test_changing_your_own_password_keeps_you_signed_in_and_ends_other_sessions(api):
    mine, elsewhere = login(api, "t_hr"), login(api, "t_hr")
    time.sleep(1.1)
    r = change(mine, api.password, "A-brand-new-pass-1")
    assert r.status_code == 200
    assert mine.get("/api/auth/me").status_code == 200               # this browser got a fresh token
    assert elsewhere.get("/api/auth/me").status_code == 401          # every older session ended
    assert api.app.test_client().post("/api/auth/login", json={"email": "t_hr@pytest.local", "password": api.password}).status_code == 401
    assert login(api, "t_hr", "A-brand-new-pass-1").get("/api/auth/me").status_code == 200
    assert len(audits(api, "PASSWORD_CHANGED")) == 1


def test_change_password_rejects_each_bad_case_and_keeps_the_old_password(api):
    client = login(api, "t_hr")
    cases = [
        (change(client, "wrong-password-1", "A-brand-new-pass-1"), "not correct"),
        (change(client, api.password, api.password), "different from"),
        (change(client, api.password, "short"), "at least 10"),
        (change(client, api.password, "t_hr@pytest.local"), "can not be your email"),
    ]
    for response, fragment in cases:
        assert response.status_code == 400 and fragment in response.get_json()["error"], fragment
    assert login(api, "t_hr").get("/api/auth/me").status_code == 200          # the old password still works
    assert not audits(api, "PASSWORD_CHANGED")


@pytest.mark.parametrize("body", [{}, {"current_password": "x"}, {"new_password": "y" * 12}, {"current_password": 1, "new_password": 2},
                                  {"current_password": "x", "new_password": "y" * 200}, []])
def test_change_password_needs_both_passwords(api, body):
    client = login(api, "t_hr")
    assert client.post(CHANGE, json=body, headers=client.h).status_code == 400


def test_change_password_needs_a_login_and_the_csrf_header(api):
    assert api.app.test_client().post(CHANGE, json={}).status_code == 401
    client = login(api, "t_hr")
    assert client.post(CHANGE, json={"current_password": api.password, "new_password": "A-brand-new-pass-1"}).status_code == 401


def test_guessing_the_current_password_is_rate_limited_and_logged(api):
    client = login(api, "t_hr")
    codes = [change(client, f"guess-number-{n}", "A-brand-new-pass-1").status_code for n in range(7)]
    assert codes[:5] == [400] * 5 and codes[5:] == [429, 429]
    assert len(audits(api, "LOGIN_FAILED")) == 5
    assert login(api, "t_hr").get("/api/auth/me").status_code == 200          # nothing was changed: the old password works


# ------------------------------------------------------------------ the units --

def test_temporary_passwords_have_enough_variety_and_no_lookalike_characters():
    passwords = {user_service.generate_temporary_password() for _ in range(200)}
    assert len(passwords) == 200
    for p in passwords:
        assert len(p) == 14 and not set(p) & set("0O1lI")
        assert re.search(r"[a-z]", p) and re.search(r"[A-Z]", p) and re.search(r"\d", p)

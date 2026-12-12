"""
user_service.py - Creating and changing user accounts (Phase 13).

The rules that keep the system safe live HERE, not in the web page:

  1. Only an Admin reaches these functions (the routes check the role).
  2. You can not change your own role or switch off your own account, so an administrator can never
     lock themselves out by accident.
  3. The LAST active administrator can never lose the Admin role or be switched off, whoever asks.
  4. Accounts are never deleted, only switched off. The audit log and the question log keep pointing
     at a real person, and the account can be switched on again.
  5. A new or reset password is made by the server (random, 14 characters) and shown ONCE to the
     administrator. It is never written to a log or to the audit trail. Only its hash is stored.
  6. Changing or resetting a password sets password_changed_at, which ends every older login session.
  7. Every change is written to the audit log (who did what to whom), without secrets.
"""

import re
import secrets
import string
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from models import Role, User
from services import audit_service as audit
from utils.security import hash_password, verify_password

ADMIN_ROLE = "Admin"
# No look-alike characters (0 O 1 l I) so a password read aloud or typed from a screen is not misread
_LOWER = "abcdefghijkmnopqrstuvwxyz"
_UPPER = "ABCDEFGHJKLMNPQRSTUVWXYZ"
_DIGITS = "23456789"
TEMP_PASSWORD_LENGTH = 14


class UserError(Exception):
    """A problem the administrator can understand. 'status' is the HTTP status the API answers with."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def generate_temporary_password():
    """Random password with at least one lowercase letter, one capital and one digit."""
    alphabet = _LOWER + _UPPER + _DIGITS
    chars = [secrets.choice(_LOWER), secrets.choice(_UPPER), secrets.choice(_DIGITS)]
    chars += [secrets.choice(alphabet) for _ in range(TEMP_PASSWORD_LENGTH - len(chars))]
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)


def _role(db, name):
    role = db.scalar(select(Role).where(Role.name == name))
    if role is None:
        raise UserError("That role does not exist.", 400)
    return role


def _free_username(db, email):
    """A username made from the part of the email before the @, made unique with a number if needed."""
    base = re.sub(r"[^a-z0-9._-]", "", email.split("@")[0].lower()).strip("._-")[:40] or "user"
    base = base.ljust(3, "0")
    name, number = base, 1
    while db.scalar(select(User.id).where(User.username == name)) is not None:
        number += 1
        name = f"{base}{number}"
    return name


def count_other_active_admins(db, user):
    return db.scalar(
        select(func.count()).select_from(User).join(Role, Role.id == User.role_id)
        .where(Role.name == ADMIN_ROLE, User.is_active.is_(True), User.id != user.id)) or 0


# ------------------------------------------------------------------- create --

def create_user(db, actor, values):
    """Returns (user, temporary_password). The password exists only in this return value."""
    role = _role(db, values["role"])
    if db.scalar(select(User.id).where(User.email == values["email"])) is not None:
        raise UserError("A user with this email already exists.", 409)
    username = values.get("username")
    if username and db.scalar(select(User.id).where(User.username == username)) is not None:
        raise UserError("This username is already taken.", 409)

    temporary = generate_temporary_password()
    user = User(username=username or _free_username(db, values["email"]), email=values["email"],
                full_name=values["full_name"], password_hash=hash_password(temporary), role=role, is_active=True)
    db.add(user)
    try:
        db.flush()
    except IntegrityError:                      # someone created the same account a moment ago
        db.rollback()
        raise UserError("A user with this email or username already exists.", 409)
    db.commit()
    audit.log_action(db, audit.USER_CREATED, user_id=actor.id, resource_type="user", resource_id=user.id,
                     details={"email": user.email, "username": user.username, "role": role.name})
    return user, temporary


# ------------------------------------------------------------------- update --

def update_user(db, actor, target, changes):
    """Apply role / is_active / full_name changes, with the safety rules. Returns the user."""
    new_role = _role(db, changes["role"]) if "role" in changes else None
    role_changes = new_role is not None and new_role.id != target.role_id
    state_changes = "is_active" in changes and changes["is_active"] != target.is_active

    if target.id == actor.id and (role_changes or (state_changes and not changes["is_active"])):
        raise UserError("You can not change your own role or switch off your own account. "
                        "Ask another administrator to do it.", 400)

    loses_admin = target.role.name == ADMIN_ROLE and target.is_active and (
        (role_changes and new_role.name != ADMIN_ROLE) or (state_changes and not changes["is_active"]))
    if loses_admin and count_other_active_admins(db, target) == 0:
        raise UserError("This is the last active administrator. Make another user an administrator first.", 409)

    events = []
    if role_changes:
        events.append((audit.USER_ROLE_CHANGED, {"from": target.role.name, "to": new_role.name}))
        target.role = new_role
    if state_changes:
        events.append((audit.USER_ACTIVATED if changes["is_active"] else audit.USER_DEACTIVATED, {}))
        target.is_active = changes["is_active"]
    if "full_name" in changes and changes["full_name"] != target.full_name:
        events.append((audit.USER_UPDATED, {"full_name_from": target.full_name, "full_name_to": changes["full_name"]}))
        target.full_name = changes["full_name"]

    db.commit()
    for action, details in events:
        audit.log_action(db, action, user_id=actor.id, resource_type="user", resource_id=target.id,
                         details={"username": target.username, **details})
    return target


# ---------------------------------------------------------------- passwords --

def reset_password(db, actor, target):
    """An administrator gives someone a new temporary password. Returns the password (shown once)."""
    if target.id == actor.id:
        raise UserError("To change your own password, use the Profile page.", 400)
    temporary = generate_temporary_password()
    target.password_hash = hash_password(temporary)
    target.password_changed_at = datetime.now(timezone.utc)      # their old login sessions end now
    db.commit()
    audit.log_action(db, audit.USER_PASSWORD_RESET, user_id=actor.id, resource_type="user", resource_id=target.id,
                     details={"username": target.username})
    return temporary


def change_own_password(db, user, current, new):
    """People change their own password. Raises UserError if the current password is wrong."""
    if not verify_password(user.password_hash, current):
        audit.log_action(db, audit.LOGIN_FAILED, user_id=user.id, resource_type="user", resource_id=user.id,
                         details={"reason": "wrong_current_password_on_change"})
        raise UserError("Your current password is not correct.", 400)
    if new.lower() in {user.email.lower(), user.username.lower()}:
        raise UserError("The password can not be your email or username.", 400)
    user.password_hash = hash_password(new)
    user.password_changed_at = datetime.now(timezone.utc)
    db.commit()
    audit.log_action(db, audit.PASSWORD_CHANGED, user_id=user.id, resource_type="user", resource_id=user.id)

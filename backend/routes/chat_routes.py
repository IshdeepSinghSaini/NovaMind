"""
chat_routes.py - Ask NovaMind a question, and manage your chat history.

    POST   /api/chat/ask                       {"question": "...", "conversation_id": 7?, "top_k": 5?}
    GET    /api/chat/conversations             your conversations (newest activity first, with paging and search)
    GET    /api/chat/conversations/<id>        one conversation with all its messages and citations
    PATCH  /api/chat/conversations/<id>        rename:  {"title": "Leave questions"}
    DELETE /api/chat/conversations/<id>        delete a conversation and its messages

"New chat" = ask WITHOUT a conversation_id: a new conversation is started and its id is returned.

Security:
- Login required everywhere; the CSRF header too for POST, PATCH and DELETE.
- Who is asking comes from the logged-in session. Any role or user id sent in the body is ignored.
- A conversation that belongs to someone else (Admin included) answers 404, exactly like one that
  does not exist.
- Asking is rate limited, because every question can call the AI service.
- Status codes: 200 for every handled outcome (answered, no_context, blocked), 400 for bad input,
  404 not found, 409 conversation full, 503 when the AI service fails.
"""

import math

from flask import Blueprint, g, jsonify, request
from sqlalchemy import func, select

from database import get_db
from extensions import limiter
from models import Conversation, Message
from services import chat_service
from services.permission_service import is_admin
from services.retrieval_service import InvalidQuery
from utils.auth import login_required
from utils.validators import like_pattern, validate_conversation_title

chat_bp = Blueprint("chat", __name__, url_prefix="/api/chat")

API_MAX_TOP_K = 10


def _error(message, status):
    return jsonify({"error": message}), status


def _int_arg(name, default, minimum, maximum):
    raw = request.args.get(name)
    if raw is None:
        return default, None
    try:
        value = int(raw)
    except ValueError:
        return None, f"'{name}' must be a number."
    if not minimum <= value <= maximum:
        return None, f"'{name}' must be between {minimum} and {maximum}."
    return value, None


# ------------------------------------------------------------------ asking --

@chat_bp.post("/ask")
@limiter.limit("20 per minute")
@login_required
def ask():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return _error("Request body must be JSON.", 400)

    top_k = data.get("top_k")
    if top_k is not None:
        if isinstance(top_k, bool) or not isinstance(top_k, int) or not 1 <= top_k <= API_MAX_TOP_K:
            return _error(f"'top_k' must be a whole number from 1 to {API_MAX_TOP_K}.", 400)

    conversation_id = data.get("conversation_id")
    if conversation_id is not None:
        if isinstance(conversation_id, bool) or not isinstance(conversation_id, int) or conversation_id < 1:
            return _error("'conversation_id' must be a positive whole number.", 400)

    try:
        outcome = chat_service.ask_in_conversation(
            get_db(), g.current_user, data.get("question"), conversation_id=conversation_id, top_k=top_k)
    except InvalidQuery as problem:
        return _error(str(problem), 400)
    except chat_service.ConversationNotFound:
        return _error("Conversation not found.", 404)
    except chat_service.ConversationFull:
        return _error(f"This conversation is full ({chat_service.MAX_MESSAGES_PER_CONVERSATION} messages). "
                      "Please start a new chat.", 409)

    payload = outcome.answer.to_dict()
    payload["conversation_id"] = outcome.conversation_id
    payload["user_message_id"] = outcome.user_message_id
    payload["assistant_message_id"] = outcome.assistant_message_id
    if not is_admin(g.current_user) and payload.get("retrieval"):
        payload["retrieval"] = {k: v for k, v in payload["retrieval"].items() if k != "searched_levels"}
    return jsonify(payload), (503 if outcome.answer.status == "error" else 200)


# ----------------------------------------------------------------- history --

@chat_bp.get("/conversations")
@login_required
def list_conversations():
    db, user = get_db(), g.current_user
    page, error = _int_arg("page", 1, 1, 100000)
    if error:
        return _error(error, 400)
    page_size, error = _int_arg("page_size", 20, 1, 100)
    if error:
        return _error(error, 400)

    conditions = [Conversation.user_id == user.id]          # ONLY the user's own conversations
    text = request.args.get("q", "").strip()[:100]
    if text:
        conditions.append(Conversation.title.ilike(like_pattern(text), escape="\\"))

    counts = (select(Message.conversation_id.label("conversation_id"), func.count().label("n"))
              .group_by(Message.conversation_id).subquery())
    total = db.scalar(select(func.count()).select_from(Conversation).where(*conditions))
    rows = db.execute(
        select(Conversation, func.coalesce(counts.c.n, 0))
        .outerjoin(counts, counts.c.conversation_id == Conversation.id)
        .where(*conditions)
        .order_by(Conversation.updated_at.desc(), Conversation.id.desc())
        .offset((page - 1) * page_size).limit(page_size)
    ).all()

    return jsonify({
        "conversations": [chat_service.conversation_to_dict(c, n) for c, n in rows],
        "page": page,
        "page_size": page_size,
        "total": total,
        "total_pages": max(1, math.ceil(total / page_size)),
    }), 200


@chat_bp.get("/conversations/<int:conversation_id>")
@login_required
def get_conversation(conversation_id):
    data = chat_service.load_conversation(get_db(), g.current_user, conversation_id)
    if data is None:
        return _error("Conversation not found.", 404)
    return jsonify(data), 200


@chat_bp.patch("/conversations/<int:conversation_id>")
@login_required
def rename_conversation(conversation_id):
    title, error = validate_conversation_title(request.get_json(silent=True))
    if error:
        return _error(error, 400)
    db = get_db()
    conversation = chat_service.get_own_conversation(db, g.current_user, conversation_id)
    if conversation is None:
        return _error("Conversation not found.", 404)
    conversation.title = title
    db.commit()
    return jsonify({"conversation": chat_service.conversation_to_dict(
        conversation, chat_service.count_messages(db, conversation.id))}), 200


@chat_bp.delete("/conversations/<int:conversation_id>")
@login_required
def delete_conversation(conversation_id):
    db = get_db()
    conversation = chat_service.get_own_conversation(db, g.current_user, conversation_id)
    if conversation is None:
        return _error("Conversation not found.", 404)
    db.delete(conversation)            # its messages and their citations are deleted with it
    db.commit()
    return jsonify({"message": "Conversation deleted."}), 200

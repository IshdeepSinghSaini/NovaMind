"""
chat_service.py - Chat history: conversations, messages and their citations.

How a question is saved:
    ask_in_conversation()
      1. use the user's own conversation (or start a new one: "new chat")
      2. get the answer from rag_service (the AI flow). In an existing conversation the earlier answered
         pairs go along, so a follow-up like "And for new joiners?" can be understood (see rag/followup.py)
      3. if it FAILED (AI service down) -> save nothing (no empty chats; the user just retries)
         otherwise save the question and the answer as two messages, with the answer's citations

Privacy rules:
- A conversation belongs to ONE user. Everyone else, including Admin, gets "not found".
  (Admins see statistics in query_logs, not other people's chats.)
- Follow-up memory only ever reads messages of the SAME conversation, which has just been checked to
  belong to the asking user.
- When an old chat is opened, every citation is checked AGAIN against the user's CURRENT
  permissions. If the document was later restricted or deleted, the answer text stays (it
  cannot be taken back) but the source excerpt and the file link are hidden.
"""

import re
from dataclasses import dataclass
from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.orm import joinedload, selectinload

from config import Config

from models import Conversation, Document, Message, MessageCitation
from rag import followup
from services import rag_service
from services.permission_service import can_view_document
from services.retrieval_service import normalize_query

MAX_MESSAGES_PER_CONVERSATION = 200
TITLE_MAX_CHARS = 60


class ConversationNotFound(Exception):
    """No such conversation for this user (also used when it belongs to someone else)."""


class ConversationFull(Exception):
    """The conversation has reached MAX_MESSAGES_PER_CONVERSATION."""


@dataclass
class AskOutcome:
    answer: rag_service.RagAnswer
    conversation_id: Optional[int]
    user_message_id: Optional[int]
    assistant_message_id: Optional[int]


def make_title(question):
    """A short title from the first question: 'How many paid leaves ...'"""
    text = re.sub(r"\s+", " ", question).strip()
    if len(text) <= TITLE_MAX_CHARS:
        return text
    cut = text[:TITLE_MAX_CHARS].rsplit(" ", 1)[0] or text[:TITLE_MAX_CHARS]
    return cut.rstrip(" ,.;:-") + "..."


def get_own_conversation(db, user, conversation_id):
    """The conversation if it exists AND belongs to this user, otherwise None."""
    return db.scalar(select(Conversation).where(Conversation.id == conversation_id,
                                                Conversation.user_id == user.id))


def recent_turns(db, conversation):
    """
    The earlier (question, answer) pairs of this conversation that a follow-up may refer to, oldest first.
    The caller has already checked that the conversation belongs to the asking user.
    """
    newest = db.scalars(select(Message).where(Message.conversation_id == conversation.id)
                        .order_by(Message.id.desc()).limit(4 * max(1, Config.FOLLOWUP_HISTORY_PAIRS))).all()
    return followup.build_turns(list(reversed(newest)))


def count_messages(db, conversation_id):
    return db.scalar(select(func.count()).select_from(Message).where(Message.conversation_id == conversation_id))


# ------------------------------------------------------------------ asking --

def ask_in_conversation(db, user, question, *, conversation_id=None, top_k=None, llm=None, store=None):
    """
    Answer a question and save it in the user's conversation (a new one if conversation_id is None).
    Raises InvalidQuery (bad question), ConversationNotFound, ConversationFull.
    """
    question = normalize_query(question)               # refuse bad questions before creating anything

    conversation, created, history = None, False, None
    if conversation_id is not None:
        conversation = get_own_conversation(db, user, conversation_id)
        if conversation is None:
            raise ConversationNotFound()
        if count_messages(db, conversation.id) >= MAX_MESSAGES_PER_CONVERSATION:
            raise ConversationFull()
        history = recent_turns(db, conversation) if Config.FOLLOWUP_ENABLED else None
    else:
        conversation = Conversation(user_id=user.id, title=make_title(question))
        db.add(conversation)
        db.flush()                                      # gives it an id, so the query log can point to it
        created = True

    try:
        answer = rag_service.answer_question(db, user, question, top_k=top_k, llm=llm, store=store,
                                             conversation_id=conversation.id, history=history)
    except Exception:
        db.rollback()
        if created:
            _discard(db, conversation)
        raise

    if answer.status == "error":                        # nothing worth keeping: the user can try again
        if created:
            _discard(db, conversation)
            return AskOutcome(answer, None, None, None)
        return AskOutcome(answer, conversation.id, None, None)

    user_message = Message(conversation_id=conversation.id, sender="user", content=answer.question)
    assistant_message = Message(conversation_id=conversation.id, sender="assistant",
                                content=answer.answer, status=answer.status)
    db.add_all([user_message, assistant_message])
    db.flush()
    for c in answer.citations:
        db.add(MessageCitation(
            message_id=assistant_message.id, document_id=c["document_id"], chunk_id=c["chunk_id"],
            rank=c["number"], score=c["score"], document_title=c["document_title"],
            page_number=c["page_number"], section_reference=c["section_reference"],
            excerpt=c["excerpt"] or "",
        ))
    conversation.updated_at = func.clock_timestamp()    # real time (now() would stay frozen inside one transaction)
    db.commit()
    return AskOutcome(answer, conversation.id, user_message.id, assistant_message.id)


def _discard(db, conversation):
    """Remove a conversation that was started for a question that then failed."""
    db.delete(conversation)
    db.commit()


# ----------------------------------------------------------------- reading --

def conversation_to_dict(conversation, message_count):
    return {
        "id": conversation.id,
        "title": conversation.title,
        "message_count": message_count,
        "created_at": conversation.created_at.isoformat() if conversation.created_at else None,
        "updated_at": conversation.updated_at.isoformat() if conversation.updated_at else None,
    }


def _citation_to_dict(citation, document, user):
    """A saved citation, shown only as far as the user's CURRENT permissions allow."""
    available = document is not None and can_view_document(user, document)
    return {
        "number": citation.rank,
        "document_id": citation.document_id,
        "document_title": citation.document_title,
        "page_number": citation.page_number,
        "section_reference": citation.section_reference,
        "score": citation.score,
        "available": available,
        "excerpt": citation.excerpt if available else None,
        "file_url": (f"/api/documents/{citation.document_id}/file"
                     + (f"#page={citation.page_number}" if citation.page_number else "")) if available else None,
    }


def load_conversation(db, user, conversation_id):
    """
    The full conversation (messages in order, each with its citations) as a dictionary,
    or None if it does not exist or is not the user's.
    """
    conversation = db.scalar(
        select(Conversation)
        .options(selectinload(Conversation.messages).selectinload(Message.citations))
        .where(Conversation.id == conversation_id, Conversation.user_id == user.id))
    if conversation is None:
        return None

    document_ids = {c.document_id for m in conversation.messages for c in m.citations if c.document_id}
    documents = {}
    if document_ids:
        documents = {d.id: d for d in db.scalars(
            select(Document).options(joinedload(Document.access_level)).where(Document.id.in_(document_ids)))}

    return {
        "conversation": conversation_to_dict(conversation, len(conversation.messages)),
        "messages": [{
            "id": m.id,
            "sender": m.sender,
            "content": m.content,
            "status": m.status,
            "created_at": m.created_at.isoformat() if m.created_at else None,
            "citations": [_citation_to_dict(c, documents.get(c.document_id), user) for c in m.citations],
        } for m in conversation.messages],
    }

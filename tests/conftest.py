"""
conftest.py - Shared setup for all tests (pytest loads this automatically).
"""

import sys
from pathlib import Path

import pytest

# Let tests import code from the "backend" folder
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

from database import SessionLocal, engine  # noqa: E402


@pytest.fixture(scope="session")
def temp_vector_store(tmp_path_factory):
    """One temporary ChromaDB for the whole test run (the real one is never touched)."""
    from rag.vector_store import VectorStore

    return VectorStore(path=tmp_path_factory.mktemp("chroma"), collection_name="test_chunks")


@pytest.fixture(autouse=True)
def _use_temp_vector_store(temp_vector_store):
    """Every test uses the temporary vector store, starting empty."""
    from rag import vector_store as vs

    previous = vs._default_store
    temp_vector_store.reset()
    vs.set_vector_store(temp_vector_store)
    yield temp_vector_store
    vs.set_vector_store(previous)


@pytest.fixture(autouse=True)
def _retrieval_defaults(monkeypatch):
    """Same search settings in every test, whatever is in .env. The reranker is OFF unless a test turns it on."""
    from config import Config

    monkeypatch.setattr(Config, "RETRIEVAL_RERANK", False)
    monkeypatch.setattr(Config, "RETRIEVAL_HYBRID", True)
    monkeypatch.setattr(Config, "RETRIEVAL_MIN_SCORE", 0.42)
    monkeypatch.setattr(Config, "RERANK_MIN_SCORE", -4.5)
    monkeypatch.setattr(Config, "RETRIEVAL_TOP_K", 5)
    monkeypatch.setattr(Config, "RETRIEVAL_CANDIDATES", 12)


@pytest.fixture(autouse=True)
def _never_call_the_real_ai():
    """
    No test may reach the real Gemini (it would use your quota and need the internet).
    Tests that need an AI answer pass in a FakeLLM (tests/fake_llm.py) or use set_llm().
    """
    from rag import llm_service

    class _Blocked:
        name = "blocked"

        def generate_json(self, *_args, **_kwargs):
            raise AssertionError("A test tried to call the real AI service. Use FakeLLM instead.")

    llm_service.set_llm(_Blocked())
    yield
    llm_service.set_llm(None)


@pytest.fixture
def db_session():
    """
    A database session whose changes are ALWAYS undone after the test.
    So tests can add/change rows without messing up the real data.

    Each test also STARTS with no documents (deleted inside the transaction, then
    rolled back at the end). Otherwise the real knowledge base would make uploads
    of the same sample files fail as "duplicates".
    """
    from sqlalchemy import delete

    from models import Document

    connection = engine.connect()
    transaction = connection.begin()
    session = SessionLocal(bind=connection, join_transaction_mode="create_savepoint")
    try:
        session.execute(delete(Document))
        session.flush()
        yield session
    finally:
        session.close()
        transaction.rollback()
        connection.close()


@pytest.fixture
def api(tmp_path, monkeypatch, _use_temp_vector_store):
    """
    A complete test setup for API tests:
    - the Flask app and a test client
    - a database session whose changes are all undone after the test (and no documents at the start)
    - a temporary vector store and a temporary upload folder (the real ones are never touched)
    - 5 temporary users (t_admin, t_employee, t_hr, t_finance, t_it) with a random password
    """
    import secrets
    from types import SimpleNamespace

    from sqlalchemy import delete, select
    from sqlalchemy.orm import sessionmaker

    from app import create_app
    from config import Config
    from extensions import limiter
    from models import AuditLog, Conversation, Document, QueryLog, Role, User
    from utils.security import hash_password

    monkeypatch.setattr(Config, "UPLOAD_DIR", tmp_path)

    connection = engine.connect()
    transaction = connection.begin()
    Session = sessionmaker(bind=connection, join_transaction_mode="create_savepoint",
                           expire_on_commit=False)
    app = create_app({"TESTING": True, "SESSION_FACTORY": Session})
    limiter.reset()

    db = Session()
    db.execute(delete(Document))
    db.execute(delete(AuditLog))  # so tests only see the audit rows THEY cause (undone at the end)
    db.execute(delete(QueryLog))  # same for the question log (the analytics tests count exact numbers)
    db.execute(delete(Conversation))  # and for real chats (their messages and citations go with them); undone at the end
    password = "Test-" + secrets.token_urlsafe(10)
    pw_hash = hash_password(password)
    roles = {r.name: r for r in db.scalars(select(Role))}
    for who, role in [("t_admin", "Admin"), ("t_employee", "Employee"), ("t_hr", "HR"),
                      ("t_finance", "Finance"), ("t_it", "IT")]:
        db.add(User(username=who, email=f"{who}@pytest.local", full_name=who,
                    password_hash=pw_hash, role=roles[role]))
    db.commit()

    yield SimpleNamespace(app=app, db=db, password=password, upload_dir=tmp_path,
                          store=_use_temp_vector_store)

    db.close()
    transaction.rollback()
    connection.close()


@pytest.fixture(scope="module")
def kb_env(tmp_path_factory):
    """
    The whole TechNova knowledge base (27 documents) loaded ONCE per test file into a
    temporary vector store and a rolled-back database transaction, plus 5 temporary users
    (keys: admin, employee, hr, finance, it).

    - Tests may change rows with flush(); undo them with the 'undo' fixture of the test file.
    - A test file that uses kb_env must NOT also use 'db_session' or 'api': those would wait
      for the database locks this fixture holds until the end of the file.
    """
    import csv
    import secrets
    from pathlib import Path
    from types import SimpleNamespace

    from sqlalchemy import delete, select
    from sqlalchemy.orm import sessionmaker

    from app import create_app
    from models import Document, Role, User
    from rag.vector_store import VectorStore
    from services.document_service import ingest_file
    from utils.security import hash_password

    kb = Path(__file__).resolve().parent.parent / "data" / "knowledge_base"
    store = VectorStore(path=tmp_path_factory.mktemp("kb_chroma"), collection_name="kb_test")
    upload_dir = tmp_path_factory.mktemp("kb_uploads")

    connection = engine.connect()
    transaction = connection.begin()
    Session = sessionmaker(bind=connection, join_transaction_mode="create_savepoint",
                           expire_on_commit=False)
    db = Session()
    db.execute(delete(Document))

    password = "Test-" + secrets.token_urlsafe(10)
    pw_hash = hash_password(password)
    roles = {r.name: r for r in db.scalars(select(Role))}
    users = {}
    for role in ["Admin", "Employee", "HR", "Finance", "IT"]:
        name = f"t_{role.lower()}"
        users[role.lower()] = User(username=name, email=f"{name}@pytest.local", full_name=name,
                                   password_hash=pw_hash, role=roles[role])
        db.add(users[role.lower()])
    db.commit()

    for row in csv.DictReader(open(kb / "index.csv", encoding="utf-8")):
        path = kb / row["relative_path"]
        document = ingest_file(
            db, path, original_filename=path.name, department=row["department"],
            access_level=row["access_level"], title=row["title"], doc_code=row["doc_code"],
            version=row["version"], document_type=row["document_type"],
            upload_dir=upload_dir, vector_store=store,
        )
        assert document.processing_status == "processed", row["doc_code"]

    app = create_app({"TESTING": True, "SESSION_FACTORY": Session})
    yield SimpleNamespace(db=db, store=store, users=users, password=password, app=app,
                          upload_dir=upload_dir)

    db.close()
    transaction.rollback()
    connection.close()

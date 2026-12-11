"""Database handle. The engine and tables are created lazily on first use, so importing the app (e.g. for
`uvicorn app.main:app`, or in tests) never touches the filesystem."""
import threading

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.models import Base
from app.db.repository import SessionRepository
from app.errors import DatabaseError

_IN_MEMORY_URLS = {"sqlite://", "sqlite:///:memory:"}


def _enable_foreign_keys(connection, _record) -> None:
    cursor = connection.cursor()
    try:
        cursor.execute("PRAGMA foreign_keys=ON")
    finally:
        cursor.close()


class Database:
    def __init__(self, url: str):
        self.url = url
        self._engine: Engine | None = None
        self._factory: sessionmaker[Session] | None = None
        self._lock = threading.Lock()

    def _ensure(self) -> sessionmaker[Session]:
        if self._factory is not None:
            return self._factory
        with self._lock:
            if self._factory is None:
                kwargs: dict = {}
                if self.url.startswith("sqlite"):
                    kwargs["connect_args"] = {"check_same_thread": False}  # FastAPI uses a thread pool
                    if self.url in _IN_MEMORY_URLS:
                        kwargs["poolclass"] = StaticPool  # one shared connection, or every query sees a new empty DB
                try:
                    engine = create_engine(self.url, **kwargs)
                    if engine.dialect.name == "sqlite":
                        event.listen(engine, "connect", _enable_foreign_keys)
                    Base.metadata.create_all(engine)
                    factory = sessionmaker(engine, expire_on_commit=False)
                    with factory() as session:
                        SessionRepository(session).backfill()
                except (SQLAlchemyError, DatabaseError) as exc:
                    raise DatabaseError("The database is unavailable. Check DATABASE_URL.") from exc
                self._engine = engine
                self._factory = factory
        return self._factory

    def session(self) -> Session:
        return self._ensure()()

    def dispose(self) -> None:
        with self._lock:
            if self._engine is not None:
                self._engine.dispose()
            self._engine = self._factory = None

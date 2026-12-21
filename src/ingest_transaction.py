"""Helpers for choosing between unified ACID storage and local compatibility stores."""
from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Callable, Iterator, Optional


def unified_session_factory(store: Any) -> Optional[Callable[[], Any]]:
    """Return the shared session factory only for genuinely transactional stores."""
    if not getattr(store, "acid_capable", False):
        return None
    mode = str(getattr(store, "transaction_mode", "") or "")
    if mode not in {"postgres_acid", "sql_acid"}:
        return None
    factory = getattr(store, "session_factory", None)
    return factory if callable(factory) else None


def is_unified_store(store: Any) -> bool:
    return unified_session_factory(store) is not None


@contextmanager
def unified_transaction(store: Any) -> Iterator[Any]:
    """Yield a Session inside one transaction, or ``None`` for compensating stores."""
    factory = unified_session_factory(store)
    if factory is None:
        yield None
        return
    db = factory()
    try:
        with db.begin():
            yield db
    finally:
        db.close()


def replace_chunks_with_callback(
    store: Any,
    chunks: Any,
    sources: Any,
    *,
    metadata_writer: Optional[Callable[[Any], None]] = None,
    session: Optional[Any] = None,
) -> int:
    """Replace chunks and run metadata writes in the same commit when possible.

    Local Chroma keeps the historical ``on_commit`` callback (a compensating
    path). PostgreSQL/pgvector opens one Session/transaction so chunk rows,
    document records, versions, assets, KB stats and blob activation commit or
    roll back together.

    ``session`` lets an existing request transaction include the vector and
    metadata writes; the caller then commits or rolls back once. Local Chroma
    ignores it and keeps its compensating callback path.
    """
    if is_unified_store(store):
        if session is not None:
            inserted = store.replace_chunks_for_sources(
                chunks, sources, session=session
            )
            if metadata_writer is not None:
                metadata_writer(session)
            flush = getattr(session, "flush", None)
            if callable(flush):
                flush()
            return int(inserted)
        db = store.session_factory()
        try:
            with db.begin():
                inserted = store.replace_chunks_for_sources(
                    chunks, sources, session=db
                )
                if metadata_writer is not None:
                    metadata_writer(db)
            return int(inserted)
        finally:
            db.close()

    if metadata_writer is None:
        return int(store.replace_chunks_for_sources(chunks, sources))
    return int(
        store.replace_chunks_for_sources(
            chunks, sources, on_commit=lambda: metadata_writer(None)
        )
    )


__all__ = [
    "is_unified_store",
    "replace_chunks_with_callback",
    "unified_session_factory",
    "unified_transaction",
]

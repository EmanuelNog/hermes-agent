"""Content search over the messages FTS index, exposed by the API server as GET /api/search.

Why this exists: `/api/sessions?title=` resolves through `_chain_search_where`, which matches session
titles and ids only. An API client (an orchestrating agent, for instance) therefore cannot look up what
was *said* in a transcript unless it pulls whole sessions and reads them itself. This module answers
that through the public Persistence search contract.

Read-only by construction: one search, no writes, no session creation.
"""

from __future__ import annotations

from typing import Any, Iterable, Sequence

MAX_LIMIT = 100
DEFAULT_LIMIT = 20
DEFAULT_ROLES: tuple[str, ...] = ("user", "assistant")


def _redact(text: str) -> str:
    """Redact at the boundary — a snippet leaves the process and may be quoted by another agent."""
    if not text:
        return ""
    try:
        from agent.redact import redact_sensitive_text

        return redact_sensitive_text(text, force=True, redact_url_credentials=True)
    except Exception:  # redaction must never break a read
        return text


def _clamp_limit(limit: int | None) -> int:
    if limit is None:
        return DEFAULT_LIMIT
    try:
        value = int(limit)
    except (TypeError, ValueError):
        return DEFAULT_LIMIT
    return max(1, min(value, MAX_LIMIT))


def _roles(roles: Sequence[str] | Iterable[str] | None) -> tuple[str, ...]:
    if roles is None:
        return DEFAULT_ROLES
    cleaned = tuple(r.strip() for r in roles if isinstance(r, str) and r.strip())
    return cleaned or DEFAULT_ROLES


def search_store(
    store: Any,
    query: str,
    *,
    limit: int | None = DEFAULT_LIMIT,
    session_id: str | None = None,
    roles: Sequence[str] | Iterable[str] | None = None,
) -> list[dict]:
    """Return hits as dicts (session_id, message_id, role, timestamp, snippet, session_title) from a
    ``Persistence`` handle.

    The route must not reach for a private raw connection: the store's public ``search``
    repository already sanitizes the query and applies the filters, and ``sessions.get_title``
    answers the title. Snippets are redacted here, at the boundary. Raises ``ValueError`` for an
    empty query (a sanitizer rejection surfaces as ``ValueError`` too) so the handler answers 400.
    """
    text = (query or "").strip()
    if not text:
        raise ValueError("query is required")

    session_ids = [session_id] if session_id and session_id != "*" else None
    matches = store.search.search_messages(
        text,
        limit=_clamp_limit(limit),
        role_filter=_roles(roles),
        session_ids=session_ids,
    )

    titles: dict[Any, Any] = {}
    hits: list[dict] = []
    for match in matches:
        sess = match.session_id
        if sess not in titles:
            titles[sess] = store.sessions.get_title(sess)
        hits.append({
            "session_id": sess,
            "message_id": match.message_id,
            "role": match.role,
            "timestamp": match.timestamp,
            "snippet": _redact(match.snippet or ""),
            "session_title": titles[sess],
        })
    return hits

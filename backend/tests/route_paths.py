"""Every path an app has registered, however FastAPI chose to store them.

Through FastAPI 0.111, include_router() copied the child's routes into app.routes, so each path was a
direct member. From about 0.135 it appends a lazy `_IncludedRouter` wrapper that holds the child router and
the prefix it was mounted at, and resolves it at request time. A test that reads `route.path` straight off
app.routes therefore fails with AttributeError on the new shape, and a test that tolerates the missing
attribute would silently see nothing. This walks both shapes and returns full paths.

`test_auth_route_coverage.py` carries its own copy of the same walk (it is the security audit, so it is
left untouched), plus a floor test that fails if the enumeration ever sees too few routes. Use this helper
when a test only needs to know that a path is registered, and keep an assertion that the path IS in the set
so an empty enumeration cannot pass.
"""
from __future__ import annotations


def route_paths(routes, prefix: str = "") -> set[str]:
    out: set[str] = set()
    for r in routes:
        original = getattr(r, "original_router", None)
        if original is not None:                                   # the lazy wrapper (newer FastAPI)
            ctx = getattr(r, "include_context", None)
            out |= route_paths(original.routes, prefix + getattr(ctx, "prefix", ""))
            continue
        path = getattr(r, "path", None)
        # A route declared with an EMPTY path (`@router.post("")`) is the collection root of its prefix: it is
        # registered at the prefix itself. `if path:` would drop it, and a missing root looks exactly like a
        # route that was never registered.
        if path is not None and (prefix + path):
            out.add(prefix + path)
    return out

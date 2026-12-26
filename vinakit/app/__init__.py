"""The vinakit desktop application: an HTTP API and a bundled UI."""

from __future__ import annotations

__all__ = ["create_app", "serve", "default_workspace"]


def __getattr__(name: str):
    # Imported lazily so that `python -m vinakit doctor` still works on an
    # installation without FastAPI: the CLI must not depend on the GUI.
    if name in __all__:
        from . import server

        return getattr(server, name)
    raise AttributeError(name)

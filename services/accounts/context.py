"""Who is making the current request, and which workspace their data lives in.

The web auth dependency sets this for every request; code that runs outside a request
(Feishu, the command line, the ARQ worker, a job resumed after a restart) sees ``SYSTEM``,
which works in the ``default`` workspace like the system did before workspaces existed.
Background tasks started from a request inherit the request's principal.
"""
from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass

DEFAULT_WORKSPACE = "default"


@dataclass(frozen=True)
class Principal:
    workspace_id: str
    workspace_name: str = ""
    user_id: str | None = None
    username: str = ""
    display_name: str = ""
    is_admin: bool = False

    @property
    def is_system(self) -> bool:
        """The shared access token / local access: not a person's account."""
        return self.user_id is None


SYSTEM = Principal(
    workspace_id=DEFAULT_WORKSPACE,
    workspace_name="默认工作区",
    username="admin",
    display_name="管理员（访问令牌）",
    is_admin=True,
)

_current: ContextVar[Principal] = ContextVar("current_principal", default=SYSTEM)


def current() -> Principal:
    return _current.get()


def current_workspace() -> str:
    return _current.get().workspace_id


def set_current(principal: Principal):
    return _current.set(principal)


def reset_current(token) -> None:
    _current.reset(token)


def owned(data: dict, key: str = "workspace_id") -> bool:
    """Whether a stored record (a dict; no field means the default workspace) is visible now."""
    return (data.get(key) or DEFAULT_WORKSPACE) == current_workspace()

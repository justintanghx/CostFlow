"""Session identity — the single source of truth for "who is acting" (Phase 1 登录).

``MainWindow`` holds one :class:`SessionContext`. It defaults to the offline
``local`` super-admin identity so unconfigured single-machine use and the test
suite keep working unchanged; after a successful cloud login the gate fills in
the real ``user_id`` / ``username`` / ``roles``. Audit authorship, permission
checks and report authorship all read their acting user from here instead of the
historical hardcoded ``"local"`` literal.
"""

from __future__ import annotations

from dataclasses import dataclass

#: Offline / single-machine identity. ``PermissionService.user_context("local")``
#: returns super-admin, so this keeps the app fully usable without a server.
LOCAL_USER_ID = "local"


@dataclass
class SessionContext:
    """Mutable holder for the currently acting user.

    Kept deliberately small and dependency-free (a plain dataclass) so it can be
    imported anywhere without circular-import risk.
    """

    user_id: str = LOCAL_USER_ID
    username: str = ""
    display_name: str = ""
    roles: tuple[str, ...] = ()
    #: True when the user was admitted from cached credentials without the server
    #: being reachable (offline login). Online sync may still be retried later.
    is_offline: bool = False
    avatar_url: str = ""

    @property
    def is_local(self) -> bool:
        """Whether this is the default offline/local super-admin identity."""
        return self.user_id == LOCAL_USER_ID

    @property
    def label(self) -> str:
        """Friendly identifier for display (display_name → username → user_id)."""
        return self.display_name or self.username or self.user_id

    def apply_login(
        self,
        *,
        user_id: str,
        username: str = "",
        display_name: str = "",
        avatar_url: str = "",
        roles=(),
        is_offline: bool = False,
    ) -> None:
        """Fill in the real identity after a successful (online or offline) login."""
        self.user_id = user_id or LOCAL_USER_ID
        self.username = username or ""
        self.display_name = display_name or ""
        self.avatar_url = avatar_url or ""
        self.roles = tuple(roles or ())
        self.is_offline = bool(is_offline)

    def reset_local(self) -> None:
        """Return to the default offline/local identity (e.g. on logout)."""
        self.user_id = LOCAL_USER_ID
        self.username = ""
        self.display_name = ""
        self.avatar_url = ""
        self.roles = ()
        self.is_offline = False

"""Route guards for the control and console APIs.

Every ``/api`` route carries ``require(...)`` naming the roles that may call it; the
guard records the caller for the audit log. With sign-in off, every route is open.
"""

from __future__ import annotations

import asyncio
import contextvars
import ipaddress
import logging
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request

from auth.config import ROLES, OidcSettings
from auth.tokens import Principal, TokenError, Validator

log = logging.getLogger(__name__)

#: Every orrery role: routes any signed-in user may reach; the service behind decides.
ANY_ROLE = ROLES
#: The caller of the request being handled, for log lines.
_actor: contextvars.ContextVar[str | None] = contextvars.ContextVar("orrery_actor", default=None)


def current_actor() -> str | None:
    """Return who made the request being handled, when sign-in is on."""
    return _actor.get()


def by_actor() -> str:
    """Return `` by <actor>`` for a log line, or nothing when the caller is unknown."""
    actor = _actor.get()
    return f" by {actor}" if actor else ""


class Auth:
    """The validator a service guards its routes with; absent when sign-in is off."""

    def __init__(self, settings: OidcSettings, validator: Validator | None = None) -> None:
        """Guard with ``settings``; ``validator`` replaces the issuer-backed one in tests."""
        self.settings = settings
        self.validator = validator or (Validator(settings) if settings.enabled else None)

    async def principal(self, request: Request) -> Principal | None:
        """Return the verified caller, None with sign-in off; raise 401 without a valid token."""
        if self.validator is None:
            return None
        header = request.headers.get("authorization", "")
        scheme, _, token = header.partition(" ")
        if scheme.lower() != "bearer" or not token:
            raise HTTPException(401, "sign in: this API needs a bearer token", _CHALLENGE)
        try:
            return await asyncio.to_thread(self.validator.validate, token.strip())
        except TokenError as exc:
            raise HTTPException(401, str(exc), _CHALLENGE) from exc


_CHALLENGE = {"WWW-Authenticate": "Bearer"}


def install(app: FastAPI, settings: OidcSettings | None = None, auth: Auth | None = None) -> Auth:
    """Attach sign-in to ``app`` and add the anonymous ``GET /api/auth/config``."""
    guard = auth or Auth(settings or OidcSettings.from_env())
    app.state.auth = guard
    if guard.validator is None:
        log.warning("sign-in is off: set ORRERY_OIDC_ISSUER to require tokens")

    @app.get("/api/auth/config")
    def auth_config() -> dict[str, Any]:
        """Where clients sign in; public, so a client can find its issuer before it has a token."""
        s = guard.settings
        return {
            "enabled": s.enabled,
            "issuer": s.issuer or None,
            "audience": s.audience,
            "console_client": s.console_client,
            "cli_client": s.cli_client,
        }

    @app.get("/api/auth/me", dependencies=[require(*ANY_ROLE)])
    async def auth_me(request: Request) -> dict[str, Any]:
        """The caller and the orrery roles the server grants it; every role with sign-in off."""
        principal = await request.app.state.auth.principal(request)
        if principal is None:
            return {"enabled": False, "actor": None, "roles": list(ROLES)}
        return {"enabled": True, "actor": principal.actor, "roles": sorted(principal.roles)}

    app.state.anonymous_routes = {("GET", "/api/auth/config")}
    return guard


class Guard:
    """A route dependency that admits a caller holding any of ``roles``; 403 otherwise."""

    def __init__(self, roles: tuple[str, ...], *, loopback: bool = False) -> None:
        """Admit ``roles``; with ``loopback``, also admit loopback callers without a token."""
        unknown = set(roles) - set(ROLES)
        if not roles or unknown:
            raise ValueError(f"a guard needs orrery roles, not {sorted(unknown) or 'none'}")
        self.roles = roles
        self.loopback = loopback

    async def __call__(self, request: Request) -> Principal | None:
        """Return the admitted caller, or None when no token was needed."""
        if self.loopback and _is_loopback(request):
            return None
        principal = await request.app.state.auth.principal(request)
        if principal is None:
            return None
        if not principal.roles.intersection(self.roles):
            raise HTTPException(403, f"{principal.actor} holds none of: {', '.join(self.roles)}")
        _actor.set(principal.actor)
        return principal


def _is_loopback(request: Request) -> bool:
    host = request.client.host if request.client else ""
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def require(*roles: str) -> Any:  # noqa: ANN401 - a FastAPI dependency
    """A dependency admitting callers that hold any of ``roles``."""
    return Depends(Guard(roles))


def loopback_or(*roles: str) -> Any:  # noqa: ANN401 - a FastAPI dependency
    """A dependency admitting loopback callers without a token, and others by ``roles``."""
    return Depends(Guard(roles, loopback=True))


def route_roles(app: FastAPI) -> dict[tuple[str, str], tuple[str, ...] | None]:
    """Return each ``/api`` route's guard roles by (method, path); None for an unguarded route."""
    from fastapi.routing import APIRoute

    out: dict[tuple[str, str], tuple[str, ...] | None] = {}
    for route in app.routes:
        if not isinstance(route, APIRoute) or not route.path.startswith("/api"):
            continue
        roles = None
        for dep in route.dependant.dependencies:
            if isinstance(dep.call, Guard):
                roles = dep.call.roles
        for method in sorted(route.methods or ()):
            out[(method, route.path)] = roles
    return out

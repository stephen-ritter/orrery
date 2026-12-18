"""OIDC settings from ``ORRERY_OIDC_*``, one set for every service."""

from __future__ import annotations

import os
from dataclasses import dataclass, field

#: orrery's roles, each granted as a client role on the API client.
ROLES = ("observer", "trainee", "author", "instructor", "admin")


@dataclass(frozen=True)
class OidcSettings:
    """Where tokens come from and how their roles are read; ``issuer`` empty means no sign-in."""

    issuer: str = ""
    internal_url: str = ""
    audience: str = "orrery-api"
    role_claim: str = "resource_access.orrery-api.roles"
    role_map: dict[str, str] = field(default_factory=dict)
    console_client: str = "orrery-console"
    cli_client: str = "orrery-cli"

    @property
    def enabled(self) -> bool:
        """Whether routes require a token."""
        return bool(self.issuer)

    @property
    def discovery_base(self) -> str:
        """The URL this process fetches discovery and keys from."""
        return (self.internal_url or self.issuer).rstrip("/")

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> OidcSettings:
        """Read the settings; a malformed role map raises ValueError."""
        env = dict(os.environ) if env is None else env
        return cls(
            issuer=env.get("ORRERY_OIDC_ISSUER", "").rstrip("/"),
            internal_url=env.get("ORRERY_OIDC_INTERNAL_URL", "").rstrip("/"),
            audience=env.get("ORRERY_OIDC_AUDIENCE", "orrery-api"),
            role_claim=env.get("ORRERY_OIDC_ROLE_CLAIM", "resource_access.orrery-api.roles"),
            role_map=parse_role_map(env.get("ORRERY_OIDC_ROLE_MAP", "")),
            console_client=env.get("ORRERY_OIDC_CONSOLE_CLIENT", "orrery-console"),
            cli_client=env.get("ORRERY_OIDC_CLI_CLIENT", "orrery-cli"),
        )


def parse_role_map(text: str) -> dict[str, str]:
    """Parse ``role=site-role,...`` into orrery role to the site's role name."""
    out: dict[str, str] = {}
    for item in filter(None, (part.strip() for part in text.split(","))):
        role, sep, site = item.partition("=")
        role, site = role.strip(), site.strip()
        if not sep or not site or role not in ROLES:
            raise ValueError(f"ORRERY_OIDC_ROLE_MAP entry {item!r} is not <orrery role>=<name>")
        out[role] = site
    return out

"""Configure a Keycloak realm for orrery through the admin REST API; safe to run again.

    python -m auth.setup --url https://sso.example.org --realm space-ops

Imports ``auth/orrery-clients.json`` (clients, roles and audience mappers) into the realm,
skipping what exists, optionally adds automation clients and demo users, and prints the
``ORRERY_OIDC_*`` settings for the realm. Signs in to Keycloak's master realm as an admin
user (``KEYCLOAK_ADMIN_USER``, ``KEYCLOAK_ADMIN_PASSWORD``) or an admin client
(``KEYCLOAK_ADMIN_CLIENT``, ``KEYCLOAK_ADMIN_SECRET``).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from auth.config import ROLES

CLIENTS = Path(__file__).with_name("orrery-clients.json")
API_CLIENT = "orrery-api"
#: Demo users get these roles, and a password equal to their name.
DEMO_USERS = {role: [role] for role in ROLES}


class SetupError(Exception):
    """A step Keycloak refused; the message names it."""


class Admin:
    """Keycloak admin REST calls for one realm."""

    def __init__(self, url: str, realm: str, token: str) -> None:
        """Call ``url``'s admin API for ``realm`` with ``token``."""
        self.base = f"{url.rstrip('/')}/admin/realms"
        self.realm = realm
        self.token = token

    def call(self, method: str, path: str, body: object = None) -> Any:  # noqa: ANN401 - JSON
        """Send a request; None for 404, the parsed answer otherwise; SetupError on refusal."""
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(
            f"{self.base}{path}",
            data=data,
            method=method,
            headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            if exc.code == 409:
                return {"_exists": True}
            detail = exc.read().decode(errors="replace")[:300]
            raise SetupError(f"{method} {path}: {exc.code} {detail}") from exc
        return json.loads(raw) if raw else {}

    def realm_path(self, path: str = "") -> str:
        """The admin path of ``path`` in this realm."""
        return f"/{urllib.parse.quote(self.realm)}{path}"

    def client(self, client_id: str) -> dict[str, Any] | None:
        """Return a client by its client id."""
        query = urllib.parse.urlencode({"clientId": client_id})
        found = self.call("GET", self.realm_path(f"/clients?{query}")) or []
        return found[0] if found else None

    def api_roles(self, names: list[str]) -> tuple[str, list[dict[str, Any]]]:
        """Return the API client's id and the role representations for ``names``."""
        api = self.client(API_CLIENT)
        if api is None:
            raise SetupError(f"the realm has no {API_CLIENT} client: the import did not apply")
        roles = []
        for name in names:
            role = self.call("GET", self.realm_path(f"/clients/{api['id']}/roles/{name}"))
            if role is None:
                raise SetupError(f"{API_CLIENT} has no role {name!r}")
            roles.append(role)
        return api["id"], roles

    def grant(self, user_id: str, names: list[str]) -> None:
        """Map the API client's ``names`` roles to a user."""
        api_id, roles = self.api_roles(names)
        self.call(
            "POST", self.realm_path(f"/users/{user_id}/role-mappings/clients/{api_id}"), roles
        )


def admin_token(url: str, env: dict[str, str]) -> str:
    """Sign in to the master realm with an admin user or admin client."""
    form = {"client_id": env.get("KEYCLOAK_ADMIN_CLIENT", "admin-cli")}
    if env.get("KEYCLOAK_ADMIN_SECRET"):
        form |= {"grant_type": "client_credentials", "client_secret": env["KEYCLOAK_ADMIN_SECRET"]}
    elif env.get("KEYCLOAK_ADMIN_PASSWORD"):
        form |= {
            "grant_type": "password",
            "username": env.get("KEYCLOAK_ADMIN_USER", "admin"),
            "password": env["KEYCLOAK_ADMIN_PASSWORD"],
        }
    else:
        raise SetupError("set KEYCLOAK_ADMIN_PASSWORD, or KEYCLOAK_ADMIN_CLIENT and its secret")
    request = urllib.request.Request(
        f"{url.rstrip('/')}/realms/master/protocol/openid-connect/token",
        data=urllib.parse.urlencode(form).encode(),
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read())["access_token"]
    except urllib.error.HTTPError as exc:
        raise SetupError(f"Keycloak admin sign-in refused: {exc.code}") from exc


def wait_for(url: str, timeout_s: float) -> None:
    """Wait until Keycloak answers its master realm."""
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            with urllib.request.urlopen(f"{url.rstrip('/')}/realms/master", timeout=5):
                return
        except OSError as exc:
            if time.monotonic() > deadline:
                raise SetupError(f"Keycloak does not answer at {url}: {exc}") from exc
            time.sleep(2)


def automation_client(admin: Admin, spec: str) -> str:
    """Create ``name:role+role[:secret]`` as a service-account client; return its secret."""
    name, _, rest = spec.partition(":")
    roles_text, _, secret = rest.partition(":")
    roles = [r for r in roles_text.split("+") if r]
    if not name or not roles or set(roles) - set(ROLES):
        raise SetupError(f"--automation {spec!r} is not <client>:<role>+<role>[:<secret>]")
    mapper = json.loads(CLIENTS.read_text())["clients"][1]["protocolMappers"][0]
    body: dict[str, Any] = {
        "clientId": name,
        "enabled": True,
        "protocol": "openid-connect",
        "publicClient": False,
        "serviceAccountsEnabled": True,
        "standardFlowEnabled": False,
        "directAccessGrantsEnabled": False,
        "clientAuthenticatorType": "client-secret",
        "protocolMappers": [mapper],
    }
    if secret:
        body["secret"] = secret
    if admin.client(name) is None:
        admin.call("POST", admin.realm_path("/clients"), body)
    found = admin.client(name)
    assert found is not None
    user = admin.call("GET", admin.realm_path(f"/clients/{found['id']}/service-account-user"))
    admin.grant(user["id"], roles)
    answer = admin.call("GET", admin.realm_path(f"/clients/{found['id']}/client-secret"))
    return str(answer.get("value", ""))


def console_urls(client: dict[str, Any], urls: list[str]) -> dict[str, Any]:
    """Return the console client with its sign-in and sign-out redirects set to ``urls``."""
    bases = [u.rstrip("/") for u in urls]
    attributes = dict(client.get("attributes") or {})
    attributes["post.logout.redirect.uris"] = "##".join(f"{b}/*" for b in bases)
    return {
        **client,
        "redirectUris": [f"{b}/*" for b in bases],
        "webOrigins": bases,
        "attributes": attributes,
    }


def demo_users(admin: Admin) -> None:
    """Create one user per role, named for the role, with the role name as password."""
    for name, roles in DEMO_USERS.items():
        body = {
            "username": name,
            "enabled": True,
            "email": f"{name}@orrery.invalid",
            "emailVerified": True,
            "firstName": name.title(),
            "lastName": "Demo",
            "credentials": [{"type": "password", "value": name, "temporary": False}],
        }
        admin.call("POST", admin.realm_path("/users"), body)
        query = urllib.parse.urlencode({"username": name, "exact": "true"})
        user = admin.call("GET", admin.realm_path(f"/users?{query}"))[0]
        admin.grant(user["id"], roles)


def main(argv: list[str] | None = None) -> int:
    """Apply the clients file to a realm and print its settings."""
    ap = argparse.ArgumentParser(prog="python -m auth.setup", description=__doc__.split("\n")[0])
    ap.add_argument("--url", required=True, help="Keycloak's base URL, as this machine reaches it")
    ap.add_argument("--realm", required=True, help="the realm orrery's clients go into")
    ap.add_argument("--create-realm", action="store_true", help="create the realm if missing")
    ap.add_argument("--public-url", help="Keycloak's URL as browsers and the CLI reach it")
    ap.add_argument(
        "--automation",
        action="append",
        default=[],
        metavar="NAME:ROLE+ROLE[:SECRET]",
        help="a client-credentials client with these roles",
    )
    ap.add_argument(
        "--console-url",
        action="append",
        default=[],
        metavar="URL",
        help="where browsers open the console (repeatable); sets its redirect URIs",
    )
    ap.add_argument("--demo-users", action="store_true", help="one user per role (development)")
    ap.add_argument("--wait", type=float, default=0, help="seconds to wait for Keycloak")
    args = ap.parse_args(argv)
    try:
        if args.wait:
            wait_for(args.url, args.wait)
        admin = Admin(args.url, args.realm, admin_token(args.url, dict(os.environ)))
        if admin.call("GET", admin.realm_path()) is None:
            if not args.create_realm:
                raise SetupError(f"no realm {args.realm!r}: create it, or pass --create-realm")
            admin.call("POST", "", {"realm": args.realm, "enabled": True})
        result = admin.call(
            "POST", admin.realm_path("/partialImport"), json.loads(CLIENTS.read_text())
        )
        print(
            f"realm {args.realm}: {result.get('added', 0)} added,"
            f" {result.get('skipped', 0)} already there"
        )
        if args.console_url:
            console = admin.client("orrery-console")
            if console is None:
                raise SetupError("no orrery-console client after the import")
            path = admin.realm_path(f"/clients/{console['id']}")
            admin.call("PUT", path, console_urls(console, args.console_url))
            print(f"client orrery-console: redirects to {', '.join(args.console_url)}")
        for spec in args.automation:
            secret = automation_client(admin, spec)
            print(f"client {spec.split(':')[0]}: secret {secret}")
        if args.demo_users:
            demo_users(admin)
            print(f"demo users: {', '.join(DEMO_USERS)} (password = name)")
    except SetupError as exc:
        print(f"auth.setup: {exc}", file=sys.stderr)
        return 1
    public = (args.public_url or args.url).rstrip("/")
    print(f"ORRERY_OIDC_ISSUER={public}/realms/{args.realm}")
    print("ORRERY_OIDC_AUDIENCE=orrery-api")
    print("ORRERY_OIDC_ROLE_CLAIM=resource_access.orrery-api.roles")
    return 0


if __name__ == "__main__":
    sys.exit(main())

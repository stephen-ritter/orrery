"""Sign-in: token validation, role mapping, every route's guard, and the guards in use."""

from __future__ import annotations

import base64
import json
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from jwt.algorithms import RSAAlgorithm

from auth.api import Auth, route_roles
from auth.config import ROLES, OidcSettings, parse_role_map
from auth.tokens import KeySet, TokenError, Validator
from control.api import create_app as control_app
from control.backend import ServicesBackend
from tests.test_console_api import FakeControl, NoFirmware
from tests.test_console_api import _settings as console_settings
from tests.test_control_api import FakeBackend
from tests.test_control_api import _settings as control_settings

ISSUER = "https://sso.example.org/realms/space-ops"
SETTINGS = OidcSettings(issuer=ISSUER)
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _jwks() -> dict[str, Any]:
    entry = json.loads(RSAAlgorithm.to_jwk(KEY.public_key()))
    return {"keys": [entry | {"kid": "k1", "use": "sig", "alg": "RS256"}]}


def _fetch(url: str) -> dict[str, Any]:
    if url.endswith("/.well-known/openid-configuration"):
        return {"jwks_uri": f"{ISSUER}/protocol/openid-connect/certs"}
    assert url == f"{ISSUER}/protocol/openid-connect/certs", url
    return _jwks()


def _validator(settings: OidcSettings = SETTINGS) -> Validator:
    return Validator(settings, KeySet(settings, _fetch))


def token(
    roles: tuple[str, ...] = ("observer",),
    *,
    key: Any = KEY,  # noqa: ANN401 - a private key
    kid: str = "k1",
    alg: str = "RS256",
    **claims: Any,  # noqa: ANN401 - claim values
) -> str:
    """Sign a token with ``roles`` on the orrery-api client, overriding ``claims``."""
    now = int(time.time())
    body = {
        "iss": ISSUER,
        "aud": ["orrery-api", "account"],
        "sub": "f00",
        "preferred_username": "ada",
        "azp": "orrery-cli",
        "iat": now,
        "exp": now + 300,
        "resource_access": {"orrery-api": {"roles": list(roles)}},
    } | claims
    return jwt.encode(body, key, algorithm=alg, headers={"kid": kid})


# ---- validation ------------------------------------------------------------------------


def test_a_good_token_names_its_user_client_and_roles() -> None:
    """A signed, current token for orrery-api yields its user, client and roles."""
    principal = _validator().validate(token(("observer", "author")))
    assert (principal.subject, principal.client) == ("ada", "orrery-cli")
    assert principal.roles == {"observer", "author"}
    assert principal.actor == "ada via orrery-cli"


@pytest.mark.parametrize(
    ("bad", "reason"),
    [
        (lambda: token(exp=int(time.time()) - 120), "expired"),
        (lambda: token(aud="someone-else"), "not for orrery-api"),
        (lambda: token(iss="https://evil.example.org/realms/x"), "not from"),
        (lambda: token(kid="k9"), "no signing key"),
        (lambda: token(key=OTHER_KEY), "does not verify"),
        (lambda: token(key="a-shared-secret-of-thirty-two-bytes!", alg="HS256"), "not accepted"),
        (lambda: "not-a-jwt", "not a JWT"),
    ],
    ids=["expired", "audience", "issuer", "unknown-kid", "wrong-key", "hmac", "garbage"],
)
def test_a_bad_token_is_refused_with_its_reason(bad: Any, reason: str) -> None:  # noqa: ANN401
    """Expired, wrong audience or issuer, unknown or wrong key and HMAC tokens are refused."""
    with pytest.raises(TokenError, match=reason):
        _validator().validate(bad())


def test_an_unsigned_token_is_refused() -> None:
    """``alg: none`` is never accepted, whatever its claims."""

    def part(data: dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()

    unsigned = f"{part({'alg': 'none', 'kid': 'k1'})}.{part({'iss': ISSUER, 'aud': 'orrery-api'})}."
    with pytest.raises(TokenError, match="not accepted"):
        _validator().validate(unsigned)


def test_a_rotated_key_is_fetched_once_its_kid_is_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    """A token signed by a key added after the last fetch verifies after one refetch."""
    calls: list[str] = []
    rotated = {"keys": list(_jwks()["keys"])}

    def fetch(url: str) -> dict[str, Any]:
        calls.append(url)
        return _fetch(url) if "well-known" in url else rotated

    keys = KeySet(SETTINGS, fetch)
    validator = Validator(SETTINGS, keys)
    validator.validate(token())
    entry = json.loads(RSAAlgorithm.to_jwk(OTHER_KEY.public_key()))
    rotated["keys"].append(entry | {"kid": "k2", "use": "sig"})
    monkeypatch.setattr("auth.tokens.REFETCH_MIN_S", 0.0)
    validator.validate(token(key=OTHER_KEY, kid="k2"))
    assert sum("certs" in c for c in calls) == 2, calls


def test_the_internal_url_serves_keys_but_the_issuer_is_still_checked() -> None:
    """Keys come from the internal URL; a token must still name the public issuer."""
    settings = OidcSettings(issuer=ISSUER, internal_url="http://keycloak:8080/realms/space-ops")
    seen: list[str] = []

    def fetch(url: str) -> dict[str, Any]:
        seen.append(url)
        if "well-known" in url:
            return {"jwks_uri": f"{ISSUER}/protocol/openid-connect/certs"}
        return _jwks()

    Validator(settings, KeySet(settings, fetch)).validate(token())
    assert all(u.startswith("http://keycloak:8080/") for u in seen), seen


def test_the_role_map_reads_a_sites_role_names() -> None:
    """``instructor=ops-lead`` grants instructor to a token holding ops-lead, and not otherwise."""
    settings = OidcSettings(issuer=ISSUER, role_map=parse_role_map("instructor=ops-lead"))
    assert _validator(settings).validate(token(("ops-lead",))).roles == {"instructor"}
    assert _validator(settings).validate(token(("instructor",))).roles == frozenset()


def test_a_role_claim_elsewhere_in_the_token_is_read() -> None:
    """A realm-role claim path reads roles from ``realm_access``."""
    settings = OidcSettings(issuer=ISSUER, role_claim="realm_access.roles")
    principal = _validator(settings).validate(token((), realm_access={"roles": ["author"]}))
    assert principal.roles == {"author"}


def test_a_malformed_role_map_is_refused() -> None:
    """A role map entry must name an orrery role and a site role."""
    for text in ("pilot=ops", "instructor", "instructor="):
        with pytest.raises(ValueError, match="ORRERY_OIDC_ROLE_MAP"):
            parse_role_map(text)


# ---- every route's guard ---------------------------------------------------------------

OBS, AUT, INS, ADM = ("observer",), ("author",), ("instructor",), ("admin",)
ANY = ("observer", "trainee", "author", "instructor", "admin")

CONTROL = {
    ("GET", "/api/health"): ANY,
    ("GET", "/api/runs"): OBS,
    ("POST", "/api/runs"): INS,
    ("GET", "/api/runs/{run_id}"): OBS,
    ("POST", "/api/runs/{run_id}/stop"): INS,
    ("PUT", "/api/runs/{run_id}/crew"): INS,
    ("POST", "/api/runs/{run_id}/contact"): INS,
    ("POST", "/api/runs/{run_id}/crosslink"): INS,
    ("POST", "/api/runs/{run_id}/delay"): INS,
    ("POST", "/api/runs/{run_id}/inject"): INS,
    ("GET", "/api/runs/{run_id}/timeline"): OBS,
    ("GET", "/api/runs/{run_id}/components"): OBS,
    ("GET", "/api/runs/{run_id}/commands"): INS,
    ("POST", "/api/runs/{run_id}/pause"): INS,
    ("POST", "/api/runs/{run_id}/resume"): INS,
    ("POST", "/api/runs/{run_id}/pace"): INS,
    ("DELETE", "/api/runs/{run_id}"): INS,
    ("GET", "/api/runs/{run_id}/events"): OBS,
    ("GET", "/api/runs/{run_id}/scenario"): OBS,
    ("GET", "/api/runs/{run_id}/archive"): INS,
    ("GET", "/api/runs/{run_id}/frames"): OBS,
    ("GET", "/api/runs/{run_id}/frames/{name}"): OBS,
    ("GET", "/api/runs/{key}/devices"): OBS,
    ("GET", "/api/runs/{key}/track"): OBS,
    ("GET", "/api/runs/{key}/track/rows"): OBS,
    ("GET", "/api/runs/{key}/track/access"): OBS,
    ("GET", "/api/runs/{key}/track/path"): OBS,
    ("POST", "/api/drafts"): INS,
    ("GET", "/api/drafts/{draft_id}"): OBS,
    ("GET", "/api/runs/{run_id}/draft"): OBS,
    ("POST", "/api/runs/{run_id}/predictions"): INS,
    ("GET", "/api/runs/{run_id}/predictions"): OBS,
    ("GET", "/api/runs/{run_id}/predictions/{prediction_id}/deviation"): OBS,
    ("DELETE", "/api/runs/{run_id}/predictions/{prediction_id}"): INS,
    ("GET", "/api/runs/{run_id}/predictions/{prediction_id}/gates/{goal}"): OBS,
    ("POST", "/api/runs/{run_id}/predictions/{prediction_id}/gates/{goal}"): INS,
    ("GET", "/api/runs/{run_id}/safety"): OBS,
    ("POST", "/api/runs/{run_id}/abort"): INS,
    ("POST", "/api/runs/{run_id}/predictions/{prediction_id}/spread"): INS,
    ("DELETE", "/api/runs/{run_id}/predictions/{prediction_id}/spread"): INS,
    ("POST", "/api/runs/{run_id}/predictions/{prediction_id}/fly"): INS,
    ("DELETE", "/api/runs/{run_id}/predictions/{prediction_id}/fly"): INS,
    ("GET", "/api/predictions/{key}/track"): OBS,
    ("GET", "/api/predictions/{key}/track/rows"): OBS,
    ("GET", "/api/predictions/{key}/track/access"): OBS,
    ("GET", "/api/predictions/{key}/track/path"): OBS,
    ("GET", "/api/me/runs"): ANY,
    ("GET", "/api/me/runs/{run_id}"): ANY,
    ("GET", "/api/me/runs/{run_id}/briefing"): ANY,
    ("GET", "/api/me/runs/{run_id}/events"): ANY,
    ("GET", "/api/me/runs/{run_id}/result"): ANY,
    ("GET", "/api/slots/{slot}/log"): ADM,
    ("GET", "/api/slots/{slot}/sha256"): ADM,
    ("GET", "/api/slots/{slot}"): ADM,
    ("POST", "/api/slots/{slot}/restart"): ADM,
    ("GET", "/api/events"): OBS,
    ("POST", "/api/plan"): AUT,
    ("POST", "/api/builds"): INS,
    ("GET", "/api/builds/{build_id}"): INS,
    ("POST", "/api/reservations"): INS,
    ("PUT", "/api/reservations/{reservation_id}"): INS,
    ("DELETE", "/api/reservations/{reservation_id}"): INS,
    ("GET", "/api/ports"): OBS,
    ("GET", "/api/models"): OBS,
    ("GET", "/api/models/{rest}"): OBS,
    ("PUT", "/api/models/{name}"): AUT,
    ("DELETE", "/api/models/{name}"): AUT,
    ("GET", "/api/mujoco"): OBS,
    ("GET", "/api/mujoco/{rest}"): OBS,
    ("PUT", "/api/mujoco/{name}"): AUT,
    ("DELETE", "/api/mujoco/{name}"): AUT,
    ("GET", "/api/packs"): OBS,
    ("GET", "/api/packs/{ref}"): OBS,
    ("GET", "/api/packs/{ref}/ground"): OBS,
    ("PUT", "/api/packs"): ADM,
    ("DELETE", "/api/packs/{ref}"): ADM,
    ("GET", "/api/flights"): OBS,
    ("POST", "/api/flights"): INS,
    ("GET", "/api/flights/{name}/archive"): INS,
    ("GET", "/api/flights/{name}/frames"): OBS,
    ("GET", "/api/flights/{name}/frames/{frame}"): OBS,
    ("GET", "/api/flights/{name}/log"): OBS,
    ("GET", "/api/flights/{name}/report"): OBS,
    ("GET", "/api/flights/{name}/grade"): INS,
    ("GET", "/api/flights/{name}/timeline"): OBS,
    ("GET", "/api/flights/{name}/recorded"): OBS,
    ("POST", "/api/flights/{name}/repeat"): INS,
    ("GET", "/api/flights/{key}/devices"): OBS,
    ("GET", "/api/flights/{key}/track"): OBS,
    ("GET", "/api/flights/{key}/track/rows"): OBS,
    ("GET", "/api/flights/{key}/track/access"): OBS,
    ("GET", "/api/flights/{key}/track/path"): OBS,
    ("GET", "/api/system"): OBS,
    ("POST", "/api/system/reset"): ADM,
    ("GET", "/api/auth/me"): ANY,
}

CONSOLE = {
    ("GET", "/api/health"): ANY,
    ("GET", "/api/version"): ANY,
    ("GET", "/api/schema"): ("observer", "author"),
    ("GET", "/api/registry"): ("observer", "author"),
    ("GET", "/api/scenarios"): AUT,
    ("GET", "/api/scenarios/{library}/{stem}"): AUT,
    ("PUT", "/api/scenarios/{library}/{stem}"): AUT,
    ("POST", "/api/scenarios"): AUT,
    ("DELETE", "/api/scenarios/{library}/{stem}"): AUT,
    ("POST", "/api/validate"): AUT,
    ("POST", "/api/edit"): AUT,
    ("POST", "/api/firmware/plan"): AUT,
    ("POST", "/api/drafts"): INS,
    ("GET", "/api/drafts/{draft_id}"): ANY,
    ("POST", "/api/builds"): INS,
    ("GET", "/api/builds/{rest}"): INS,
    ("POST", "/api/cosmos/plugin"): AUT,
    ("POST", "/api/reservations"): INS,
    ("PUT", "/api/reservations/{rest}"): INS,
    ("DELETE", "/api/reservations/{rest}"): INS,
    ("GET", "/api/ports"): ANY,
    ("GET", "/api/models"): ANY,
    ("GET", "/api/models/{rest}"): ANY,
    ("PUT", "/api/models/{name}"): AUT,
    ("DELETE", "/api/models/{name}"): AUT,
    ("GET", "/api/mujoco"): ANY,
    ("GET", "/api/mujoco/{rest}"): ANY,
    ("PUT", "/api/mujoco/{name}"): AUT,
    ("DELETE", "/api/mujoco/{name}"): AUT,
    ("GET", "/api/packs"): ANY,
    ("GET", "/api/packs/{ref}"): ANY,
    ("PUT", "/api/packs"): ADM,
    ("DELETE", "/api/packs/{ref}"): ADM,
    ("POST", "/api/runs"): INS,
    ("GET", "/api/runs"): ANY,
    ("GET", "/api/runs/{run_id}/cosmos-plugin"): OBS,
    ("GET", "/api/runs/{rest}"): ANY,
    ("POST", "/api/runs/{rest}"): ANY,
    ("PUT", "/api/runs/{rest}"): ANY,
    ("DELETE", "/api/runs/{rest}"): ANY,
    ("GET", "/api/me/{rest}"): ANY,
    ("GET", "/api/events"): ANY,
    ("GET", "/api/flights"): ANY,
    ("POST", "/api/flights"): INS,
    ("GET", "/api/flights/{rest}"): ANY,
    ("GET", "/api/predictions/{rest}"): ANY,
    ("GET", "/api/system"): ANY,
    ("POST", "/api/system/{rest}"): ADM,
    ("GET", "/api/auth/me"): ANY,
}

ANONYMOUS = {("GET", "/api/auth/config")}


def _normalised(table: dict[tuple[str, str], Any]) -> dict[tuple[str, str], Any]:
    return {(m, p.replace(":path}", "}")): r for (m, p), r in table.items()}


def _control(tmp_path: Path, auth: Auth | None = None) -> Any:  # noqa: ANN401 - FastAPI app
    return control_app(control_settings(tmp_path), cast(ServicesBackend, FakeBackend()), auth)


def _console(tmp_path: Path, auth: Auth | None = None) -> Any:  # noqa: ANN401 - FastAPI app
    from console.api import create_app

    upstream = httpx.AsyncClient(
        transport=httpx.MockTransport(FakeControl().handle), base_url="http://control.invalid"
    )
    return create_app(console_settings(tmp_path), upstream, NoFirmware(), auth)


@pytest.mark.parametrize(("name", "expected"), [("control", CONTROL), ("console", CONSOLE)])
def test_every_api_route_names_the_roles_that_may_call_it(
    tmp_path: Path, name: str, expected: dict[tuple[str, str], tuple[str, ...]]
) -> None:
    """Each /api route has a guard matching the table; a new route without one fails here."""
    app = _control(tmp_path) if name == "control" else _console(tmp_path)
    actual = _normalised(route_roles(app))
    unguarded = sorted(k for k, v in actual.items() if v is None and k not in ANONYMOUS)
    assert not unguarded, f"{name} routes without require(): {unguarded}"
    guarded = {k: v for k, v in actual.items() if k not in ANONYMOUS}
    assert guarded == _normalised(expected), {
        k: (guarded.get(k), expected.get(k))
        for k in set(guarded) | set(_normalised(expected))
        if guarded.get(k) != _normalised(expected).get(k)
    }


# ---- the guards in use -----------------------------------------------------------------


@pytest.fixture()
def secured(tmp_path: Path) -> Iterator[TestClient]:
    """Control with sign-in on, validating against the test key."""
    with TestClient(_control(tmp_path, Auth(SETTINGS, _validator()))) as c:
        yield c


def _bearer(roles: tuple[str, ...]) -> dict[str, str]:
    return {"Authorization": f"Bearer {token(roles)}"}


def test_a_request_without_a_token_is_401(secured: TestClient) -> None:
    """No bearer token: 401 with a Bearer challenge."""
    answer = secured.get("/api/runs")
    assert answer.status_code == 401, answer.text
    assert answer.headers["www-authenticate"] == "Bearer"


def test_a_role_too_low_is_403_and_enough_is_admitted(secured: TestClient) -> None:
    """An observer reads runs but cannot inject; the refusal names the caller."""
    assert secured.get("/api/runs", headers=_bearer(OBS)).status_code == 200
    refused = secured.post("/api/runs/x/inject", json={}, headers=_bearer(OBS))
    assert refused.status_code == 403, refused.text
    assert "ada via orrery-cli" in refused.json()["detail"]
    assert secured.post("/api/system/reset", headers=_bearer(INS)).status_code == 403


def test_health_is_anonymous_only_from_loopback(tmp_path: Path) -> None:
    """Docker's loopback health check needs no token; a remote caller does."""
    app = _control(tmp_path, Auth(SETTINGS, _validator()))
    with TestClient(app, client=("127.0.0.1", 50000)) as local:
        assert local.get("/api/health").status_code == 200
    with TestClient(app, client=("10.1.2.3", 50000)) as remote:
        assert remote.get("/api/health").status_code == 401
        assert remote.get("/api/health", headers=_bearer(OBS)).status_code == 200


def test_the_auth_config_is_public(secured: TestClient) -> None:
    """A client finds the issuer and its client id without a token."""
    config = secured.get("/api/auth/config").json()
    assert config == {
        "enabled": True,
        "issuer": ISSUER,
        "audience": "orrery-api",
        "console_client": "orrery-console",
        "cli_client": "orrery-cli",
    }


def test_me_names_the_caller_and_the_roles_the_server_grants(secured: TestClient) -> None:
    """The console reads its user's roles from the server, not from the token."""
    me = secured.get("/api/auth/me", headers=_bearer(OBS)).json()
    assert me == {"enabled": True, "actor": "ada via orrery-cli", "roles": ["observer"]}, me
    assert secured.get("/api/auth/me").status_code == 401


def test_me_with_sign_in_off_grants_every_role(tmp_path: Path) -> None:
    """With no issuer, the console shows every action, as the APIs allow them all."""
    with TestClient(_control(tmp_path, Auth(OidcSettings()))) as c:
        me = c.get("/api/auth/me").json()
    assert me["enabled"] is False and me["actor"] is None, me
    assert set(me["roles"]) == set(ROLES), me


def test_sign_in_off_leaves_every_route_open(tmp_path: Path) -> None:
    """With no issuer, the APIs answer without a token."""
    with TestClient(_control(tmp_path, Auth(OidcSettings()))) as c:
        assert c.get("/api/runs").status_code == 200
        assert c.get("/api/auth/config").json()["enabled"] is False


def test_the_console_passes_the_token_to_control(tmp_path: Path) -> None:
    """A forwarded request carries the caller's bearer token to control."""
    seen: list[str | None] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("authorization"))
        return httpx.Response(200, json={"runs": []})

    from console.api import create_app

    upstream = httpx.AsyncClient(transport=httpx.MockTransport(handle), base_url="http://c")
    guard = Auth(SETTINGS, _validator())
    app = create_app(console_settings(tmp_path), upstream, NoFirmware(), guard)
    with TestClient(app) as c:
        headers = _bearer(OBS)
        assert c.get("/api/runs", headers=headers).status_code == 200
        assert c.get("/api/runs").status_code == 401
    assert seen == [headers["Authorization"]]


# ---- the realm's clients file ----------------------------------------------------------


def test_the_clients_file_offers_no_password_grant_and_adds_the_audience() -> None:
    """Every client refuses the password grant; each signing-in client adds orrery-api."""
    doc = json.loads((Path(__file__).parent.parent / "auth" / "orrery-clients.json").read_text())
    clients = {c["clientId"]: c for c in doc["clients"]}
    assert set(clients) == {"orrery-api", "orrery-console", "orrery-cli"}
    assert not any(c["directAccessGrantsEnabled"] for c in clients.values())
    for name in ("orrery-console", "orrery-cli"):
        mappers = clients[name]["protocolMappers"]
        assert [m["config"]["included.client.audience"] for m in mappers] == ["orrery-api"], name
    assert clients["orrery-console"]["attributes"]["pkce.code.challenge.method"] == "S256"
    device = clients["orrery-cli"]["attributes"]["oauth2.device.authorization.grant.enabled"]
    assert device == "true"


def test_the_clients_file_composites_match_the_role_table() -> None:
    """All five roles exist; instructor includes observer and author, admin includes instructor."""
    doc = json.loads((Path(__file__).parent.parent / "auth" / "orrery-clients.json").read_text())
    roles = {r["name"]: r for r in doc["roles"]["client"]["orrery-api"]}
    assert set(roles) == set(ANY)
    composites = {
        name: sorted(r.get("composites", {}).get("client", {}).get("orrery-api", []))
        for name, r in roles.items()
    }
    assert composites == {
        "observer": [],
        "trainee": [],
        "author": [],
        "instructor": ["author", "observer"],
        "admin": ["instructor"],
    }


def test_the_console_url_sets_its_redirects_and_keeps_other_fields() -> None:
    """--console-url points sign-in and sign-out back at where browsers open the console."""
    from auth.setup import console_urls

    client = {"clientId": "orrery-console", "attributes": {"pkce.code.challenge.method": "S256"}}
    updated = console_urls(client, ["https://orrery.example.org/", "http://localhost:5173"])
    assert updated["redirectUris"] == ["https://orrery.example.org/*", "http://localhost:5173/*"]
    assert updated["webOrigins"] == ["https://orrery.example.org", "http://localhost:5173"]
    attributes = updated["attributes"]
    assert attributes["pkce.code.challenge.method"] == "S256", attributes
    assert attributes["post.logout.redirect.uris"] == (
        "https://orrery.example.org/*##http://localhost:5173/*"
    ), attributes

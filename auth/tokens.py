"""Bearer token validation: signature by the issuer's published keys, issuer, audience, expiry."""

from __future__ import annotations

import json
import threading
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import jwt
from jwt.algorithms import get_default_algorithms

from auth.config import ROLES, OidcSettings

#: Signature algorithms a token may use; ``none`` and HMAC never verify.
ALGORITHMS = ("RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "EdDSA")
#: Clock skew allowed on ``exp``, ``iat`` and ``nbf``.
LEEWAY_S = 30
#: Keys are fetched again after this long, and at most this often for an unknown key id.
KEYS_TTL_S = 300.0
REFETCH_MIN_S = 30.0

Fetch = Callable[[str], dict[str, Any]]


class TokenError(Exception):
    """A token that does not verify; the message says why without echoing the token."""


@dataclass(frozen=True)
class Principal:
    """Who a verified token names and the orrery roles it holds."""

    subject: str
    client: str
    roles: frozenset[str]

    @property
    def actor(self) -> str:
        """The name the audit log records: the user, and the client that acted for them."""
        return self.subject if self.subject == self.client else f"{self.subject} via {self.client}"


def fetch_json(url: str) -> dict[str, Any]:
    """GET a JSON document."""
    with urllib.request.urlopen(url, timeout=10) as response:
        return json.loads(response.read())


class KeySet:
    """The issuer's signing keys by key id, fetched through discovery and cached."""

    def __init__(self, settings: OidcSettings, fetch: Fetch = fetch_json) -> None:
        """Fetch through ``fetch`` from the settings' discovery URL."""
        self._settings = settings
        self._fetch = fetch
        self._lock = threading.Lock()
        self._keys: dict[str, Any] = {}
        self._fetched_at = 0.0
        self._jwks_uri = ""

    def _jwks_uri_now(self) -> str:
        if not self._jwks_uri:
            base = self._settings.discovery_base
            uri = str(self._fetch(f"{base}/.well-known/openid-configuration")["jwks_uri"])
            issuer = self._settings.issuer
            if self._settings.internal_url and uri.startswith(issuer):
                uri = self._settings.internal_url + uri[len(issuer) :]
            self._jwks_uri = uri
        return self._jwks_uri

    def _refresh(self) -> None:
        document = self._fetch(self._jwks_uri_now())
        keys: dict[str, Any] = {}
        for entry in document.get("keys", []):
            if entry.get("use", "sig") != "sig" or "kid" not in entry:
                continue
            try:
                keys[entry["kid"]] = jwt.PyJWK.from_dict(entry).key
            except jwt.PyJWKError:
                continue
        self._keys = keys
        self._fetched_at = time.monotonic()

    def key(self, kid: str) -> Any:  # noqa: ANN401 - a cryptography public key
        """Return the key for ``kid``, fetching the set again when it is stale or lacks it."""
        with self._lock:
            age = time.monotonic() - self._fetched_at
            unknown = kid not in self._keys and age > REFETCH_MIN_S
            if not self._keys or age > KEYS_TTL_S or unknown:
                try:
                    self._refresh()
                except (OSError, ValueError, KeyError) as exc:
                    if not self._keys:
                        raise TokenError(f"the issuer's keys cannot be fetched: {exc}") from exc
            found = self._keys.get(kid)
        if found is None:
            raise TokenError(f"no signing key {kid!r} at the issuer")
        return found


class Validator:
    """Turns a bearer token into a Principal, or raises TokenError."""

    def __init__(self, settings: OidcSettings, keys: KeySet | None = None) -> None:
        """Validate against ``settings``; ``keys`` defaults to the issuer's published set."""
        self.settings = settings
        self.keys = keys or KeySet(settings)
        self._known = set(get_default_algorithms())

    def validate(self, token: str) -> Principal:
        """Verify ``token`` and read its roles."""
        try:
            header = jwt.get_unverified_header(token)
        except jwt.InvalidTokenError as exc:
            raise TokenError("the token is not a JWT") from exc
        alg = header.get("alg")
        if alg not in ALGORITHMS or alg not in self._known:
            raise TokenError(f"signature algorithm {alg!r} is not accepted")
        kid = header.get("kid")
        if not isinstance(kid, str):
            raise TokenError("the token names no signing key")
        try:
            claims = jwt.decode(
                token,
                self.keys.key(kid),
                algorithms=[alg],
                audience=self.settings.audience,
                issuer=self.settings.issuer,
                leeway=LEEWAY_S,
                options={"require": ["exp", "iat", "iss", "aud"]},
            )
        except jwt.ExpiredSignatureError as exc:
            raise TokenError("the token has expired") from exc
        except jwt.InvalidAudienceError as exc:
            raise TokenError(f"the token is not for {self.settings.audience}") from exc
        except jwt.InvalidIssuerError as exc:
            raise TokenError(f"the token is not from {self.settings.issuer}") from exc
        except jwt.InvalidTokenError as exc:
            raise TokenError(f"the token does not verify: {exc}") from exc
        client = str(claims.get("azp") or claims.get("client_id") or "")
        subject = str(claims.get("preferred_username") or claims.get("sub") or client)
        return Principal(subject, client or subject, self.roles(claims))

    def roles(self, claims: dict[str, Any]) -> frozenset[str]:
        """Return the orrery roles the claims grant, through the configured claim and map."""
        node: Any = claims
        for part in self.settings.role_claim.split("."):
            node = node.get(part) if isinstance(node, dict) else None
        held = {str(r) for r in node} if isinstance(node, list) else set()
        return frozenset(r for r in ROLES if self.settings.role_map.get(r, r) in held)

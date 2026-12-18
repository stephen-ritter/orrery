"""Tokens for orrery's command-line clients: device login, client credentials and a cache.

Standard library only, except signing a ``private_key_jwt`` assertion, which needs PyJWT.
A client finds its issuer at ``GET <control>/api/auth/config``.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
ASSERTION_TYPE = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"
#: A cached token is renewed this long before it expires.
MARGIN_S = 30.0


class SignInError(Exception):
    """Sign-in that cannot complete; the message says what to do."""


def cache_path() -> Path:
    """Where signed-in tokens are kept: ``$XDG_CACHE_HOME/orrery/tokens.json``."""
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "orrery" / "tokens.json"


def _get(url: str) -> dict[str, Any]:
    with urllib.request.urlopen(url, timeout=15) as response:
        return json.loads(response.read())


def _post(url: str, form: dict[str, str]) -> dict[str, Any]:
    data = urllib.parse.urlencode(form).encode()
    request = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/x-www-form-urlencoded"}
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as exc:
        try:
            return json.loads(exc.read()) | {"_status": exc.code}
        except ValueError as inner:
            raise SignInError(f"{url}: {exc.code} {exc.reason}") from inner


class TokenSource:
    """Bearer tokens for one control service, by whichever means its environment offers."""

    def __init__(self, control_url: str, env: dict[str, str] | None = None) -> None:
        """Get tokens for the control service at ``control_url``."""
        self.control_url = control_url.rstrip("/")
        self.env = dict(os.environ) if env is None else env
        self._config: dict[str, Any] | None = None
        self._endpoints: dict[str, Any] | None = None
        self._token: dict[str, Any] | None = None

    # ---- discovery -------------------------------------------------------------------

    def config(self) -> dict[str, Any]:
        """Return the service's sign-in settings."""
        if self._config is None:
            try:
                self._config = _get(f"{self.control_url}/api/auth/config")
            except urllib.error.HTTPError as exc:
                if exc.code == 404:
                    self._config = {"enabled": False}
                else:
                    raise SignInError(f"{self.control_url}: {exc.code} {exc.reason}") from exc
            except OSError as exc:
                raise SignInError(f"control does not answer at {self.control_url}: {exc}") from exc
        return self._config

    def endpoints(self) -> dict[str, Any]:
        """Return the issuer's discovery document."""
        if self._endpoints is None:
            issuer = str(self.config()["issuer"]).rstrip("/")
            try:
                self._endpoints = _get(f"{issuer}/.well-known/openid-configuration")
            except OSError as exc:
                raise SignInError(f"the issuer does not answer at {issuer}: {exc}") from exc
        return self._endpoints

    @property
    def cache_key(self) -> str:
        """The cache entry for this issuer and the CLI's client."""
        config = self.config()
        return f"{config.get('issuer')}|{config.get('cli_client')}"

    # ---- tokens ----------------------------------------------------------------------

    def bearer(self) -> str | None:
        """Return a valid access token, or None when sign-in is off or nobody signed in."""
        if not self.config().get("enabled"):
            return None
        if self._token and self._token["expires_at"] - MARGIN_S > time.time():
            return str(self._token["access_token"])
        if self.env.get("ORRERY_CLIENT_ID"):
            self._token = self._client_credentials()
            return str(self._token["access_token"])
        cached = self._load().get(self.cache_key)
        if cached and cached["expires_at"] - MARGIN_S > time.time():
            self._token = cached
        elif cached and cached.get("refresh_token"):
            self._token = self._refresh(cached)
        return str(self._token["access_token"]) if self._token else None

    def _stamp(self, answer: dict[str, Any]) -> dict[str, Any]:
        if "access_token" not in answer:
            reason = answer.get("error_description") or answer.get("error") or "no token"
            raise SignInError(f"the issuer refused: {reason}")
        now = time.time()
        out = {
            "access_token": answer["access_token"],
            "expires_at": now + float(answer.get("expires_in", 60)),
        }
        if answer.get("refresh_token"):
            out["refresh_token"] = answer["refresh_token"]
        return out

    def _client_credentials(self) -> dict[str, Any]:
        client = self.env["ORRERY_CLIENT_ID"]
        form = {"grant_type": "client_credentials", "client_id": client}
        token_url = str(self.endpoints()["token_endpoint"])
        if self.env.get("ORRERY_CLIENT_SECRET"):
            form["client_secret"] = self.env["ORRERY_CLIENT_SECRET"]
        elif self.env.get("ORRERY_CLIENT_KEY"):
            form["client_assertion_type"] = ASSERTION_TYPE
            form["client_assertion"] = signed_assertion(
                client, token_url, Path(self.env["ORRERY_CLIENT_KEY"]).read_text()
            )
        else:
            raise SignInError("ORRERY_CLIENT_ID needs ORRERY_CLIENT_SECRET or ORRERY_CLIENT_KEY")
        return self._stamp(_post(token_url, form))

    def _refresh(self, cached: dict[str, Any]) -> dict[str, Any] | None:
        answer = _post(
            str(self.endpoints()["token_endpoint"]),
            {
                "grant_type": "refresh_token",
                "client_id": str(self.config()["cli_client"]),
                "refresh_token": cached["refresh_token"],
            },
        )
        if "access_token" not in answer:
            self._save(None)
            return None
        token = self._stamp(answer)
        self._save(token)
        return token

    def login(self, show: Callable[[str], None] = print) -> str:
        """Sign in with the device grant, cache the token and return who signed in."""
        if not self.config().get("enabled"):
            raise SignInError("sign-in is off on this service: no login needed")
        endpoints = self.endpoints()
        device_url = endpoints.get("device_authorization_endpoint")
        if not device_url:
            raise SignInError("the issuer offers no device authorization endpoint")
        client = str(self.config()["cli_client"])
        start = _post(str(device_url), {"client_id": client, "scope": "openid"})
        if "device_code" not in start:
            reason = start.get("error_description") or start.get("error") or start
            raise SignInError(f"device sign-in refused: {reason}")
        where = start.get("verification_uri_complete") or start["verification_uri"]
        show(f"open {where}")
        show(f"and confirm the code {start['user_code']}")
        interval = float(start.get("interval", 5))
        deadline = time.time() + float(start.get("expires_in", 600))
        while time.time() < deadline:
            time.sleep(interval)
            answer = _post(
                str(endpoints["token_endpoint"]),
                {
                    "grant_type": DEVICE_GRANT,
                    "client_id": client,
                    "device_code": start["device_code"],
                },
            )
            error = answer.get("error")
            if error == "authorization_pending":
                continue
            if error == "slow_down":
                interval += 5
                continue
            token = self._stamp(answer)
            self._save(token)
            self._token = token
            return who(token["access_token"])
        raise SignInError("the device code expired before sign-in was confirmed")

    def logout(self) -> bool:
        """Forget the cached token; True when there was one."""
        had = self.cache_key in self._load()
        self._save(None)
        return had

    # ---- the cache -------------------------------------------------------------------

    def _load(self) -> dict[str, Any]:
        try:
            return json.loads(cache_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save(self, token: dict[str, Any] | None) -> None:
        entries = self._load()
        if token is None:
            entries.pop(self.cache_key, None)
        else:
            entries[self.cache_key] = token
        path = cache_path()
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(entries, handle)


def claims(token: str) -> dict[str, Any]:
    """Read a token's claims without verifying it, for display only."""
    import base64

    try:
        body = token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    except (IndexError, ValueError):
        return {}


def who(token: str) -> str:
    """Return the user or client a token names."""
    c = claims(token)
    return str(c.get("preferred_username") or c.get("azp") or c.get("sub") or "unknown")


def signed_assertion(client: str, audience: str, private_key_pem: str) -> str:
    """Return a ``private_key_jwt`` client assertion signed with an RSA key."""
    import jwt

    now = int(time.time())
    return jwt.encode(
        {
            "iss": client,
            "sub": client,
            "aud": audience,
            "jti": uuid.uuid4().hex,
            "iat": now,
            "exp": now + 60,
        },
        private_key_pem,
        algorithm="RS256",
    )

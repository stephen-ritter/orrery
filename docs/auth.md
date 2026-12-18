# Sign-in and roles

orrery's control and console APIs accept OIDC bearer tokens from one issuer and admit
each request by role. Keycloak is the reference provider; any OIDC provider that puts
roles in the access token works. Sign-in protects orrery's own APIs and the CLI. COSMOS
keeps its own sign-in, and the world's ZMQ ports and the link service's TCP ports are
internal transports outside it.

With `ORRERY_OIDC_ISSUER` unset, sign-in is off and every route is open; the services log
a warning at start. Run with sign-in on wherever the ports are reachable by others.

## Settings

One set for every service, in the environment:

| Setting | Default | Use |
|---|---|---|
| `ORRERY_OIDC_ISSUER` | none (sign-in off) | Issuer URL, realm included, e.g. `https://sso.example.org/realms/space-ops`. Tokens must carry exactly this `iss`. |
| `ORRERY_OIDC_INTERNAL_URL` | the issuer | Where the services fetch discovery and keys when they cannot reach the issuer's public URL. |
| `ORRERY_OIDC_AUDIENCE` | `orrery-api` | Audience every token must carry. |
| `ORRERY_OIDC_ROLE_CLAIM` | `resource_access.orrery-api.roles` | Dotted path to the token's role list. |
| `ORRERY_OIDC_ROLE_MAP` | none | `role=site-role,...`: read an orrery role from a site's own role name. |
| `ORRERY_OIDC_CONSOLE_CLIENT` | `orrery-console` | Client id the web console signs in with. |
| `ORRERY_OIDC_CLI_CLIENT` | `orrery-cli` | Client id `control login` uses. |

`GET /api/auth/config` answers these, without a token, so clients find the issuer.
`GET /api/auth/me` names the caller and the orrery roles the server grants it; with
sign-in off it grants every role.
`GET /api/health` answers without a token from loopback only, for Docker's health check.

## Roles

Client roles on the `orrery-api` client. Composites carry the inclusions, so a token
lists every role it holds and each route checks one name.

| Role | Includes | Can |
|---|---|---|
| `observer` | | Read runs, events, timelines, frames, flight records and system status. |
| `trainee` | | Their own runs through `/api/me`: status, briefing and, after the flight, their result ([crews](#crews)). They fly in COSMOS. |
| `author` | | Read the registry and schema; list, edit, validate, plan and delete scenarios. |
| `instructor` | `observer`, `author` | Start, stop and delete runs; pause, resume, pace; faults, notes, link and crosslink modes, delay, resync; grades. |
| `admin` | `instructor` | Firmware builds, flight-computer slots and their logs, system reset. |

Each route's role is in `tests/test_auth.py`; a route without a guard fails that test.
The console checks the role for its own routes and passes the caller's token on to
control, which checks again.

## Crews

A run's crew names who flies it, by sign-in name (`preferred_username`), and
optionally which spacecraft each of them flies. An instructor sets it at launch
(`--crew trainee`, `--crew ada:chief`, or the Fly dialog) and can change it during or
after the run (`PUT /api/runs/{id}/crew`, `python -m control crew`, or the run page).
Every change is logged with who made it.

The `/api/me` routes show the caller only the runs they are crew on, and only the
spacecraft they fly; any other run answers 404.

| Route | Gives |
|---|---|
| `GET /api/me/runs` | The caller's runs: status, clock, their spacecraft and COSMOS target names. |
| `GET /api/me/runs/{id}` | One of them. |
| `GET /api/me/runs/{id}/briefing` | That, with the objectives for the caller's spacecraft. |
| `GET /api/me/runs/{id}/events` | The run's status as a stream: no log lines, frames or faults. |
| `GET /api/me/runs/{id}/result` | After the run ends, the objective results for the caller's spacecraft, scored on their own. |

A crew member never sees the run's scenario file, scheduled events, faults, notes, link
modes, process logs, camera frames, tracks or flight records. Objective descriptions
are shown as the scenario writes them, so write them as briefings. In the console a
trainee lands on **My runs**. `python -m control mine` lists the same from the
terminal, and `python -m control mine RUN` shows one.

COSMOS has no per-user permissions, so orrery cannot hide targets inside it. To keep
truth from trainees who fly from COSMOS, download the plugin with truth targets off
(the Fly dialog's switch, or `python -m codegen.cosmos_bundle --no-truth`): it then
carries `SAT_<NAME>` targets only. Grading reads orrery's own flight record, so it does not need the `TRUTH_`
targets. The world still serves truth on its truth ports; keep those off networks
that trainees reach.

## Grants

- **People, command line:** device authorization grant on `orrery-cli` (public client).
  `python -m control login` prints a URL and code to confirm in any browser, then keeps
  the token in `~/.cache/orrery/tokens.json` (mode 600) and refreshes it;
  `python -m control logout` forgets it.
- **People, browser:** authorization code with PKCE on `orrery-console` (public client).
  See [the web console](#the-web-console).
- **Machines:** client credentials, one confidential client per automation, holding only
  the roles it needs. The CLI and scripts read `ORRERY_CLIENT_ID` with either
  `ORRERY_CLIENT_SECRET` or `ORRERY_CLIENT_KEY` (a PEM RSA key for `private_key_jwt`).
- The password grant is not offered.

Every client carries an audience mapper adding `orrery-api`; Keycloak does not add a
resource server's audience on its own.

The audit trail names the caller: instructor commands, pace changes and stops log
`by <user> via <client>`, and a run's record keeps `started_by`.

## The web console

With sign-in on, the console sends the browser to the issuer before it loads, and
Keycloak returns it to `/auth/callback` and then to the page it was opened at. The
console uses [oidc-client-ts](https://github.com/authts/oidc-client-ts) for the code
flow, PKCE and token refresh, and keeps the tokens in the tab's session storage.

- **API calls** carry the access token. A 401 starts sign-in again; a 403 says which
  role the action needs.
- **Live streams** use a `fetch` that carries the token and resumes with
  `Last-Event-ID`, since a browser `EventSource` cannot send one. Camera frames load the
  same way, as blob URLs; no token travels in a URL.
- **What it shows** follows `GET /api/auth/me`: the scenario library and editor for
  authors, run controls, faults, link modes and grades for instructors, and slot reset
  for admins. The APIs still decide each call.
- **Sign out** ends the session at Keycloak.

With sign-in off, the console behaves as it does without a provider: no sign-in, every
action shown.

## A development Keycloak

```bash
scripts/compose.sh up -d           # adds compose.auth.yml
python -m control login            # observer, trainee, author, instructor or admin; password = name
ORRERY_CLIENT_ID=orrery-automation ORRERY_CLIENT_SECRET=orrery-dev-secret python -m control auth check
```

`scripts/compose.sh` adds `compose.auth.yml` unless `ORRERY_AUTH=0` or
`ORRERY_OIDC_ISSUER` is set. It starts Keycloak on port 8180 and a one-shot
`keycloak-setup` that creates the `orrery` realm, one user per role and the
`orrery-automation` client (admin, secret `orrery-dev-secret`):

| User | Password | Roles in the token |
|---|---|---|
| `observer` | `observer` | observer |
| `trainee` | `trainee` | trainee |
| `author` | `author` | author |
| `instructor` | `instructor` | instructor, observer, author |
| `admin` | `admin` | admin, instructor, observer, author |

Keycloak's admin console is `http://localhost:8180/admin`, as `admin`/`admin` in the
master realm. Every credential here is public: development only. `scripts/smoke.sh`
signs in as `orrery-automation` when the services use this Keycloak. The console client accepts the console at
`http://localhost:8470` and the Vite dev server at `http://localhost:5173`.

## A site's Keycloak

```bash
KEYCLOAK_ADMIN_PASSWORD=... scripts/keycloak_setup.sh --url https://sso.example.org --realm space-ops \
    --console-url https://orrery.example.org --automation nightly-campaign:instructor
```

For compose, set `ORRERY_OIDC_ISSUER` (and any other `ORRERY_OIDC_*` setting) in the
environment or `.env`; `compose.yml` passes them to control and the console, and
`scripts/compose.sh` then starts no development Keycloak.

`--console-url`, once per address browsers open the console at, sets the console
client's redirect URIs, post-sign-out URIs and web origins.

The script imports `auth/orrery-clients.json` into the realm, skipping clients and roles
that exist, creates any `--automation` client and prints its secret, then prints the
`ORRERY_OIDC_*` settings. It signs in to Keycloak's master realm with an admin user
(`KEYCLOAK_ADMIN_USER`, `KEYCLOAK_ADMIN_PASSWORD`) or an admin client
(`KEYCLOAK_ADMIN_CLIENT`, `KEYCLOAK_ADMIN_SECRET`). Grant users the `orrery-api` roles
directly or through the site's groups.

To configure by hand, or for another provider, create:

- a client `orrery-api` with the five roles above and their composites;
- a public client `orrery-console` with the standard flow, PKCE `S256` and the console's
  redirect URI;
- a public client `orrery-cli` with the device grant;
- an audience mapper adding `orrery-api` on each client that signs people or machines in.

`python -m control auth check` reports the issuer, the device endpoint, the token's
audience and roles, and whether a read succeeds.

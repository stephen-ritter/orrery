"""Sign-in for orrery's APIs: OIDC bearer tokens checked against a configured issuer.

``auth.config`` reads the settings, ``auth.tokens`` validates tokens, ``auth.api`` guards
FastAPI routes by role, ``auth.client`` gets tokens for the CLI and ``auth.setup``
configures a Keycloak realm. With no issuer configured, every route is open.
"""

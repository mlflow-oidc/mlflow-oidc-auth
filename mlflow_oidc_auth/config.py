"""
Application configuration for MLflow OIDC Auth Plugin.

This module provides configuration management with support for multiple
configuration sources (environment variables, AWS Secrets Manager, Azure Key Vault,
Kubernetes Secrets, etc.) through the pluggable provider system.

Environment Variables for Provider Configuration:
    CONFIG_AWS_SECRETS_ENABLED: Enable AWS Secrets Manager provider
    CONFIG_AWS_PARAMETER_STORE_ENABLED: Enable AWS Parameter Store provider
    CONFIG_AZURE_KEYVAULT_ENABLED: Enable Azure Key Vault provider
    CONFIG_VAULT_ENABLED: Enable HashiCorp Vault provider
    CONFIG_K8S_SECRETS_ENABLED: Enable Kubernetes Secrets provider
    CONFIG_PROVIDERS: Comma-separated list of providers to use (optional filter)

See config_providers/ for detailed configuration of each provider.
"""

import secrets
from typing import Optional

from dotenv import load_dotenv

from mlflow_oidc_auth.config_providers import config_manager
from mlflow_oidc_auth.logger import get_logger
from mlflow_oidc_auth.ownership import parse_enforcement
from mlflow_oidc_auth.provider_registry import build_provider_registry

load_dotenv()  # take environment variables from .env.
logger = get_logger()


def get_bool_env_variable(variable: str, default_value: bool) -> bool:
    """Get a boolean value from configuration.

    Parameters:
        variable: The configuration key name.
        default_value: Default value if not found.

    Returns:
        Boolean value parsed from configuration.
    """
    return config_manager.get_bool(variable, default=default_value)


class AppConfig:
    """Application configuration container.

    This class loads configuration from the pluggable provider system,
    which supports multiple sources in priority order:
        1. Cloud providers (AWS Secrets Manager, Azure Key Vault, etc.)
        2. Kubernetes Secrets (mounted as files)
        3. Environment variables (fallback)

    Attributes:
        DEFAULT_MLFLOW_PERMISSION: Default permission level for new resources.
        SECRET_KEY: Secret key for session management.
        OIDC_USERS_DB_URI: Database URI for user/permission storage.
        OIDC_CLIENT_ID: OAuth client ID.
        OIDC_CLIENT_SECRET: OAuth client secret (sensitive).
        ... and more (see source for full list)
    """

    def __init__(self) -> None:
        """Initialize configuration from the provider chain."""
        # Permission settings
        # Deny by default (issue #293). A resource with no user, group, regex or
        # group-regex grant is not reachable. This shipped as MANAGE, which made a fresh
        # install open by default — every authenticated user could read, edit and delete
        # every experiment and model until grants existed — and silently defeated
        # RESTRICT_RESOURCE_CREATION. Set this to MANAGE explicitly to keep the old
        # behaviour; see "Migrating to deny-by-default" in docs/permissions.md.
        self.DEFAULT_MLFLOW_PERMISSION = config_manager.get("DEFAULT_MLFLOW_PERMISSION", "NO_PERMISSIONS")
        # Opt-in: enforce permission checks on experiment/registered-model creation.
        # When enabled, a user needs EDIT+ (via name regex / group-regex, with a workspace
        # fallback) to create. Off by default, matching upstream MLflow (anyone can create).
        self.RESTRICT_RESOURCE_CREATION = config_manager.get_bool("RESTRICT_RESOURCE_CREATION", default=False)
        # Opt-in: non-admins list only themselves, their groups and the members of the workspaces
        # they manage, so tenants sharing one server cannot list each other's users and groups
        # (docs/permissions.md#restricting-user-and-group-listing).
        self.RESTRICT_USER_AND_GROUP_LISTING = config_manager.get_bool("RESTRICT_USER_AND_GROUP_LISTING", default=False)
        # Opt-in, workspaces only: a non-admin may create or update a user or group grant on a
        # workspace-scoped resource only for a grantee holding READ on the resource's workspace, so a
        # resource's owner cannot share it beyond its workspace (docs/permissions.md#keeping-grants-within-a-workspace).
        self.RESTRICT_GRANTS_TO_WORKSPACE_MEMBERS = config_manager.get_bool("RESTRICT_GRANTS_TO_WORKSPACE_MEMBERS", default=False)
        self.PERMISSION_SOURCE_ORDER = config_manager.get_list("PERMISSION_SOURCE_ORDER", default=["user", "group", "regex", "group-regex"])

        # Security settings (secrets - may come from Secrets Manager/Key Vault)
        _secret_key = config_manager.get("SECRET_KEY")
        if not _secret_key:
            logger.warning(
                "SECRET_KEY is not configured — using a random key. "
                "Sessions will not survive restarts and will be invalid across replicas. "
                "Set the SECRET_KEY environment variable for production deployments."
            )
            _secret_key = secrets.token_hex(16)
        self.SECRET_KEY = _secret_key
        # Key for the provider tokens (refresh token, IdP expiry, id_token) that a server-side
        # session keeps encrypted on its row (issue #367). One or more comma-separated
        # urlsafe-base64 32-byte Fernet keys; the first encrypts, all decrypt, so a key can be
        # rotated. Unset: a key is derived from SECRET_KEY with HKDF, and rotating SECRET_KEY then
        # makes stored tokens unreadable (sessions re-login once their IdP expiry passes).
        self.SESSION_TOKEN_ENCRYPTION_KEY = config_manager.get("SESSION_TOKEN_ENCRYPTION_KEY")
        # Fail at startup, not on the first login: a malformed key would otherwise surface as
        # every session being refused. The error never includes the value.
        from mlflow_oidc_auth.session.token_vault import validate_encryption_key

        validate_encryption_key(self.SESSION_TOKEN_ENCRYPTION_KEY)
        self.OIDC_CLIENT_SECRET = config_manager.get("OIDC_CLIENT_SECRET")

        # Session cookie settings
        self.SESSION_COOKIE_NAME = config_manager.get("SESSION_COOKIE_NAME", "session")
        self.SESSION_COOKIE_MAX_AGE_SECONDS = config_manager.get_int("SESSION_COOKIE_MAX_AGE_SECONDS", default=14 * 24 * 60 * 60) or None
        _session_cookie_samesite = config_manager.get("SESSION_COOKIE_SAMESITE", "lax").lower()
        if _session_cookie_samesite not in {"lax", "strict", "none"}:
            raise ValueError(f"Invalid SESSION_COOKIE_SAMESITE value: '{_session_cookie_samesite}'")
        self.SESSION_COOKIE_SAMESITE = _session_cookie_samesite
        self.SESSION_COOKIE_SECURE = config_manager.get_bool("SESSION_COOKIE_SECURE", default=False)
        # Binds a SAML login to the browser that started it with a nonce cookie (issue #374).
        # ``auto`` (default): on exactly when SESSION_COOKIE_SECURE is — the cookie is
        # ``SameSite=None; Secure``, which a browser only returns over https. ``on`` forces it
        # without secure session cookies, for http test rigs; ``off`` disables it. Raises on
        # anything else, like SESSION_COOKIE_SAMESITE: a typo in a CSRF switch must not
        # silently pick a mode.
        _saml_login_binding = str(config_manager.get("SAML_LOGIN_BINDING", "auto") or "auto").strip().lower()
        if _saml_login_binding not in self.SAML_LOGIN_BINDING_MODES:
            # The value itself is not repeated: config values may come from a secrets provider.
            raise ValueError("Invalid SAML_LOGIN_BINDING value (expected one of auto, on, off)")
        self.SAML_LOGIN_BINDING = _saml_login_binding

        # Database settings (sensitive)
        self.OIDC_USERS_DB_URI = config_manager.get("OIDC_USERS_DB_URI", "sqlite:///auth.db")

        # OIDC provider settings
        self.OIDC_DISCOVERY_URL = config_manager.get("OIDC_DISCOVERY_URL")
        self.OIDC_CLIENT_ID = config_manager.get("OIDC_CLIENT_ID")
        # OIDC_REDIRECT_URI: If not set, will be calculated dynamically based on request headers
        # This enables automatic proxy path detection for OIDC callbacks
        self.OIDC_REDIRECT_URI = config_manager.get("OIDC_REDIRECT_URI")
        # Space-delimited per OAuth 2.0 (RFC 6749 §3.3). Comma-separated values are also
        # accepted for backward compatibility and normalized in oauth._build_scope (#238).
        self.OIDC_SCOPE = config_manager.get("OIDC_SCOPE", "openid email profile")
        # Extra authorization-request parameters for the default provider, as a JSON object; the
        # registry field ``authorize_params`` is the same thing per provider. Validated there.
        self.OIDC_AUTHORIZE_PARAMS = config_manager.get("OIDC_AUTHORIZE_PARAMS", "")
        self.OIDC_PROVIDER_DISPLAY_NAME = config_manager.get("OIDC_PROVIDER_DISPLAY_NAME", "Login with OIDC")
        self.OIDC_GROUPS_ATTRIBUTE = config_manager.get("OIDC_GROUPS_ATTRIBUTE", "groups")
        self.OIDC_AUDIENCE = config_manager.get("OIDC_AUDIENCE")

        # Session re-authentication settings
        # When True, the session is rejected once the IdP-issued access/ID token expires.
        # Leeway compensates for clock skew between this server and the IdP.
        self.OIDC_SESSION_EXPIRY_LEEWAY_SECONDS = config_manager.get_int("OIDC_SESSION_EXPIRY_LEEWAY_SECONDS", default=30)
        # When True, request `offline_access` and persist the refresh token so the
        # session can be silently refreshed against the IdP on expiry. Many enterprises
        # require additional approval for offline_access, so this is opt-in.
        self.OIDC_USE_REFRESH_TOKEN = config_manager.get_bool("OIDC_USE_REFRESH_TOKEN", default=False)

        # JWKS caching settings
        self.OIDC_JWKS_CACHE_TTL_SECONDS = config_manager.get_int("OIDC_JWKS_CACHE_TTL_SECONDS", default=300)

        # HTTP timeout for OIDC discovery and JWKS fetches (seconds). Without
        # this, a hung IdP can block request threads until the OS-level TCP
        # timeout (~2 minutes), causing cascading auth failures.
        self.OIDC_HTTP_TIMEOUT_SECONDS = config_manager.get_int("OIDC_HTTP_TIMEOUT_SECONDS", default=10)
        # Opt-in bounds on the authentication queues. 0 (the default) is unbounded.
        self.BASIC_AUTH_MAX_QUEUED = config_manager.get_int("BASIC_AUTH_MAX_QUEUED", default=0)
        self.AUTH_DB_MAX_QUEUED = config_manager.get_int("AUTH_DB_MAX_QUEUED", default=0)
        self.AUTH_PROVISION_MAX_QUEUED = config_manager.get_int("AUTH_PROVISION_MAX_QUEUED", default=0)
        for name in ("BASIC_AUTH_MAX_QUEUED", "AUTH_DB_MAX_QUEUED", "AUTH_PROVISION_MAX_QUEUED"):
            if getattr(self, name) < 0:
                raise ValueError(f"{name} must be 0 (unbounded) or a positive number, got {getattr(self, name)}")
        # TLS verification for OIDC discovery/JWKS and the token endpoint. Default True;
        # only disable for providers with self-signed certs in trusted networks.
        self.OIDC_VERIFY_SSL = config_manager.get_bool("OIDC_VERIFY_SSL", default=True)
        # RP-initiated logout (OIDC RP-Initiated Logout 1.0): whether to send post_logout_redirect_uri to the
        # provider's end_session_endpoint. Default True. Set false for providers that offer no way to register
        # a post-logout redirect URI and show an error page for an unregistered one; the provider then ends
        # its session and shows its own logged-out page. client_id / id_token_hint are sent either way.
        # Only an explicit false spelling disables it: a default-true flag must not turn off on a typo.
        self.OIDC_POST_LOGOUT_REDIRECT = config_manager.get_bool_default_on("OIDC_POST_LOGOUT_REDIRECT")
        # PKCE (RFC 7636), on by default since #312. Binding the authorization code to a
        # per-attempt secret is what stops a code intercepted from a redirect — through a
        # browser log, a proxy, a shared machine — from being redeemed by anyone else.
        #
        # Opt out with any of the disabling words below, for a provider that rejects the extra
        # parameters. An unrecognised value warns and falls back to S256 rather than taking the
        # process down — this module is imported by migration tooling that has no interest in
        # login, and the secure direction is the safe one to fall back to.
        _code_challenge = config_manager.get("OIDC_CODE_CHALLENGE", "S256")
        self.OIDC_CODE_CHALLENGE = self._parse_code_challenge(_code_challenge)
        # Declares the flat-configured client a *public* client: one the provider issued without a
        # client secret, whose token exchange PKCE authenticates instead. Opt-in rather than
        # inferred from a missing OIDC_CLIENT_SECRET, so a secret that failed to load from a
        # secrets manager is reported as missing instead of silently turning the deployment into a
        # public client. Requires PKCE, and refuses a client secret configured alongside it.
        self.OIDC_PUBLIC_CLIENT = config_manager.get_bool("OIDC_PUBLIC_CLIENT", default=False)
        # Whether the flat-configured provider's groups and workspace claims may be read from its
        # UserInfo endpoint when the ID token lacks them. Off by default: those claims decide
        # access and administrator status. Identity claims are completed from UserInfo either way.
        self.OIDC_USERINFO_GROUPS = config_manager.get_bool("OIDC_USERINFO_GROUPS", default=False)

        # Permission cache settings
        # Whether a write from one source may overwrite a row another source owns (#319).
        # ``report`` by default and deliberately: the guard's failure mode is lockout, so the
        # telemetry ships a release before the enforcement and an operator can look at their own
        # traffic before turning it on.
        self.MANAGED_BY_ENFORCEMENT = parse_enforcement(config_manager.get("MANAGED_BY_ENFORCEMENT", "report"))

        self.PERMISSION_CACHE_TTL_SECONDS = config_manager.get_int("PERMISSION_CACHE_TTL_SECONDS", default=30)
        # Entries in the permission resolution cache (issue #456). Each entry is one small
        # (user, resource, decision) tuple; a single list page can fill hundreds of slots.
        self.PERMISSION_CACHE_MAX_SIZE = config_manager.get_positive_int("PERMISSION_CACHE_MAX_SIZE", default=10000)

        # username source
        self.OIDC_USERNAME_FIELD = config_manager.get_list("OIDC_USERNAME_FIELD", default=["email", "preferred_username"])
        self.OIDC_DISPLAY_NAME_FIELD = config_manager.get_list("OIDC_DISPLAY_NAME_FIELD", default=["name"])

        # Group settings. OIDC_GROUP_NAME is exact names; OIDC_GROUP_NAME_PATTERN is opt-in
        # shell-style patterns (issue #78), kept separate so a name containing a pattern
        # character keeps meaning only itself.
        self.OIDC_GROUP_NAME = config_manager.get_list("OIDC_GROUP_NAME", default=["mlflow"])
        self.OIDC_GROUP_NAME_PATTERN = config_manager.get_list("OIDC_GROUP_NAME_PATTERN", default=[])
        self.OIDC_ADMIN_GROUP_NAME = config_manager.get_list("OIDC_ADMIN_GROUP_NAME", default=["mlflow-admin"])
        self.OIDC_GROUP_DETECTION_PLUGIN = config_manager.get("OIDC_GROUP_DETECTION_PLUGIN")
        # Optional issuer (iss) validation for JWTs. When set, tokens must carry a matching
        # iss claim. Also a required precondition for bearer auto-provisioning below.
        self.OIDC_ISSUER = config_manager.get("OIDC_ISSUER")
        # Issue #262: auto-provision a permission-DB record on first bearer authentication
        # for API-first users who never logged in via the browser. Opt-in and hardened:
        # requires OIDC_AUDIENCE and OIDC_ISSUER to be set so only aud/iss-scoped tokens
        # can provision. Provisioned users are non-admin and must pass the same group
        # authorization gate as interactive login.
        self.OIDC_PROVISION_ON_BEARER_AUTH = config_manager.get_bool("OIDC_PROVISION_ON_BEARER_AUTH", default=False)
        # Whether a bearer token may confer admin (via OIDC_ADMIN_GROUP_NAME membership in
        # its group claim). Default False: admin is never granted from a token. Only enable
        # if the IdP, not the subject, controls the groups claim on aud-restricted tokens.
        self.OIDC_TRUST_BEARER_GROUP_CLAIMS = config_manager.get_bool("OIDC_TRUST_BEARER_GROUP_CLAIMS", default=False)

        # Database migration settings
        self.OIDC_ALEMBIC_VERSION_TABLE = config_manager.get("OIDC_ALEMBIC_VERSION_TABLE", "alembic_version")

        # UI settings
        self.EXTEND_MLFLOW_MENU = config_manager.get_bool("EXTEND_MLFLOW_MENU", default=True)
        # Inject a small script into MLflow's index.html that forces a full reload on
        # any 401 response, so expired sessions trigger the IdP redirect flow instead
        # of leaving the user staring at empty SPA pages.
        self.EXTEND_MLFLOW_REAUTH = config_manager.get_bool("EXTEND_MLFLOW_REAUTH", default=True)
        # Inject a small script into MLflow's index.html that sends MLflow's built-in admin
        # pages (#/admin, #/admin/users/<u>, #/admin/ws, #/account) to the plugin's UI. Those
        # pages target MLflow's basic-auth RBAC APIs, which this plugin does not implement.
        self.EXTEND_MLFLOW_REDIRECT_ADMIN = config_manager.get_bool("EXTEND_MLFLOW_REDIRECT_ADMIN", default=True)
        self.DEFAULT_LANDING_PAGE_IS_PERMISSIONS = config_manager.get_bool("DEFAULT_LANDING_PAGE_IS_PERMISSIONS", default=True)
        self.AUTOMATIC_LOGIN_REDIRECT = config_manager.get_bool("AUTOMATIC_LOGIN_REDIRECT", default=False)

        # Feature flags
        self.OIDC_GEN_AI_GATEWAY_ENABLED = config_manager.get_bool("OIDC_GEN_AI_GATEWAY_ENABLED", default=True)

        # Workspace feature flags
        self.MLFLOW_ENABLE_WORKSPACES = config_manager.get_bool("MLFLOW_ENABLE_WORKSPACES", default=False)

        # Workspace cache settings
        self.WORKSPACE_CACHE_MAX_SIZE = config_manager.get_positive_int("WORKSPACE_CACHE_MAX_SIZE", default=1024)
        self.WORKSPACE_CACHE_TTL_SECONDS = config_manager.get_int("WORKSPACE_CACHE_TTL_SECONDS", default=300)
        # The highest permission a workspace group rule may grant (issue #418). MANAGE is reachable
        # only by raising this, and is warned about at startup. Normalised by
        # _resolve_workspace_rules_max_permission below.
        self.WORKSPACE_RULES_MAX_PERMISSION = config_manager.get("WORKSPACE_RULES_MAX_PERMISSION", "EDIT")
        # Let a workspace group rule create the workspace a group names when the group arrives. Needs MLFLOW_ENABLE_WORKSPACES.
        self.WORKSPACE_RULES_AUTO_CREATE = config_manager.get_bool("WORKSPACE_RULES_AUTO_CREATE", default=False)
        # The most workspaces one arrival (a SCIM or admin group create, a login, a first bearer request) may create.
        self.WORKSPACE_RULES_AUTO_CREATE_LIMIT = config_manager.get_non_negative_int("WORKSPACE_RULES_AUTO_CREATE_LIMIT", 10)

        # Proxy trust settings
        self.TRUSTED_PROXIES = config_manager.get_list("TRUSTED_PROXIES", default=[])

        # Cache backend settings
        # "local" (default, in-process TTLCache) or "redis" (shared across replicas)
        self.CACHE_BACKEND = config_manager.get("CACHE_BACKEND", "local")
        self.CACHE_REDIS_URL = config_manager.get("CACHE_REDIS_URL")
        self.CACHE_KEY_PREFIX = config_manager.get("CACHE_KEY_PREFIX", "mlflow_oidc_auth:")

        # Database connection pool settings (auth DB only — separate from MLflow tracking store)
        # These are passed to SQLAlchemy's create_engine().  A value of 0 / None
        # means "use SQLAlchemy defaults".  SQLite ignores pool_size/max_overflow.
        self.DB_POOL_SIZE = config_manager.get_int("OIDC_DB_POOL_SIZE", default=0)
        self.DB_POOL_MAX_OVERFLOW = config_manager.get_int("OIDC_DB_POOL_MAX_OVERFLOW", default=0)
        self.DB_POOL_RECYCLE_SECONDS = config_manager.get_int("OIDC_DB_POOL_RECYCLE_SECONDS", default=0)

        # Threads per process that run MLflow's Flask requests (middleware/auth_aware_wsgi_middleware.py,
        # issue #482). Each request in flight holds its response in memory, and Python runs one
        # thread's code at a time: a few threads let short requests pass a long one, more mostly add memory.
        self.WSGI_THREADS = config_manager.get_positive_int("WSGI_THREADS", default=4)

        # OIDC workspace detection settings
        self.OIDC_WORKSPACE_CLAIM_NAME = config_manager.get("OIDC_WORKSPACE_CLAIM_NAME", "workspace")
        # The most workspaces one login's workspace claim (or detection plugin) may create; the rest are
        # created at later logins. Grants on workspaces that exist are not limited.
        self.OIDC_WORKSPACE_AUTO_CREATE_LIMIT = config_manager.get_non_negative_int("OIDC_WORKSPACE_AUTO_CREATE_LIMIT", 10)
        self.OIDC_WORKSPACE_DETECTION_PLUGIN = config_manager.get("OIDC_WORKSPACE_DETECTION_PLUGIN")
        self.OIDC_WORKSPACE_DEFAULT_PERMISSION = config_manager.get("OIDC_WORKSPACE_DEFAULT_PERMISSION", "NO_PERMISSIONS")
        self.OIDC_WORKSPACE_REQUIRE_CREATION_CONTEXT = config_manager.get_bool("OIDC_WORKSPACE_REQUIRE_CREATION_CONTEXT", default=False)
        self.OIDC_WORKSPACE_DENY_DEFAULT_CREATION = config_manager.get_bool("OIDC_WORKSPACE_DENY_DEFAULT_CREATION", default=False)
        # The workspace permission needed to create experiments, models, gateway resources, MCP
        # servers and skills in a workspace: MANAGE (default) or EDIT. Normalised by
        # _resolve_workspace_creation_permission below.
        self.OIDC_WORKSPACE_CREATION_PERMISSION = config_manager.get("OIDC_WORKSPACE_CREATION_PERMISSION", "MANAGE")

        # Audit logging settings
        self.AUDIT_LOG_ENABLED = config_manager.get_bool("AUDIT_LOG_ENABLED", default=True)
        self.AUDIT_LOG_LEVEL = config_manager.get("AUDIT_LOG_LEVEL", "INFO")

        # API documentation settings
        self.ENABLE_API_DOCS = config_manager.get_bool("ENABLE_API_DOCS", default=False)

        # SCIM
        # Provisioning endpoint at /scim/v2 (#321, #322, #324). Inert until an administrator
        # issues a SCIM token: the endpoint accepts nothing else, so a deployment that never
        # issues one is unaffected.
        # How long a rotated SCIM token keeps working alongside its replacement, so the new one
        # can be pasted into the directory without a sync failing in between.
        self.SCIM_TOKEN_ROTATION_OVERLAP_SECONDS = config_manager.get_int("SCIM_TOKEN_ROTATION_OVERLAP_SECONDS", default=3600)
        # Per-token request budget. In-process: with N replicas the effective ceiling is N times
        # this. A value of 0 disables the limit.
        self.SCIM_RATE_LIMIT_PER_MINUTE = config_manager.get_int("SCIM_RATE_LIMIT_PER_MINUTE", default=600)
        # Failed SCIM authentications allowed per client IP per minute before answering 429.
        # In-process, like the limit above; 0 disables it.
        self.SCIM_AUTH_FAILURE_LIMIT_PER_MINUTE = config_manager.get_int("SCIM_AUTH_FAILURE_LIMIT_PER_MINUTE", default=60)
        # SCIM activity log (#325): one row per /scim/v2 request for the admin UI's provisioning
        # status. Rows older than this are swept by `mlflow-oidc db prune-sessions` and, at most
        # hourly, by the server itself.
        self.SCIM_ACTIVITY_RETENTION_DAYS = config_manager.get_int("SCIM_ACTIVITY_RETENTION_DAYS", default=30)
        # Provisioning counts as healthy while a SCIM request succeeded within this many seconds.
        self.SCIM_ACTIVITY_HEALTHY_WINDOW_SECONDS = config_manager.get_int("SCIM_ACTIVITY_HEALTHY_WINDOW_SECONDS", default=86400)
        # MLflow 3.18 recurring issue detection. The guard re-checks every stored schedule this
        # often (and shortly after any permission change) and pauses one whose recorded writer
        # could no longer write it. 0 turns the background check off; schedules are then checked
        # only when written and when an administrator runs the check from the admin UI.
        self.ISSUE_DETECTION_SCHEDULE_GUARD_INTERVAL_SECONDS = config_manager.get_int("ISSUE_DETECTION_SCHEDULE_GUARD_INTERVAL_SECONDS", default=300)
        # When true, only administrators may run issue detection on the MLflow server's own
        # provider credentials (its environment): everyone else must name a gateway endpoint or a
        # gateway secret they have USE on, for a one-off run, a job, or a recurring schedule.
        self.ISSUE_DETECTION_SERVER_CREDENTIALS_ADMIN_ONLY = config_manager.get_bool("ISSUE_DETECTION_SERVER_CREDENTIALS_ADMIN_ONLY", default=False)
        # When set, resources a hard-deleted user was the last MANAGE holder of are granted MANAGE
        # to this username before the delete cascades. Unset means orphans are only reported.
        self.ORPHAN_FALLBACK_PRINCIPAL = config_manager.get("ORPHAN_FALLBACK_PRINCIPAL")
        # Placeholder for a future purge of deactivated users. 0 means never purge; nothing
        # reads this yet.
        self.USER_RETENTION_DAYS = config_manager.get_int("USER_RETENTION_DAYS", default=0)

        # Identity provider registry (issue #308). Built from AUTH_PROVIDERS /
        # AUTH_PROVIDERS_FILE, falling back to a single "default" provider synthesised from the
        # flat OIDC_* values above — so a deployment that sets neither behaves exactly as it
        # does today. Nothing consumes this yet; the flat variables remain authoritative.
        # Must run after the OIDC_* block, which it reads.
        self.AUTH_PROVIDERS = build_provider_registry(config_manager, self)

        # Run last: these read settings loaded above.
        self._resolve_workspace_rules_max_permission()
        self._warn_if_workspace_rules_auto_create()
        self._resolve_workspace_creation_permission()
        self._warn_if_resource_creation_restriction_is_inert()
        self._warn_if_default_permission_is_permissive()
        self._warn_if_username_field_unusable()
        self._warn_if_group_name_unusable()
        self._warn_if_provider_registry_invalid()
        self._log_saml_login_binding()

    #: Accepted ``SAML_LOGIN_BINDING`` values.
    SAML_LOGIN_BINDING_MODES = ("auto", "on", "off")

    @property
    def saml_login_binding_enabled(self) -> bool:
        """Whether SAML logins are bound to the starting browser by a nonce cookie (#374).

        ``auto`` follows ``SESSION_COOKIE_SECURE``: the binding cookie is ``Secure``, so with
        secure cookies off (plain-http development) it would never come back and every SAML
        login would fail.
        """
        mode = getattr(self, "SAML_LOGIN_BINDING", "auto")
        if mode == "on":
            return True
        if mode == "off":
            return False
        return bool(getattr(self, "SESSION_COOKIE_SECURE", False))

    def _log_saml_login_binding(self) -> None:
        """Say once, at startup, when a configured SAML provider logs in without the binding.

        Silent when no SAML provider is configured: the setting has nothing to act on then.
        """
        if not any(provider.type == "saml" for provider in self.AUTH_PROVIDERS.providers):
            return
        # Fixed messages only: no config value is ever interpolated into these lines.
        if self.SAML_LOGIN_BINDING == "on" and not self.SESSION_COOKIE_SECURE:
            logger.warning(
                "SAML login binding is forced on without secure cookies. This is for http test rigs only; production "
                "deployments must serve https and enable secure session cookies."
            )
        elif not self.saml_login_binding_enabled:
            logger.warning(
                "SAML login binding is disabled while a SAML provider is configured: a SAML response is not bound to the "
                "browser that started the login, so login CSRF is possible. Serve https and enable secure session "
                "cookies to turn it on."
            )

    #: Values that turn PKCE off. Both the words and the boolean spellings, because operators
    #: reach for whichever their config tooling already uses and a rejected value stops the
    #: server from starting.
    CODE_CHALLENGE_DISABLED_VALUES = frozenset({"", "none", "off", "false", "no", "disabled", "0"})

    #: Values that mean "leave it on", accepted for the same reason.
    CODE_CHALLENGE_ENABLED_VALUES = frozenset({"true", "yes", "on", "enabled", "1"})

    #: The only method that can actually be applied. RFC 7636 also defines ``plain``, but authlib
    #: emits a challenge for S256 alone ("only S256 is supported" — ``authlib/oauth2/client.py``),
    #: so a client configured for ``plain`` sends a request with *no* code_challenge at all.
    #: Accepting it would report PKCE as enabled while nothing was bound to the code.
    CODE_CHALLENGE_METHODS = ("S256",)

    @classmethod
    def _parse_code_challenge(cls, value) -> Optional[str]:
        """Normalize ``OIDC_CODE_CHALLENGE`` into a method name, or None to disable PKCE.

        Parameters:
            value: The configured value. ``None`` means "not set", which now means S256 rather
                than off (issue #312).

        Accepted: ``S256`` and the affirmative words for on; the disabling words for off. Every
        other value — a typo, or ``plain``, which earlier versions accepted and did nothing
        useful with — falls back to ``S256`` with a warning naming the value.

        **Falls back rather than raising**, deliberately. ``AppConfig`` is a module-level
        singleton imported by tooling that has nothing to do with login: raising here stops
        ``mlflow-oidc db upgrade`` and every other entry point, so a stale value in a Helm chart
        would block the very upgrade that introduced the check. The fallback is the secure
        direction — PKCE ends up on — and the warning is what the operator acts on. This matches
        the treatment of the other unusable-configuration cases in this class.

        Returns:
            ``"S256"``, or None when PKCE is explicitly disabled.
        """
        if value is None:
            return "S256"

        normalized = str(value).strip()
        lowered = normalized.lower()

        if lowered in cls.CODE_CHALLENGE_DISABLED_VALUES:
            # Said out loud, because an environment variable that is *set but empty* lands here
            # too — a Helm value that rendered blank, or a compose file with a trailing "=".
            # Without this, a deployment silently runs without PKCE while the docs say it is on
            # by default, and nothing anywhere reports the difference.
            logger.warning(
                "PKCE is disabled (OIDC_CODE_CHALLENGE=%r). Authorization codes will not be bound to the login "
                "attempt that requested them. Unset the variable to restore the S256 default.",
                normalized,
            )
            return None

        if lowered in cls.CODE_CHALLENGE_ENABLED_VALUES:
            return "S256"

        for method in cls.CODE_CHALLENGE_METHODS:
            if lowered == method.lower():
                return method

        if lowered == "plain":
            # Accepted by earlier versions, so a live deployment may be carrying it. It never
            # did anything: authlib emits a challenge for S256 only, so 'plain' produced an
            # authorization request with no challenge at all.
            logger.warning(
                "OIDC_CODE_CHALLENGE=plain is not supported and has been ignored; using S256. The pinned authlib "
                "emits a code challenge for S256 only, so 'plain' sent no challenge at all and gave no PKCE "
                "protection. Set OIDC_CODE_CHALLENGE=none if this provider cannot do PKCE."
            )
            return "S256"

        logger.warning(
            "Unrecognised OIDC_CODE_CHALLENGE value %r; using S256. Expected %s (or one of %s) to enable PKCE, " "or one of %s to disable it.",
            normalized,
            ", ".join(cls.CODE_CHALLENGE_METHODS),
            ", ".join(sorted(cls.CODE_CHALLENGE_ENABLED_VALUES)),
            ", ".join(sorted(v for v in cls.CODE_CHALLENGE_DISABLED_VALUES if v)),
        )
        return "S256"

    @staticmethod
    def _has_usable_entry(field_list) -> bool:
        """Return True if field_list contains at least one non-blank string.

        Shared by every "is this list-of-names config usable" startup check below.
        Defends against two footguns of the underlying config_manager.get_list():
        a comma-split value of "" resolves to [""] rather than [], and a
        provider-supplied list (e.g. from JSON in a secret) may contain non-string
        or None entries. Never raises — every input, including a non-iterable
        value from a misbehaving config provider, is simply "not usable".
        """
        try:
            return any(isinstance(field, str) and field.strip() for field in field_list)
        except TypeError:
            return False

    def _warn_if_provider_registry_invalid(self) -> None:
        """Report registry entries that were rejected at startup (issue #308).

        Warns rather than raises, for the same reason as the checks around it: ``AppConfig`` is
        a module-level singleton imported by tooling with nothing to do with login, and taking
        Alembic down over a malformed provider it never reads would be worse than the
        misconfiguration. Rejected entries are already absent from the registry, so nothing
        unvalidated is reachable — this only makes the reason visible.

        Logged at WARNING per entry: an operator who wrote a provider and cannot use it needs
        the specific reason, and each of these is a security-relevant rejection (a missing
        audience, an admin source that would allow privilege escalation, an email binding with
        no domain restriction), not a formatting nit.
        """
        for message in self.AUTH_PROVIDERS.errors:
            logger.warning("Identity provider registry: %s", message)

    def _warn_if_username_field_unusable(self) -> None:
        """Warn at startup when OIDC_USERNAME_FIELD or OIDC_DISPLAY_NAME_FIELD is unusable.

        Both are lists of claim names tried in order against the OIDC userinfo/token
        payload; a list with no usable entry means no field can ever be found, so every
        OIDC login (and, for OIDC_USERNAME_FIELD, every bearer-token authentication too)
        fails for every user. That failure only surfaces on the first real login attempt
        in production — warn here instead so a typo'd or emptied config value (e.g. from
        a misconfigured secret provider) is caught before anyone tries to sign in.

        This deliberately warns rather than raises, unlike SESSION_COOKIE_SAMESITE above.
        AppConfig() is a module-level singleton imported by tooling that has nothing to
        do with OIDC login (e.g. the Alembic migration environment in
        db/migrations/env.py), so raising here would take that unrelated tooling down
        too. It matches the existing precedent for "OIDC is completely unusable" failures
        elsewhere in this plugin: OIDC_DISCOVERY_URL is validated lazily on first JWKS
        fetch (auth.py), and a failed OIDC client registration at ASGI lifespan startup
        (app.py's `lifespan`) only logs a warning and lets the app come up — OIDC-specific
        breakage is surfaced without ever taking down the whole process.
        """
        if not self._has_usable_entry(self.OIDC_USERNAME_FIELD):
            logger.warning("OIDC_USERNAME_FIELD is empty; no OIDC login or bearer-token authentication will be able to resolve a username.")
        if not self._has_usable_entry(self.OIDC_DISPLAY_NAME_FIELD):
            logger.warning("OIDC_DISPLAY_NAME_FIELD is empty; no OIDC login will be able to resolve a display name.")

    def _resolve_workspace_rules_max_permission(self) -> None:
        """Normalise WORKSPACE_RULES_MAX_PERMISSION, and warn when it lets rules grant MANAGE.

        MANAGE on a workspace is enough to update or delete it and to grant MANAGE onward, so a rule
        at that level hands the directory — whoever can create a matching group name — control of a
        tenant. An unrecognised value (NO_PERMISSIONS included) is treated as READ rather than the
        default: a typo in a ceiling must not raise it.
        """
        value = str(self.WORKSPACE_RULES_MAX_PERMISSION or "").strip().upper()
        if value not in ("READ", "USE", "EDIT", "MANAGE"):
            logger.warning("WORKSPACE_RULES_MAX_PERMISSION must be READ, USE, EDIT or MANAGE; treating the unrecognised value as READ.")
            value = "READ"
        self.WORKSPACE_RULES_MAX_PERMISSION = value
        if value == "MANAGE":
            logger.warning(
                "WORKSPACE_RULES_MAX_PERMISSION=MANAGE lets workspace group rules grant MANAGE, which can update or delete a workspace "
                "and grant MANAGE onward. Anyone who can create a group whose name matches such a rule gains that. Prefer EDIT."
            )

    def _warn_if_workspace_rules_auto_create(self) -> None:
        """Warn at startup that a matching group name can now bring a workspace into being."""
        if self.WORKSPACE_RULES_AUTO_CREATE and not self.MLFLOW_ENABLE_WORKSPACES:
            logger.warning("WORKSPACE_RULES_AUTO_CREATE has no effect without MLFLOW_ENABLE_WORKSPACES.")
        elif self.WORKSPACE_RULES_AUTO_CREATE and self.MLFLOW_ENABLE_WORKSPACES:
            logger.warning(
                "WORKSPACE_RULES_AUTO_CREATE is on: anyone who can create a group matching an enforcing workspace group rule "
                "can create its workspace (at most %d per arrival, WORKSPACE_RULES_AUTO_CREATE_LIMIT). Keep rule patterns narrow.",
                self.WORKSPACE_RULES_AUTO_CREATE_LIMIT,
            )

    def _resolve_workspace_creation_permission(self) -> None:
        """Normalise OIDC_WORKSPACE_CREATION_PERMISSION to EDIT or MANAGE.

        EDIT lets workspace members create resources without the workspace-level rights MANAGE
        carries (update or delete the workspace, grant access onward). An unrecognised value is
        treated as MANAGE: a typo in a creation threshold must not lower it.
        """
        raw = str(self.OIDC_WORKSPACE_CREATION_PERMISSION or "")
        value = raw.strip().upper()
        if value not in ("EDIT", "MANAGE"):
            # The value is not echoed: configuration can come from a secret provider, and a value set
            # by mistake may be one.
            logger.warning("OIDC_WORKSPACE_CREATION_PERMISSION must be EDIT or MANAGE (got %d characters, not shown); treating it as MANAGE.", len(raw))
            value = "MANAGE"
        self.OIDC_WORKSPACE_CREATION_PERMISSION = value
        if value == "EDIT" and self.MLFLOW_ENABLE_WORKSPACES:
            logger.warning(
                "OIDC_WORKSPACE_CREATION_PERMISSION=EDIT: every workspace EDIT grant also creates resources, and the creator "
                "holds MANAGE on each, which can share it beyond the workspace. That includes EDIT given by workspace group "
                "rules (WORKSPACE_RULES_MAX_PERMISSION, EDIT by default) and by OIDC_WORKSPACE_DEFAULT_PERMISSION."
            )

    def _warn_if_group_name_unusable(self) -> None:
        """Warn at startup when OIDC_GROUP_NAME or OIDC_ADMIN_GROUP_NAME is unusable.

        Both are lists of group names matched against the groups claim to decide
        whether a user may log in (OIDC_GROUP_NAME) or is an admin (OIDC_ADMIN_GROUP_NAME).
        Like OIDC_USERNAME_FIELD/OIDC_DISPLAY_NAME_FIELD above, `OIDC_GROUP_NAME=""`
        resolves to [""] via get_list rather than [] and would otherwise silently
        deny every non-admin user with no signal at startup — a login-time symptom
        (every user rejected as "not in an allowed group") with no config-time warning
        to point an operator at the cause. Warns rather than raises for the same
        reason as _warn_if_username_field_unusable: this is a module-level singleton
        imported by tooling that has nothing to do with OIDC login.
        """
        if not self._has_usable_entry(self.OIDC_GROUP_NAME) and not self._has_usable_entry(self.OIDC_GROUP_NAME_PATTERN):
            logger.warning(
                "OIDC_GROUP_NAME and OIDC_GROUP_NAME_PATTERN are empty; no user will ever be recognized as a member of an allowed group and be able to log in."
            )
        from mlflow_oidc_auth.group_patterns import matches_everything

        # The offending pattern is not echoed: configuration values can come from a secret store,
        # and the operator can find a match-everything entry in their own setting.
        if any(isinstance(p, str) and matches_everything(p) for p in self.OIDC_GROUP_NAME_PATTERN):
            logger.warning(
                "OIDC_GROUP_NAME_PATTERN contains a pattern such as '*', which admits every user whose token carries any group at all. "
                "Prefer a scoped pattern such as 'mlflow-*'."
            )
        if not self._has_usable_entry(self.OIDC_ADMIN_GROUP_NAME):
            logger.warning("OIDC_ADMIN_GROUP_NAME is empty; no user will ever be granted admin access via group membership.")

    def _warn_if_default_permission_is_permissive(self) -> None:
        """Warn when DEFAULT_MLFLOW_PERMISSION is configured to grant access.

        DEFAULT_MLFLOW_PERMISSION decides access when a resource has no user, group, regex
        or group-regex grant. It defaults to NO_PERMISSIONS (since v7.6.0, issue #293); a
        granting value such as MANAGE makes the deployment open by default — every
        authenticated user can read, edit and delete every experiment and model until
        grants exist. That is usually set to keep pre-7.6 behaviour while migrating.

        Warned at startup so the open default stays visible rather than becoming a
        forgotten setting. The counters (get_permission_fallback_counts) show how much
        access is actually coming from the fallback in a running deployment.

        Silent when the deployment is unaffected: a default that grants nothing, or
        workspaces enabled — with workspaces, workspace permissions take the fallback role
        and the global default is not consulted as a resource fallback at all.
        """
        if self.MLFLOW_ENABLE_WORKSPACES:
            return

        from mlflow_oidc_auth.permissions import get_permission

        try:
            default_permission = get_permission(self.DEFAULT_MLFLOW_PERMISSION)
        except Exception:
            return

        if not default_permission.can_read:
            return

        logger.warning(
            f"DEFAULT_MLFLOW_PERMISSION={self.DEFAULT_MLFLOW_PERMISSION} grants access to every resource that has no "
            "explicit permission, so any authenticated user can reach resources nobody granted them. "
            "The shipped default is NO_PERMISSIONS (issue #293). "
            "See docs/permissions.md 'Migrating to deny-by-default' to replace fallback access with explicit grants."
        )

    def _warn_if_resource_creation_restriction_is_inert(self) -> None:
        """Warn when RESTRICT_RESOURCE_CREATION is enabled but cannot deny anything.

        The creation validators require EDIT+ on the resource NAME, resolved from name
        regex and group-regex rules with a workspace fallback. When workspaces are off and
        no regex matches, that resolution lands on DEFAULT_MLFLOW_PERMISSION. It ships as
        NO_PERMISSIONS (since v7.6.0), but when it is set to EDIT or MANAGE, both of which
        grant can_update, enabling the flag denies nothing at all: every user can still create
        every experiment and registered model, exactly as before.

        A flag that silently does nothing is worse than no flag, because operators
        reasonably read "RESTRICT_RESOURCE_CREATION=true" as "creation is restricted" and
        stop looking. This is documented in docs/permissions.md, and the documentation
        evidently was not enough — hence a startup warning (issue #293).

        Warn rather than refuse to start: this combination is not dangerous in itself, and
        refusing would take down running deployments on upgrade over a configuration that
        was already ineffective.
        """
        if not self.RESTRICT_RESOURCE_CREATION or self.MLFLOW_ENABLE_WORKSPACES:
            return

        # Imported here: mlflow_oidc_auth.permissions imports this module, so a top-level
        # import would be circular.
        from mlflow_oidc_auth.permissions import get_permission

        try:
            default_permission = get_permission(self.DEFAULT_MLFLOW_PERMISSION)
        except Exception:
            # An invalid value is reported elsewhere; nothing useful to say here.
            return

        if default_permission.can_update:
            logger.warning(
                f"RESTRICT_RESOURCE_CREATION is enabled but has no effect: workspaces are disabled and "
                f"DEFAULT_MLFLOW_PERMISSION={self.DEFAULT_MLFLOW_PERMISSION} already grants create rights, "
                "so a name matching no regex rule can still be created by anyone. "
                "Set DEFAULT_MLFLOW_PERMISSION below EDIT (e.g. NO_PERMISSIONS) so only regex or "
                "group-regex matches may create, or enable workspaces and use the workspace creation gate."
            )

    def refresh(self) -> None:
        """Reload configuration from all providers.

        Call this method to reload configuration after secret rotation
        or configuration changes.
        """
        config_manager.refresh()
        self.__init__()


config = AppConfig()

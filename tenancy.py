"""
Tenant resolution + scope enforcement.

THE security rule from the architecture doc lives here:
  "The AI client never chooses its tenant. The tenant is derived server-side
   from the validated OAuth token."

Keycloak access tokens carry:
  - `azp` (authorized party) = the OAuth client_id, e.g. "example-project"
  - `scope` = space-separated granted scopes, e.g. "openid kb:read kb:write"

tenants.json maps client_id -> tenant config (Spaces prefix, KB id).
A client_id not present in the map is rejected outright.
"""

import json
import logging
import os
import uuid
from dataclasses import dataclass

from fastmcp.exceptions import ToolError
from fastmcp.server.dependencies import get_access_token

log = logging.getLogger("moontower.tenancy")


@dataclass(frozen=True)
class Tenant:
    slug: str            # e.g. "example-project"
    spaces_prefix: str   # e.g. "example-project/"
    kb_id: str           # DO Knowledge Base UUID for this project


def _load_tenants() -> dict[str, Tenant]:
    path = os.environ.get("TENANTS_FILE", "tenants.json")
    with open(path) as f:
        raw = json.load(f)
    return {
        client_id: Tenant(slug=cfg["slug"],
                          spaces_prefix=cfg["spaces_prefix"],
                          kb_id=cfg["kb_id"])
        for client_id, cfg in raw.items()
    }


_TENANTS: dict[str, Tenant] | None = None


def current_tenant() -> Tenant:
    """Resolve the tenant from the validated access token. Raises if the
    calling client is unknown. Also logs a correlation id per call."""
    global _TENANTS
    if _TENANTS is None:
        _TENANTS = _load_tenants()

    token = get_access_token()  # already signature/iss/aud/exp-verified
    claims = token.claims or {}
    client_id = claims.get("azp") or claims.get("client_id")
    tenant = _TENANTS.get(client_id or "")
    if tenant is None:
        log.warning("rejected unknown client_id=%r", client_id)
        raise ToolError("Unknown client — this project is not registered with the hub.")

    corr = uuid.uuid4().hex[:12]
    log.info("call corr=%s tenant=%s client=%s sub=%s",
             corr, tenant.slug, client_id, claims.get("sub"))
    return tenant


def require_scope(scope: str) -> None:
    """Enforce a kb:* scope from the token's `scope` claim."""
    token = get_access_token()
    granted = set((token.claims or {}).get("scope", "").split())
    if scope not in granted:
        raise ToolError(
            f"This project's credentials do not include the '{scope}' scope."
        )

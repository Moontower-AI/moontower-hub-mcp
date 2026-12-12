"""
Moontower Knowledge Hub — MCP Server
====================================
FastMCP (Streamable HTTP) resource server, OAuth-protected by Keycloak.

Auth model (per architecture doc):
  - Keycloak realm (KEYCLOAK_REALM_URL) is the authorization server.
  - One Keycloak client per project (e.g. `example-project`). The client_id in the
    validated token — NEVER a tool argument — determines the tenant.
  - Scopes gate tools: kb:read / kb:write / kb:delete.
  - Tokens must be audience-bound to this hub (aud check via JWTVerifier).

Run locally:   uvicorn-free — `python server.py` (FastMCP serves Streamable HTTP)
Deploy:        DO App Platform or a droplet behind nginx at https://hub.example.com
"""

import os

from fastmcp import FastMCP
from fastmcp.server.auth import RemoteAuthProvider
from fastmcp.server.auth.providers.jwt import JWTVerifier

from tenancy import current_tenant, require_scope
from storage import SpacesStore, KBRetriever

# ---------------------------------------------------------------------------
# Configuration (env-driven; see .env.example)
# ---------------------------------------------------------------------------
# Required: no deployment-specific defaults live in the repo.
KEYCLOAK_REALM_URL = os.environ["KEYCLOAK_REALM_URL"].rstrip("/")
HUB_PUBLIC_URL = os.environ["HUB_PUBLIC_URL"]
# Must match the audience mapper configured in Keycloak (kb:read scope mapper).
HUB_AUDIENCE = os.environ.get("HUB_AUDIENCE", HUB_PUBLIC_URL)

verifier = JWTVerifier(
    jwks_uri=f"{KEYCLOAK_REALM_URL}/protocol/openid-connect/certs",
    issuer=KEYCLOAK_REALM_URL,
    audience=HUB_AUDIENCE,
)

# RemoteAuthProvider also serves /.well-known/oauth-protected-resource so
# Claude / Codex can discover Keycloak automatically during `mcp login`.
auth = RemoteAuthProvider(
    token_verifier=verifier,
    authorization_servers=[KEYCLOAK_REALM_URL],
    base_url=HUB_PUBLIC_URL,
    resource_name="Moontower Knowledge Hub",
)

mcp = FastMCP("moontower-hub", auth=auth)

store = SpacesStore.from_env()
retriever = KBRetriever.from_env()


# ---------------------------------------------------------------------------
# Tools — read
# ---------------------------------------------------------------------------
@mcp.tool
def search_documents(query: str, doc_type: str | None = None,
                     tags: list[str] | None = None) -> dict:
    """Search the knowledge hub (hybrid retrieval with reranking) for the
    calling project's documents. Returns ranked passages with source doc ids."""
    tenant = current_tenant()
    require_scope("kb:read")
    results = retriever.retrieve(tenant, query)
    # V4 (architecture doc): KB chunk metadata has no doc_type/tags, so
    # filter against the Spaces object metadata (system of record) with one
    # HEAD per unique source doc. A doc whose metadata can't be fetched is
    # dropped rather than leaked past the filter.
    if doc_type or tags:
        meta_cache: dict[str, dict] = {}
        for r in results:
            did = r.get("doc_id")
            if did and did not in meta_cache:
                try:
                    meta_cache[did] = store.meta(tenant, did)
                except Exception:
                    meta_cache[did] = {}
        results = [
            r for r in results
            if (m := meta_cache.get(r.get("doc_id") or "", {}))
            and not m["deleted"]
            and (not doc_type or m["doc_type"] == doc_type)
            and (not tags or set(tags) & set(m["tags"]))
        ]
    return {"tenant": tenant.slug, "query": query, "results": results}


@mcp.tool
def get_document(doc_id: str) -> dict:
    """Fetch a full document by id (tenant-checked)."""
    tenant = current_tenant()
    require_scope("kb:read")
    return store.get(tenant, doc_id)


@mcp.tool
def list_documents(doc_type: str | None = None, tag: str | None = None,
                   limit: int = 100) -> dict:
    """List documents in the calling project's hub, optionally filtered."""
    tenant = current_tenant()
    require_scope("kb:read")
    docs = store.list(tenant, doc_type=doc_type, tag=tag, limit=limit)
    return {"tenant": tenant.slug, "count": len(docs), "documents": docs}


@mcp.tool
def list_tags() -> dict:
    """List all tags in use across the calling project's documents."""
    tenant = current_tenant()
    require_scope("kb:read")
    return {"tenant": tenant.slug, "tags": store.tags(tenant)}


# ---------------------------------------------------------------------------
# Tools — write
# ---------------------------------------------------------------------------
@mcp.tool
def create_document(title: str, body: str, tags: list[str] | None = None,
                    doc_type: str = "note") -> dict:
    """Save a new document to the hub. Deduplicates on content hash.
    The document becomes searchable once KB auto-indexing picks it up."""
    tenant = current_tenant()
    require_scope("kb:write")
    return store.create(tenant, title=title, body=body,
                        tags=tags or [], doc_type=doc_type)


@mcp.tool
def update_document(doc_id: str, body: str) -> dict:
    """Replace a document's body (new object version in Spaces;
    auto-index re-embeds the delta)."""
    tenant = current_tenant()
    require_scope("kb:write")
    return store.update(tenant, doc_id, body)


@mcp.tool
def delete_document(doc_id: str) -> dict:
    """Soft-delete a document (tombstone; excluded from listings and
    expired later by a Spaces lifecycle rule). Requires kb:delete."""
    tenant = current_tenant()
    require_scope("kb:delete")
    return store.soft_delete(tenant, doc_id)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "3100"))
    mcp.run(transport="http", host="0.0.0.0", port=port)

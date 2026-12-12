# Moontower Knowledge Hub — MCP Server

FastMCP resource server for the org knowledge hub. OAuth-protected by the
Keycloak realm at `auth.example.com/realms/your-realm` (already live).
One Keycloak client per project; tenant is derived from the validated token.

## Layout

| File | Purpose |
|---|---|
| `server.py` | FastMCP app, auth wiring, the 7 tools |
| `tenancy.py` | client_id → tenant resolution, scope enforcement |
| `storage.py` | DO Spaces (system of record) + KB retrieval client |
| `tenants.json` | client_id → {slug, spaces_prefix, kb_id} (copy from example) |
| `.env.example` | all required environment variables |

## Local setup

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp tenants.example.json tenants.json   # fill in the real DO KB UUID
cp .env.example .env                   # fill in Spaces keys + DO API token
set -a; source .env; set +a
python server.py                       # serves Streamable HTTP on :3100
```

## Deploy (droplet + nginx)

nginx server block for `hub.example.com` → `proxy_pass http://127.0.0.1:3100;`
(same pattern as your existing apps; Cloudflare handles the cert edge).
Run under systemd:

```ini
[Service]
WorkingDirectory=/opt/moontower-hub
EnvironmentFile=/opt/moontower-hub/.env
ExecStart=/opt/moontower-hub/.venv/bin/python server.py
Restart=always
```

App Platform works too — set the env vars in the app spec and point the
custom domain at it.

## Verify end to end

1. `curl https://hub.example.com/.well-known/oauth-protected-resource`
   → should return JSON pointing at the Keycloak realm.
2. `codex mcp add example-project --url https://hub.example.com/mcp`
   then `codex mcp login example-project` → browser opens Keycloak → sign in with
   the realm user → Codex reports authenticated.
3. In Codex: ask it to call `list_documents` — empty list is success.
4. `create_document` a test note, wait for KB indexing, `search_documents` it.

## Before production (from the architecture doc)

- **V1:** verify the DO KB retrieve endpoint path/payload in `storage.py`
  (`KBRetriever.retrieve`) against current Gradient AI docs, and confirm
  hybrid vector+BM25. If vector-only, add the direct OpenSearch BM25 leg + RRF.
- **V4:** confirm KB metadata filtering; the scaffold filters post-retrieval.
- Cross-tenant leak test: call tools with Project A's token and assert
  Project B's prefix is unreachable.
- `list_documents`/`list_tags` do a HEAD per object — fine at hundreds of
  docs; swap for a manifest index object when the corpus grows.

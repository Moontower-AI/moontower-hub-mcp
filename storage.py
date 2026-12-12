"""
Storage layer:
  - SpacesStore: DO Spaces (S3-compatible) as the system of record.
      Keys: {tenant_prefix}docs/{hash8}-{slug}.md
      Object metadata: tenant, doc-type, source, created-by, tags, title, deleted
  - KBRetriever: calls the tenant's DO Knowledge Base retrieval endpoint.

V1/V2 verification hooks (from the architecture doc) are marked inline.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re

import boto3
import httpx

log = logging.getLogger("moontower.storage")


def _slugify(s: str, max_len: int = 60) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")
    return s[:max_len] or "untitled"


class SpacesStore:
    def __init__(self, bucket: str, region: str, key: str, secret: str):
        self.bucket = bucket
        self.s3 = boto3.client(
            "s3",
            region_name=region,
            endpoint_url=f"https://{region}.digitaloceanspaces.com",
            aws_access_key_id=key,
            aws_secret_access_key=secret,
        )

    @classmethod
    def from_env(cls) -> "SpacesStore":
        return cls(
            bucket=os.environ["SPACES_BUCKET"],
            region=os.environ.get("SPACES_REGION", "nyc3"),
            key=os.environ["SPACES_KEY"],
            secret=os.environ["SPACES_SECRET"],
        )

    # -- helpers ------------------------------------------------------------
    def _key(self, tenant, doc_id: str) -> str:
        # doc_id is the object key relative to the tenant prefix.
        # Reject any attempt to escape the prefix.
        if ".." in doc_id or doc_id.startswith("/"):
            raise ValueError("invalid doc_id")
        return f"{tenant.spaces_prefix}docs/{doc_id}"

    # -- operations ---------------------------------------------------------
    def create(self, tenant, *, title: str, body: str,
               tags: list[str], doc_type: str) -> dict:
        digest = hashlib.sha256(body.encode()).hexdigest()[:8]
        doc_id = f"{digest}-{_slugify(title)}.md"
        key = self._key(tenant, doc_id)

        # Dedupe: identical content hash + slug already stored.
        try:
            self.s3.head_object(Bucket=self.bucket, Key=key)
            return {"doc_id": doc_id, "status": "duplicate",
                    "uri": f"spaces://{self.bucket}/{key}"}
        except self.s3.exceptions.ClientError:
            pass

        self.s3.put_object(
            Bucket=self.bucket, Key=key,
            Body=body.encode(), ContentType="text/markdown",
            Metadata={
                "tenant": tenant.slug, "title": title, "doc-type": doc_type,
                "source": "agent", "tags": ",".join(tags), "deleted": "false",
            },
        )
        return {"doc_id": doc_id, "status": "created",
                "uri": f"spaces://{self.bucket}/{key}",
                "note": "Searchable after KB auto-indexing completes."}

    def meta(self, tenant, doc_id: str) -> dict:
        """Lightweight metadata lookup (HEAD, no body) for search-time
        filtering — KB chunks don't carry doc_type/tags, Spaces does."""
        head = self.s3.head_object(Bucket=self.bucket,
                                   Key=self._key(tenant, doc_id))
        m = head.get("Metadata", {})
        return {
            "doc_type": m.get("doc-type"),
            "tags": [t for t in m.get("tags", "").split(",") if t],
            "deleted": m.get("deleted") == "true",
        }

    def get(self, tenant, doc_id: str) -> dict:
        key = self._key(tenant, doc_id)
        obj = self.s3.get_object(Bucket=self.bucket, Key=key)
        meta = obj.get("Metadata", {})
        if meta.get("deleted") == "true":
            return {"doc_id": doc_id, "status": "deleted"}
        return {
            "doc_id": doc_id,
            "title": meta.get("title"),
            "doc_type": meta.get("doc-type"),
            "tags": [t for t in meta.get("tags", "").split(",") if t],
            "body": obj["Body"].read().decode(),
        }

    def update(self, tenant, doc_id: str, body: str) -> dict:
        key = self._key(tenant, doc_id)
        old = self.s3.get_object(Bucket=self.bucket, Key=key)
        # New version of the same key (bucket versioning keeps history).
        self.s3.put_object(Bucket=self.bucket, Key=key, Body=body.encode(),
                           ContentType="text/markdown",
                           Metadata=old.get("Metadata", {}))
        return {"doc_id": doc_id, "status": "updated"}

    def soft_delete(self, tenant, doc_id: str) -> dict:
        key = self._key(tenant, doc_id)
        old = self.s3.get_object(Bucket=self.bucket, Key=key)
        meta = dict(old.get("Metadata", {}))
        meta["deleted"] = "true"
        self.s3.copy_object(
            Bucket=self.bucket, Key=key,
            CopySource={"Bucket": self.bucket, "Key": key},
            Metadata=meta, MetadataDirective="REPLACE",
        )
        return {"doc_id": doc_id, "status": "tombstoned",
                "note": "Excluded from listings; lifecycle rule expires it."}

    def list(self, tenant, *, doc_type=None, tag=None, limit=100) -> list[dict]:
        prefix = f"{tenant.spaces_prefix}docs/"
        out, token = [], None
        while len(out) < limit:
            kwargs = {"Bucket": self.bucket, "Prefix": prefix, "MaxKeys": 200}
            if token:
                kwargs["ContinuationToken"] = token
            page = self.s3.list_objects_v2(**kwargs)
            for item in page.get("Contents", []):
                head = self.s3.head_object(Bucket=self.bucket, Key=item["Key"])
                meta = head.get("Metadata", {})
                if meta.get("deleted") == "true":
                    continue
                if doc_type and meta.get("doc-type") != doc_type:
                    continue
                doc_tags = [t for t in meta.get("tags", "").split(",") if t]
                if tag and tag not in doc_tags:
                    continue
                out.append({
                    "doc_id": item["Key"].removeprefix(prefix),
                    "title": meta.get("title"),
                    "doc_type": meta.get("doc-type"),
                    "tags": doc_tags,
                    "modified": item["LastModified"].isoformat(),
                })
                if len(out) >= limit:
                    break
            if not page.get("IsTruncated"):
                break
            token = page.get("NextContinuationToken")
        return out

    def tags(self, tenant) -> list[str]:
        seen: set[str] = set()
        for doc in self.list(tenant, limit=1000):
            seen.update(doc["tags"])
        return sorted(seen)


class KBRetriever:
    """Calls the DO Gradient Knowledge Base retrieval endpoint for a tenant.

    !! V1/V2 VERIFICATION REQUIRED (architecture doc) !!
    Calls the DO Gradient KB serving endpoint per tenant:
        POST https://kbaas.do-ai.run/v1/{kb_id}/retrieve
    Auth: Bearer token = the knowledge base access key from the DO Gradient
    console (not necessarily your general DO API token).

    V1 RESOLVED: the retrieve API natively runs hybrid (lexical + semantic)
    retrieval; `alpha` balances the two and `reranking` is requestable.
    """

    def __init__(self, api_base: str, do_token: str):
        self.api_base = api_base.rstrip("/")
        self.client = httpx.Client(
            headers={"Authorization": f"Bearer {do_token}"}, timeout=30
        )

    @classmethod
    def from_env(cls) -> "KBRetriever":
        return cls(
            api_base=os.environ.get("DO_KB_API_BASE", "https://kbaas.do-ai.run/v1"),
            do_token=os.environ["DO_API_TOKEN"],
        )

    def retrieve(self, tenant, query: str, top_k: int = 10) -> list[dict]:
        payload = {
            "query": query,
            "num_results": top_k,
            "alpha": 0.5,                      # lexical/semantic balance
            "reranking": {"enabled": True},    # required quality lever (V5)
        }
        url = f"{self.api_base}/{tenant.kb_id}/retrieve"
        resp = self.client.post(url, json=payload)
        if resp.status_code == 400:
            # Reranking is a KB-LEVEL setting in DO (BGE Reranker v2 M3,
            # enabled in the console); a KB without it rejects the request-
            # level flag with a 400. Degrade loudly rather than failing the
            # whole search — V5 wants reranking, so keep warning until the
            # KB is fixed.
            log.warning(
                "KB %s rejected retrieve (400): %s — retrying WITHOUT "
                "reranking; enable BGE Reranker on this KB in the DO "
                "console to restore result quality (arch doc V5)",
                tenant.kb_id, resp.text[:500],
            )
            payload.pop("reranking")
            resp = self.client.post(url, json=payload)
        if resp.is_error:
            # Surface DO's error body in the logs; raise_for_status alone
            # discards it, which made the original 400 undiagnosable.
            log.error("KB retrieve failed %s %s: %s",
                      resp.status_code, url, resp.text[:500])
        resp.raise_for_status()
        data = resp.json()
        out = []
        for r in data.get("results", []):
            meta = r.get("metadata") or {}
            out.append({
                "text": r.get("text_content"),
                "score": r.get("score"),
                # item_name / file_id identify the source object in Spaces
                "doc_id": meta.get("item_name") or meta.get("file_id"),
                "ingested": meta.get("ingested_timestamp"),
            })
        return out

#!/usr/bin/env python3
"""Storage Management JSON state store with Contents API SHA-CAS and Git Blob read fallback."""
from __future__ import annotations
import base64, binascii, copy, hashlib, json, os, time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

MAX_API_RETRIES = 3
MAX_RATE_LIMIT_WAIT_SECONDS = 60.0
RETRY_BASE_SECONDS = 0.5

DEFAULT_QUEUE_PATH = "automation/task_queue.json"
ALLOWED_STATE_PATHS = {DEFAULT_QUEUE_PATH, "storage/v2/incidents.json", "storage/v2/projections/repository_integrity.json"}
class QueueStoreError(RuntimeError): pass
class ConcurrentUpdate(QueueStoreError): pass
class GitHubAPIError(QueueStoreError): pass

@dataclass(frozen=True)
class QueueSnapshot:
    document: dict[str, Any]
    content_sha: str
    git_blob_sha: str | None = None

def _digest(d):
    return hashlib.sha256(json.dumps(d, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

def _logical_sha(d):
    r = d.get("revision")
    if isinstance(r, bool) or not isinstance(r, int):
        raise ValueError("revision must be int")
    return f"{r}:{_digest(d)}"

class GitHubContentsJsonStore:
    def __init__(self, repository, path=DEFAULT_QUEUE_PATH, *, branch="main", token=None, api_url="https://api.github.com", timeout=20, bootstrap_path=None):
        if not repository or "/" not in repository:
            raise ValueError("repository must be owner/name")
        if path not in ALLOWED_STATE_PATHS:
            raise ValueError("Storage Management path is not allowlisted")
        self.repository, self.path, self.branch = repository, path, branch
        self.token = token if token is not None else os.environ.get("GITHUB_TOKEN", "")
        self.api_url, self.timeout = api_url.rstrip("/"), timeout
        self.bootstrap_path = bootstrap_path or path

    @property
    def contents_endpoint(self):
        return f"{self.api_url}/repos/{self.repository}/contents/{self.path}"

    @property
    def blobs_endpoint(self):
        return f"{self.api_url}/repos/{self.repository}/git/blobs"

    def _request(self, method, url, payload=None):
        if not self.token:
            raise GitHubAPIError("GitHub token required")
        headers = {"Accept": "application/vnd.github+json", "Authorization": f"Bearer {self.token}", "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "shadowrocket-storage-management"}
        data = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
        req = Request(url, data=data, headers=headers, method=method)
        for attempt in range(MAX_API_RETRIES + 1):
            try:
                with urlopen(req, timeout=self.timeout) as resp:
                    raw = resp.read()
                break
            except HTTPError as e:
                if e.code == 409:
                    raise ConcurrentUpdate("conflict") from None
                detail = e.read(2048).decode("utf-8", "replace")
                headers = e.headers or {}
                lowered_detail = detail.lower()
                remaining = headers.get("X-RateLimit-Remaining", "")
                is_rate_limited = (
                    e.code == 429
                    or (
                        e.code == 403
                        and (
                            "rate limit" in lowered_detail
                            or "secondary rate limit" in lowered_detail
                            or "abuse detection" in lowered_detail
                            or str(remaining).strip() == "0"
                        )
                    )
                )
                if is_rate_limited and attempt < MAX_API_RETRIES:
                    delays = []
                    retry_after = headers.get("Retry-After")
                    if retry_after:
                        try:
                            delays.append(max(0.0, float(retry_after)))
                        except (TypeError, ValueError):
                            pass
                    reset_at = headers.get("X-RateLimit-Reset")
                    if reset_at and str(remaining).strip() == "0":
                        try:
                            delays.append(max(0.0, float(reset_at) - time.time()))
                        except (TypeError, ValueError):
                            pass
                    delay = max(delays) if delays else min(
                        8.0, RETRY_BASE_SECONDS * (2 ** attempt)
                    )
                    if delay <= MAX_RATE_LIMIT_WAIT_SECONDS:
                        time.sleep(delay)
                        continue
                    raise GitHubAPIError(
                        f"{method} rate limited (HTTP {e.code}); retry window "
                        f"{delay:.1f}s exceeds bounded wait {MAX_RATE_LIMIT_WAIT_SECONDS}s"
                    ) from None
                raise GitHubAPIError(f"{method} HTTP {e.code} {detail[:300]}") from None
            except (URLError, TimeoutError, OSError) as e:
                raise GitHubAPIError(str(e)) from None
        else:
            raise GitHubAPIError(f"{method} exhausted bounded rate-limit retries") from None
        if not raw:
            raise GitHubAPIError(f"{method} returned an empty HTTP response")
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise GitHubAPIError(f"{method} returned malformed JSON") from None

    @staticmethod
    def _decode_base64_document(encoded, *, source):
        if not isinstance(encoded, str) or not encoded:
            raise QueueStoreError(f"{source} returned empty Base64 content")
        try:
            # GitHub may line-wrap Base64 in Git Blobs API responses; ignore only ASCII whitespace.
            compact = encoded.translate(str.maketrans("", "", " \t\r\n"))
            raw = base64.b64decode(compact.encode("ascii"), validate=True)
            if not raw:
                raise QueueStoreError(f"{source} decoded to an empty document")
            decoded = raw.decode("utf-8")
            document = json.loads(decoded)
        except (UnicodeEncodeError, UnicodeDecodeError, binascii.Error, ValueError, json.JSONDecodeError):
            raise QueueStoreError(f"{source} content is not valid Base64-encoded UTF-8 JSON") from None
        if not isinstance(document, dict):
            raise QueueStoreError(f"{source} JSON root must be an object")
        try:
            _logical_sha(document)
        except (TypeError, ValueError) as e:
            raise QueueStoreError(f"{source} JSON schema invalid: {e}") from None
        return document

    def _read_blob(self, expected_sha):
        if not isinstance(expected_sha, str) or not expected_sha:
            raise QueueStoreError("Contents API omitted the Git blob SHA; refusing an unverifiable read")
        blob = self._request("GET", f"{self.blobs_endpoint}/{expected_sha}")
        if not isinstance(blob, dict):
            raise QueueStoreError("Git Blobs API returned no blob object")
        actual_sha = blob.get("sha")
        if actual_sha != expected_sha:
            raise QueueStoreError(f"Git blob SHA mismatch: expected {expected_sha}, received {actual_sha!r}")
        if blob.get("encoding") != "base64":
            raise QueueStoreError(f"Git Blobs API returned unsupported encoding: {blob.get('encoding')!r}")
        return self._decode_base64_document(blob.get("content"), source="Git Blobs API")

    def _read_remote(self):
        try:
            p = self._request("GET", f"{self.contents_endpoint}?ref={self.branch}")
        except GitHubAPIError as e:
            if "HTTP 404" in str(e):
                return None
            raise
        if not isinstance(p, dict):
            raise QueueStoreError("Contents API returned no file metadata")
        blob_sha = p.get("sha")
        if not isinstance(blob_sha, str) or not blob_sha:
            raise QueueStoreError("Contents API omitted the Git blob SHA; refusing an unverifiable read")
        encoded = p.get("content")
        if p.get("encoding") == "base64" and isinstance(encoded, str) and encoded:
            doc = self._decode_base64_document(encoded, source="Contents API")
        else:
            # GitHub Contents API omits content for files above its 1 MiB threshold.
            # Read the exact immutable Git object, and verify its SHA before parsing.
            doc = self._read_blob(blob_sha)
        return QueueSnapshot(document=doc, content_sha=_logical_sha(doc), git_blob_sha=blob_sha)

    def _write_remote(self, document, *, git_blob_sha, message):
        body = json.dumps(document, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
        payload = {"message": message, "content": base64.b64encode(body.encode()).decode("ascii"), "branch": self.branch}
        if git_blob_sha:
            payload["sha"] = git_blob_sha
        r = self._request("PUT", self.contents_endpoint, payload) or {}
        return ((r.get("content") or {}).get("sha"))

    def read(self):
        remote = self._read_remote()
        if remote is not None:
            return remote
        path = Path(self.bootstrap_path)
        if path.is_file():
            return QueueSnapshot(document=json.loads(path.read_text(encoding="utf-8")), content_sha="")
        empty = {"schema_version": 1, "revision": 0}
        if self.path == DEFAULT_QUEUE_PATH:
            empty.update({"tasks": [], "resource_leases": {}})
        elif self.path == "storage/v2/incidents.json":
            empty.update({"incidents": [], "events": []})
        else:
            empty.update({"latest_snapshot": None})
        return QueueSnapshot(document=empty, content_sha="")

    def _ensure_bootstrap(self):
        s = self.read()
        if s.content_sha:
            return s
        d = copy.deepcopy(s.document)
        d.setdefault("schema_version", 1); d.setdefault("revision", 0)
        if self.path == DEFAULT_QUEUE_PATH:
            d.setdefault("tasks", []); d.setdefault("resource_leases", {})
        elif self.path == "storage/v2/incidents.json":
            d.setdefault("incidents", []); d.setdefault("events", [])
        else:
            d.setdefault("latest_snapshot", None)
        self._write_remote(d, git_blob_sha=None, message=f"chore(storage): bootstrap {self.path}")
        return self.read()

    def _cas(self, document, expected_sha, current):
        if not expected_sha or not current.content_sha or current.content_sha != expected_sha:
            raise ConcurrentUpdate("sha mismatch")
        if document.get("revision") != current.document["revision"] + 1:
            raise ValueError("revision must advance by one")
        cand = _logical_sha(document)
        self._write_remote(document, git_blob_sha=current.git_blob_sha, message=f"chore(storage): update {self.path} revision {document.get('revision')}")
        if self.read().content_sha != cand:
            raise ConcurrentUpdate("lost race")
        return cand

    def compare_and_swap(self, document, expected_sha):
        return self._cas(document, expected_sha, self.read())

    def mutate(self, mutator, *, max_conflicts=5):
        for i in range(max_conflicts + 1):
            s = self._ensure_bootstrap()
            c, r = mutator(copy.deepcopy(s.document))
            if c == s.document:
                return r
            try:
                self._cas(c, s.content_sha, s); return r
            except ConcurrentUpdate:
                if i >= max_conflicts: raise
        raise ConcurrentUpdate("conflict budget exhausted")


# Backward-compatible import name for existing queue runtime callers.
GitHubContentsQueueStore = GitHubContentsJsonStore

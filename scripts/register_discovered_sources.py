#!/usr/bin/env python3
"""Persist every discovered repository and rule-list file as a non-activating registry."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from json_document_store import manifest_path, read_document, write_document
from resource_lease_runtime import assert_resource_lease_from_environment

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "rulesets/source_candidate_registry.json"
REGISTRY_SCHEMA = 1
MAX_REGISTRY_BYTES = 40_000_000
REPOSITORY_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
SENSITIVE_PATH_RE = re.compile(r"(?:porn|adult|nsfw|xxx|sex[-_]?content)", re.I)


def source_id_for(repository: str, url: str) -> str:
    key = repository.casefold() + "\n" + url
    return "src_" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]


def _validate_rule_url(repository: str, value: str) -> tuple[str, str]:
    parsed = urlparse(value)
    if (parsed.scheme != "https" or parsed.hostname != "raw.githubusercontent.com"
            or parsed.username or parsed.password or parsed.port not in (None, 443)
            or parsed.query or parsed.fragment):
        raise ValueError("discovered rule-list URL must be a clean HTTPS raw.githubusercontent.com URL")
    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) < 4 or "/".join(parts[:2]).casefold() != repository.casefold():
        raise ValueError("discovered rule-list URL does not belong to its repository")
    if SENSITIVE_PATH_RE.search(parsed.path):
        raise ValueError("sensitive rule-list paths are excluded from the candidate registry")
    return parsed.path, Path(parts[-1]).suffix.lower().lstrip(".")


def build_registry(existing: dict, discovery: dict, provenance: dict, now: str) -> dict:
    if not isinstance(existing, dict):
        raise ValueError("existing source candidate registry must be an object")
    if existing and existing.get("schema_version") != REGISTRY_SCHEMA:
        raise ValueError("existing source candidate registry schema is unsupported")
    # Keep a stable append order across repository and source-file records.
    # Existing v1 registries receive sequence numbers once, in their stored order;
    # every newly discovered record is then assigned a larger sequence.
    used_sequences = set()
    next_sequence = 0
    repositories = {}
    for raw_item in existing.get("repositories", []):
        if not isinstance(raw_item, dict) or not raw_item.get("repository"):
            continue
        item = dict(raw_item)
        sequence = int(item.get("_registry_sequence", next_sequence))
        if sequence < 0 or sequence in used_sequences:
            raise ValueError("source registry record sequence is invalid or duplicated")
        item["_registry_sequence"] = sequence
        used_sequences.add(sequence)
        next_sequence = max(next_sequence, sequence + 1)
        repositories[str(item["repository"]).casefold()] = item
    source_files = {}
    for raw_item in existing.get("source_files", []):
        if not isinstance(raw_item, dict) or not raw_item.get("source_id"):
            continue
        item = dict(raw_item)
        sequence = int(item.get("_registry_sequence", next_sequence))
        if sequence < 0 or sequence in used_sequences:
            raise ValueError("source registry record sequence is invalid or duplicated")
        item["_registry_sequence"] = sequence
        used_sequences.add(sequence)
        next_sequence = max(next_sequence, sequence + 1)
        source_files[str(item["source_id"])] = item
    run_id = str(provenance.get("workflow_run_id", ""))
    if not run_id.isdigit():
        raise ValueError("discovery provenance must contain a numeric workflow run ID")
    if not re.fullmatch(r"[0-9a-f]{40}", str(provenance.get("workflow_head_sha", ""))):
        raise ValueError("discovery provenance must contain a full workflow head SHA")
    artifact_sha = str(provenance.get("artifact_sha256", ""))
    if not re.fullmatch(r"[0-9a-f]{64}", artifact_sha):
        raise ValueError("discovery provenance must contain an artifact SHA-256 digest")

    for item in repositories.values():
        item["present_in_latest_discovery_inventory"] = False
    for item in source_files.values():
        item["present_in_latest_discovery_inventory"] = False

    candidates = discovery.get("candidates")
    if not isinstance(candidates, list):
        raise ValueError("discovery artifact candidates must be an array")
    for candidate in candidates:
        if not isinstance(candidate, dict):
            raise ValueError("discovery candidates must be objects")
        repository = str(candidate.get("repository", "")).strip()
        if not REPOSITORY_RE.fullmatch(repository):
            raise ValueError("discovered repository identity is invalid")
        repo_key = repository.casefold()
        old_repo = repositories.get(repo_key, {})
        is_new_repository = not bool(old_repo)
        repository_sequence = next_sequence if is_new_repository else int(old_repo["_registry_sequence"])
        if is_new_repository:
            next_sequence += 1
        is_new_run = old_repo.get("last_seen_run_id") != run_id
        discovered_at = str(candidate.get("discovered_at") or now)
        urls = candidate.get("rule_list_urls", [])
        if not isinstance(urls, list):
            raise ValueError("rule_list_urls must be an array")
        unique_urls = sorted(set(str(url) for url in urls))
        ids = []
        for url in unique_urls:
            path, extension = _validate_rule_url(repository, url)
            source_id = source_id_for(repository, url)
            ids.append(source_id)
            old_source = source_files.get(source_id, {})
            is_new_source = not bool(old_source)
            source_sequence = next_sequence if is_new_source else int(old_source["_registry_sequence"])
            if is_new_source:
                next_sequence += 1
            source_new_run = old_source.get("last_seen_run_id") != run_id
            methods = []
            if url in candidate.get("readme_rule_list_urls", []):
                methods.append("readme_link")
            if url in candidate.get("seeded_source_urls", []):
                methods.append("curated_seed")
            if not methods:
                methods.append("repository_tree")
            source_files[source_id] = {
                **old_source,
                "source_id": source_id,
                "_registry_sequence": source_sequence,
                "source_type": "policy_rule_list_candidate",
                "repository": repository,
                "publisher": repository,
                "url": url,
                "path": path,
                "format_hint": extension,
                "default_branch": str(candidate.get("default_branch") or "main"),
                "discovery_methods": sorted(set(methods)),
                "policy_classification": None,
                "activation_status": "NOT_ACTIVATED",
                "assessment_status": old_source.get("assessment_status", "PENDING"),
                "first_seen_at": old_source.get("first_seen_at", discovered_at),
                "last_seen_at": now if source_new_run else old_source.get("last_seen_at", now),
                "first_seen_run_id": old_source.get("first_seen_run_id", run_id),
                "last_seen_run_id": run_id if source_new_run else old_source.get("last_seen_run_id", run_id),
                "present_in_latest_discovery_inventory": True,
            }

        old_ids = old_repo.get("source_ids", [])
        if not isinstance(old_ids, list):
            old_ids = []
        merged_ids = sorted(set(old_ids) | set(ids))
        repo_record = {
            **old_repo,
            "repository": repository,
            "_registry_sequence": repository_sequence,
            "html_url": str(candidate.get("html_url") or ("https://github.com/" + repository)),
            "description": str(candidate.get("description") or "")[:1000],
            "default_branch": str(candidate.get("default_branch") or "main"),
            "updated_at": candidate.get("updated_at"),
            "pushed_at": candidate.get("pushed_at"),
            "stars": max(0, int(candidate.get("stars") or 0)),
            "archived": bool(candidate.get("archived", False)),
            "fork": bool(candidate.get("fork", False)),
            "license": candidate.get("license"),
            "readme_sha256": candidate.get("readme_sha256"),
            "tree_scan_status": str(candidate.get("tree_scan_status") or "not_scanned"),
            "tree_scanned_at": candidate.get("tree_scanned_at"),
            "search_queries": sorted(set(old_repo.get("search_queries", [])) | set(candidate.get("search_queries", []))),
            "source_ids": merged_ids,
            "rule_list_url_count": len(merged_ids),
            "discovery_status": (
                "RULE_FILES_DISCOVERED" if ids else
                "AWAITING_TREE_SCAN" if candidate.get("tree_scan_status") in {None, "error", "truncated"} else
                "NO_SUPPORTED_RULE_FILES_FOUND"
            ),
            "first_seen_at": old_repo.get("first_seen_at", discovered_at),
            "last_seen_at": now if is_new_run else old_repo.get("last_seen_at", now),
            "first_seen_run_id": old_repo.get("first_seen_run_id", run_id),
            "last_seen_run_id": run_id if is_new_run else old_repo.get("last_seen_run_id", run_id),
            "present_in_latest_discovery_inventory": True,
        }
        repositories[repo_key] = repo_record

    previous_latest = existing.get("latest_discovery", {})
    same_run = previous_latest.get("workflow_run_id") == run_id
    latest = previous_latest if same_run else {
        **provenance,
        "recorded_at": now,
        "mode": provenance.get("mode", "independent"),
    }
    ordered_repositories = sorted(repositories.values(), key=lambda x: x["repository"].casefold())
    ordered_sources = sorted(source_files.values(), key=lambda x: (x["repository"].casefold(), x["url"]))
    fingerprint_payload = [item["source_id"] for item in ordered_sources]
    fingerprint = hashlib.sha256(
        json.dumps(fingerprint_payload, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return {
        "schema_version": REGISTRY_SCHEMA,
        "registry_type": "discovered_source_candidates_non_activating",
        "updated_at": existing.get("updated_at", now) if same_run else now,
        "latest_discovery": latest,
        "repository_count": len(ordered_repositories),
        "source_file_count": len(ordered_sources),
        "pending_assessment_count": sum(1 for item in ordered_sources if item.get("assessment_status") in {"PENDING", "FETCH_ERROR"}),
        "discovery_fingerprint": fingerprint,
        "latest_assessment": existing.get("latest_assessment"),
        "repositories": ordered_repositories,
        "source_files": ordered_sources,
        "policy_boundary": (
            "This is a discovery registration ledger only. It does not assign DIRECT/PROXY/REJECT, "
            "does not activate sources, and does not replace source assessment or rule-level review. "
            "External-intelligence observations are excluded from policy rule-source records."
        ),
    }




def merge_assessment_results(registry: dict, runtime: dict, now: str, run_id: str) -> dict:
    """Persist verified assessment state alongside each discovered source-file record.

    Only hashes, parser/policy metadata and truncated domain fingerprints are stored;
    raw domain names and untrusted source payloads never enter this registry.
    """
    if not isinstance(registry, dict) or not isinstance(runtime, dict):
        raise ValueError("source registry and assessment runtime must be objects")
    records = registry.get("source_files")
    assessments = runtime.get("assessments")
    if not isinstance(records, list) or not isinstance(assessments, list):
        raise ValueError("source registry files and runtime assessments must be arrays")
    by_url = {}
    for record in records:
        if not isinstance(record, dict) or not isinstance(record.get("url"), str):
            raise ValueError("source registry contains a malformed source-file record")
        if record["url"] in by_url:
            raise ValueError("source registry contains duplicate source URLs")
        by_url[record["url"]] = record

    parser_types = {
        "domain-only", "adblock-domain-rules", "shadowrocket-domain-rules",
        "quantumult-domain-rules",
    }
    persisted_fields = (
        "url", "repository", "sha256", "bytes", "substantive_lines",
        "parser_candidate", "parser_version", "clash_yaml_rule_lines",
        "exact_domain_count", "suffix_domain_count", "adblock_domain_count",
        "domain_only_count", "leading_dot_domain_count", "domain_fingerprints",
        "duplicate_domain_lines", "domain_keyword_rules_ignored",
        "ip_asn_rules_ignored", "explicit_action_counts", "readme_policy_claims",
        "policy_candidate", "policy_evidence", "assessed_at", "drift",
    )
    merged = 0
    for item in assessments:
        if not isinstance(item, dict) or not isinstance(item.get("url"), str):
            raise ValueError("runtime assessment contains a malformed source URL")
        record = by_url.get(item["url"])
        if record is None:
            raise ValueError("assessment URL is absent from the discovered source registry: " + item["url"])
        attempt_at = str(item.get("assessed_at") or now)
        if item.get("error"):
            record["last_assessment_attempt"] = {
                "at": attempt_at,
                "status": "FETCH_ERROR",
                "error": str(item["error"])[:500],
            }
            if not isinstance(record.get("assessment"), dict):
                record["assessment_status"] = "FETCH_ERROR"
            continue

        digest = item.get("sha256")
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("successful assessment is missing a full content SHA-256")
        parser = item.get("parser_candidate")
        fingerprints = item.get("domain_fingerprints", [])
        if not isinstance(fingerprints, list) or len(fingerprints) != len(set(fingerprints)):
            raise ValueError("assessment domain fingerprints must be a unique array")
        if any(not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{32}", value) for value in fingerprints):
            raise ValueError("assessment contains an invalid domain fingerprint")
        domain_count = sum(int(item.get(key, 0) or 0) for key in (
            "exact_domain_count", "suffix_domain_count",
            "adblock_domain_count", "domain_only_count",
        ))
        if parser in parser_types and domain_count > 0 and not fingerprints:
            raise ValueError("supported parser assessment is missing domain fingerprints")

        saved = {key: item[key] for key in persisted_fields if key in item}
        saved["domain_fingerprints"] = list(fingerprints)
        saved["url"] = item["url"]
        saved["assessed_at"] = attempt_at
        record["assessment"] = saved
        record["assessment_status"] = "ASSESSED"
        record["last_assessment_attempt"] = {
            "at": attempt_at,
            "status": "ASSESSED",
            "sha256": digest,
        }
        merged += 1

    latest = {
        "workflow_run_id": str(run_id),
        "updated_at": now,
        "assessed_this_run_count": len(assessments),
        "persisted_success_count": merged,
        "next_cursor_url": runtime.get("next_cursor_url"),
        "batch_id": runtime.get("batch_id"),
        "candidate_url_count": runtime.get("candidate_url_count"),
    }
    if not str(run_id).isdigit():
        raise ValueError("assessment registry update requires a numeric workflow run ID")
    registry["latest_assessment"] = latest
    registry["pending_assessment_count"] = sum(
        1 for record in records
        if record.get("assessment_status") in {"PENDING", "FETCH_ERROR"}
    )
    registry["updated_at"] = now
    registry["policy_boundary"] = (
        "This is a discovery and non-activating assessment evidence registry. It stores "
        "content hashes, parser/policy metadata and truncated domain fingerprints only; "
        "it does not activate sources, authorize routing policy or replace rule-level review."
    )
    return registry


def load_assessment_runtime() -> dict:
    """Load the current run's assessment output from its isolated workspace."""
    supplied_root = os.environ.get("AUTOMATION_SOURCE_ASSESSMENT_ROOT", "").strip()
    if supplied_root:
        root = Path(supplied_root).resolve()
        runner_temp = Path(os.environ.get("RUNNER_TEMP", "/tmp")).resolve()
        if not root.is_relative_to(runner_temp) or root == runner_temp:
            raise ValueError("verified Assessment artifact root must remain beneath RUNNER_TEMP")
        path = root / "data/source_assessments_runtime.json"
        if not path.exists() and not path.with_name(path.name + ".manifest.json").exists():
            raise FileNotFoundError("verified Assessment artifact is missing runtime assessment output")
        return read_document(path, "assessments", {"assessments": []})
    path = ROOT / "data/source_assessments_runtime.json"
    if not path.exists() and not path.with_name(path.name + ".manifest.json").exists():
        return {"assessments": []}
    return read_document(path, "assessments", {"assessments": []})

def decode_registry_storage(payload: dict) -> dict:
    """Read schema-v1 inline JSON or schema-v2 typed JSONL-shard storage."""
    if payload.get("schema_version") != 2 or payload.get("storage_format") != "typed-jsonl-shards-v1":
        return payload
    records = payload.get("records", [])
    if not isinstance(records, list):
        raise ValueError("sharded source registry records must be an array")
    repositories, source_files = [], []
    for record in records:
        if not isinstance(record, dict):
            raise ValueError("sharded source registry record must be an object")
        item = dict(record)
        kind = item.pop("record_type", "")
        if kind == "repository":
            repositories.append(item)
        elif kind == "source_file":
            source_files.append(item)
        else:
            raise ValueError("sharded source registry contains an unknown record type")
    result = {key: value for key, value in payload.items() if key != "records"}
    result.pop("storage_format", None)
    result.pop("record_count", None)
    result["schema_version"] = REGISTRY_SCHEMA
    # The logical v1 shape has canonical per-type ordering. Keep that public
    # shape stable after decoding; the hidden sequence remains on each record
    # and encode_registry_storage() uses it to preserve global append order.
    repositories.sort(key=lambda item: str(item.get("repository", "")).casefold())
    source_files.sort(key=lambda item: (
        str(item.get("repository", "")).casefold(), str(item.get("url", ""))
    ))
    result["repositories"] = repositories
    result["source_files"] = source_files
    return result


def encode_registry_storage(registry: dict) -> dict:
    """Convert the stable v1 logical shape to one typed, checksummed shard collection."""
    ordered_records = []
    for kind, items in (
        ("repository", registry.get("repositories", [])),
        ("source_file", registry.get("source_files", [])),
    ):
        for item in items:
            if "_registry_sequence" not in item:
                raise ValueError("source registry record is missing its append sequence")
            ordered_records.append((int(item["_registry_sequence"]), {"record_type": kind, **item}))
    ordered_records.sort(key=lambda entry: entry[0])
    sequences = [sequence for sequence, _ in ordered_records]
    if len(sequences) != len(set(sequences)):
        raise ValueError("source registry record sequences must be unique")
    records = [record for _, record in ordered_records]
    metadata = {key: value for key, value in registry.items()
                if key not in {"repositories", "source_files", "schema_version"}}
    return {
        **metadata,
        "schema_version": 2,
        "storage_format": "typed-jsonl-shards-v1",
        "record_count": len(records),
        "records": records,
    }

def persist_registry(
    logical_registry: dict, *, output: Path = OUTPUT, lease_required: bool = True
) -> dict:
    """Persist the registry as multiple independently bounded 40 MB shards."""
    if lease_required:
        assert_resource_lease_from_environment("rulesets/source_candidate_registry.json")
    payload = encode_registry_storage(logical_registry)
    storage = write_document(
        output, payload, "records", lease_required=lease_required,
        force_sharded=True, max_file_bytes=MAX_REGISTRY_BYTES,
        # The 40 MB ceiling applies to the final gzip file stored in GitHub.
        # Allow bounded decompression headroom so compressible registries can
        # fill the physical shard instead of rolling over at 35 MB raw.
        shard_target_bytes=MAX_REGISTRY_BYTES,
        compress_shards=True,
        max_uncompressed_file_bytes=MAX_REGISTRY_BYTES * 4,
    )
    if read_document(output, "records") != payload:
        raise ValueError("source candidate registry read-after-write verification failed")
    return storage


def load_discovery() -> tuple[dict, dict]:
    supplied_root = os.environ.get("AUTOMATION_SOURCE_DISCOVERY_ROOT", "").strip()
    if supplied_root:
        root = Path(supplied_root).resolve()
        runner_temp = Path(os.environ.get("RUNNER_TEMP", "/tmp")).resolve()
        if not root.is_relative_to(runner_temp) or root == runner_temp:
            raise ValueError("verified Discovery artifact root must remain beneath RUNNER_TEMP")
        path = root / "sources/discovered_sources.json"
        if not path.exists() and not path.with_name(path.name + ".manifest.json").exists():
            raise FileNotFoundError("verified Discovery artifact is missing discovered_sources.json")
        discovery = read_document(path, "candidates", {"candidates": []})
        producer = discovery.get("producer")
        if not isinstance(producer, dict):
            raise ValueError("independent Discovery artifact is missing producer provenance")
        run_id = str(producer.get("workflow_run_id", ""))
        head_sha = str(producer.get("workflow_head_sha", ""))
        if (producer.get("workflow_name") != "Shadowrocket Source Discovery (Watchdog)"
                or run_id != os.environ.get("AUTOMATION_SOURCE_DISCOVERY_RUN_ID", "")
                or not re.fullmatch(r"[0-9a-f]{40}", head_sha)):
            raise ValueError("Discovery artifact provenance does not match the verified predecessor")
        artifact_sha = os.environ.get("AUTOMATION_SOURCE_DISCOVERY_SHA256", "")
        if not re.fullmatch(r"[0-9a-f]{64}", artifact_sha):
            raise ValueError("verified Discovery artifact digest is missing")
        return discovery, {
            "workflow_name": producer["workflow_name"],
            "workflow_run_id": run_id,
            "workflow_head_sha": head_sha,
            "artifact_sha256": artifact_sha,
            "mode": "independent",
        }

    current_root = os.environ.get("AUTOMATION_CURRENT_SOURCE_DISCOVERY_ROOT", "").strip()
    if current_root:
        root = Path(current_root).resolve()
        runner_temp = Path(os.environ.get("RUNNER_TEMP", "/tmp")).resolve()
        if not root.is_relative_to(runner_temp) or root == runner_temp:
            raise ValueError("current monolithic Discovery snapshot must remain beneath RUNNER_TEMP")
        path = root / "sources/discovered_sources.json"
        if not path.exists() and not path.with_name(path.name + ".manifest.json").exists():
            raise FileNotFoundError("current monolithic Discovery snapshot is missing discovered_sources.json")
    else:
        path = ROOT / "sources/discovered_sources.json"
    discovery = read_document(path, "candidates", {"candidates": []})
    canonical = json.dumps(discovery, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    artifact_sha = hashlib.sha256(canonical).hexdigest()
    override_run_id = os.environ.get("AUTOMATION_SOURCE_DISCOVERY_RUN_ID", "").strip()
    override_head_sha = os.environ.get("AUTOMATION_SOURCE_DISCOVERY_HEAD_SHA", "").strip()
    override_workflow = os.environ.get("AUTOMATION_SOURCE_DISCOVERY_WORKFLOW_NAME", "").strip()
    override_sha = os.environ.get("AUTOMATION_SOURCE_DISCOVERY_SHA256", "").strip()
    if any((override_run_id, override_head_sha, override_workflow, override_sha)):
        if (not override_run_id.isdigit()
                or not re.fullmatch(r"[0-9a-f]{40}", override_head_sha)
                or override_workflow != "Shadowrocket Deterministic Domain Audit (User Config Baseline)"
                or not re.fullmatch(r"[0-9a-f]{64}", override_sha)
                or artifact_sha != override_sha):
            raise ValueError("reused Discovery snapshot provenance or logical artifact SHA-256 is invalid")
        return discovery, {
            "workflow_name": override_workflow,
            "workflow_run_id": override_run_id,
            "workflow_head_sha": override_head_sha,
            "artifact_sha256": artifact_sha,
            "mode": "reused_snapshot",
        }
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    head_sha = os.environ.get("GITHUB_SHA", "")
    if not run_id.isdigit() or not re.fullmatch(r"[0-9a-f]{40}", head_sha):
        raise ValueError("monolithic discovery fallback requires the current workflow run identity")
    return discovery, {
        "workflow_name": os.environ.get("GITHUB_WORKFLOW", "monolithic-fallback"),
        "workflow_run_id": run_id,
        "workflow_head_sha": head_sha,
        "artifact_sha256": artifact_sha,
        "mode": "monolithic_fallback",
    }


def restore_prior_discovery_snapshot(
    manifest_file: Path = ROOT / "rulesets/source_candidate_registry.json.manifest.json",
    *,
    repo: str | None = None,
    runner_temp: Path | None = None,
    github_env: Path | None = None,
    github_output: Path | None = None,
    run_command=None,
) -> bool:
    """Restore only the exact, successful Discovery snapshot named by the registry manifest.

    Missing/expired artifacts are a normal cache miss: the caller must run fresh
    Discovery. Any downloaded content is staged under RUNNER_TEMP and verified
    against the manifest's canonical logical-document SHA-256 before use.
    """
    runner_temp = Path(runner_temp or os.environ.get("RUNNER_TEMP", "/tmp")).resolve()
    github_env = Path(github_env or os.environ.get("GITHUB_ENV", "")) if (github_env or os.environ.get("GITHUB_ENV")) else None
    github_output = Path(github_output or os.environ.get("GITHUB_OUTPUT", "")) if (github_output or os.environ.get("GITHUB_OUTPUT")) else None
    repo = repo or os.environ.get("REPO", "").strip()

    def write_output(value: bool) -> None:
        if github_output is not None:
            github_output.parent.mkdir(parents=True, exist_ok=True)
            with github_output.open("a", encoding="utf-8") as stream:
                stream.write(f"restored={'true' if value else 'false'}\\n")

    def write_env(values: dict[str, str]) -> None:
        if github_env is None:
            raise ValueError("GITHUB_ENV is unavailable for Discovery snapshot handoff")
        github_env.parent.mkdir(parents=True, exist_ok=True)
        with github_env.open("a", encoding="utf-8") as stream:
            for key, value in values.items():
                if "\\n" in value or "\\r" in value:
                    raise ValueError("Discovery snapshot provenance contains a newline")
                stream.write(f"{key}={value}\\n")

    download_root = runner_temp / "source-discovery-download"
    restored_root = runner_temp / "source-discovery-restored"
    try:
        if not repo or "/" not in repo or not runner_temp.is_dir():
            raise ValueError("repository or RUNNER_TEMP is unavailable")
        manifest = json.loads(Path(manifest_file).read_text(encoding="utf-8"))
        metadata = manifest.get("metadata") if isinstance(manifest, dict) else None
        latest = metadata.get("latest_discovery") if isinstance(metadata, dict) else None
        if not isinstance(latest, dict):
            raise ValueError("registry manifest has no latest Discovery provenance")
        run_id = str(latest.get("workflow_run_id", ""))
        workflow_name = str(latest.get("workflow_name", ""))
        head_sha = str(latest.get("workflow_head_sha", ""))
        artifact_sha = str(latest.get("artifact_sha256", ""))
        discovery_fingerprint = str(metadata.get("discovery_fingerprint", ""))
        if (not run_id.isdigit()
                or workflow_name != "Shadowrocket Deterministic Domain Audit (User Config Baseline)"
                or not re.fullmatch(r"[0-9a-f]{40}", head_sha)
                or not re.fullmatch(r"[0-9a-f]{64}", artifact_sha)
                or not re.fullmatch(r"[0-9a-f]{64}", discovery_fingerprint)
                or latest.get("mode") not in {"monolithic_fallback", "reused_snapshot"}):
            raise ValueError("latest Discovery provenance is outside the approved workflow contract")

        runner = run_command or subprocess.run
        run_info_result = runner(
            ["gh", "api", f"repos/{repo}/actions/runs/{run_id}"],
            check=True, capture_output=True, text=True,
        )
        run_info = json.loads(run_info_result.stdout)
        if (run_info.get("path") != ".github/workflows/auto_sync.yml"
                or run_info.get("name") != workflow_name
                or run_info.get("head_sha") != head_sha
                or run_info.get("status") != "completed"
                or run_info.get("conclusion") != "success"):
            raise ValueError("the exact Discovery producer run is not a successful matching Auto Sync run")

        shutil.rmtree(download_root, ignore_errors=True)
        shutil.rmtree(restored_root, ignore_errors=True)
        download_root.mkdir(parents=True, exist_ok=True)
        runner(
            ["gh", "run", "download", run_id, "--repo", repo,
             "--name", "source-discovery-input", "--dir", str(download_root)],
            check=True, capture_output=True, text=True,
        )
        candidates = [p for p in download_root.rglob("discovered_sources.json")
                      if p.is_file() and not p.is_symlink()]
        if len(candidates) != 1:
            raise ValueError("Discovery artifact must contain exactly one discovered_sources.json")
        source_file = candidates[0]
        source_parent = source_file.parent
        destination = restored_root / "sources"
        destination.mkdir(parents=True, exist_ok=True)
        copied = 0
        for item in source_parent.iterdir():
            if not item.name.startswith("discovered_sources.json"):
                continue
            if item.is_symlink() or not (item.is_file() or item.is_dir()):
                raise ValueError("Discovery artifact contains an unsupported storage entry")
            target = destination / item.name
            if item.is_dir():
                shutil.copytree(item, target)
            else:
                shutil.copy2(item, target)
            copied += 1
        if copied == 0:
            raise ValueError("Discovery artifact did not contain a complete document and storage manifest")

        restored_file = destination / "discovered_sources.json"
        discovery = read_document(restored_file, "candidates", {"candidates": []})
        candidates_data = discovery.get("candidates")
        if not isinstance(candidates_data, list) or not candidates_data:
            raise ValueError("restored Discovery snapshot has no candidate records")
        canonical = json.dumps(discovery, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        actual_sha = hashlib.sha256(canonical).hexdigest()
        if actual_sha != artifact_sha:
            raise ValueError("restored Discovery snapshot logical SHA-256 does not match the registry manifest")

        write_env({
            "AUTOMATION_CURRENT_SOURCE_DISCOVERY_ROOT": str(restored_root),
            "AUTOMATION_PREDECESSOR_ARTIFACT_ROOT": str(restored_root),
            "AUTOMATION_SOURCE_DISCOVERY_RUN_ID": run_id,
            "AUTOMATION_SOURCE_DISCOVERY_HEAD_SHA": head_sha,
            "AUTOMATION_SOURCE_DISCOVERY_WORKFLOW_NAME": workflow_name,
            "AUTOMATION_SOURCE_DISCOVERY_SHA256": artifact_sha,
        })
        write_output(True)
        print(f"Restored exact Discovery snapshot from successful Auto Sync run {run_id}; SHA-256 verified.")
        return True
    except Exception as exc:
        shutil.rmtree(restored_root, ignore_errors=True)
        write_output(False)
        print(f"Verified Discovery snapshot unavailable; fresh Discovery will run: {exc}")
        return False
    finally:
        shutil.rmtree(download_root, ignore_errors=True)


def main() -> int:
    try:
        discovery, provenance = load_discovery()
        if manifest_path(OUTPUT).exists():
            stored = read_document(OUTPUT, "records", {"records": []})
        elif OUTPUT.exists():
            stored = json.loads(OUTPUT.read_text(encoding="utf-8"))
        else:
            stored = {}
        existing = decode_registry_storage(stored)
        now = datetime.now(timezone.utc).isoformat()
        logical_registry = build_registry(existing, discovery, provenance, now)
        assessment_runtime = load_assessment_runtime()
        assessment_items = assessment_runtime.get("assessments")
        require_assessment_merge = os.environ.get("AUTOMATION_REQUIRE_ASSESSMENT_MERGE") == "1"
        if require_assessment_merge and (
            not isinstance(assessment_items, list) or not assessment_items
        ):
            raise ValueError("verified current-run assessment runtime is missing; refusing to publish an empty assessment registry")
        if assessment_items:
            logical_registry = merge_assessment_results(
                logical_registry, assessment_runtime, now, os.environ.get("GITHUB_RUN_ID", "")
            )
            if require_assessment_merge:
                expected_successes = sum(
                    1 for item in assessment_items
                    if isinstance(item, dict) and not item.get("error")
                )
                latest = logical_registry.get("latest_assessment", {})
                if (latest.get("workflow_run_id") != os.environ.get("GITHUB_RUN_ID", "")
                        or latest.get("assessed_this_run_count") != len(assessment_items)
                        or latest.get("persisted_success_count") != expected_successes):
                    raise ValueError("durable source registry did not merge every successful current-run assessment")
        storage = persist_registry(logical_registry)
        print(json.dumps({
            "registered_repositories": logical_registry["repository_count"],
            "registered_rule_list_files": logical_registry["source_file_count"],
            "pending_assessment": logical_registry["pending_assessment_count"],
            "discovery_run_id": provenance["workflow_run_id"],
            "activated": 0,
            "output": "rulesets/source_candidate_registry.json",
            "storage": storage["storage"],
            "shard_count": storage["shards"],
            "stored_bytes": storage["bytes"],
            "stored_total_bytes": storage["total_bytes"],
            "max_shard_bytes": MAX_REGISTRY_BYTES,
        }, sort_keys=True))
        return 0
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        import sys
        print("SOURCE CANDIDATE REGISTRY BLOCKED: " + str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--restore-discovery-snapshot":
        restore_prior_discovery_snapshot()
        raise SystemExit(0)
    raise SystemExit(main())

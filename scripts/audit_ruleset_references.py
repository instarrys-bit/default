#!/usr/bin/env python3
"""Read-only consistency audit for RULE-SET references in the user config."""
from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "modules" / "uu.conf"
RULESETS = ROOT / "rulesets"
MANIFEST = RULESETS / "manifest.json"
REPORT_JSON = ROOT / "reports" / "ruleset-reference-audit.json"
REPORT_MD = ROOT / "reports" / "ruleset-reference-audit.md"
EXPECTED_REPO_PATH = "/instarrys-bit/default/main/rulesets/"
POLICY_BY_FILE = {"direct.list": "DIRECT", "proxy.list": "PROXY", "reject.list": "REJECT"}
DOMAIN_LINE = re.compile(r"^(DOMAIN|DOMAIN-SUFFIX),([A-Za-z0-9.-]+)$", re.IGNORECASE)
DOMAIN_RE = re.compile(
    r"^(?=.{1,253}$)(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)(?:\.(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?))+$"
)

REQUIRED_RULESET_PAIRS = {
    ("reject.list", "REJECT"),
    ("proxy.list", "PROXY"),
    ("direct.list", "DIRECT"),
}
# Structural anchors only. Descriptive Layer comment headings are optional.
STRUCTURAL_ANCHORS = {
    "geoip_cn_rule": "GEOIP,CN,DIRECT",
    "final_rule": "FINAL,PROXY",
}


def inspect_rule_layout(config_text: str, observed: list[dict]) -> tuple[dict, list[str]]:
    """Validate managed RULE-SET placement relative to GEOIP/FINAL structural anchors.

    Comment headings such as "# === Layer N:" are not structural requirements.
    Real user configs (modules/uu.conf) do not carry those headings; requiring them
    caused every production run to fail the audit job and skip publish.
    """
    lines = config_text.splitlines()
    positions: dict[str, int] = {}
    errors: list[str] = []

    for key, marker in STRUCTURAL_ANCHORS.items():
        matches = [
            index + 1
            for index, raw in enumerate(lines)
            if raw.strip().upper() == marker.upper()
        ]
        if len(matches) != 1:
            errors.append(
                f"structural anchor {key!r} ({marker!r}) must appear exactly once; found {len(matches)}"
            )
        else:
            positions[key] = matches[0]

    observed_sorted = sorted(observed, key=lambda x: x["line"])
    observed_order = [(item["file"], item["policy"]) for item in observed_sorted]
    if len(observed_order) != 3 or set(observed_order) != REQUIRED_RULESET_PAIRS:
        errors.append(
            "external RULE-SET references must contain each managed file/policy pair exactly once; "
            f"observed={observed_order}"
        )

    if "geoip_cn_rule" in positions and "final_rule" in positions and len(observed_sorted) == 3:
        last_ruleset_line = max(item["line"] for item in observed_sorted)
        if last_ruleset_line >= positions["geoip_cn_rule"]:
            errors.append(
                "all managed RULE-SET references must appear before GEOIP,CN,DIRECT "
                f"(last RULE-SET line {last_ruleset_line}, GEOIP line {positions['geoip_cn_rule']})"
            )
        if positions["geoip_cn_rule"] >= positions["final_rule"]:
            errors.append(
                "GEOIP,CN,DIRECT must appear before FINAL,PROXY "
                f"(GEOIP line {positions['geoip_cn_rule']}, FINAL line {positions['final_rule']})"
            )

    layout = {
        "expected_ruleset_order": "authoritative order from modules/uu.conf",
        "observed_ruleset_order": [f"{file}:{policy}" for file, policy in observed_order],
        "marker_lines": positions,
        "passed": not errors,
        "layout_policy": "structural_anchors_only",
    }
    return layout, errors


def extract_rule_set_references(config_text: str) -> list[dict]:
    refs, in_rules = [], False
    for line_no, raw in enumerate(config_text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            in_rules = line[1:-1].strip().lower() == "rule"
            continue
        if not in_rules or not line.upper().startswith("RULE-SET,"):
            continue
        fields = [part.strip() for part in line.split(",")]
        if len(fields) < 3:
            refs.append({"line": line_no, "raw": line, "error": "RULE-SET requires URL and policy"})
        else:
            refs.append(
                {
                    "line": line_no,
                    "url": fields[1],
                    "policy": fields[2].upper(),
                    "raw": line,
                }
            )
    return refs


def inspect(config_text: str, manifest: dict, ruleset_dir: Path = RULESETS) -> dict:
    refs = extract_rule_set_references(config_text)
    errors, observed, seen_urls, seen_files = [], [], set(), set()
    for ref in refs:
        if "error" in ref:
            errors.append(f"line {ref['line']}: {ref['error']}")
            continue
        url = urlparse(ref["url"])
        filename = url.path.rsplit("/", 1)[-1].lower()
        expected_policy = POLICY_BY_FILE.get(filename)
        if url.scheme != "https" or url.netloc.lower() != "raw.githubusercontent.com":
            errors.append(f"line {ref['line']}: RULE-SET host must be raw.githubusercontent.com")
        if not url.path.startswith(EXPECTED_REPO_PATH):
            errors.append(
                f"line {ref['line']}: RULE-SET path is outside this repository's rulesets directory"
            )
        if expected_policy is None:
            errors.append(f"line {ref['line']}: unknown managed ruleset filename {filename!r}")
        elif ref["policy"] != expected_policy:
            errors.append(
                f"line {ref['line']}: {filename} is paired with {ref['policy']}, expected {expected_policy}"
            )
        if ref["url"] in seen_urls:
            errors.append(f"line {ref['line']}: duplicate RULE-SET URL")
        if filename in seen_files:
            errors.append(f"line {ref['line']}: duplicate RULE-SET file reference")
        seen_urls.add(ref["url"])
        seen_files.add(filename)
        observed.append(
            {
                "line": ref["line"],
                "url": ref["url"],
                "file": filename,
                "policy": ref["policy"],
            }
        )

    layout, layout_errors = inspect_rule_layout(config_text, observed)
    errors.extend(layout_errors)

    expected_files = set(POLICY_BY_FILE)
    if seen_files != expected_files:
        errors.append(
            f"configured RULE-SET files differ: missing={sorted(expected_files - seen_files)}, "
            f"extra={sorted(seen_files - expected_files)}"
        )
    if {str(x).lower() for x in manifest.get("outputs", [])} != expected_files:
        errors.append("manifest outputs do not match the three managed RULE-SET files")

    file_stats = {}
    domain_owners = {}
    for filename, policy in POLICY_BY_FILE.items():
        path = ruleset_dir / filename
        if not path.is_file():
            errors.append(f"missing generated ruleset file: {filename}")
            continue
        lines = [x.strip() for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
        entries = []
        for raw in lines:
            m = DOMAIN_LINE.fullmatch(raw)
            if not m:
                continue
            kind, domain = m.group(1).upper(), m.group(2).lower()
            entry = {"kind": kind, "domain": domain, "policy": policy, "file": filename}
            entries.append(entry)
            domain_owners.setdefault((kind, domain), []).append(policy)
        file_stats[filename] = {
            "line_count": len(lines),
            "policy": policy,
            "domain_entry_count": len(entries),
        }

    cross_file_duplicates = []
    cross_policy_conflicts = []
    cross_policy_scope_overlaps = []
    entries = []
    for filename, policy in POLICY_BY_FILE.items():
        path = ruleset_dir / filename
        if not path.is_file():
            continue
        for raw in path.read_text(encoding="utf-8").splitlines():
            raw = raw.strip()
            m = DOMAIN_LINE.fullmatch(raw)
            if not m:
                continue
            entries.append(
                {
                    "kind": m.group(1).upper(),
                    "domain": m.group(2).lower(),
                    "policy": policy,
                    "file": filename,
                }
            )

    for key, policies in sorted(domain_owners.items()):
        if len(policies) > 1:
            cross_file_duplicates.append(
                {"kind": key[0], "domain": key[1], "policies": policies}
            )

    def intersects(left, right):
        a, b = left["domain"], right["domain"]
        if left["kind"] == "DOMAIN" and right["kind"] == "DOMAIN":
            return a == b
        if left["kind"] == "DOMAIN":
            return a == b or a.endswith("." + b)
        if right["kind"] == "DOMAIN":
            return b == a or b.endswith("." + a)
        return a == b or a.endswith("." + b) or b.endswith("." + a)

    for i, left in enumerate(entries):
        for right in entries[i + 1 :]:
            if left["policy"] == right["policy"] or not intersects(left, right):
                continue
            overlap = {"left": left, "right": right}
            same_scope = left["kind"] == right["kind"] and left["domain"] == right["domain"]
            if same_scope:
                if overlap not in cross_policy_conflicts:
                    cross_policy_conflicts.append(overlap)
            elif overlap not in cross_policy_scope_overlaps:
                cross_policy_scope_overlaps.append(overlap)

    for item in cross_file_duplicates:
        if len(set(item["policies"])) == 1:
            errors.append(
                "cross-file duplicate domain scope under the same policy: "
                + item["kind"]
                + ","
                + item["domain"]
            )
    for item in cross_policy_conflicts:
        errors.append(
            "the same domain scope is assigned to multiple policies: "
            + item["left"]["kind"]
            + ","
            + item["left"]["domain"]
            + " ("
            + item["left"]["policy"]
            + " vs "
            + item["right"]["policy"]
            + "); no winner is selected"
        )

    return {
        "schema_version": 2,
        "config_path": "modules/uu.conf",
        "config_rule_set_reference_count": len(refs),
        "references": observed,
        "managed_output_files": sorted(expected_files),
        "file_stats": file_stats,
        "cross_file_duplicates": cross_file_duplicates,
        "cross_policy_conflicts": cross_policy_conflicts,
        "cross_policy_scope_overlaps": cross_policy_scope_overlaps,
        "layout": layout,
        "errors": errors,
        "passed": not errors,
        "scope": (
            "read-only; validates DOMAIN and DOMAIN-SUFFIX scope duplicates and intersections "
            "without resolving rule order or policy winners; does not edit config, DNS, MITM, or "
            "RULE-SET references"
        ),
    }


def main() -> int:
    report = inspect(
        CONFIG.read_text(encoding="utf-8-sig"),
        json.loads(MANIFEST.read_text(encoding="utf-8")),
    )
    REPORT_JSON.parent.mkdir(parents=True, exist_ok=True)
    REPORT_JSON.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    lines = [
        "# RULE-SET reference audit",
        "",
        "- Config authority: modules/uu.conf",
        f"- RULE-SET references: {report['config_rule_set_reference_count']}",
        f"- Result: {'PASS' if report['passed'] else 'FAIL'}",
        f"- External RULE-SET order: {' -> '.join(item.split(':', 1)[1] for item in report['layout']['observed_ruleset_order'])}",
        f"- Placement audit: {'PASS' if report['layout']['passed'] else 'FAIL'}",
        "",
        "## References",
        "",
    ]
    lines += [f"- line {x['line']}: {x['file']} -> {x['policy']}" for x in report["references"]]
    lines += ["", "## Generated file counts", ""]
    lines += [
        f"- {name}: {stats['line_count']} lines; policy {stats['policy']}"
        for name, stats in sorted(report["file_stats"].items())
    ]
    lines += ["", "## Cross-file duplicates", ""]
    lines += [
        "- " + x["domain"] + ": " + ", ".join(x["policies"])
        for x in report["cross_file_duplicates"]
    ] or ["- None"]
    lines += ["", "## Cross-policy scope overlaps (no winner selected)", ""]
    lines += [
        f"- {x['left']['kind']},{x['left']['domain']} ({x['left']['policy']}) intersects "
        f"{x['right']['kind']},{x['right']['domain']} ({x['right']['policy']})"
        for x in report["cross_policy_scope_overlaps"]
    ] or ["- None"]
    lines += ["", "## Findings", ""]
    lines += [f"- {x}" for x in report["errors"]] or ["- No inconsistencies detected."]
    lines += ["", "Read-only audit; no config or RULE-SET references were changed.", ""]
    REPORT_MD.write_text("\n".join(lines), encoding="utf-8")
    print(
        json.dumps(
            {
                "passed": report["passed"],
                "reference_count": report["config_rule_set_reference_count"],
                "layout": report["layout"],
                "errors": report["errors"],
            },
            ensure_ascii=False,
        )
    )
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

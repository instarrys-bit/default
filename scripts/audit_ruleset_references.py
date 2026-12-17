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
DOMAIN_RE = re.compile(r"^(?=.{1,253}$)(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)(?:\.(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?))+$" )


REQUIRED_RULESET_PAIRS = {
    ("reject.list", "REJECT"),
    ("proxy.list", "PROXY"),
    ("direct.list", "DIRECT"),
}
# Structural anchors only. Descriptive Layer 2-5 / 5E / 5F comment headings are
# optional documentation and must not block production against the real uu.conf.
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
            index + 1 for index, raw in enumerate(lines)
            if raw.strip().upper() == marker.upper()
        ]
        if len(matches) != 1:
            errors.append(f"structural anchor {key!r} ({marker!r}) must appear exactly once; found {len(matches)}")
        else:
            positions[key] = matches[0]

    observed_sorted = sorted(observed, key=lambda x: x["line"])
    observed_order = [(item["file"], item["policy"]) for item in observed_sorted]
    if len(observed_order) != 3 or set(observed_order) != REQUIRED_RULESET_PAIRS:
        errors.append(
            "external RULE-SET references must contain each managed file/policy pair exactly once; "
            f"observed={observed_order}"
        )

    # All three RULE-SET lines must appear before GEOIP and FINAL when anchors exist.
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
            refs.append({"line": line_no, "url": fields[1], "policy": fields[2].upper(), "raw": line})
    return refs

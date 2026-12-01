import tempfile
import unittest
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from shadowrocket_ini import section_blocks, section_lines
from domain_rule_engine import load_domain_rules
from deterministic_review import parse_skip_proxy as review_parse_skip_proxy, special_rule_lines
from audit_ruleset_config_overlap import all_rule_lines, parse_skip_proxy as audit_parse_skip_proxy


CONFIG = """[General]
# This comment mentions [Rule] but is not a section header.
skip-proxy = localhost, *.example.cn
[Rule]
DOMAIN,first.example.com,DIRECT
; another comment mentioning [Rule]
[Host]
127.0.0.1 localhost
# [Rule] in a comment must not create another block
[Rule]
DOMAIN-SUFFIX,second.example.com,PROXY
DOMAIN-KEYWORD,third,REJECT
[Host]
127.0.0.2 example.local
"""


class ShadowrocketIniSectionTests(unittest.TestCase):
    def test_section_blocks_ignore_comment_text_and_keep_multiple_real_sections(self):
        blocks = section_blocks(CONFIG, "Rule")
        self.assertEqual(len(blocks), 2)
        self.assertEqual(blocks[0][0], 4)
        self.assertEqual(blocks[1][0], 10)

    def test_repository_user_config_parses_without_mutation(self):
        rules, conditional, ignored = load_domain_rules(ROOT / "modules/uu.conf")
        self.assertGreater(len(rules), 0)
        self.assertIsInstance(conditional, list)
        self.assertIsInstance(ignored, list)

    def test_general_section_is_unique_despite_rule_mentions_in_comments(self):
        lines = section_lines(CONFIG, "General", unique=True)
        self.assertEqual(
            [raw.strip() for _, raw in lines if raw.strip().startswith("skip-proxy")],
            ["skip-proxy = localhost, *.example.cn"],
        )

    def test_domain_rule_engine_merges_repeated_rule_sections_with_original_line_numbers(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "uu.conf"
            path.write_text(CONFIG, encoding="utf-8")
            rules, conditional, ignored = load_domain_rules(path)
        self.assertEqual([(item.domain, item.policy, item.line) for item in rules], [
            ("first.example.com", "DIRECT", 5),
            ("second.example.com", "PROXY", 11),
        ])
        self.assertEqual(conditional, [])
        self.assertEqual(ignored, [])

    def test_all_config_auditors_parse_the_real_general_section_consistently(self):
        config = (ROOT / "modules/uu.conf").read_text(encoding="utf-8")
        self.assertEqual(
            review_parse_skip_proxy(config),
            audit_parse_skip_proxy(config),
        )

    def test_deterministic_review_skip_proxy_uses_shared_parser(self):
        self.assertEqual(
            review_parse_skip_proxy(CONFIG),
            ["localhost", "*.example.cn"],
        )

    def test_deterministic_review_special_rules_collect_all_rule_sections(self):
        self.assertEqual(
            special_rule_lines(CONFIG),
            ("DOMAIN-KEYWORD,third,REJECT",),
        )

    def test_ruleset_overlap_parser_uses_shared_parser_for_skip_proxy_and_rules(self):
        self.assertEqual(
            audit_parse_skip_proxy(CONFIG),
            ["localhost", "*.example.cn"],
        )
        self.assertEqual(
            all_rule_lines(CONFIG),
            [
                (5, "DOMAIN,first.example.com,DIRECT"),
                (11, "DOMAIN-SUFFIX,second.example.com,PROXY"),
                (12, "DOMAIN-KEYWORD,third,REJECT"),
            ],
        )

    def test_duplicate_real_general_sections_are_rejected(self):
        config = "[General]\nskip-proxy = localhost\n[Rule]\n[General]\nskip-proxy = example.com\n"
        with self.assertRaisesRegex(ValueError, "expected one real"):
            audit_parse_skip_proxy(config)
        with self.assertRaisesRegex(SystemExit, "expected one real"):
            review_parse_skip_proxy(config)


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""
Tests for tools/check_submission.py (and the image URL parsing it shares
with tools/issue_to_scripts.py).

Usage:
    uv run tools/test_check_submission.py
    python3 -m unittest tools/test_check_submission.py
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from check_submission import MARKER, check, render, suggest_names  # noqa: E402
from issue_to_scripts import extract_image_urls  # noqa: E402

SCRIPTS = [
    {
        "name": "Existing Widget",
        "category": "Telemetry & Widgets",
        "description": "Already in the gallery.",
        "infourl": "https://github.com/example/existing",
        "images": ["ASSETS/existing/screenshot-1.png"],
        "tags": ["widget", "color"],
        "added": "2026-01-01",
    }
]
CATEGORIES = {"Telemetry & Widgets", "Radio Tools"}
TAGS = {"widget", "color", "telemetry"}

FIELDS = ["App Name", "Category", "New Category", "Description", "Info URL",
          "Image URLs", "Tags", "Additional Tags"]


def body(**values: str) -> str:
    """An issue form body; unspecified fields are '_No response_'."""
    parts = []
    for field in FIELDS:
        key = field.replace(" ", "_").lower()
        parts.append(f"### {field}\n\n{values.get(key, '_No response_')}\n")
    return "\n".join(parts)


GOOD = dict(
    app_name="New Widget",
    category="Telemetry & Widgets",
    description="Shows things on the screen.",
    info_url="https://github.com/example/new",
    image_urls="https://example.com/shot.png",
    tags="- [x] widget\n- [ ] color",
)


def run(title: str, issue_body: str) -> dict:
    return check(title, issue_body, [dict(e) for e in SCRIPTS], CATEGORIES, TAGS)


class TestImageUrls(unittest.TestCase):
    def test_html_img_tag_has_no_trailing_quote(self):
        text = '<img width="480" alt="x" src="https://github.com/user-attachments/assets/abc-123" />'
        self.assertEqual(extract_image_urls(text), ["https://github.com/user-attachments/assets/abc-123"])

    def test_markdown_and_bare_urls(self):
        text = "![img](https://example.com/a.png)\nhttps://example.com/b.png"
        self.assertEqual(extract_image_urls(text), ["https://example.com/a.png", "https://example.com/b.png"])


class TestCheck(unittest.TestCase):
    def test_not_a_submission(self):
        self.assertIsNone(run("Something is broken", "### What happened\n\nIt broke."))

    def test_good_insert_passes(self):
        r = run("[Lua App Submission] New Widget", body(**GOOD))
        self.assertEqual(r["mode"], "insert")
        self.assertFalse(r["guessed"])
        self.assertEqual(r["errors"], [])
        self.assertEqual(r["entry"]["name"], "New Widget")
        self.assertEqual(r["entry"]["images"], ["https://example.com/shot.png"])

    def test_insert_reports_every_problem_at_once(self):
        r = run("[Lua App Submission] X", body(app_name="X", info_url="ftp://nope"))
        text = " ".join(r["errors"])
        for needle in ("Category", "Description", "Info URL", "Tags"):
            self.assertIn(needle, text)
        self.assertEqual(len(r["errors"]), 4)
        self.assertIsNone(r["entry"])

    def test_insert_duplicate_name(self):
        r = run("[Lua App Submission] existing widget", body(**{**GOOD, "app_name": "existing widget"}))
        self.assertEqual(len(r["errors"]), 1)
        self.assertIn("already in the gallery", r["errors"][0])

    def test_insert_warnings_and_notes(self):
        r = run("[Lua App Submission] New Widget", body(**{
            **GOOD,
            "image_urls": "_No response_",
            "description": "x" * 700,
            "info_url": "https://github.com/example/existing",
            "new_category": "Brand New",
            "additional_tags": "Sparkly",
        }))
        self.assertEqual(r["errors"], [])
        warnings = " ".join(r["warnings"])
        self.assertIn("No screenshots", warnings)
        self.assertIn("700 characters", warnings)
        self.assertIn("Existing Widget", warnings)  # same Info URL
        notes = " ".join(r["notes"])
        self.assertIn("Brand New", notes)
        self.assertIn("`sparkly`", notes)

    def test_patch_changes(self):
        r = run("[Lua App Update] Existing Widget",
                "### App Name\n\nExisting Widget\n\n### Description\n\nBetter words.\n")
        self.assertEqual(r["mode"], "patch")
        self.assertEqual(r["errors"], [])
        self.assertEqual(r["changes"], ["description"])

    def test_patch_noop_is_an_error(self):
        r = run("[Lua App Update] Existing Widget",
                "### App Name\n\nExisting Widget\n\n### Description\n\nAlready in the gallery.\n")
        self.assertEqual(len(r["errors"]), 1)
        self.assertIn("wouldn't change anything", r["errors"][0])

    def test_patch_unknown_name(self):
        r = run("[Lua App Update] Nope", "### App Name\n\nNope\n\n### Description\n\nNew.\n")
        self.assertEqual(len(r["errors"]), 1)
        self.assertIn("no gallery entry named **Nope**", r["errors"][0])
        self.assertIn("use the add form", r["errors"][0])

    def test_patch_unknown_name_suggests_close_match(self):
        for typo in ("Existing Widgit", "existing"):
            r = run("[Lua App Update] x", f"### App Name\n\n{typo}\n\n### Description\n\nNew.\n")
            self.assertIn("Did you mean **Existing Widget**?", r["errors"][0])

    def test_suggest_names_by_shared_word(self):
        # Issue #103: an update for "dsm fwdprg" meant "Spektrum DSM Tools".
        # Only names count, so an entry merely describing DSM isn't suggested,
        # and generic words like "tools" don't match everything.
        scripts = [
            {"name": "Spektrum DSM Tools", "description": "DSM Forward Programming."},
            {"name": "Multi Protocol Module Tools", "description": "Includes DSM forward programming."},
            {"name": "Log Viewer Tools", "description": "Logs."},
        ]
        self.assertEqual(suggest_names("dsm fwdprg", scripts), ["Spektrum DSM Tools"])
        self.assertEqual(suggest_names("fancy tools", scripts), [])

    def test_mode_guessed_without_title_prefix(self):
        r = run("my widget", body(**GOOD))
        self.assertEqual((r["mode"], r["guessed"]), ("insert", True))
        r = run("fix", "### App Name\n\nExisting Widget\n\n### Description\n\nBetter words.\n")
        self.assertEqual((r["mode"], r["guessed"]), ("patch", True))


class TestRender(unittest.TestCase):
    def test_pass_and_fail_headers(self):
        ok = render(run("[Lua App Submission] New Widget", body(**GOOD)))
        self.assertTrue(ok.startswith(MARKER))
        self.assertIn("✅", ok)
        self.assertIn("add-to-gallery", ok)
        bad = render(run("[Lua App Submission] X", body(app_name="X")))
        self.assertIn("❌", bad)
        self.assertNotIn("Preview of the gallery entry", bad)

    def test_user_text_cannot_ping_or_break_out_of_fence(self):
        r = run("[Lua App Submission] @someone", body(**{
            **GOOD, "app_name": "Existing Widget", "description": "has ``` fence",
        }))
        out = render(r)
        self.assertNotIn("@Existing", out)
        r = run("[Lua App Submission] New Widget", body(**{**GOOD, "description": "has ```` fence"}))
        out = render(r)
        self.assertIn("`````json", out)  # fence longer than the 4 backticks inside


if __name__ == "__main__":
    unittest.main()

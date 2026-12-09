#!/usr/bin/env python3
"""
Dry-run a gallery submission issue and report what would happen.

Runs the same parsing as tools/issue_to_scripts.py (which the
`add-to-gallery` / `update-in-gallery` labels trigger) against a copy of
scripts.json, without writing anything, and renders a Markdown report for a
sticky issue comment: whether the submission is ready for a maintainer, the
problems the submitter needs to fix, softer suggestions, and a preview of the
resulting scripts.json entry.

Used by .github/workflows/submission-check.yml on every issue open/edit.

Usage:
    uv run tools/check_submission.py --issue-body <path> --issue-title "<title>" \\
        --scripts-json scripts.json --output report.md

Exit codes:
    0  report written (whatever the verdict), or the issue isn't a submission
       (no report written; the output file is left absent)
    2  file I/O error
"""

import argparse
import difflib
import json
import re
import sys
from pathlib import Path

from issue_to_scripts import (
    _is_empty,
    build_category,
    build_insert_entry,
    build_tags,
    do_insert,
    do_patch,
    extract_image_urls,
    parse_issue_body,
)
from validate_scripts import validate

MARKER = "<!-- submission-check-bot -->"
INSERT_PREFIX = "[Lua App Submission]"
PATCH_PREFIX = "[Lua App Update]"
# Soft limit: longer descriptions get clipped visually on gallery cards.
LONG_DESCRIPTION = 600
# Fixed date for the preview, so editing an issue on a different day doesn't
# churn the comment. The real date is stamped when the PR is created.
PREVIEW_DATE = "YYYY-MM-DD"


def detect_mode(title: str, sections: dict[str, str], scripts: list) -> tuple[str, bool]:
    """
    Return (mode, guessed). Mode comes from the template's title prefix; if
    the submitter edited that away, guess from whether App Name already
    exists in scripts.json.
    """
    stripped = title.strip()
    if stripped.startswith(INSERT_PREFIX):
        return "insert", False
    if stripped.startswith(PATCH_PREFIX):
        return "patch", False
    name = sections.get("App Name", "").strip().lower()
    exists = any(e.get("name", "").lower() == name for e in scripts)
    return ("patch" if exists else "insert"), True


def insert_problems(sections: dict[str, str], scripts: list) -> list[str]:
    """
    Every reason a new submission would be rejected, in form order, worded
    for the submitter. build_insert_entry() stops at the first problem, which
    would make people fix and re-save once per mistake.
    """
    problems = []
    name = sections.get("App Name", "").strip()
    if _is_empty(name):
        problems.append("**App Name** is empty.")
    elif any(e.get("name", "").lower() == name.lower() for e in scripts):
        problems.append(
            f"An entry named **{name}** is already in the gallery. If this is the same script, use the "
            "update form instead; if it's a different one, give it a distinct name."
        )
    if build_category(sections) is None:
        problems.append("No **Category** chosen: pick one from the list, or fill in **New Category**.")
    if _is_empty(sections.get("Description", "").strip()):
        problems.append("**Description** is empty.")
    infourl = sections.get("Info URL", "").strip()
    if _is_empty(infourl):
        problems.append("**Info URL** is empty: link to the project page or repository.")
    elif not infourl.startswith(("http://", "https://")):
        problems.append("**Info URL** must start with `http://` or `https://`.")
    raw_images = sections.get("Image URLs", "")
    if not _is_empty(raw_images) and not extract_image_urls(raw_images):
        problems.append("**Image URLs** has text but no `http://` or `https://` image links in it.")
    if not build_tags(sections):
        problems.append("No **Tags** chosen: tick at least one, or add some under **Additional Tags**.")
    return problems


# Words too common in gallery names to say anything about which entry is meant.
GENERIC_WORDS = {"lua", "app", "apps", "widget", "widgets", "script", "scripts", "tool", "tools",
                 "the", "and", "for", "with", "edgetx"}


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) >= 3 and w not in GENERIC_WORDS}


def suggest_names(name: str, scripts: list, limit: int = 3) -> list[str]:
    """Gallery names the submitter may have meant, best guesses first."""
    names = [e.get("name", "") for e in scripts]
    by_lower = {n.lower(): n for n in names}
    query = name.lower()
    # Fuzzy-match with generic words removed, so "my cool widget" doesn't
    # look like every "... Widget" in the gallery.
    def core(text: str) -> str:
        return " ".join(w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in GENERIC_WORDS)
    by_core = {core(n): n for n in by_lower if core(n)}
    close = [by_core[c] for c in difflib.get_close_matches(core(name), list(by_core), n=limit, cutoff=0.6)]
    if query in by_lower and query not in close:
        close.insert(0, query)
    # A partial name, e.g. "Lipo" for "Lipo Nanny".
    close += [n for n in by_lower if query in n and n not in close]
    # A shared distinctive word, e.g. "dsm fwdprg" for "Spektrum DSM Tools".
    wanted = _words(name)
    if wanted:
        shared = sorted(
            ((len(wanted & _words(n)), n) for n in by_lower if n not in close),
            key=lambda pair: -pair[0],
        )
        close += [n for count, n in shared if count]
    return [by_lower[n] for n in close[:limit]]


def not_found_message(name: str, scripts: list) -> str:
    """Update for a name that isn't in the gallery: suggest close matches."""
    close = suggest_names(name, scripts)
    msg = (f"There's no gallery entry named **{name}**. **App Name** must match the existing entry's name "
           "(case doesn't matter).")
    if close:
        msg += " Did you mean " + " or ".join(f"**{c}**" for c in close) + "?"
    else:
        msg += " If it isn't in the gallery yet, use the add form instead."
    return msg


def load_vocab(schema_path: Path) -> tuple[set[str], set[str]]:
    """Known categories and tags, from scripts.schema.json's examples."""
    try:
        props = json.loads(schema_path.read_text(encoding="utf-8"))["items"]["properties"]
        return set(props["category"]["examples"]), set(props["tags"]["items"]["examples"])
    except (OSError, KeyError, TypeError, json.JSONDecodeError):
        return set(), set()


def check(title: str, body: str, scripts: list, categories: set[str], tags: set[str]) -> dict | None:
    """
    Dry-run the submission. Returns None if the issue isn't a gallery
    submission, else a dict with mode, guessed, name, errors, warnings,
    notes, entry (the resulting entry or None) and changes (patch only).
    """
    sections = parse_issue_body(body)
    if "App Name" not in sections:
        return None

    mode, guessed = detect_mode(title, sections, scripts)
    errors: list[str] = []
    warnings: list[str] = []
    notes: list[str] = []
    entry = None
    changes: list[str] = []

    if mode == "insert":
        errors += insert_problems(sections, scripts)
    if not errors:
        # The real parser has the final say, so anything insert_problems()
        # misses still surfaces here.
        try:
            if mode == "insert":
                entry = build_insert_entry(sections, PREVIEW_DATE)
                do_insert(scripts, entry)
            else:
                _, entry = do_patch(scripts, sections, PREVIEW_DATE)
        except ValueError as e:
            entry = None
            name = sections.get("App Name", "").strip()
            if mode == "patch" and name and str(e).startswith("No entry named"):
                errors.append(not_found_message(name, scripts))
            else:
                errors.append(str(e))

    if entry is not None:
        # validate() checks the entry on its own; do_insert/do_patch already
        # covered name clashes against scripts.json. The placeholder date
        # isn't a real date, so leave it out of validation.
        dated = {k: v for k, v in entry.items() if v != PREVIEW_DATE}
        v_errors, v_warnings = validate([dated])
        errors += [re.sub(r"^Entry 0: ", "", m) for m in v_errors]
        warnings += [re.sub(r"^Entry 0: ", "", m) for m in v_warnings
                     if "'images'" not in m]  # reported below, with advice

        if mode == "patch":
            original = next(e for e in scripts if e.get("name", "").lower() == entry["name"].lower())
            changes = [k for k in entry if k != "updated" and entry.get(k) != original.get(k)]
            if not changes:
                errors.append(
                    "This update wouldn't change anything: every field you filled in already "
                    "matches the gallery. Fill in only the fields you want to change."
                )

        if not entry.get("images"):
            warnings.append(
                "No screenshots. Entries with screenshots get far more attention in the gallery: "
                "drag one or more images into **Image URLs**."
            )

        desc = entry.get("description", "")
        if len(desc) > LONG_DESCRIPTION:
            warnings.append(
                f"The description is {len(desc)} characters; gallery cards read best under "
                f"{LONG_DESCRIPTION}. Consider trimming it and leaving the detail to your project page."
            )

        if categories and entry.get("category") not in categories:
            notes.append(f"**{entry.get('category')}** is a new category; a maintainer will confirm it's needed.")

        new_tags = [t for t in entry.get("tags", []) if tags and t not in tags]
        if new_tags:
            notes.append("New tag(s) that will be added to the gallery: "
                         + ", ".join(f"`{t}`" for t in new_tags) + ".")

        if mode == "insert":
            url = entry.get("infourl", "")
            same_url = [e["name"] for e in scripts if url and e.get("infourl") == url]
            if same_url:
                warnings.append(
                    "Another gallery entry already links to this Info URL ("
                    + ", ".join(f"**{n}**" for n in same_url)
                    + "). If this is the same script, use the update form instead."
                )

    if guessed:
        notes.append(
            f"The issue title doesn't start with `{INSERT_PREFIX}` or `{PATCH_PREFIX}`, so this was "
            f"checked as {'a new submission' if mode == 'insert' else 'an update'} based on whether the "
            "App Name is already in the gallery."
        )

    return {
        "mode": mode,
        "guessed": guessed,
        "name": sections.get("App Name", "").strip(),
        "errors": errors,
        "warnings": warnings,
        "notes": notes,
        "entry": entry,
        "changes": changes,
    }


def _safe(text: str) -> str:
    """Neutralise @mentions and #refs from user text outside code blocks."""
    return text.replace("@", "@​").replace("#", "#​")


def _fence(content: str) -> str:
    """A code fence longer than any backtick run in content."""
    longest = max((len(m) for m in re.findall(r"`+", content)), default=0)
    return "`" * max(3, longest + 1)


def render(result: dict) -> str:
    ok = not result["errors"]
    kind = "new submission" if result["mode"] == "insert" else "update"
    lines = [MARKER, ""]
    if ok:
        lines.append(f"### ✅ Submission check passed ({kind})")
        lines.append("")
        lines.append("Thanks! This looks ready for a maintainer to review."
                     + (" A couple of suggestions below, if you'd like to act on them." if result["warnings"] else ""))
    else:
        lines.append(f"### ❌ Submission check found problems ({kind})")
        lines.append("")
        lines.append("Please **edit this issue** to fix the following. This check runs again automatically "
                     "when you save.")
        lines.append("")
        lines += [f"- {_safe(e)}" for e in result["errors"]]

    if result["warnings"]:
        lines += ["", "**Suggestions**", ""]
        lines += [f"- {_safe(w)}" for w in result["warnings"]]
    if result["notes"]:
        lines += ["", "**Notes**", ""]
        lines += [f"- {_safe(n)}" for n in result["notes"]]

    entry = result["entry"]
    if entry is not None:
        if result["mode"] == "patch" and result["changes"]:
            lines += ["", "Fields this update changes: " + ", ".join(f"`{c}`" for c in result["changes"]) + "."]
        preview = json.dumps(entry, indent=2, ensure_ascii=False)
        fence = _fence(preview)
        lines += [
            "",
            "<details><summary>Preview of the gallery entry</summary>",
            "",
            f"{fence}json",
            preview,
            fence,
            "",
            "</details>",
        ]

    label = "add-to-gallery" if result["mode"] == "insert" else "update-in-gallery"
    lines += [
        "",
        "---",
        f"<sub>Automated check; nothing has been changed yet. Once it passes, a maintainer reviews the "
        f"submission and applies the `{label}` label, which opens a pull request.</sub>",
    ]
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--issue-body", type=Path, required=True)
    parser.add_argument("--issue-title", default="")
    parser.add_argument("--scripts-json", type=Path, default=Path("scripts.json"))
    parser.add_argument("--schema", type=Path, default=Path("scripts.schema.json"))
    parser.add_argument("--output", type=Path, required=True,
                        help="Where to write the Markdown report (not written if the issue isn't a submission)")
    args = parser.parse_args()

    try:
        body = args.issue_body.read_text(encoding="utf-8")
        scripts = json.loads(args.scripts_json.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(2)
    categories, tags = load_vocab(args.schema)

    result = check(args.issue_title, body, scripts, categories, tags)
    if result is None:
        print("Not a gallery submission issue; no report written.")
        return

    report = render(result)
    try:
        args.output.write_text(report, encoding="utf-8", newline="\n")
    except OSError as e:
        print(f"Error writing report: {e}", file=sys.stderr)
        sys.exit(2)
    verdict = "passed" if not result["errors"] else f"{len(result['errors'])} problem(s)"
    print(f"Checked {result['mode']} '{result['name']}': {verdict}. Report written to {args.output}")


if __name__ == "__main__":
    main()

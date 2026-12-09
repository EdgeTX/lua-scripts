#!/usr/bin/env python3
"""
Backfill missing "added" / "updated" dates in scripts.json from git history.

Only fills fields that are missing, so it is safe to re-run. New entries get
their dates from tools/issue_to_scripts.py, so this is mainly a one-off for
entries that predate the date fields, or for entries added by hand.

How dates are derived (all dates are the commit date, YYYY-MM-DD):

  added    the earliest of
             - the first commit that put `"name": "<name>"` into scripts.json
             - the first commit that put the entry's infourl into a Markdown
               file (README.md / games.md were the index before scripts.json
               existed). Skipped when another entry shares the same infourl,
               since the first mention could belong to that other entry.
  updated  the latest commit touching scripts.json whose subject contains
           "update" and the entry's name (e.g. "feat(scripts): Update Lipo
           Nanny (#98)"), if it is later than "added".

Needs full git history (not a shallow clone). Review the result before
committing: git history is a heuristic, and the dates can be hand-corrected.

Usage:
    uv run tools/backfill_dates.py --dry-run
    uv run tools/backfill_dates.py
"""

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path


def git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, encoding="utf-8"
    )
    if result.returncode != 0:
        print(f"Error: git {' '.join(args)} failed: {result.stderr.strip()}", file=sys.stderr)
        sys.exit(2)
    return result.stdout


def first_commit_date(repo: Path, needle: str, *paths: str) -> str | None:
    """Date of the oldest commit that changed the number of occurrences of needle."""
    out = git(repo, "log", "--reverse", "--format=%cs", "-S", needle, "--", *paths)
    lines = out.split()
    return lines[0] if lines else None


def added_date(repo: Path, entry: dict, shared_urls: set[str]) -> tuple[str | None, str]:
    candidates: list[tuple[str, str]] = []

    name_needle = '"name": ' + json.dumps(entry["name"], ensure_ascii=False)
    d = first_commit_date(repo, name_needle, "scripts.json")
    if d:
        candidates.append((d, "scripts.json"))

    url = (entry.get("infourl") or "").strip()
    url_date = None
    if url:
        for needle in dict.fromkeys([url, url.rstrip("/")]):
            url_date = first_commit_date(repo, needle, "*.md")
            if url_date:
                break
    if url_date and url not in shared_urls:
        candidates.append((url_date, "markdown index"))
    elif url_date:
        # Several entries share this URL (e.g. one repo hosting several
        # widgets), so its first mention may belong to a sibling. Look for a
        # Markdown line mentioning this entry's own name instead, and only
        # trust it if it isn't older than the URL itself.
        out = git(repo, "log", "--reverse", "--format=%cs", "-i",
                  "-G", re.escape(entry["name"]), "--", "*.md")
        dates = [d for d in out.split() if d >= url_date]
        if dates:
            candidates.append((dates[0], "markdown index, by name"))

    if not candidates:
        return None, ""
    return min(candidates)


def updated_date(entry: dict, added: str | None, history: list[tuple[str, str]]) -> str | None:
    name = entry["name"].casefold()
    for date, subject in history:  # newest first
        s = subject.casefold()
        if re.search(r"\bupdate\b", s) and name in s:
            if added is None or date > added:
                return date
            return None
    return None


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--scripts-json", type=Path, default=Path("scripts.json"))
    parser.add_argument("--dry-run", action="store_true", help="print the dates without writing")
    args = parser.parse_args()

    scripts_path = args.scripts_json.resolve()
    repo = Path(git(scripts_path.parent, "rev-parse", "--show-toplevel").strip())
    if git(repo, "rev-parse", "--is-shallow-repository").strip() == "true":
        print("Error: shallow clone - run `git fetch --unshallow` first.", file=sys.stderr)
        sys.exit(2)

    with open(scripts_path, encoding="utf-8") as f:
        scripts = json.load(f)

    urls = [(e.get("infourl") or "").strip() for e in scripts]
    shared_urls = {u for u in urls if u and urls.count(u) > 1}

    history = [
        tuple(line.split("\t", 1))
        for line in git(repo, "log", "--format=%cs%x09%s", "--", "scripts.json").splitlines()
        if "\t" in line
    ]

    changed = 0
    for entry in scripts:
        notes = []
        if "added" not in entry:
            date, source = added_date(repo, entry, shared_urls)
            if date:
                entry["added"] = date
                notes.append(f"added={date} ({source})")
                changed += 1
            else:
                notes.append("added: not found")
        if "updated" not in entry:
            date = updated_date(entry, entry.get("added"), history)
            if date:
                entry["updated"] = date
                notes.append(f"updated={date}")
                changed += 1
        if notes:
            print(f"{entry['name']}: {', '.join(notes)}")

    if args.dry_run:
        print(f"\nDry run: {changed} field(s) would be set.")
        return

    scripts_path.write_text(
        json.dumps(scripts, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n"
    )
    print(f"\nSet {changed} field(s) in {args.scripts_json}.")


if __name__ == "__main__":
    main()

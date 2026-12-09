#!/usr/bin/env python3
"""
Validate scripts.json against the expected schema.

Exit 0 = valid or warnings only, Exit 1 = errors found.
"""

import argparse
import datetime
import json
import re
import sys
from pathlib import Path

REQUIRED_FIELDS = ["name", "category", "description", "infourl", "tags"]
STRING_FIELDS = ["name", "category", "description", "infourl"]
DATE_FIELDS = ["added", "updated"]
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def parse_date(value) -> datetime.date | None:
    """Return the date for a strict YYYY-MM-DD string, else None."""
    if not isinstance(value, str) or not DATE_RE.match(value):
        return None
    try:
        return datetime.date.fromisoformat(value)
    except ValueError:
        return None


def load_and_parse(path: Path) -> list:
    if not path.exists():
        print(f"Error: {path} not found", file=sys.stderr)
        sys.exit(1)
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except OSError as e:
        print(f"Error: unable to read {path}: {e}", file=sys.stderr)
        sys.exit(1)
    except json.JSONDecodeError as e:
        print(f"Error: invalid JSON in {path}: {e}", file=sys.stderr)
        sys.exit(1)
    if not isinstance(data, list):
        print(f"Error: {path} must be a JSON array", file=sys.stderr)
        sys.exit(1)
    return data


def validate(data: list) -> tuple[list[str], list[str]]:
    errors = []
    warnings = []
    seen_names: dict[str, int] = {}

    for i, entry in enumerate(data):
        prefix = f"Entry {i}"

        if not isinstance(entry, dict):
            errors.append(f"{prefix}: not an object")
            continue

        for field in REQUIRED_FIELDS:
            if field not in entry:
                errors.append(f"{prefix}: missing required field '{field}'")

        for field in STRING_FIELDS:
            if field in entry:
                if not isinstance(entry[field], str) or not entry[field].strip():
                    errors.append(f"{prefix}: '{field}' must be a non-empty string")

        infourl = entry.get("infourl")
        if isinstance(infourl, str) and infourl.strip():
            if not (infourl.startswith("http://") or infourl.startswith("https://")):
                errors.append(f"{prefix}: 'infourl' must start with http:// or https://")

        if "images" not in entry:
            warnings.append(f"{prefix}: 'images' should be a non-empty list")
        elif not isinstance(entry["images"], list):
            errors.append(f"{prefix}: 'images' must be a list")
        elif len(entry["images"]) == 0:
            warnings.append(f"{prefix}: 'images' should be a non-empty list")

        if "tags" in entry and (
            not isinstance(entry["tags"], list) or len(entry["tags"]) == 0
        ):
            errors.append(f"{prefix}: 'tags' must be a non-empty list")

        dates: dict[str, datetime.date] = {}
        for field in DATE_FIELDS:
            if field not in entry:
                continue
            parsed = parse_date(entry[field])
            if parsed is None:
                errors.append(
                    f"{prefix}: '{field}' must be a valid date in YYYY-MM-DD format"
                    f" (got {entry[field]!r})"
                )
                continue
            dates[field] = parsed
            # One day of slack so a UTC date written just after midnight
            # doesn't fail validation on a machine still on the previous day.
            if parsed > datetime.date.today() + datetime.timedelta(days=1):
                errors.append(f"{prefix}: '{field}' is in the future ({entry[field]})")
        if "added" in dates and "updated" in dates and dates["updated"] < dates["added"]:
            errors.append(
                f"{prefix}: 'updated' ({entry['updated']}) is earlier than"
                f" 'added' ({entry['added']})"
            )

        name = entry.get("name")
        if isinstance(name, str) and name.strip():
            key = name.strip().lower()
            if key in seen_names:
                errors.append(
                    f"{prefix}: duplicate name '{name}'"
                    f" (also at entry {seen_names[key]})"
                )
            else:
                seen_names[key] = i

    return errors, warnings


def main() -> None:
    parser = argparse.ArgumentParser(description="Validate scripts.json schema")
    parser.add_argument(
        "--scripts-json",
        default="scripts.json",
        type=Path,
        help="Path to scripts.json (default: scripts.json)",
    )
    args = parser.parse_args()

    data = load_and_parse(args.scripts_json)
    errors, warnings = validate(data)

    if warnings:
        print(f"Found {len(warnings)} warning(s) in {args.scripts_json}:", file=sys.stderr)
        for warning in warnings:
            print(f"  - {warning}", file=sys.stderr)

    if errors:
        print(f"Found {len(errors)} error(s) in {args.scripts_json}:")
        for error in errors:
            print(f"  - {error}")
        sys.exit(1)

    print(f"{args.scripts_json} is valid ({len(data)} entries).")


if __name__ == "__main__":
    main()

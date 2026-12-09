"""
Parse a GitHub Issue Form body and insert or update an entry in scripts.json.

Usage:
    uv run tools/issue_to_scripts.py \\
        --issue-body <path>     path to file containing the issue body markdown
        --scripts-json <path>   path to scripts.json (modified in place)
        --mode insert           insert a new entry (default)
        --mode patch            update fields on an existing entry
        --date YYYY-MM-DD       date to stamp (default: today, UTC)

Insert mode sets the new entry's "added" date; patch mode sets "updated"
when the submission actually changes the entry.

Exit codes:
    0  success
    1  validation / not-found / duplicate error
    2  file I/O error
"""

import argparse
import datetime
import json
import re
import sys
from pathlib import Path

_NO_RESPONSE = "_no response_"


# ── Parsing ────────────────────────────────────────────────────────────────────

def parse_issue_body(text: str) -> dict[str, str]:
    """Split the issue form markdown into {heading: content} pairs."""
    sections: dict[str, str] = {}
    current_heading: str | None = None
    lines_buf: list[str] = []

    for line in text.splitlines():
        if line.startswith("### "):
            if current_heading is not None:
                sections[current_heading] = "\n".join(lines_buf).strip()
            current_heading = line[4:].strip()
            lines_buf = []
        elif current_heading is not None:
            lines_buf.append(line)

    if current_heading is not None:
        sections[current_heading] = "\n".join(lines_buf).strip()

    return sections


def _is_empty(value: str) -> bool:
    return not value or value.lower() == _NO_RESPONSE


def extract_checkboxes(text: str) -> list[str]:
    """Return labels of checked checkboxes."""
    checked = []
    for line in text.splitlines():
        m = re.match(r"^- \[x\]\s+(.+)$", line.strip(), re.IGNORECASE)
        if m:
            checked.append(m.group(1).strip())
    return checked


IMAGE_URL_RE = re.compile(r"""https?://[^\s)\]"'<>]+""")


def extract_image_urls(text: str) -> list[str]:
    """
    Return http(s) URLs referenced anywhere in the textarea, in order.
    Handles bare URLs (one per line), Markdown image syntax, e.g.
    ![image](https://github.com/user-attachments/assets/<uuid>), and HTML
    <img src="..."> tags — GitHub inserts one of the latter two when a
    contributor drags/pastes an image directly into the field rather than
    typing a URL. Quotes and angle brackets end a URL so the src="..."
    quoting isn't captured.
    """
    if _is_empty(text):
        return []
    return IMAGE_URL_RE.findall(text)


def extract_extra_tags(text: str) -> list[str]:
    """Parse comma-separated additional tags into a normalised list."""
    if _is_empty(text):
        return []
    return [t.strip().lower() for t in text.split(",") if t.strip()]


def build_category(sections: dict[str, str]) -> str | None:
    """
    Return the category to use: the free-text "New Category" field takes
    precedence over the "Category" dropdown when both are filled in.
    """
    new_category = sections.get("New Category", "").strip()
    if not _is_empty(new_category):
        return new_category
    dropdown = sections.get("Category", "").strip()
    return dropdown if not _is_empty(dropdown) else None


def build_tags(sections: dict[str, str]) -> list[str] | None:
    """
    Return the combined tag list, or None if the submitter left tags entirely
    untouched (no checkboxes checked and no extra tags — patch mode only).
    """
    checked = extract_checkboxes(sections.get("Tags", ""))
    extra = extract_extra_tags(sections.get("Additional Tags", ""))
    if not checked and not extra:
        return None
    seen: set[str] = set()
    tags: list[str] = []
    for tag in checked + extra:
        if tag not in seen:
            seen.add(tag)
            tags.append(tag)
    return tags


# ── Insert mode ────────────────────────────────────────────────────────────────

def build_insert_entry(sections: dict[str, str], today: str) -> dict:
    """Validate sections and return a complete scripts.json entry."""
    name = sections.get("App Name", "").strip()
    if not name:
        raise ValueError("App Name is required.")

    category = build_category(sections)
    if category is None:
        raise ValueError("Category is required (pick one from the dropdown or fill in New Category).")

    description = sections.get("Description", "").strip()
    if _is_empty(description):
        raise ValueError("Description is required.")

    infourl = sections.get("Info URL", "").strip()
    if not infourl or not infourl.startswith(("http://", "https://")):
        raise ValueError(f"Info URL must start with http:// or https://: {infourl!r}")

    raw_images = sections.get("Image URLs", "")
    images = extract_image_urls(raw_images)
    if not _is_empty(raw_images) and not images:
        raise ValueError(
            f"Image URLs must contain at least one http:// or https:// URL: {raw_images!r}"
        )
    tags = build_tags(sections) or []

    return {
        "name": name,
        "category": category,
        "description": description,
        "infourl": infourl,
        "images": images,
        "tags": tags,
        "added": today,
    }


def do_insert(scripts: list, new_entry: dict) -> list:
    """Insert new_entry after the last existing entry in the same category."""
    target_lower = new_entry["name"].lower()
    for existing in scripts:
        if existing.get("name", "").lower() == target_lower:
            raise ValueError(
                f"Duplicate: an entry named '{existing['name']}' already exists in scripts.json."
            )

    insert_after = -1
    for i, entry in enumerate(scripts):
        if entry.get("category") == new_entry["category"]:
            insert_after = i

    result = list(scripts)
    if insert_after == -1:
        result.append(new_entry)
    else:
        result.insert(insert_after + 1, new_entry)
    return result


# ── Patch mode ─────────────────────────────────────────────────────────────────

def do_patch(scripts: list, sections: dict[str, str], today: str) -> tuple[list, dict]:
    """
    Update fields on the entry matching the submitted App Name, and stamp
    "updated" with today's date if anything actually changed.
    Returns (updated_list, patched_entry).
    """
    lookup = sections.get("App Name", "").strip()
    if not lookup:
        raise ValueError("App Name is required to identify the entry to update.")

    target_idx = next(
        (i for i, e in enumerate(scripts) if e.get("name", "").lower() == lookup.lower()),
        None,
    )
    if target_idx is None:
        raise ValueError(
            f"No entry named '{lookup}' found in scripts.json. "
            "Check the name matches exactly (case-insensitive)."
        )

    entry = dict(scripts[target_idx])

    new_category = build_category(sections)
    if new_category is not None:
        entry["category"] = new_category

    raw_description = sections.get("Description", "").strip()
    if not _is_empty(raw_description):
        entry["description"] = raw_description

    raw_infourl = sections.get("Info URL", "").strip()
    if not _is_empty(raw_infourl):
        if not raw_infourl.startswith(("http://", "https://")):
            raise ValueError(f"Info URL must start with http:// or https://: {raw_infourl!r}")
        entry["infourl"] = raw_infourl

    raw_images = sections.get("Image URLs", "")
    if not _is_empty(raw_images):
        urls = extract_image_urls(raw_images)
        if not urls:
            raise ValueError(
                f"Image URLs must contain at least one http:// or https:// URL: {raw_images!r}"
            )
        entry["images"] = urls

    new_tags = build_tags(sections)
    if new_tags is not None:
        entry["tags"] = new_tags

    if entry != scripts[target_idx]:
        entry["updated"] = today

    result = list(scripts)
    result[target_idx] = entry
    return result, entry


# ── Main ───────────────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--issue-body", type=Path, required=True,
                        help="Path to file containing the issue body markdown")
    parser.add_argument("--scripts-json", type=Path, default=Path("scripts.json"),
                        help="Path to scripts.json (modified in place)")
    parser.add_argument("--mode", choices=["insert", "patch"], default="insert",
                        help="insert: add a new entry; patch: update an existing entry")
    parser.add_argument("--date", type=datetime.date.fromisoformat, default=None,
                        help="Date to record as 'added'/'updated' (YYYY-MM-DD; default: today, UTC)")
    args = parser.parse_args()
    today = (args.date or datetime.datetime.now(datetime.timezone.utc).date()).isoformat()

    try:
        body_text = args.issue_body.read_text(encoding="utf-8")
    except OSError as e:
        print(f"Error reading issue body: {e}", file=sys.stderr)
        sys.exit(2)

    try:
        with open(args.scripts_json, encoding="utf-8") as f:
            scripts = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        print(f"Error reading scripts.json: {e}", file=sys.stderr)
        sys.exit(2)

    sections = parse_issue_body(body_text)

    try:
        if args.mode == "insert":
            new_entry = build_insert_entry(sections, today)
            updated = do_insert(scripts, new_entry)
            result_entry = new_entry
        else:
            updated, result_entry = do_patch(scripts, sections, today)
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)

    try:
        content = json.dumps(updated, indent=2, ensure_ascii=False) + "\n"
        args.scripts_json.write_text(content, encoding="utf-8")
    except OSError as e:
        print(f"Error writing scripts.json: {e}", file=sys.stderr)
        sys.exit(2)

    action = "Added" if args.mode == "insert" else "Updated"
    print(f"{action} '{result_entry['name']}' in {args.scripts_json}")
    print(json.dumps(result_entry, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()

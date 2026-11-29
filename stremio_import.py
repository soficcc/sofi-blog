#!/usr/bin/env python3
"""Review Stremio CSV titles using the existing sofi-blog import workflow.

Recommended: ./sofi-blog.sh import-stremio stremio-sorted.csv
Alternatively, activate the existing sofi-blog conda environment and run:
    python stremio_import.py stremio-sorted.csv
"""

import argparse
import copy
import csv
import importlib.util
import inspect
import shlex
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path


# Stremio calls movies "movie"; the website calls them "film".
KINDS = {"movie": "film", "film": "film", "series": "series"}


@dataclass(frozen=True)
class CsvTitle:
    """One supported CSV record; number excludes the header row."""

    number: int
    title: str
    kind: str
    year: str
    stremio_id: str


def read_titles(path):
    """Validate the whole CSV before opening any website editing workflow."""
    titles = []
    unsupported = 0
    # utf-8-sig accepts both ordinary UTF-8 and the sorter's Excel-friendly BOM.
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames is None:
            raise ValueError("The CSV is empty or has no header.")
        reader.fieldnames = [name.strip() for name in reader.fieldnames]
        if len(set(reader.fieldnames)) != len(reader.fieldnames):
            raise ValueError("The CSV has duplicate column names.")
        missing = {"name", "type"} - set(reader.fieldnames)
        if missing:
            raise ValueError("Missing CSV columns: " + ", ".join(sorted(missing)))

        for number, row in enumerate(reader, 1):
            if None in row:
                raise ValueError(f"CSV row {number} has more values than its header.")
            if not any((value or "").strip() for value in row.values()):
                continue
            media_type = (row.get("type") or "").strip().lower()
            if not media_type:
                raise ValueError(f"CSV row {number} has no media type.")
            if media_type not in KINDS:
                unsupported += 1
                continue
            title = (row.get("name") or "").strip()
            if not title:
                # Skip records with an empty or whitespace-only title.
                continue
            titles.append(CsvTitle(
                number=number,
                title=title,
                kind=KINDS[media_type],
                year=(row.get("year") or "").strip(),
                stremio_id=(row.get("_id") or "").strip(),
            ))
    return titles, unsupported


def load_blog():
    """Import the adjacent helper without opening its main menu."""
    path = Path(__file__).resolve().with_name("sofi-blog.py")
    if not path.is_file():
        raise ValueError("Put stremio_import.py beside the updated sofi-blog.py.")
    spec = importlib.util.spec_from_file_location("sofi_blog_for_stremio", path)
    if spec is None or spec.loader is None:
        raise ValueError(f"Could not load {path}.")
    blog = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = blog
    try:
        spec.loader.exec_module(blog)
    except ModuleNotFoundError as error:
        raise ValueError(
            f"Missing dependency {error.name!r}. Run through "
            "./sofi-blog.sh import-stremio CSV_FILE to use its conda environment."
        ) from error
    return blog


def entry_snapshot(data):
    """Keep a copy so unsaved in-memory edits cannot inflate the summary."""
    return {entry["id"]: copy.deepcopy(entry) for entry in data["entries"]}


def count_changes(before, after, counts):
    """Count actual persisted changes, including edits from duplicate handling."""
    added = after.keys() - before.keys()
    deleted = before.keys() - after.keys()
    updated = [
        key for key in before.keys() & after.keys()
        if before[key] != after[key]
    ]
    counts["added"] += len(added)
    counts["updated"] += len(updated)
    counts["deleted"] += len(deleted)
    if not (added or deleted or updated):
        counts["unchanged"] += 1


def show_resume(blog, path, number):
    """Print a safely quoted command; never execute it automatically."""
    blog.say(
        "  Resume: ./sofi-blog.sh import-stremio "
        f"{shlex.quote(str(path))} --start-at {number}"
    )


def review_titles(blog, path, titles):
    """Ask about each title, then let the original helper own its entire flow."""
    counts = Counter()
    exit_code = 0
    for index, item in enumerate(titles, 1):
        year = f" ({item.year})" if item.year else ""
        blog.say(f"\n  [{index}/{len(titles)}] {item.title}{year} · {item.kind}")
        blog.say(f"  CSV row {item.number}" + (
            f" · Stremio ID {item.stremio_id}" if item.stremio_id else ""
        ))
        try:
            action = blog.select("import this title?", [
                blog.Choice("import using the usual prompts", value="import"),
                blog.Choice("skip this title", value="skip"),
                blog.Choice("quit the importer", value="quit"),
            ], default="import")
        except (blog.Cancel, KeyboardInterrupt, EOFError):
            action = "quit"
        if action == "quit":
            show_resume(blog, path, item.number)
            break
        if action == "skip":
            counts["skipped"] += 1
            continue

        try:
            # Reload before each workflow, dropping any earlier cancelled edits.
            data = blog.load_data()
            before = entry_snapshot(data)
            cancelled = False
            try:
                # This is the original pipeline, including its duplicate check.
                # No status, watch date, rating, or homepage choice is inferred.
                blog.add_entry(data, kind=item.kind, title=item.title)
            except blog.Cancel:
                cancelled = True
                counts["cancelled"] += 1
                blog.say("  cancelled this title; moving to the next one.")

            # Only the original helper writes website data and rebuilds the site.
            # Inspect disk again because the user may have chosen not to save.
            after = entry_snapshot(blog.load_data())
            if not cancelled:
                count_changes(before, after, counts)
        except (KeyboardInterrupt, EOFError):
            blog.say("\n  stopped. Check any saved changes before retrying this row.")
            show_resume(blog, path, item.number)
            exit_code = 130
            break
        except Exception as error:
            # Stop rather than starting another import after a partial save/build.
            blog.say(f"  stopped at CSV row {item.number}: {type(error).__name__}: {error}")
            blog.say("  Check the website data before retrying; a save may have completed.")
            show_resume(blog, path, item.number)
            exit_code = 1
            break

    blog.say(
        "\n  Import review finished: "
        + ", ".join(f"{counts[key]} {key}" for key in (
            "added", "updated", "deleted", "unchanged", "skipped", "cancelled"
        )) + "."
    )
    return exit_code


def main(argv=None, blog=None):
    """Support the existing launcher and direct execution in its environment."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv_file", type=Path, help="CSV from the Stremio sorter")
    parser.add_argument(
        "--start-at", type=int, default=1, metavar="N",
        help="Resume at CSV data row N, excluding the header (default: 1)",
    )
    args = parser.parse_args(argv)
    if args.start_at < 1:
        parser.error("--start-at must be at least 1.")
    path = args.csv_file.expanduser().resolve()
    try:
        titles, unsupported = read_titles(path)
        if blog is None:
            blog = load_blog()
        parameters = inspect.signature(blog.add_entry).parameters
        if not {"kind", "title"} <= set(parameters):
            raise ValueError("Replace sofi-blog.py with the updated copy from this package.")
    except (OSError, ValueError, csv.Error) as error:
        parser.exit(1, f"Error: {error}\n")

    titles = [item for item in titles if item.number >= args.start_at]
    blog.say(f"\n  ✦ Stremio import: {len(titles)} titles to review ✦")
    if unsupported:
        blog.say(f"  Ignoring {unsupported} rows that are neither films nor series.")
    if not titles:
        blog.say("  No movie or series rows remain at this starting position.")
        return 0
    blog.say("  Ctrl+C inside the usual prompts cancels that title.")
    blog.say("  At the import/skip question, Ctrl+C quits the importer.")
    return review_titles(blog, path, titles)


if __name__ == "__main__":
    raise SystemExit(main())

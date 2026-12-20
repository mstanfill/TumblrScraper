"""
tumblr_dedupe.py
================
Find posts that were collected under more than one search tag, write a
de-duplicated CSV, and report how much the tags overlap.

Works on the output of tumblr_multitag_scraper.py (which has a `search_tag`
column) and on any set of CSVs from tumblr_scraper.py (one file per tag — the
file name is used as the tag label). Standard library only.

Usage examples
--------------
    # Output of the multi-tag scraper
    python tumblr_dedupe.py tumblr_multitag_20261218_120000_all.csv

    # Several single-tag runs — each file counts as one tag
    python tumblr_dedupe.py ao3.csv fanfic.csv fandom.csv --out combined_deduped.csv

    # Treat reblogs of the same original post as duplicates
    python tumblr_dedupe.py all.csv --key root_post_id

Outputs
-------
    <out>                one row per unique post, with columns
                         search_tags    (pipe-separated tags it was found under)
                         n_search_tags  (how many search tags found it)
    <out>_overlap.csv    tag × tag matrix: number of posts each pair shares
                         (the diagonal is the number of unique posts per tag)
"""

import argparse
import csv
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

DUP_COLUMNS = ["search_tags", "n_search_tags"]


def _key(row: dict, key: str) -> str:
    """Row identity; falls back to post_id when e.g. root_post_id is blank."""
    return str(row.get(key) or row.get("post_id") or "")


def group_by_post(rows: list[dict], key: str = "post_id") -> dict[str, list[str]]:
    """Map each post key → ordered list of distinct search tags that found it."""
    tags_by_post = defaultdict(list)
    for r in rows:
        k, tag = _key(r, key), r.get("search_tag", "")
        if k and tag not in tags_by_post[k]:
            tags_by_post[k].append(tag)
    return tags_by_post


def annotate(rows: list[dict], key: str = "post_id") -> list[dict]:
    """
    Add `search_tags` / `n_search_tags` to every row (in place) without
    removing anything — handy for spotting duplicates in the full dataset.
    """
    tags_by_post = group_by_post(rows, key)
    for r in rows:
        tags = tags_by_post.get(_key(r, key), [r.get("search_tag", "")])
        r["search_tags"]   = " | ".join(tags)
        r["n_search_tags"] = len(tags)
    return rows


def dedupe(rows: list[dict], key: str = "post_id") -> list[dict]:
    """Return one row per unique post (first occurrence kept), annotated."""
    tags_by_post = group_by_post(rows, key)
    seen, out = set(), []
    for r in rows:
        k = _key(r, key)
        if not k or k in seen:
            continue
        seen.add(k)
        row = {c: v for c, v in r.items() if c != "search_tag"}
        tags = tags_by_post[k]
        row["search_tags"]   = " | ".join(tags)
        row["n_search_tags"] = len(tags)
        out.append(row)
    return out


def overlap_matrix(rows: list[dict], key: str = "post_id") -> tuple[list[str], dict]:
    """Return (tags, matrix) where matrix[a][b] = number of posts shared by a and b."""
    tags = []
    for r in rows:
        t = r.get("search_tag", "")
        if t not in tags:
            tags.append(t)
    matrix = {a: {b: 0 for b in tags} for a in tags}
    for post_tags in group_by_post(rows, key).values():
        for a in post_tags:
            for b in post_tags:
                matrix[a][b] += 1
    return tags, matrix


def print_summary(rows: list[dict], key: str = "post_id") -> None:
    tags_by_post = group_by_post(rows, key)
    multi        = {k: t for k, t in tags_by_post.items() if len(t) > 1}
    tags, matrix = overlap_matrix(rows, key)

    print(f"\nRows collected        : {len(rows)}")
    print(f"Unique posts          : {len(tags_by_post)}")
    print(f"Posts in 2+ tags      : {len(multi)}")
    print(f"Duplicate rows        : {len(rows) - len(tags_by_post)}")

    print("\nPer tag (unique posts / shared with another tag):")
    for t in tags:
        shared = sum(1 for p in tags_by_post.values() if t in p and len(p) > 1)
        print(f"  {t:<30} {matrix[t][t]:6d}  / {shared:6d}")

    pairs = sorted(
        ((matrix[a][b], a, b) for i, a in enumerate(tags) for b in tags[i + 1:] if matrix[a][b]),
        reverse=True,
    )
    if pairs:
        print("\nLargest tag overlaps:")
        for n, a, b in pairs[:10]:
            print(f"  {n:6d}  {a}  ∩  {b}")


# ── input / output ────────────────────────────────────────────────────────────

def load_rows(paths: list[Path]) -> list[dict]:
    """
    Load and concatenate scraper CSVs. Files without a `search_tag` column get
    one filled in from the file name, so each file counts as a separate tag.
    """
    rows = []
    for p in paths:
        with open(p, encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            has_tag = "search_tag" in (reader.fieldnames or [])
            for r in reader:
                if not has_tag or not r.get("search_tag"):
                    r["search_tag"] = p.stem
                rows.append(r)
    return rows


def save_rows(rows: list[dict], path: Path, columns: list[str] | None = None) -> None:
    if columns is None:
        columns = []
        for r in rows:
            for c in r:
                if c not in columns:
                    columns.append(c)
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    print(f"✓  Saved {len(rows)} rows → {path}")


def save_overlap(rows: list[dict], path: Path, key: str = "post_id") -> None:
    tags, matrix = overlap_matrix(rows, key)
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["tag"] + tags)
        for a in tags:
            w.writerow([a] + [matrix[a][b] for b in tags])
    print(f"✓  Saved tag overlap matrix → {path}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="De-duplicate Tumblr scraper CSVs and report tag overlap.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("csv_files", nargs="+", type=Path, help="Scraper CSV file(s)")
    parser.add_argument("--key", default="post_id",
                        help='Column identifying a post (default: post_id; use root_post_id '
                             'to also merge reblogs of the same original)')
    parser.add_argument("--out", type=Path, default=None,
                        help="De-duplicated CSV path (auto-generated if omitted)")
    args = parser.parse_args()

    rows = load_rows(args.csv_files)
    if not rows:
        parser.error("No rows found in the input file(s).")

    run_ts = datetime.now(tz=timezone.utc).strftime("%Y%m%d_%H%M%S")
    out    = args.out or Path(f"tumblr_deduped_{run_ts}.csv")

    print_summary(rows, args.key)
    print()
    save_rows(dedupe(rows, args.key), out)
    save_overlap(rows, out.with_name(f"{out.stem}_overlap.csv"), args.key)


if __name__ == "__main__":
    main()

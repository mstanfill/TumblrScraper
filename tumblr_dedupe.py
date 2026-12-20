"""
tumblr_dedupe.py
================
Combine scraper CSVs (from one run or many, collected at different times),
find posts that appear more than once — under several search tags and/or in
several files — write a de-duplicated CSV, and report how much the tags and
files overlap.

Accepts any mix of:
  * `_all.csv` / `_deduped.csv` files from tumblr_multitag_scraper.py
    (tags are read from the `search_tag` / `search_tags` columns)
  * files from tumblr_scraper.py or tumblr_url_scraper.py, which have no
    tag column. The file name is used as the tag label, unless you give one
    with FILE=TAG (e.g. tumblr_ao3_20241101.csv=ao3)
  * any of the above after being opened and re-saved in Excel or another
    program: UTF-8, Windows-1252, a mix of the two, UTF-16, and comma-,
    semicolon- or tab-separated files are all read; post IDs that Excel
    shortened to scientific notation (7.33E+17) are recovered from the URL.

Standard library only.

Usage examples
--------------
    # Output of one multi-tag run
    python tumblr_dedupe.py tumblr_multitag_20261218_120000_all.csv

    # Runs collected at different times. List them oldest → newest and use
    # --keep last to keep the most recent copy (e.g. latest note counts).
    python tumblr_dedupe.py nov_all.csv dec_all.csv --keep last --out combined.csv

    # Several single-tag runs — each file counts as one tag
    python tumblr_dedupe.py ao3.csv fanfic.csv fandom.csv --out combined_deduped.csv

    # Label old single-tag files so they match the tags in newer runs
    python tumblr_dedupe.py tumblr_ao3_20241101.csv=ao3 dec_all.csv

    # Treat reblogs of the same original post as duplicates
    python tumblr_dedupe.py all.csv --key root_post_id

Outputs
-------
    <out>                one row per unique post, with columns
                         search_tags     (pipe-separated tags it was found under)
                         n_search_tags   (how many search tags found it)
                         source_files    (pipe-separated input files it was in)
                         n_source_files  (how many input files it was in)
    <out>_overlap.csv    tag × tag matrix: number of posts each pair shares
                         (the diagonal is the number of unique posts per tag)
"""

import argparse
import codecs
import csv
import io
import re
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

DUP_COLUMNS = ["search_tags", "n_search_tags"]
SOURCE_COLUMNS = ["source_files", "n_source_files"]


def _key(row: dict, key: str) -> str:
    """Row identity; falls back to post_id when e.g. root_post_id is blank."""
    return str(row.get(key) or row.get("post_id") or "")


def _distinct(rows: list[dict], key: str, field: str) -> dict[str, list[str]]:
    """
    Map each post key → distinct values of `field`, always listed in the order
    each value first appears in `rows` (e.g. the tag-list or file order), so
    the same combination is always written the same way.
    """
    rank, out = {}, defaultdict(list)
    for r in rows:
        k, v = _key(r, key), r.get(field, "")
        if v and v not in rank:
            rank[v] = len(rank)
        if k and v and v not in out[k]:
            out[k].append(v)
    for values in out.values():
        values.sort(key=rank.__getitem__)
    return out


def group_by_post(rows: list[dict], key: str = "post_id") -> dict[str, list[str]]:
    """Map each post key → ordered list of distinct search tags that found it."""
    return _distinct(rows, key, "search_tag")


def annotate(rows: list[dict], key: str = "post_id") -> list[dict]:
    """
    Add `search_tags` / `n_search_tags` to every row (in place) without
    removing anything — handy for spotting duplicates in the full dataset.
    """
    tags_by_post = group_by_post(rows, key)
    for r in rows:
        tags = tags_by_post.get(_key(r, key)) or [r.get("search_tag", "")]
        r["search_tags"]   = " | ".join(tags)
        r["n_search_tags"] = len(tags)
    return rows


def dedupe(rows: list[dict], key: str = "post_id", keep: str = "first") -> list[dict]:
    """
    Return one row per unique post, annotated with the tags (and, when rows
    carry a `source_file`, the files) it was found in.

    keep="first" keeps the data from the first copy seen; keep="last" keeps
    the last one, e.g. the most recent collection when files are listed
    oldest → newest. Posts stay in order of first appearance either way.
    """
    tags_by_post = group_by_post(rows, key)
    files_by_post = _distinct(rows, key, "source_file")

    chosen, order = {}, []
    for r in rows:
        k = _key(r, key)
        if not k:
            continue
        if k not in chosen:
            order.append(k)
            chosen[k] = r
        elif keep == "last":
            chosen[k] = r

    out = []
    for k in order:
        row = {c: v for c, v in chosen[k].items() if c not in ("search_tag", "source_file")}
        row["search_tags"]   = " | ".join(tags_by_post[k])
        row["n_search_tags"] = len(tags_by_post[k])
        if files_by_post:
            row["source_files"]   = " | ".join(files_by_post[k])
            row["n_source_files"] = len(files_by_post[k])
        out.append(row)
    return out


def overlap_matrix(rows: list[dict], key: str = "post_id") -> tuple[list[str], dict]:
    """Return (tags, matrix) where matrix[a][b] = number of posts shared by a and b."""
    tags = []
    for r in rows:
        t = r.get("search_tag", "")
        if t and t not in tags:
            tags.append(t)
    matrix = {a: {b: 0 for b in tags} for a in tags}
    for post_tags in group_by_post(rows, key).values():
        for a in post_tags:
            for b in post_tags:
                matrix[a][b] += 1
    return tags, matrix


def print_summary(rows: list[dict], key: str = "post_id") -> None:
    rows         = [r for r in rows if _key(r, key)]
    tags_by_post = group_by_post(rows, key)
    multi        = {k: t for k, t in tags_by_post.items() if len(t) > 1}
    tags, matrix = overlap_matrix(rows, key)

    print(f"\nRows collected        : {len(rows)}")
    print(f"Unique posts          : {len(tags_by_post)}")
    print(f"Posts in 2+ tags      : {len(multi)}")
    print(f"Duplicate rows        : {len(rows) - len(tags_by_post)}")

    # Per-file breakdown, when combining files
    files = []
    for r in rows:
        f = r.get("source_file")
        if f and f not in files:
            files.append(f)
    if len(files) > 1:
        print("\nPer file, in the order given (unique posts / new — not in an earlier file):")
        seen = set()
        for f in files:
            keys = {_key(r, key) for r in rows if r.get("source_file") == f}
            new  = keys - seen
            seen |= keys
            print(f"  {f:<45} {len(keys):6d}  / {len(new):6d}")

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

# A long run of digits in a Tumblr post URL, e.g. tumblr.com/blog/7331… or
# blog.tumblr.com/post/7331…/slug
_URL_ID_RE = re.compile(r"/(\d{6,})(?=[/?#]|$)")


def _recover_id(row: dict) -> str:
    """Get the post ID from the row's URL (when Excel has mangled post_id)."""
    for col in ("post_url", "input_url"):
        m = _URL_ID_RE.search(row.get(col) or "")
        if m:
            return m.group(1)
    return ""


def _cp1252_char(b: int) -> str:
    """One byte as Windows-1252 (the 5 bytes it leaves undefined map to Latin-1)."""
    try:
        return bytes([b]).decode("cp1252")
    except UnicodeDecodeError:
        return chr(b)


def read_table(path: Path) -> tuple[list[list[str]], str]:
    """
    Read a CSV however it was saved. Returns (rows, description).

    * UTF-8 (with or without a byte-order mark): the normal case.
    * UTF-8 with some bytes that aren't valid UTF-8, e.g. a file Excel saved
      as plain "CSV" (Windows-1252), or one edited in several programs:
      just those bytes are read as Windows-1252; the rest stays UTF-8.
    * UTF-16, which Excel's "Unicode Text" option produces.
    * Comma-, semicolon- or tab-separated (detected from the header row).
    """
    path = Path(path)
    raw = path.read_bytes()
    if raw[:4] == b"PK\x03\x04":
        raise ValueError(
            f"{path.name} is an Excel workbook, not a CSV. Open it in Excel and use "
            "File → Save As → CSV UTF-8 (Comma delimited)."
        )
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        text, how = raw.decode("utf-16"), "UTF-16"
    else:
        fallback = 0

        def _to_cp1252(err):
            nonlocal fallback
            chunk = err.object[err.start:err.end]
            fallback += len(chunk)
            return "".join(_cp1252_char(b) for b in chunk), err.end

        codecs.register_error("tumblr_cp1252_fallback", _to_cp1252)
        text = raw.decode("utf-8-sig", errors="tumblr_cp1252_fallback")
        how = (f"UTF-8, with {fallback} byte(s) read as Windows-1252" if fallback
               else "UTF-8")

    first = text.lstrip("\ufeff").split("\n", 1)[0]
    delim = max([",", ";", "\t"], key=first.count) if first else ","
    if delim != ",":
        how += ", " + {";": "semicolon", "\t": "tab"}[delim] + "-separated"
    rows = list(csv.reader(io.StringIO(text.lstrip("\ufeff"), newline=""), delimiter=delim))
    return rows, how


def _read_csv(path: Path) -> tuple[list[str], list[dict]]:
    """Read a CSV (any encoding/separator read_table handles) as (header, dict rows)."""
    rows, how = read_table(path)
    if how != "UTF-8":
        print(f"  {Path(path).name}: read as {how}")
    if not rows:
        return [], []
    header = [h.strip() for h in rows[0]]
    return header, [dict(zip(header, r)) for r in rows[1:] if any(c.strip() for c in r)]


def load_rows(paths: list, labels: dict | None = None) -> list[dict]:
    """
    Load and combine scraper CSVs, one row per (post, search tag, file).

    `paths` items are file paths, or (path, tag) pairs to label a file that
    has no tag column. `labels` can also map file names to tags.

    * `search_tag` column → used as-is.
    * `search_tags` column only (a `_deduped.csv`) → one row per listed tag.
    * neither → the given label, otherwise the file name, is used as the tag.
    * Every row gets `source_file` (the file name).
    * Post IDs that aren't plain digits (Excel's 7.33E+17) are recovered from
      the post URL; rows with no usable ID (e.g. failed URL lookups) are skipped.
    """
    rows, labels = [], dict(labels or {})
    for item in paths:
        if isinstance(item, (tuple, list)):
            labels[Path(item[0]).name] = item[1]
            item = item[0]
        p = Path(item)
        label = labels.get(p.name) or p.stem
        fields, file_rows = _read_csv(p)
        has_tag, has_tags = "search_tag" in fields, "search_tags" in fields
        repaired = skipped = 0

        for r in file_rows:
            pid = str(r.get("post_id") or "").strip()
            if not pid.isdigit():
                recovered = _recover_id(r)
                if recovered:
                    if pid:
                        repaired += 1
                    pid = recovered
                else:
                    skipped += 1
                    continue
            r["post_id"] = pid
            if "root_post_id" in r:
                root = str(r["root_post_id"] or "").strip()
                r["root_post_id"] = root if root.isdigit() else ""   # blank → falls back to post_id
            r["source_file"] = p.name

            if has_tag and r.get("search_tag"):
                rows.append(r)
            elif has_tags and r.get("search_tags"):
                for t in (t.strip() for t in r["search_tags"].split("|")):
                    if t:
                        rows.append({**r, "search_tag": t})
            else:
                rows.append({**r, "search_tag": label})

        if repaired:
            print(f"  {p.name}: recovered {repaired} post ID(s) shortened by Excel, using the post URL")
        if skipped:
            print(f"  {p.name}: skipped {skipped} row(s) with no usable post ID")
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
        description="Combine and de-duplicate Tumblr scraper CSVs; report tag/file overlap.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("csv_files", nargs="+",
                        help="Scraper CSV file(s). Write FILE=TAG to set the tag label "
                             "for a file without a tag column")
    parser.add_argument("--key", default="post_id",
                        help='Column identifying a post (default: post_id; use root_post_id '
                             'to also merge reblogs of the same original)')
    parser.add_argument("--keep", choices=["first", "last"], default="first",
                        help="Which copy of a duplicate to keep: from the first file listed "
                             "(default) or the last, e.g. the newest run")
    parser.add_argument("--out", type=Path, default=None,
                        help="De-duplicated CSV path (auto-generated if omitted)")
    args = parser.parse_args()

    inputs = []
    for arg in args.csv_files:
        path, sep, tag = arg.rpartition("=")
        if sep and path and tag and not Path(arg).is_file():
            inputs.append((Path(path), tag.strip().lstrip("#")))
        else:
            inputs.append((Path(arg), None))
    missing = [str(p) for p, _ in inputs if not p.is_file()]
    if missing:
        parser.error("File(s) not found: " + ", ".join(missing))

    try:
        rows = load_rows([(p, t) if t else p for p, t in inputs])
    except ValueError as exc:
        parser.error(str(exc))
    if not rows:
        parser.error("No rows with a usable post ID found in the input file(s).")

    run_ts = datetime.now(tz=timezone.utc).strftime("%Y%m%d_%H%M%S")
    out    = args.out or Path(f"tumblr_deduped_{run_ts}.csv")

    print_summary(rows, args.key)
    print()
    save_rows(dedupe(rows, args.key, args.keep), out)
    save_overlap(rows, out.with_name(f"{out.stem}_overlap.csv"), args.key)


if __name__ == "__main__":
    main()

"""
tumblr_multitag_scraper.py
==========================
Collect a set number of Tumblr posts from each tag in a list via the v2
/tagged API, strip HTML from all text fields, and flag posts that turn up
under more than one tag.

Authentication
--------------
Only a free Consumer Key (API key) is required. Get one at
https://www.tumblr.com/oauth/apps and set it via environment variable
(recommended) or the --api-key CLI flag:

    export TUMBLR_API_KEY="aBcDeFgHiJkLmNoPqRsTuVwXyZ0123456789aBcD"

Usage examples
--------------
    # 200 recent posts from each of three tags
    python tumblr_multitag_scraper.py ao3 "fan fiction" fandom --limit 200

    # Tags from a file (.txt one per line, or .csv with a "tag" column)
    python tumblr_multitag_scraper.py --tags-file tags.txt --limit 500

    # Up to 1000 posts per tag within a date range
    python tumblr_multitag_scraper.py --tags-file tags.csv --tag-column name \\
        --limit 1000 --since 2024-01-01 --until 2024-12-31

Outputs (prefix set by --out-prefix, auto-generated if omitted)
---------------------------------------------------------------
    <prefix>_all.csv       every post collected, one row per tag × post.
                           A post found under 3 tags appears 3 times.
    <prefix>_deduped.csv   one row per unique post.
    <prefix>_overlap.csv   tag × tag matrix of shared posts.

Both post CSVs include `search_tags` (every search tag that found the post)
and `n_search_tags` (how many), so `n_search_tags > 1` marks duplicates.

Duplicates are matched on post_id by default. Use --dedupe-key root_post_id
to also treat reblogs of the same original post as duplicates. The
de-duplication step is also available on its own: see tumblr_dedupe.py.
"""

import argparse
import csv
import html
import logging
import os
import re
import sys
import time
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path

import requests
from ftfy import TextFixerConfig, fix_text as _ftfy_fix

from tumblr_dedupe import annotate, dedupe, print_summary, save_overlap, save_rows

# ── logging ───────────────────────────────────────────────────────────────────

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("tumblr_multitag_scraper")

# ── constants ─────────────────────────────────────────────────────────────────

TUMBLR_TAGGED_URL = "https://api.tumblr.com/v2/tagged"
POSTS_PER_REQUEST = 20
REQUEST_DELAY     = 0.5   # seconds between requests
MAX_RETRIES       = 3     # retries on network errors / HTTP 429 / 5xx

POST_COLUMNS = [
    "search_tag",
    "post_id", "post_type", "blog_name", "date", "timestamp", "datetime_utc",
    "post_url", "note_count", "tags", "title", "body_or_caption",
    "source_url", "source_title", "media_url", "short_url",
    "root_post_id", "root_blog_name",
]
ALL_COLUMNS     = POST_COLUMNS + ["search_tags", "n_search_tags"]
DEDUPED_COLUMNS = [c for c in ALL_COLUMNS if c != "search_tag"]

# ── HTML stripping ────────────────────────────────────────────────────────────

_BLOCK_TAGS = {
    "address", "article", "aside", "blockquote", "br", "dd", "div", "dl", "dt",
    "figcaption", "figure", "footer", "h1", "h2", "h3", "h4", "h5", "h6",
    "header", "hr", "li", "main", "nav", "ol", "p", "pre", "section", "table",
    "td", "th", "tr", "ul",
}
_SKIP_TAGS = {"script", "style", "noscript"}


class _TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self._skip_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP_TAGS:
            self._skip_depth += 1
        elif tag in _BLOCK_TAGS:
            self.parts.append(" ")

    def handle_startendtag(self, tag, attrs):
        if tag in _BLOCK_TAGS:
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in _SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
        elif tag in _BLOCK_TAGS:
            self.parts.append(" ")

    def handle_data(self, data):
        if not self._skip_depth:
            self.parts.append(data)


# Repair "mojibake" — text that was decoded with the wrong encoding somewhere
# along the way (e.g. "donâ€™t" → "don’t", "cafÃ©" → "café"). Curly quotes,
# full-width characters and ligatures are deliberately left untouched.
_FTFY_CONFIG = TextFixerConfig(
    uncurl_quotes=False, fix_character_width=False, fix_latin_ligatures=False,
)


def fix_text(text) -> str:
    """Repair encoding errors such as â€™ → ’ and Ã© → é."""
    return _ftfy_fix(str(text), config=_FTFY_CONFIG) if text else ""


def strip_html(text) -> str:
    """Remove HTML tags, decode entities, repair mojibake, and collapse whitespace."""
    if not text:
        return ""
    parser = _TextExtractor()
    parser.feed(str(text))
    parser.close()
    out = html.unescape("".join(parser.parts)).replace("\xa0", " ")
    return re.sub(r"\s+", " ", fix_text(out)).strip()


# ── date utilities ────────────────────────────────────────────────────────────

def parse_date(date_str: str, label: str) -> datetime:
    """Parse YYYY-MM-DD → UTC-aware datetime. Raises ValueError on bad input."""
    try:
        return datetime.strptime(date_str.strip(), "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        raise ValueError(f"{label} '{date_str}' must be in YYYY-MM-DD format.")


def ts_to_dt(ts) -> datetime:
    return datetime.fromtimestamp(float(ts), tz=timezone.utc)


def to_iso(ts) -> str:
    return ts_to_dt(ts).isoformat()


# ── post flattening ───────────────────────────────────────────────────────────

def extract_media_url(post: dict) -> str:
    ptype = post.get("type", "")
    if ptype == "photo":
        photos = post.get("photos", [])
        if photos:
            return photos[0].get("original_size", {}).get("url", "")
    elif ptype == "video":
        return post.get("thumbnail_url", "")
    elif ptype == "audio":
        return post.get("album_art", "")
    elif ptype == "link":
        return post.get("link_image", "")
    return ""


def extract_text_content(post: dict) -> str:
    ptype = post.get("type", "")
    if ptype == "text":
        return strip_html(post.get("body", ""))
    elif ptype == "quote":
        text   = strip_html(post.get("text", ""))
        source = strip_html(post.get("source", ""))
        return f"{text} — {source}" if source else text
    elif ptype == "link":
        return strip_html(post.get("description", ""))
    elif ptype == "chat":
        dialogue = post.get("dialogue", [])
        return strip_html(" | ".join(
            f"{d.get('label', '')} {d.get('phrase', '')}" for d in dialogue
        ))
    elif ptype == "answer":
        q, a  = strip_html(post.get("question", "")), strip_html(post.get("answer", ""))
        asker = post.get("asking_name", "")
        return f"{'Q (' + asker + '): ' if asker else 'Q: '}{q} A: {a}".strip()
    else:
        return strip_html(post.get("caption", ""))


def flatten_post(post: dict, search_tag: str) -> dict:
    post_id = post.get("id_string") or post.get("id", "")
    return {
        "search_tag":      search_tag,
        "post_id":         post_id,
        "post_type":       post.get("type", ""),
        "blog_name":       strip_html(post.get("blog_name", "")),
        "date":            post.get("date", ""),
        "timestamp":       post.get("timestamp", ""),
        "datetime_utc":    to_iso(post["timestamp"]) if post.get("timestamp") else "",
        "post_url":        post.get("post_url", ""),
        "note_count":      post.get("note_count", 0),
        "tags":            " | ".join(strip_html(t) for t in post.get("tags", [])),
        "title":           strip_html(post.get("title", "")),
        "body_or_caption": extract_text_content(post),
        "source_url":      post.get("source_url", ""),
        "source_title":    strip_html(post.get("source_title", "")),
        "media_url":       extract_media_url(post),
        "short_url":       post.get("short_url", ""),
        # For reblogs these point at the original post; otherwise the post itself
        "root_post_id":    post.get("reblogged_root_id") or post_id,
        "root_blog_name":  post.get("reblogged_root_name") or strip_html(post.get("blog_name", "")),
    }


# ── API ───────────────────────────────────────────────────────────────────────

def fetch_page(tag: str, api_key: str, before=None):
    """
    Fetch one page (≤20 posts) from /tagged, retrying transient failures.
    Returns (posts, None) on success or (None, error_message) on failure.
    """
    params = {"tag": tag, "limit": POSTS_PER_REQUEST, "api_key": api_key}
    if before is not None:
        params["before"] = before

    err = "unknown error"
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            resp = requests.get(TUMBLR_TAGGED_URL, params=params, timeout=15)
        except requests.RequestException as exc:
            # Exception text includes the request URL — keep the key out of logs
            err = f"network error: {exc}".replace(api_key, "***")
        else:
            if resp.status_code == 429 or resp.status_code >= 500:
                err = f"HTTP {resp.status_code}"
            else:
                try:
                    data = resp.json()
                except ValueError:
                    return None, f"HTTP {resp.status_code}: non-JSON response"
                meta = data.get("meta", {})
                if meta.get("status") != 200:
                    return None, f"API {meta.get('status', resp.status_code)}: {meta.get('msg', 'unknown error')}"
                return data.get("response", []), None

        if attempt < MAX_RETRIES:
            wait = 2 ** attempt
            log.warning(f"    {err} — retrying in {wait} s ({attempt}/{MAX_RETRIES})")
            time.sleep(wait)
    return None, err


# ── scrape ────────────────────────────────────────────────────────────────────

def scrape_tag(tag: str, api_key: str, limit: int, since: str = None, until: str = None) -> list[dict]:
    """Collect up to `limit` posts for one tag, paginating backwards in time."""
    clean_tag = tag.strip().lstrip("#")
    ts_from   = int(parse_date(since, "since").timestamp()) if since else None
    ts_to     = int(parse_date(until, "until").timestamp()) + 86_399 if until else None   # through 23:59:59 UTC
    before    = (ts_to + 1) if ts_to else None   # start the cursor at the upper bound

    rows, seen_ids, page = [], set(), 0
    while len(rows) < limit:
        page += 1
        cursor = ts_to_dt(before).strftime("%Y-%m-%d %H:%M") if before else "now"
        log.info(f"    page {page:3d} | cursor={cursor} | collected: {len(rows)}")

        posts, err = fetch_page(clean_tag, api_key, before=before)
        if err:
            log.error(f"    ✗ {err} — stopping this tag.")
            break
        if not posts:
            log.info("    No more posts available.")
            break

        passed_from = False
        for post in posts:
            if len(rows) >= limit:
                break
            pid = post.get("id")
            if pid in seen_ids:
                continue
            seen_ids.add(pid)
            post_ts = post.get("timestamp", 0)
            if ts_to and post_ts > ts_to:
                continue
            if ts_from and post_ts < ts_from:
                passed_from = True
                break
            rows.append(flatten_post(post, clean_tag))

        if passed_from:
            log.info(f"    Reached posts older than {since}.")
            break
        oldest_ts = posts[-1].get("timestamp")
        if oldest_ts is None or oldest_ts == before:
            break
        before = oldest_ts
        if len(posts) < POSTS_PER_REQUEST:
            break
        time.sleep(REQUEST_DELAY)

    return rows


def scrape_tags(tags: list[str], api_key: str, limit: int,
                since: str = None, until: str = None) -> list[dict]:
    """Collect up to `limit` posts from each tag. Returns one row per tag × post."""
    seen, unique = set(), []
    for t in tags:
        t = t.strip().lstrip("#")
        if t and t.lower() not in seen:
            seen.add(t.lower())
            unique.append(t)

    window = f" | {since or 'start'} → {until or 'now'}" if (since or until) else ""
    log.info(f"Scraping {len(unique)} tags | up to {limit} posts each{window}")

    all_rows, counts = [], {}
    for i, tag in enumerate(unique, 1):
        log.info(f"[{i}/{len(unique)}] #{tag}")
        rows = scrape_tag(tag, api_key, limit, since, until)
        counts[tag] = len(rows)
        all_rows.extend(rows)
        log.info(f"  → {len(rows)} posts collected for #{tag}")
        if i < len(unique):
            time.sleep(REQUEST_DELAY)

    log.info("Per-tag totals: " + ", ".join(f"#{t}={n}" for t, n in counts.items()))
    short = [t for t, n in counts.items() if n < limit]
    if short:
        log.info(f"Fewer than {limit} posts found for: " + ", ".join(f"#{t}" for t in short))
    return all_rows


# ── input ─────────────────────────────────────────────────────────────────────

def load_tags(path: Path, tag_column: str = "tag") -> list[str]:
    """
    Load tags from a .csv (reads `tag_column`) or a plain-text file
    (one tag per line; blank lines and lines starting with // are ignored —
    a leading # is treated as part of the tag notation and stripped later).
    """
    if path.suffix.lower() == ".csv":
        with open(path, encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            if tag_column not in (reader.fieldnames or []):
                raise ValueError(
                    f"Column '{tag_column}' not found in {path}. "
                    f"Available columns: {reader.fieldnames}"
                )
            return [r[tag_column].strip() for r in reader if (r.get(tag_column) or "").strip()]

    with open(path, encoding="utf-8-sig") as f:
        return [ln.strip() for ln in f if ln.strip() and not ln.strip().startswith("//")]


# ── CLI ───────────────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Collect N posts from each of a list of Tumblr tags and flag cross-tag duplicates.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("tags", nargs="*", help="Tags to search (optional if --tags-file is used)")
    parser.add_argument("--tags-file", type=Path, default=None,
                        help="File of tags: .txt (one per line) or .csv (see --tag-column)")
    parser.add_argument("--tag-column", default="tag",
                        help='Column holding tags when --tags-file is a CSV (default: "tag")')
    parser.add_argument("--limit", type=int, default=500, help="Max posts per tag (default: 500)")
    parser.add_argument("--since", default=None, help="Start date YYYY-MM-DD (inclusive)")
    parser.add_argument("--until", default=None, help="End date YYYY-MM-DD (inclusive)")
    parser.add_argument("--dedupe-key", default="post_id", choices=["post_id", "root_post_id"],
                        help="How to match duplicates (default: post_id)")
    parser.add_argument("--out-prefix", default=None,
                        help="Output file prefix (auto-generated if omitted)")
    parser.add_argument(
        "--api-key",
        default=os.environ.get("TUMBLR_API_KEY", ""),
        help="Tumblr Consumer Key (or set TUMBLR_API_KEY env var)",
    )
    args = parser.parse_args()

    if not args.api_key:
        parser.error(
            "No API key found. Set TUMBLR_API_KEY as an environment variable "
            "or pass --api-key YOUR_KEY.\n"
            "Get a free key at https://www.tumblr.com/oauth/apps"
        )
    tags = list(args.tags)
    if args.tags_file:
        tags += load_tags(args.tags_file, args.tag_column)
    if not tags:
        parser.error("No tags given. Pass tags as arguments or use --tags-file FILE.")
    since_dt = parse_date(args.since, "--since") if args.since else None
    until_dt = parse_date(args.until, "--until") if args.until else None
    if since_dt and until_dt and since_dt > until_dt:
        parser.error(f"--since ({args.since}) is after --until ({args.until})")

    run_ts = datetime.now(tz=timezone.utc).strftime("%Y%m%d_%H%M%S")
    prefix = args.out_prefix or f"tumblr_multitag_{run_ts}"

    rows = scrape_tags(tags, args.api_key, args.limit, args.since, args.until)
    if not rows:
        print("No posts collected.")
        sys.exit(1)

    print_summary(rows, args.dedupe_key)
    print()
    save_rows(annotate(rows, args.dedupe_key), Path(f"{prefix}_all.csv"), ALL_COLUMNS)
    save_rows(dedupe(rows, args.dedupe_key), Path(f"{prefix}_deduped.csv"), DEDUPED_COLUMNS)
    save_overlap(rows, Path(f"{prefix}_overlap.csv"), args.dedupe_key)


if __name__ == "__main__":
    main()

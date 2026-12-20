"""
tumblr_fix_text.py
==================
Repair encoding errors ("mojibake") in CSV files you already have, e.g.

    donâ€™t   → don’t        â€œhiâ€   → “hi”        cafÃ©   → café

Works on output from any of the scrapers, or any other CSV. Every cell is
checked; curly quotes, full-width characters and ligatures are left as they
are. Each input file is saved as a new `<name>_fixed.csv` next to it — the
original is not modified.

The fixed file is written as UTF-8 with a byte-order mark, so Excel opens it
correctly. (If text looks fine in a text editor but shows â€™ in Excel, the
file itself is fine — Excel just guessed the wrong encoding. Re-saving it
with this script fixes that too.)

Usage examples
--------------
    python tumblr_fix_text.py posts.csv
    python tumblr_fix_text.py run1.csv run2.csv
    python tumblr_fix_text.py posts.csv --out posts_clean.csv
"""

import argparse
import codecs
import csv
import io
import sys
from pathlib import Path

from ftfy import TextFixerConfig, fix_text as _ftfy_fix

_FTFY_CONFIG = TextFixerConfig(
    uncurl_quotes=False, fix_character_width=False, fix_latin_ligatures=False,
)


def fix_text(text) -> str:
    """Repair encoding errors such as â€™ → ’ and Ã© → é."""
    return _ftfy_fix(str(text), config=_FTFY_CONFIG) if text else ""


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


def fix_csv(path: Path, out: Path | None = None, show: int = 5) -> Path:
    """Fix every cell in `path` and write the result. Returns the output path."""
    table, how = read_table(path)
    header, rows = (table[0], table[1:]) if table else ([], [])
    out = out or path.with_name(f"{path.stem}_fixed.csv")

    changed, examples = 0, []
    fixed_rows = []
    for row in rows:
        new_row = []
        for cell in row:
            new = fix_text(cell)
            if new != cell:
                changed += 1
                if len(examples) < show:
                    examples.append((cell, new))
            new_row.append(new)
        fixed_rows.append(new_row)

    with open(out, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)   # always written back comma-separated
        w.writerow([fix_text(h) for h in header])
        w.writerows(fixed_rows)

    print(f"\n{path.name}  (read as {how})")
    print(f"  {len(rows)} rows · {changed} cell{'' if changed == 1 else 's'} repaired")
    for before, after in examples:
        print(f"    {before[:70]!r}\n  → {after[:70]!r}")
    print(f"✓  Saved → {out}")
    return out


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Repair mojibake (â€™ etc.) in CSV files.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("csv_files", nargs="+", type=Path, help="CSV file(s) to fix")
    parser.add_argument("--out", type=Path, default=None,
                        help="Output path (only with a single input file; default: <name>_fixed.csv)")
    args = parser.parse_args()

    if args.out and len(args.csv_files) > 1:
        parser.error("--out can only be used with a single input file.")
    missing = [str(p) for p in args.csv_files if not p.is_file()]
    if missing:
        parser.error("File(s) not found: " + ", ".join(missing))

    for p in args.csv_files:
        try:
            fix_csv(p, args.out)
        except ValueError as exc:
            print(f"\n✗  {exc}")


if __name__ == "__main__":
    sys.exit(main())

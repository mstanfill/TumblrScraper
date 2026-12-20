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
import csv
import sys
from pathlib import Path

from ftfy import TextFixerConfig, fix_text as _ftfy_fix

_FTFY_CONFIG = TextFixerConfig(
    uncurl_quotes=False, fix_character_width=False, fix_latin_ligatures=False,
)


def fix_text(text) -> str:
    """Repair encoding errors such as â€™ → ’ and Ã© → é."""
    return _ftfy_fix(str(text), config=_FTFY_CONFIG) if text else ""


def read_csv(path: Path) -> tuple[list[str], list[list[str]], str]:
    """
    Read a CSV as UTF-8, falling back to Windows-1252 (what Excel's plain
    "CSV" save option produces). Returns (header, rows, encoding_used).
    """
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            with open(path, encoding=encoding, newline="") as f:
                rows = list(csv.reader(f))
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ValueError(f"{path}: could not read as UTF-8 or Windows-1252")
    return (rows[0] if rows else []), rows[1:], encoding


def fix_csv(path: Path, out: Path | None = None, show: int = 5) -> Path:
    """Fix every cell in `path` and write the result. Returns the output path."""
    header, rows, encoding = read_csv(path)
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
        w = csv.writer(f)
        w.writerow([fix_text(h) for h in header])
        w.writerows(fixed_rows)

    print(f"\n{path.name}  (read as {'UTF-8' if encoding == 'utf-8-sig' else 'Windows-1252'})")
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
        fix_csv(p, args.out)


if __name__ == "__main__":
    sys.exit(main())

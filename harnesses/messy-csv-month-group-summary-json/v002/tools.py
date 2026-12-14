"""Inspection tools. They describe the data and the result; they never write files."""
import ast
import csv
import io
import json
import re
from collections import Counter
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

KNOWN_FORMATS = ["%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y", "%Y/%m/%d", "%d-%m-%Y", "%d.%m.%Y"]
LIMIT = 3300


# ---- same reader as in checks.py (the two files may not be able to import each other) ----
def load(path):
    """-> header, rows [(first_line, last_line, cells)], blank line count, delimiter"""
    text = Path(path).read_bytes().decode("utf-8-sig", errors="replace")
    first = text.splitlines()[0] if text else ""
    delim = max(",;\t|", key=first.count)
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delim)
    header = [h.strip() for h in next(reader, [])]
    rows, blanks, prev = [], 0, reader.line_num
    for cells in reader:
        if len(cells) <= len(header) and not any(c.strip() for c in cells):
            blanks += 1
        else:
            rows.append((prev + 1, reader.line_num, cells))
        prev = reader.line_num
    return header, rows, blanks, delim


def to_amount(text):
    try:
        d = Decimal(text.strip().replace(",", ""))
    except InvalidOperation:
        return None
    return d if d.is_finite() else None


def to_month(text, formats):
    for fmt in formats:
        try:
            d = datetime.strptime(text, fmt)
            return f"{d.year:04d}-{d.month:02d}"
        except ValueError:
            pass
    return None


def read_config():
    cfg = {}
    for node in ast.parse(Path("summarize.py").read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            try:
                cfg[node.targets[0].id] = ast.literal_eval(node.value)
            except ValueError:
                pass
    return cfg
# ---- end of shared part ----


def _cell(cells, i):
    return cells[i].strip() if i < len(cells) else ""


def _some(items, n=8):
    items = [str(x) for x in items]
    more = f" (+{len(items) - n} more)" if len(items) > n else ""
    return ", ".join(items[:n]) + more


def _profile(path):
    header, rows, blanks, delim = load(path)
    n = len(rows)
    out = [f"FILE {path}: {n} non-blank data rows, {blanks} blank lines, delimiter {delim!r}",
           f"HEADER: {header}"]
    if not n:
        return "\n".join(out + ["There are no data rows."])
    for i, name in enumerate(header):
        cells = [(last, _cell(c, i)) for _, last, c in rows]
        filled = [(ln, v) for ln, v in cells if v]
        empty = [ln for ln, v in cells if not v]
        bad_dates = [(ln, v) for ln, v in filled if not to_month(v, KNOWN_FORMATS)]
        bad_nums = [(ln, v) for ln, v in filled if to_amount(v) is None]
        if (len(filled) - len(bad_dates)) * 2 >= n:
            out.append(f"COLUMN {name!r}: DATES")
            shapes = Counter(re.sub(r"\d", "9", v) for _, v in filled)
            out.append("  shapes: " + _some([f"{s!r} x{k}" for s, k in shapes.most_common()], 6))
            pairs = [re.fullmatch(r"(\d{1,2})/(\d{1,2})/\d{4}", v) for _, v in filled]
            pairs = [(int(m[1]), int(m[2])) for m in pairs if m]
            if pairs:
                day = sum(a > 12 >= b for a, b in pairs)
                month = sum(b > 12 >= a for a, b in pairs)
                verdict = ("proves day-first" if day and not month else
                           "proves month-first" if month and not day else
                           "not conclusive, use the decided detail")
                out.append(f"  slash dates: {len(pairs)}; first number above 12: {day}; "
                           f"second number above 12: {month} -> {verdict}")
            if bad_dates:
                out.append("  invalid or impossible: " + _some([f"line {a} {v[:30]!r}" for a, v in bad_dates]))
        elif (len(filled) - len(bad_nums)) * 2 >= n:
            out.append(f"COLUMN {name!r}: NUMBERS, e.g. {_some([repr(v) for _, v in filled], 3)}")
            out.append(f"  with thousands commas: {sum(',' in v for _, v in filled)}; "
                       f"negative: {sum(v.startswith('-') for _, v in filled)}")
            if bad_nums:
                out.append("  not numeric: " + _some([f"line {a} {v[:30]!r}" for a, v in bad_nums]))
        else:
            groups = Counter(v.title() for _, v in filled)
            if len(groups) > max(2, n / 2):
                out.append(f"COLUMN {name!r}: FREE TEXT ({len(groups)} different values), "
                           f"e.g. {_some([repr(v[:30]) for _, v in filled], 3)}")
                continue
            out.append(f"COLUMN {name!r}: GROUPS ({len(groups)} after trim and title-case)")
            out.append("  " + _some([f"{g} x{k}" for g, k in groups.most_common()], 12))
            raw = {c[i] for _, _, c in rows if i < len(c) and c[i].strip()}
            variants = sorted(v for v in raw if v != v.strip().title())
            if variants:
                out.append("  variants to merge: " + _some([repr(v) for v in variants], 10))
        if empty:
            out.append(f"  empty or cut off on lines: {_some(empty)}")
    short = [last for _, last, c in rows if len(c) < len(header)]
    long = [last for _, last, c in rows if len(c) > len(header)]
    if short:
        out.append(f"TRUNCATED ROWS (fewer cells than the header): lines {_some(short)}")
    if long:
        out.append(f"ROWS WITH EXTRA CELLS (maybe an unquoted comma): lines {_some(long)}")
    return "\n".join(out)


def csv_profile():
    files = sorted(Path(".").glob("*.csv")) or sorted(Path(".").rglob("*.csv"))
    if not files:
        return "No .csv file was found in the task folder."
    shown = files[:3]
    parts = []
    for p in shown:
        try:
            parts.append(_profile(p)[:LIMIT // len(shown)])
        except Exception as e:
            parts.append(f"FILE {p}: could not be read ({e})")
    if len(files) > 1:
        parts.insert(0, "Several CSV files: " + _some(files) + ". Use the one the user asked about.")
    return "\n\n".join(parts)


def report_facts():
    try:
        return _facts()[:LIMIT + 150]
    except Exception as e:
        return (f"WARNING: the independent recount could not be done ({type(e).__name__}: {e}). "
                "Tell the user that the totals were not cross-checked.")


def _facts():
    cfg = read_config()
    src, formats = cfg["DEFAULT_INPUT"], cfg["DATE_FORMATS"]
    cols = [cfg["DATE_COL"].strip(), cfg["GROUP_COL"].strip(), cfg["VALUE_COL"].strip()]
    header, rows, blanks, _ = load(src)
    idx = [header.index(c) for c in cols]
    totals, counts, skipped = {}, Counter(), []
    left_out, left_lines = Decimal(0), []
    other_dates, commas, variants, extra = 0, 0, set(), []
    for _, line, cells in rows:
        date, group, value = (_cell(cells, i) for i in idx)
        amount, month = to_amount(value), to_month(date, formats)
        if len(cells) > len(header):
            extra.append(f"line {line} (value read as {value!r})")
        reasons = []
        if not value:
            reasons.append(f"missing {cols[2]}")
        elif amount is None:
            reasons.append(f"invalid {cols[2]} {value!r}")
        if month is None:
            reasons.append(f"invalid {cols[0]} {date!r}")
        if not group:
            reasons.append(f"missing {cols[1]}")
        if reasons:
            if amount is not None:
                left_out += amount
                left_lines.append(line)
            skipped.append(f"  line {line}: {reasons[0]}")
            continue
        name = group.title()
        totals[month, name] = totals.get((month, name), Decimal(0)) + amount
        counts[month, name] += 1
        other_dates += to_month(date, formats[:1]) is None
        commas += "," in value
        raw = cells[idx[1]]
        if raw != name:
            variants.add(f"{raw!r} -> {name}")

    used = sum(counts.values())
    months = sorted({m for m, _ in totals})
    out = [f"Independent recount of {src}, done without summarize.py:",
           f"{len(rows)} non-blank data rows = {used} used + {len(skipped)} skipped"]

    want = {m: {"total": float(sum(t for (a, _), t in totals.items() if a == m)),
                cfg["GROUP_KEY"]: {g: {"total": float(t), "count": counts[a, g]}
                                   for (a, g), t in totals.items() if a == m}} for m in months}
    got = json.loads(Path("summary.json").read_text(encoding="utf-8"))
    if got == want:
        out.append("Cross-check: every month total, group total and count in summary.json matches the recount.")
    else:
        wrong = [m for m in sorted(set(want) | set(got)) if want.get(m) != got.get(m)] if isinstance(got, dict) else "all"
        out.append(f"MISMATCH: summary.json differs from the recount for: {wrong}. Tell the user.")

    out.append("month | total | rows (from the recount)")
    for m in months[:36]:
        total = sum(t for (a, _), t in totals.items() if a == m)
        out.append(f"{m} | {total:,f} | {sum(k for (a, _), k in counts.items() if a == m)}")
    if len(months) > 36:
        out.append(f"(+{len(months) - 36} more months in summary.json)")

    out.append(f"Normalized: {other_dates} used dates were not YYYY-MM-DD (read with {formats[1:]}); "
               f"{commas} used values had thousands commas; {blanks} blank lines ignored.")
    if variants:
        out.append("Merged name variants: " + _some(sorted(variants), 10))
    out.append(f"Valid {cols[2]} left out because of a bad {cols[0]} or {cols[1]}: {left_out:,f}"
               + (f" (lines {_some(left_lines, 15)})" if left_lines else ""))
    if extra:
        out.append("WARNING: rows with more cells than the header, maybe an unquoted comma, "
                   "so their value may be wrong: " + _some(extra, 5))
    out.append(f"Rerun: python summarize.py   or: python summarize.py other.csv other.json")
    out.append(f"Skipped rows ({len(skipped)}):")
    out += skipped[:30]
    if len(skipped) > 30:
        out.append(f"  (+{len(skipped) - 30} more; running the script prints all of them)")
    return "\n".join(out)

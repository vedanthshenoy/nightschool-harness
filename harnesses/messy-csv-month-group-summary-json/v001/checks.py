"""Runs the student's summarize.py on the real CSV and on a generated nasty CSV, in a temp folder."""
import ast
import csv
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

CONSTANTS = ["DEFAULT_INPUT", "DATE_COL", "GROUP_COL", "VALUE_COL", "GROUP_KEY", "DATE_FORMATS"]
ISO, DAY, MONTH = "%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y"


# ---- same reader as in tools.py (the two files may not be able to import each other) ----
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


def _slash_format(dates, brief):
    """Evidence in the file wins; otherwise the decided detail; otherwise day-first."""
    pairs = [re.fullmatch(r"(\d{1,2})/(\d{1,2})/\d{4}", d) for d in dates]
    pairs = [(int(m[1]), int(m[2])) for m in pairs if m]
    day = any(a > 12 >= b for a, b in pairs)
    month = any(b > 12 >= a for a, b in pairs)
    if day != month:
        return (DAY if day else MONTH), "values in the CSV prove it"
    text = str(brief.get("slash_date_order", "")).lower()
    m = re.search(r"month[- ]first|mm/dd", text)
    d = re.search(r"day[- ]first|dd/mm", text)
    use_month = m and (not d or m.start() < d.start())
    return (MONTH if use_month else DAY), "see the decided details"


def _config_problems(cfg, brief):
    missing = [c for c in CONSTANTS if c not in cfg]
    if missing:
        return [f"Define {', '.join(missing)} at the top level of summarize.py as plain literal values."]
    not_text = [c for c in CONSTANTS[:5] if not isinstance(cfg[c], str) or not cfg[c].strip()]
    if not_text:
        return [f"{', '.join(not_text)} must be a non-empty string."]
    formats = cfg["DATE_FORMATS"]
    if not isinstance(formats, (list, tuple)) or not all(isinstance(f, str) for f in formats):
        return ["DATE_FORMATS must be a list of strptime format strings."]
    src = Path(cfg["DEFAULT_INPUT"])
    if src.is_absolute() or ".." in src.parts or not src.is_file():
        found = [str(p) for p in Path(".").rglob("*.csv")][:5]
        return [f"DEFAULT_INPUT {str(src)!r} must be the relative name of an existing CSV. Found: {found}"]

    header, rows, _, _ = load(src)
    names = [cfg[c].strip() for c in CONSTANTS[1:4]]
    bad = [f"{c} is {cfg[c]!r}, which is not in the CSV header {header}."
           for c, name in zip(CONSTANTS[1:4], names) if name not in header]
    if bad:
        return bad
    if len(set(names)) < 3:
        return ["DATE_COL, GROUP_COL and VALUE_COL must be three different columns."]

    problems = []
    dates, groups, values = ([_cell(c, header.index(n)) for _, _, c in rows] for n in names)
    slash, why = _slash_format(dates, brief)
    if list(formats[:2]) != [ISO, slash]:
        problems.append(f"DATE_FORMATS must start with {ISO!r}, {slash!r} ({why}). It is {list(formats)}.")
    if slash == DAY and MONTH in formats or slash == MONTH and DAY in formats:
        problems.append("DATE_FORMATS must not contain both slash orders; that would guess dates.")
    n = len(rows)
    for fmt in formats[2:]:
        only = sum(to_month(d, [ISO, slash]) is None and to_month(d, [fmt]) is not None for d in dates)
        if fmt not in (DAY, MONTH) and only * 5 < n:
            problems.append(f"Remove {fmt!r} from DATE_FORMATS: the card accepts only {ISO!r} and {slash!r}.")
    if n and sum(to_month(d, formats) is not None for d in dates) * 5 < n:
        problems.append(f"Almost no value in {names[0]!r} is a date under DATE_FORMATS {list(formats)}, "
                        f"e.g. {dates[:3]}. Choose the right DATE_COL, or add the format this file uses.")
    if n and sum(to_amount(v) is not None for v in values) * 5 < n:
        problems.append(f"Almost no value in {names[2]!r} is a number, e.g. {values[:3]}. Choose the right VALUE_COL.")
    if n >= 20 and len({g.title() for g in groups if g}) > 0.8 * n:
        problems.append(f"Nearly every row has its own {names[1]!r}, so it does not group anything. Choose another GROUP_COL.")
    key, col = cfg["GROUP_KEY"].lower(), names[1].lower()
    if key[:2] != col[:2] or (key == col and not col.endswith("s")):
        plural = (col[:-1] + "ies" if re.search(r"[^aeiou]y$", col) else
                  col + "es" if re.search(r"(s|x|ch|sh)$", col) else col + "s").replace(" ", "_")
        problems.append(f"GROUP_KEY must be the plural of the grouping column {names[1]!r}, e.g. {plural!r}.")
    return problems


def _expected(path, cfg):
    header, rows, _, _ = load(path)
    cols = [cfg[c].strip() for c in CONSTANTS[1:4]]
    idx = [header.index(c) for c in cols]
    sums, skipped, used = {}, [], 0
    for first, last, cells in rows:
        date, group, value = (_cell(cells, i) for i in idx)
        amount, month = to_amount(value), to_month(date, cfg["DATE_FORMATS"])
        reasons = []
        if not value:
            reasons.append(("missing", cols[2], ""))
        elif amount is None:
            reasons.append(("invalid", cols[2], value))
        if month is None:
            reasons.append(("invalid", cols[0], date))
        if not group:
            reasons.append(("missing", cols[1], ""))
        if reasons:
            skipped.append((first, last, reasons))
            continue
        used += 1
        entry = sums.setdefault(month, {}).setdefault(group.title(), [Decimal(0), 0])
        entry[0] += amount
        entry[1] += 1
    want = {m: {"total": float(sum(t for t, _ in g.values())),
                cfg["GROUP_KEY"]: {k: {"total": float(t), "count": n} for k, (t, n) in g.items()}}
            for m, g in sums.items()}
    return want, skipped, used


def _compare_json(got, want, key):
    if not isinstance(got, dict):
        return ["The JSON top level must be an object keyed by month."]
    out = []
    missing = sorted(set(want) - set(got))
    extra = sorted(set(got) - set(want))
    if missing:
        out.append(f"JSON lacks these months: {missing[:5]}.")
    if extra:
        out.append(f"JSON has top-level keys that should not be there: {extra[:5]}.")
    noise = False
    for m in sorted(set(want) & set(got)):
        g, w = got[m], want[m]
        if not isinstance(g, dict) or set(g) != {"total", key} or not isinstance(g[key], dict):
            out.append(f'Each month must be an object with exactly "total" and "{key}" (an object); {m} is not.')
            break
        if g["total"] != w["total"]:
            out.append(f"{m}: total is {g['total']!r}, correct is {w['total']!r}.")
            noise |= isinstance(g["total"], (int, float)) and abs(g["total"] - w["total"]) < 0.01
        for name in sorted(set(g[key]) | set(w[key])):
            a, b = g[key].get(name), w[key].get(name)
            if a != b:
                out.append(f"{m} / {name}: JSON has {a}, correct is {b}.")
    if noise:
        out.insert(0, "Some totals are off by a tiny amount: add Decimal values, call float() only at the end, never round().")
    if not out and (list(got) != sorted(got) or any(list(v[key]) != sorted(v[key]) for v in got.values())):
        out.append("Sort the months ascending and the group names alphabetically in the JSON.")
    return out


def _compare_console(stdout, skipped, used):
    lines = [x.rstrip() for x in stdout.splitlines() if x.strip()]
    head = re.fullmatch(r"Wrote .+: (\d+) rows used, (\d+) skipped", lines[0]) if lines else None
    if not head:
        return [f"The first console line must look like 'Wrote summary.json: {used} rows used, "
                f"{len(skipped)} skipped'. It is {lines[0] if lines else ''!r}."]
    out = []
    if (int(head[1]), int(head[2])) != (used, len(skipped)):
        out.append(f"Console says {head[1]} used and {head[2]} skipped; correct is {used} used and {len(skipped)} skipped.")
    reported = {}
    for x in lines[1:]:
        m = re.fullmatch(r"  line (\d+): (.+)", x)
        if not m:
            return out + [f"Console line {x!r} must have the form '  line L: reason' (two leading spaces), and nothing else may be printed."]
        reported[int(m[1])] = m[2]
    for first, last, reasons in skipped:
        word, col, value = reasons[0]
        ideal = f"{word} {col}" + (f" {value!r}" if word == "invalid" else "")
        hit = next((k for k in range(first, last + 1) if k in reported), None)
        if hit is None:
            out.append(f"Console must report '  line {last}: {ideal}' (physical file line, header = 1, use reader.line_num).")
            continue
        text = reported.pop(hit)
        ok = any((w in text.lower() or not v and "missing" in text.lower()) and c.lower() in text.lower()
                 and (v in text or repr(v)[1:-1] in text) for w, c, v in reasons)
        if not ok:
            out.append(f"Reason for line {hit} should be \"{ideal}\", but it is \"{text}\".")
    if reported:
        out.append(f"These lines are reported as skipped but are valid or do not exist: {sorted(reported)[:6]}.")
    return out


def _run_case(folder, args, csv_path, out_path, cfg, strict):
    before = csv_path.read_bytes()
    try:
        r = subprocess.run([sys.executable, "summarize.py", *args], cwd=folder, text=True,
                           capture_output=True, timeout=30, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return ["The script did not finish within 30 seconds. It must not wait for input or loop forever."]
    if r.returncode:
        return [f"The script crashed or exited with code {r.returncode}:\n{(r.stderr or r.stdout)[-700:]}"]
    if csv_path.read_bytes() != before:
        return ["The script changed the input CSV. It must only read it."]
    if not out_path.is_file():
        return [f"The script did not write {out_path.name}. Output path = second argument, or 'summary.json'."]
    try:
        text = out_path.read_bytes().decode("utf-8")
        got = json.loads(text)
    except ValueError as e:
        return [f"{out_path.name} is not valid UTF-8 JSON: {e}"]
    if not strict:
        return []
    want, skipped, used = _expected(csv_path, cfg)
    out = _compare_json(got, want, cfg["GROUP_KEY"])
    if not out and text != json.dumps(got, indent=2, ensure_ascii=False) + "\n":
        out.append("JSON layout: use json.dumps(result, indent=2, ensure_ascii=False) and end the file with one newline.")
    return out[:5] + _compare_console(r.stdout, skipped, used)[:4]


def _write_test_csv(path, cfg):
    header, _, _, delim = load(cfg["DEFAULT_INPUT"])
    idx = [header.index(cfg[c].strip()) for c in CONSTANTS[1:4]]
    slash = cfg["DATE_FORMATS"][1]
    impossible = "31/04/2031" if slash == DAY else "04/31/2031"
    cases = [
        ("2031-03-05", "alpha", "1,000.10"),
        (datetime(2031, 2, 24).strftime(slash), " ALPHA ", "0.1"),
        (datetime(2031, 3, 5).strftime(slash), "Alpha", "0.2"),
        None,
        ("2031-02-07", "alpha", "0.2"),
        ("2031-02-07", "alpha", "0.2"),
        "cut",
        ("2031-02-30", "Beta", "10"),
        (impossible, "Beta", "10"),
        ("soon", "Beta", "10"),
        ("2031-03-09", "  ", "10"),
        ("2031-03-09", "Onlybad", ""),
        ("2031-03-09", "Onlybad", "abc"),
        ("2031-03-09", "Onlybad", "NaN"),
        ("2031-03-09", "Onlybad", "inf"),
        (" 2031-03-10 ", "énergie", " 7.125 "),
        ("2031-03-11", "beta", "-5.05"),
        ("2030-12-31", "Zeta", "3"),
    ]
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, delimiter=delim)
    # Keep the raw header names, including any odd spaces the student's constants rely on.
    raw = Path(cfg["DEFAULT_INPUT"]).read_bytes().decode("utf-8-sig", errors="replace")
    writer.writerow(next(csv.reader(io.StringIO(raw, newline=""), delimiter=delim)))
    for case in cases:
        if case is None:
            buf.write("\r\n")
            continue
        row = ["x"] * len(header)
        for i, v in zip(idx, ("2031-03-08", "Beta", "10") if case == "cut" else case):
            row[i] = v
        writer.writerow(row[:max(idx)] if case == "cut" else row)
    path.write_bytes(buf.getvalue().encode("utf-8-sig"))
    return buf.getvalue().replace("\r\n", "\n")


def check_script(brief):
    brief = brief or {}
    if not Path("summarize.py").is_file():
        return ["summarize.py does not exist in the task folder. Create it with write_file."]
    try:
        cfg = read_config()
    except SyntaxError as e:
        return [f"summarize.py has a syntax error on line {e.lineno}: {e.msg}. Line: {(e.text or '').strip()!r}"]
    problems = _config_problems(cfg, brief)
    if problems:
        return problems

    # If other behaviour was explicitly decided, only check that the script runs and writes JSON.
    bad_rows = str(brief.get("bad_row_handling", "")).lower()
    shape = str(brief.get("output_structure", "")).lower()
    strict = not (re.search(r"\b(stop|abort|repair)", bad_rows) and "skip" not in bad_rows) \
        and not re.search(r"\b(array|list of|flat)\b", shape)

    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        shutil.copy("summarize.py", tmp / "summarize.py")
        real = tmp / cfg["DEFAULT_INPUT"]
        real.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(cfg["DEFAULT_INPUT"], real)
        fresh = tmp / "summary.json"
        problems = _run_case(tmp, [], real, fresh, cfg, strict)
        if problems:
            return ["Running 'python summarize.py' on the real CSV: " + p for p in problems]
        if strict:
            test = tmp / "test_input.csv"
            shown = _write_test_csv(test, cfg)
            problems = _run_case(tmp, [test.name, "test_output.json"], test, tmp / "test_output.json", cfg, True)
            if problems:
                return ["Running 'python summarize.py test_input.csv test_output.json': " + p for p in problems] + [
                    "That test CSV (starts with a BOM, CRLF line endings) was:\n" + shown]
        mine = Path("summary.json")
        if not mine.is_file() or mine.read_bytes() != fresh.read_bytes():
            return ["The script is correct, but summary.json in the task folder is missing or old. "
                    "Run: python summarize.py   then finish."]
    return []

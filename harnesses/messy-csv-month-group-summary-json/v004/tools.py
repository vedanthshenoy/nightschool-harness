"""Tools for the student: look at the CSV, save one function, recalculate the result."""
import ast
import csv
import glob
import json
import os
import re
import textwrap
from collections import Counter
from datetime import datetime
from decimal import Decimal, InvalidOperation

ISO, DAY_FIRST, MONTH_FIRST = "%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y"
FUNCTIONS = ("parse_month", "parse_amount", "check_row", "read_rows", "add_up", "build_output", "main")


def _script():
    for path in sorted(glob.glob("*.py")):
        if path in ("tools.py", "checks.py"):
            continue
        with open(path, encoding="utf-8", errors="replace") as f:
            if "INPUT_FILE" in f.read():
                return path
    return "summarize.py"


def _read(path):
    rows, blank = [], 0
    with open(path, newline="", encoding="utf-8-sig", errors="replace") as f:
        reader = csv.reader(f)
        header = [h.strip() for h in next(reader, [])]
        for values in reader:
            if any(v.strip() for v in values):
                rows.append((reader.line_num, values))
            else:
                blank += 1
    return header, rows, blank


def _month(text, formats):
    for fmt in formats:
        try:
            return datetime.strptime(text.strip(), fmt).strftime("%Y-%m")
        except ValueError:
            pass
    return None


def _number(text):
    try:
        number = Decimal(text.strip().replace(",", ""))
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def _some(items, limit=8):
    items = list(dict.fromkeys(items))
    more = f" and {len(items) - limit} more" if len(items) > limit else ""
    return ", ".join(repr(i[:40]) for i in items[:limit]) + more


def _describe(name, values):
    filled = [v for v in values if v]
    empty = len(values) - len(filled)
    start = f"- {name!r}: "
    end = f"; empty or absent in {empty} rows" if empty else ""
    if not filled:
        return start + "always empty"
    dates = [v for v in filled if _month(v, [ISO, DAY_FIRST, MONTH_FIRST])]
    numbers = [v for v in filled if _number(v) is not None]
    if len(dates) * 2 >= len(filled):
        slash = [v for v in dates if "/" in v]
        day = [v for v in slash if not _month(v, [MONTH_FIRST])]
        month = [v for v in slash if not _month(v, [DAY_FIRST])]
        text = f"DATES, {len(dates) - len(slash)} like YYYY-MM-DD, {len(slash)} with slashes"
        if slash:
            order = "month-first" if len(month) > len(day) else "day-first"
            text += (f" ({len(day)} can only be day-first {_some(day, 2)}; "
                     f"{len(month)} can only be month-first {_some(month, 2)}; so read them {order})")
        bad = [v for v in filled if v not in dates]
        if bad:
            text += f"; not valid dates: {_some(bad)}"
        return start + text + end
    if len(numbers) * 2 >= len(filled):
        commas = sum("," in v for v in numbers)
        text = f"NUMBERS such as {_some(numbers, 3)}, {commas} with thousands commas"
        bad = [v for v in filled if _number(v) is None]
        if bad:
            text += f"; not numbers: {_some(bad)}"
        return start + text + end
    names = Counter(v.title() for v in filled)
    text = f"TEXT, {len(names)} different values in {len(filled)} rows: {_some([n for n, _ in names.most_common()])}"
    if len(set(filled)) > len(names):
        text += "; some differ only in upper/lower case"
    return start + text + end


def inspect_csv():
    paths = sorted(glob.glob("*.csv")) or sorted(glob.glob("**/*.csv", recursive=True))
    if not paths:
        return "No .csv file found. Use list_files to find the data file."
    out = []
    for path in paths[:3]:
        header, rows, blank = _read(path)
        out.append(f"CSV facts for {path}: {len(rows)} data rows, {blank} blank lines. Columns:")
        for i, name in enumerate(header):
            out.append(_describe(name, [v[i].strip() if i < len(v) else "" for _, v in rows]))
        short = [str(line) for line, v in rows if len(v) < len(header)]
        if short:
            out.append(f"Rows with too few fields at lines: {', '.join(short[:15])}")
    return "\n".join(out)


def _bound(alias):
    return alias.asname or alias.name.split(".")[0]


def _missing_imports(imports, function, old_body):
    """Import lines for names that the function uses and the script does not import yet."""
    known = {_bound(a) for n in old_body if isinstance(n, (ast.Import, ast.ImportFrom)) for a in n.names}
    used = {n.id for n in ast.walk(function) if isinstance(n, ast.Name)}
    out = []
    for node in imports:
        for alias in node.names:
            if _bound(alias) in known or _bound(alias) not in used:
                continue
            known.add(_bound(alias))
            if isinstance(node, ast.Import):
                out.append(ast.unparse(ast.Import(names=[alias])))
            else:
                out.append(ast.unparse(ast.ImportFrom(module=node.module, names=[alias], level=node.level)))
    return out


def _assigned(node):
    return {t.id for t in node.targets if isinstance(t, ast.Name)} if isinstance(node, ast.Assign) else set()


def save_function(name, code):
    if name not in FUNCTIONS:
        return (f"NOT SAVED. The script has only these functions: {', '.join(FUNCTIONS)}. "
                "The imports and constants are already in it. Save the function from your goal, or call finish if it is saved.")
    script = _script()
    if not os.path.exists(script):
        return f"NOT SAVED. {script} does not exist yet. Create it with write_file first."
    code = re.sub(r"^\s*```\w*\s*$", "", code, flags=re.M)
    code = textwrap.dedent(code).strip("\n")
    lines = code.splitlines()
    try:
        body = ast.parse(code).body
    except SyntaxError as e:
        number = min(max(e.lineno or 1, 1), max(len(lines), 1))
        shown = lines[number - 1].strip() if lines else ""
        return f"NOT SAVED. Syntax error in line {number} of your code: {shown}   ({e.msg}). Send the whole function again."

    with open(script, encoding="utf-8") as f:
        old = f.read()
    try:
        old_body = ast.parse(old).body
    except SyntaxError as e:
        return f"NOT SAVED. {script} itself has a syntax error in line {e.lineno}: {e.msg}."
    constants = {c for node in old_body for c in _assigned(node) if c.isupper()}

    function = function_node = guard = None
    imports, ignored = [], []
    for node in body:
        text = "\n".join(lines[node.lineno - 1:node.end_lineno])
        if isinstance(node, ast.FunctionDef) and node.name == name:
            function, function_node = text, node
        elif isinstance(node, ast.If):
            guard = text
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            imports.append(node)
        elif _assigned(node) and _assigned(node) <= constants:
            continue  # a repeated constant: the script already has it
        else:
            ignored.append(text.splitlines()[0][:60])
    if function is None:
        return f"NOT SAVED. The code must contain 'def {name}(' at the left margin."

    repeated = sorted({n.lineno for n in ast.walk(function_node)
                       if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store) and n.id in constants})
    if repeated:
        shown = "\n".join(lines[n - 1].strip() for n in repeated)
        return (f"NOT SAVED. These constants already exist at the top of the script. Delete these lines from {name} "
                f"and send the whole function again (for a changed value use a new lower-case name):\n{shown}")

    old_lines = old.splitlines()
    drop = set()
    for node in old_body:
        if isinstance(node, ast.If):
            guard = guard or "\n".join(old_lines[node.lineno - 1:node.end_lineno])
        elif not (isinstance(node, ast.FunctionDef) and node.name == name):
            continue
        drop.update(range(node.lineno - 1, node.end_lineno))
    kept = "\n".join(l for i, l in enumerate(old_lines) if i not in drop).strip("\n")
    new_imports = _missing_imports(imports, function_node, old_body)
    parts = ["\n".join(new_imports + [kept]), function] + ([guard] if guard else [])
    text = re.sub(r"\n{4,}", "\n\n\n", "\n\n\n".join(parts)) + "\n"
    with open(script, "w", encoding="utf-8") as f:
        f.write(text)
    message = f"Saved {name} in {script}."
    if ignored:
        message += (f" Only {name} was saved; these other parts were ignored: {'; '.join(ignored[:4])}. "
                    f"If {name} needs them, put them inside {name}.")
    return message


def _constants():
    found = {}
    with open(_script(), encoding="utf-8") as f:
        for node in ast.parse(f.read()).body:
            if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
                try:
                    found[node.targets[0].id] = ast.literal_eval(node.value)
                except ValueError:
                    pass
    return found


def cross_check():
    try:
        c = _constants()
        header, rows, blank = _read(c["INPUT_FILE"])
        with open(c["OUTPUT_FILE"], encoding="utf-8") as f:
            data = json.load(f)
        date_col, group_col, value_col = c["DATE_COL"], c["GROUP_COL"], c["VALUE_COL"]
        formats, groups_key = c["DATE_FORMATS"], c["GROUPS_KEY"]
    except (OSError, KeyError, SyntaxError, ValueError) as e:
        return f"Cross-check NOT DONE: {type(e).__name__}: {e}"

    groups, months, skipped, left_out = {}, {}, [], []
    slashes = commas = 0
    spellings = {}
    for line, values in rows:
        row = dict(zip(header, values))
        date, raw, value = row.get(date_col, "").strip(), row.get(group_col, ""), row.get(value_col, "").strip()
        month, group, number = _month(date, formats), raw.strip().title(), _number(value)
        if month is None or not group:
            reason = f"invalid {date_col} {date!r}" if month is None else f"missing {group_col}"
            if number is not None:
                left_out.append((line, number))
        elif number is None:
            reason = f"invalid {value_col} {value!r}" if value else f"missing {value_col}"
        else:
            entry = groups.setdefault((month, group), [Decimal(0), 0])
            entry[0] += number
            entry[1] += 1
            entry = months.setdefault(month, [Decimal(0), 0])
            entry[0] += number
            entry[1] += 1
            slashes += "/" in date
            commas += "," in value
            spellings.setdefault(group, set()).add(raw)
            continue
        skipped.append(f"  line {line}: {reason}")

    different = []
    try:
        for month, (total, _) in months.items():
            if data[month]["total"] != float(total):
                different.append(f"{month} total: JSON {data[month]['total']}, recalculated {total}")
        for (month, group), (total, count) in groups.items():
            got = data[month][groups_key].get(group)
            if not got or got["total"] != float(total) or got["count"] != count:
                different.append(f"{month} {group}: JSON {got}, recalculated {total}, {count} rows")
        if set(data) != set(months):
            different.append(f"months: JSON {sorted(data)}, recalculated {sorted(months)}")
    except (KeyError, TypeError, AttributeError):
        different.append("the JSON has another structure than month -> total and groups, so it was not compared")

    used = sum(count for _, count in months.values())
    out = [f"Cross-check: totals recalculated from the raw rows of {c['INPUT_FILE']} without using the script."]
    if different:
        out.append("DIFFERENT from the JSON: " + "; ".join(different[:5]))
    else:
        out.append(f"MATCH: all {len(months)} month totals and all {len(groups)} group totals and counts in {c['OUTPUT_FILE']} are the same.")
    out.append(f"{used} used + {len(skipped)} skipped = {len(rows)} non-blank data rows. {blank} blank lines ignored.")
    out.append("Month, total, rows used:")
    out += [f"  {m}, {months[m][0]:f}, {months[m][1]}" for m in sorted(months)]
    out.append(f"Skipped rows ({len(skipped)}):")
    out += skipped[:60] or ["  none"]
    if len(skipped) > 60:
        out.append(f"  and {len(skipped) - 60} more, all printed by the script")
    total = sum((n for _, n in left_out), Decimal(0))
    where = ", ".join(f"line {line}: {n:f}" for line, n in left_out[:15])
    out.append(f"Valid amounts left out because of a bad date or group: {total:f}" + (f" ({where})" if where else ""))
    merged = [g for g, s in sorted(spellings.items()) if len(s) > 1]
    out.append(f"Normalized: {slashes} slash dates read with {[f for f in formats if '/' in f]}, {commas} amounts with thousands commas, "
               f"case/space variants merged for: {', '.join(merged[:15]) or 'none'}")
    out.append(f"Run again: python {_script()} [input.csv] [output.json]")
    return "\n".join(out)

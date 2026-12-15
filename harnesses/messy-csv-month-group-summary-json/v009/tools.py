"""Tools for the student: look at the CSV, save one function, recalculate the result."""
import ast
import csv
import glob
import json
import os
import re
import subprocess
import sys
import textwrap
from collections import Counter
from datetime import datetime
from decimal import Decimal, InvalidOperation

ISO, DAY_FIRST, MONTH_FIRST = "%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y"
# the functions of the script, in the order of the steps
FUNCTIONS = ["parse_month", "parse_amount", "check_row", "read_rows", "add_up", "build_output", "main"]
# what each function returns: (number of values, description)
RETURNS = {"parse_month": (1, "one month text or None"), "parse_amount": (1, "one Decimal or None"),
           "check_row": (4, "4 values: month, group, amount, reason"),
           "read_rows": (1, "one list of (line, row) pairs"),
           "add_up": (3, "3 values: groups, used, skipped"), "build_output": (1, "one dict")}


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


def _imported(node):
    """The names that an import statement creates."""
    return [a.asname or a.name.split(".")[0] for a in node.names]


def _bad_import(node):
    """True for an import that is relative, outside the standard library, or of one of the script's own functions."""
    stdlib = getattr(sys, "stdlib_module_names", ())
    if isinstance(node, ast.ImportFrom):
        if node.level or not node.module or node.module.split(".")[0] not in stdlib:
            return True
        return any(a.name in FUNCTIONS for a in node.names)
    return any(a.name.split(".")[0] not in stdlib or a.name.split(".")[0] in FUNCTIONS for a in node.names)


def _interface_problems(function_node, lines, old_body, name):
    """Calls to the script's existing functions that do not fit their signature or return shape."""
    params = {n.name: n.args for n in old_body if isinstance(n, ast.FunctionDef) and n.name != name}
    out = []
    for node in ast.walk(function_node):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in params:
            if any(isinstance(a, ast.Starred) for a in node.args) or any(k.arg is None for k in node.keywords):
                continue
            args = params[node.func.id]
            most = len(args.args)
            least = most - len(args.defaults)
            given = len(node.args) + len(node.keywords)
            if not least <= given <= most:
                sig = ", ".join(a.arg for a in args.args)
                out.append(f"the line   {lines[node.lineno - 1].strip()}   gives {node.func.id} {given} values, "
                           f"but the script has def {node.func.id}({sig}), which takes {most}")
        elif (isinstance(node, ast.Assign) and isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Name)
              and node.value.func.id in params and node.value.func.id in RETURNS):
            target = node.targets[0]
            count, shape = RETURNS[node.value.func.id]
            if isinstance(target, (ast.Tuple, ast.List)) and len(target.elts) != count:
                out.append(f"the line   {lines[node.lineno - 1].strip()}   unpacks {len(target.elts)} values, "
                           f"but {node.value.func.id} returns {shape}")
    return list(dict.fromkeys(out))


def _own_nodes(function_node):
    """All nodes of the function itself, without the bodies of functions nested inside it."""
    stack = list(function_node.body)
    while stack:
        node = stack.pop()
        yield node
        for child in ast.iter_child_nodes(node):
            if not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
                stack.append(child)


def _return_problems(function_node, lines, name):
    """Return lines that give another number of values than the function's fixed return shape."""
    if name not in RETURNS:
        return []
    count, shape = RETURNS[name]
    out = []
    for node in _own_nodes(function_node):
        if not isinstance(node, ast.Return):
            continue
        value = node.value
        if isinstance(value, ast.Tuple):
            if any(isinstance(e, ast.Starred) for e in value.elts):
                continue
            given = len(value.elts)
        elif value is None or isinstance(value, ast.Constant):
            given = 1
        else:
            continue  # a name or a call: its shape cannot be seen here
        if given != count:
            out.append(f"the line   {lines[node.lineno - 1].strip()}   returns {given} value{'s' if given != 1 else ''}")
    return list(dict.fromkeys(out))


def _needed_imports(nodes, known, function):
    """Import lines for names that the function uses and the script does not have yet."""
    used = {n.id for n in ast.walk(function) if isinstance(n, ast.Name)}
    out = []
    for node in nodes:
        for alias, name in zip(node.names, _imported(node)):
            if name not in used or name in known:
                continue
            known = known | {name}
            if isinstance(node, ast.ImportFrom):
                out.append(ast.unparse(ast.ImportFrom(module=node.module, names=[alias], level=node.level)))
            else:
                out.append(ast.unparse(ast.Import(names=[alias])))
    return out


def _run_script(script):
    try:
        done = subprocess.run([sys.executable, script], capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=30, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    except subprocess.TimeoutExpired:
        return f"Then ran python {script}: it did not stop after 30 seconds."
    if done.returncode:
        tail = " | ".join(l.strip() for l in done.stderr.strip().splitlines()[-4:])
        return f"Then ran python {script}: it crashed: {tail}"
    return f"Then ran python {script}. It printed:\n{done.stdout.strip()[:1500]}\nNow call finish."


def save_function(name, code):
    script = _script()
    if not os.path.exists(script):
        return f"NOT SAVED. {script} does not exist yet. Create it with write_file first."
    if name not in FUNCTIONS:
        return (f"NOT SAVED. The script needs no function {name}. Its imports and constants already exist. "
                "Save only the function named in the goal, or call finish if it is saved.")
    with open(script, encoding="utf-8") as f:
        old = f.read()
    try:
        old_body = ast.parse(old).body
    except SyntaxError as e:
        return f"NOT SAVED. {script} itself has a syntax error in line {e.lineno}: {e.msg}."
    defined = {n.name for n in old_body if isinstance(n, ast.FunctionDef)}
    if any(f not in defined for f in FUNCTIONS[:FUNCTIONS.index(name)]):
        return f"NOT SAVED. {name} belongs to a later step. If the function named in the goal is saved, call finish now."
    constants = {t.id for n in old_body if isinstance(n, ast.Assign) for t in n.targets if isinstance(t, ast.Name)}
    known = {i for n in old_body if isinstance(n, (ast.Import, ast.ImportFrom)) and not _bad_import(n)
             for i in _imported(n)}

    code = re.sub(r"^\s*```\w*\s*$", "", code, flags=re.M)
    code = textwrap.dedent(code).strip("\n")
    lines = code.splitlines()
    try:
        body = ast.parse(code).body
    except SyntaxError as e:
        number = min(max(e.lineno or 1, 1), max(len(lines), 1))
        shown = lines[number - 1].strip() if lines else ""
        return f"NOT SAVED. Syntax error in line {number} of your code: {shown}   ({e.msg}). Send the whole function again."
    function = function_node = guard = None
    imports, ignored = [], []
    for node in body:
        text = "\n".join(lines[node.lineno - 1:node.end_lineno])
        if isinstance(node, ast.FunctionDef) and node.name == name:
            function, function_node = text, node
        elif isinstance(node, ast.If):
            if name == "main":
                guard = text
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            if _bad_import(node):
                ignored.append(text.splitlines()[0][:60])
            else:
                imports.append(node)
        elif isinstance(node, ast.Assign) and all(isinstance(t, ast.Name) and t.id in constants for t in node.targets):
            pass  # a repeated constant: the script already has it
        else:
            ignored.append(text.splitlines()[0][:60])
    if function is None:
        return f"NOT SAVED. The code must contain 'def {name}(' at the left margin."

    bad = [n.lineno for n in ast.walk(function_node) if isinstance(n, (ast.Import, ast.ImportFrom)) and _bad_import(n)]
    if bad:
        shown = "; ".join(lines[n - 1].strip() for n in sorted(set(bad)))
        return (f"NOT SAVED. The functions of the script are already in {script}, not in other files. "
                f"Delete these lines inside {name} and call the functions directly: {shown}")

    repeated = set()
    for node in ast.walk(function_node):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store) and node.id in constants:
            repeated.add(node.lineno)
        elif isinstance(node, (ast.Import, ast.ImportFrom)) and all(i in known for i in _imported(node)):
            repeated.add(node.lineno)
    if repeated:
        shown = "; ".join(lines[n - 1].strip() for n in sorted(repeated))
        return (f"NOT SAVED. The top of the script already has these imports and constants. "
                f"Delete these lines inside {name} and save it again: {shown}")

    wrong_returns = _return_problems(function_node, lines, name)
    if wrong_returns:
        return (f"NOT SAVED. {name} must return {RETURNS[name][1]}, but " + "; ".join(wrong_returns[:3]) + ". "
                f"If this code does the job of another function, that function is already saved and tested in {script}: "
                f"do not save it under the name {name}. Save only the function named in the goal, "
                "or call finish if it is saved.")

    mismatches = _interface_problems(function_node, lines, old_body, name)
    if mismatches:
        message = (f"NOT SAVED. The other functions in {script} are already saved and tested. Call them as they are: "
                   + "; ".join(mismatches[:3]) + ".")
        if name == "main":
            message += " In main, write exactly this line: groups, used, skipped = add_up(read_rows(in_path))"
        return message + f" Then save {name} again."

    old_lines = old.splitlines()
    drop = set()
    for node in old_body:
        if isinstance(node, ast.If):
            guard = guard or "\n".join(old_lines[node.lineno - 1:node.end_lineno])
        elif isinstance(node, (ast.Import, ast.ImportFrom)) and _bad_import(node):
            pass  # a broken import from an earlier save: remove it
        elif not (isinstance(node, ast.FunctionDef) and node.name == name):
            continue
        drop.update(range(node.lineno - 1, node.end_lineno))
    kept = "\n".join(l for i, l in enumerate(old_lines) if i not in drop).strip("\n")
    new_imports = _needed_imports(imports, known, function_node)
    parts = ["\n".join(new_imports + [kept]), function] + ([guard] if guard else [])
    text = re.sub(r"\n{4,}", "\n\n\n", "\n\n\n".join(parts)) + "\n"
    with open(script, "w", encoding="utf-8") as f:
        f.write(text)
    message = f"Saved {name} in {script}."
    if ignored:
        message += (f" Only {name} was saved. The script keeps its own tested versions of everything else, "
                    f"so these other parts were ignored: {'; '.join(ignored[:4])}")
    if name == "main":
        if not guard:
            return message + (' The last lines are missing. Save main again and put below it, not indented: '
                              'if __name__ == "__main__": and then, indented, main()')
        message += " " + _run_script(script)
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

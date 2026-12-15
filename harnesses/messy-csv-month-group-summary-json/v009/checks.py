"""Each check tests one function of the student's script on small inputs."""
import ast
import csv
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import traceback
from datetime import datetime
from decimal import Decimal, InvalidOperation

ISO, DAY_FIRST, MONTH_FIRST = "%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y"
MARK = "(stated in the request"
GUARD = 'if __name__ == "__main__":'


# ---------- what the request changed ----------

def _own(brief, name):
    """The part the user stated, or '' when the default applies."""
    text = str(brief.get(name, ""))
    return text.split(MARK)[0] if MARK in text else ""


def _says(brief, name, words):
    return bool(re.search(rf"\b({words})\b", _own(brief, name), re.I))


def _custom_bad(brief):
    return _says(brief, "bad_row_handling", "stop|abort|fail|repair|fix|zero|guess|correct|json|separate|file")


def _custom_names(brief):
    return _says(brief, "category_normalization", "no|not|don't|separate|distinct|upper|uppercase|lower|lowercase|exact|as is")


def _custom_shape(brief):
    return _says(brief, "output_structure", "list|array|flat|records|wrapper|rows|under|inside")


def _extra_metrics(brief):
    words = "average|averages|avg|mean|min|max|minimum|maximum|median|grand|highest|lowest|percent|percentage|share|overall"
    return _says(brief, "metrics", words) or _says(brief, "output_structure", words)


# ---------- loading and calling the script ----------

def _script():
    for path in sorted(glob.glob("*.py")):
        if path in ("tools.py", "checks.py"):
            continue
        with open(path, encoding="utf-8", errors="replace") as f:
            if "INPUT_FILE" in f.read():
                return path
    return "summarize.py"


def _load():
    script = _script()
    if not os.path.exists(script):
        return {}, [f"{script} does not exist. Create it with write_file."]
    with open(script, encoding="utf-8") as f:
        source = f.read()
    lines = source.splitlines()
    space = {"__name__": "student_script"}
    try:
        exec(compile(source, "student_script", "exec"), space)
    except SyntaxError as e:
        line = lines[e.lineno - 1].strip() if e.lineno and e.lineno <= len(lines) else ""
        return {}, [f"{script} line {e.lineno} has a syntax error: {line}   ({e.msg})"]
    except (Exception, SystemExit) as e:
        return {}, [f"{script} crashes when loaded: {type(e).__name__}: {e}"]
    space["__source__"] = source
    return space, []


def _short(value):
    text = repr(value)
    return text if len(text) <= 420 else text[:420] + "..."


def _call(space, name, arg, shown=None):
    """Return (value, problem)."""
    if not callable(space.get(name)):
        return None, f"The script has no function {name}. Save it with save_function(name=\"{name}\", code=...)."
    try:
        return space[name](arg), None
    except (Exception, SystemExit) as e:
        lines, line = space["__source__"].splitlines(), ""
        for frame in traceback.extract_tb(e.__traceback__):
            if frame.filename == "student_script":
                line = lines[frame.lineno - 1].strip()
        hint = ""
        if "has no attribute 'datetime'" in str(e):
            hint = " Write datetime.strptime(...), not datetime.datetime.strptime(...)."
        elif isinstance(e, NameError):
            hint = " Use only names that the goal lists, or create this name earlier in the function."
        return None, (f"called {name}({shown or _short(arg)}): crashed with {type(e).__name__}: {e}. "
                      f"The line that failed: {line}{hint}")


def _wrong(name, arg, got, expected, hint):
    return f"called {name}({arg}): got {_short(got)}, expected {_short(expected)}. {hint}"


def _run_cases(space, name, cases):
    problems = []
    for arg, expected, hint in cases:
        got, problem = _call(space, name, arg)
        if problem:
            return [problem]
        if got != expected or type(got) is not type(expected):
            problems.append(_wrong(name, repr(arg), got, expected, hint))
    return problems[:2]


# ---------- setup ----------

def _read(path):
    with open(path, newline="", encoding="utf-8-sig", errors="replace") as f:
        reader = csv.reader(f)
        header = [h.strip() for h in next(reader, [])]
        return header, [v for v in reader if any(x.strip() for x in v)]


def _is_date(text, formats=(ISO, DAY_FIRST, MONTH_FIRST)):
    for fmt in formats:
        try:
            datetime.strptime(text, fmt)
            return True
        except ValueError:
            pass
    return False


def _is_number(text):
    try:
        return Decimal(text.replace(",", "")).is_finite()
    except InvalidOperation:
        return False


def _slash_format(brief, dates):
    own = _own(brief, "slash_date_order")
    match = re.search(r"(day.?first|dd?/mm?)|(month.?first|mm?/dd?)", own, re.I)
    if match:
        return DAY_FIRST if match.group(1) else MONTH_FIRST
    slash = [d for d in dates if "/" in d and _is_date(d)]
    only_day = sum(not _is_date(d, [MONTH_FIRST]) for d in slash)
    only_month = sum(not _is_date(d, [DAY_FIRST]) for d in slash)
    return MONTH_FIRST if only_month > only_day else DAY_FIRST


def _not_setup(source):
    """First lines of everything that is not an import, a constant or a docstring."""
    lines, found = source.splitlines(), []
    for node in ast.parse(source).body:
        docstring = isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
        if not docstring and not isinstance(node, (ast.Import, ast.ImportFrom, ast.Assign)):
            found.append(lines[node.lineno - 1].strip()[:60])
    return found


def _wanted_output(brief, chosen):
    """The output file name the request asks for.
    A .json name stated in any detail wins. If the file-name detail was stated but names no .json file
    (the request's own words went elsewhere), keep the student's plain .json name, read from the request.
    Otherwise the default summary.json."""
    stated = " ".join(_own(brief, name) for name in brief)
    files = re.findall(r"[\w.\-]+\.json\b", _own(brief, "file_names_and_invocation")) or \
        re.findall(r"[\w.\-]+\.json\b", stated)
    if files:
        return files[0]
    if (_own(brief, "file_names_and_invocation").strip() and isinstance(chosen, str)
            and re.fullmatch(r"[\w.\-]+\.json", chosen)):
        return chosen
    return "summary.json"


def check_setup(brief):
    space, problems = _load()
    if problems:
        return problems
    extra = _not_setup(space["__source__"])
    if extra:
        return [f"Write {_script()} again with write_file: only the imports and the constants, and stop after the DATE_FORMATS line. "
                f"Later steps add the functions. Leave out: {'; '.join(extra[:6])}"]
    names = ["INPUT_FILE", "OUTPUT_FILE", "DATE_COL", "GROUP_COL", "VALUE_COL", "GROUPS_KEY"]
    for name in names:
        if not isinstance(space.get(name), str) or not space[name] or "<" in space[name]:
            problems.append(f'Add a line {name} = "..." with the real value as text.')
    for name, line in [("csv", "import csv"), ("json", "import json"), ("sys", "import sys"),
                       ("Decimal", "from decimal import Decimal, InvalidOperation"),
                       ("InvalidOperation", "from decimal import Decimal, InvalidOperation")]:
        if name not in space:
            problems.append(f"Add this line at the top: {line}")
    if not hasattr(space.get("datetime"), "strptime"):
        problems.append("Add this line at the top: from datetime import datetime")
    if problems:
        return problems

    path = space["INPUT_FILE"]
    if os.path.isabs(path) or not os.path.isfile(path):
        return [f"INPUT_FILE = {path!r} is not a file in this folder. Use the CSV name from the notes."]
    header, rows = _read(path)
    date_col, group_col, value_col = space["DATE_COL"], space["GROUP_COL"], space["VALUE_COL"]
    for name in ("DATE_COL", "GROUP_COL", "VALUE_COL"):
        if space[name] not in header:
            problems.append(f"{name} = {space[name]!r} is not a header. Choose one of {header}.")
    if problems:
        return problems
    if len({date_col, group_col, value_col}) < 3:
        return ["DATE_COL, GROUP_COL and VALUE_COL must be three different headers."]

    columns = {h: [v[i].strip() for v in rows if i < len(v) and v[i].strip()] for i, h in enumerate(header)}

    def share(name, test):
        values = columns[name]
        return sum(map(test, values)) / len(values) if values else 0

    for name, chosen, test, kind in [("DATE_COL", date_col, _is_date, "dates"), ("VALUE_COL", value_col, _is_number, "numbers")]:
        best = max(header, key=lambda h: share(h, test))
        if share(best, test) > share(chosen, test) + 0.3:
            problems.append(f"{name} = {chosen!r} holds few {kind}. The column {best!r} holds {kind}.")

    own = _own(brief, "column_mapping")
    asked = [h for h in header if h and h not in (date_col, value_col)
             and re.search(rf"(?<!\w){re.escape(h)}(?!\w)", own, re.I)]
    if asked and group_col not in asked:
        problems.append(f"The request names the column {asked[0]!r}. Set GROUP_COL = {asked[0]!r}.")
    values = columns[group_col]
    if not asked and len(values) >= 10 and len({v.title() for v in values}) > 0.8 * len(values):
        problems.append(f"GROUP_COL = {group_col!r} has a different value in almost every row. "
                        "Choose the text column whose values repeat.")

    key = space["GROUPS_KEY"]
    words = [w for w in re.split(r"[^a-z0-9]+", group_col.lower()) if w]
    if not _own(brief, "output_structure"):
        if key == group_col or key != key.lower() or (words and not any(key.startswith(w[:2]) for w in words)):
            problems.append(f"GROUPS_KEY = {key!r} must be the plural of {group_col!r} in lower case.")

    wanted = [ISO, _slash_format(brief, columns[date_col])]
    formats = space.get("DATE_FORMATS")
    if not isinstance(formats, list) or formats[:2] != wanted:
        problems.append(f"Write this line: DATE_FORMATS = {json.dumps(wanted)}")

    output = _wanted_output(brief, space["OUTPUT_FILE"])
    if os.path.basename(space["OUTPUT_FILE"]) != output:
        problems.append(f'Write this line: OUTPUT_FILE = "{output}"')
    return problems


# ---------- single functions ----------

def check_parse_month(brief):
    space, problems = _load()
    if problems:
        return problems
    month_first = MONTH_FIRST in space["DATE_FORMATS"]
    loop = "Try every format in DATE_FORMATS before returning None: 'return None' belongs after the loop, not inside it."
    return _run_cases(space, "parse_month", [
        ("2026-10-05", "2026-10", 'Return the parsed date\'s strftime("%Y-%m").'),
        (" 2026-09-17 ", "2026-09", "Strip the text first: text = text.strip()"),
        ("10/24/2026" if month_first else "24/10/2026", "2026-10", loop),
        ("05/11/2026", "2026-05" if month_first else "2026-11", loop),
        ("2026-11-31", None, "Impossible dates must return None."),
        ("not a date", None, "Invalid text must return None."),
        ("", None, "Empty text must return None."),
    ])


def check_parse_amount(brief):
    space, problems = _load()
    if problems:
        return problems
    comma = 'Clean the text first: text = text.strip().replace(",", "")'
    return _run_cases(space, "parse_amount", [
        ("2747.89", Decimal("2747.89"), "Return Decimal(text), not a float."),
        (" 2,512.58 ", Decimal("2512.58"), comma),
        ("1,234,567.10", Decimal("1234567.10"), comma),
        ("-40.5", Decimal("-40.5"), "Negative numbers are valid."),
        ("abc", None, "On InvalidOperation return None."),
        ("", None, "Empty text must return None, not 0."),
        ("nan", None, "Add: if not number.is_finite(): return None"),
    ])


def _row(space, date, group, value):
    row = {space["DATE_COL"]: date, space["GROUP_COL"]: group, space["VALUE_COL"]: value}
    return {k: v for k, v in row.items() if v is not None}


def check_check_row(brief):
    space, problems = _load()
    if problems:
        return problems
    date, group, value = space["DATE_COL"], space["GROUP_COL"], space["VALUE_COL"]
    messy = "Software" if _custom_names(brief) else " SOFTWARE "
    name = "check_row"

    row = _row(space, "2026-10-05", messy, " 1,908.62 ")
    got, problem = _call(space, name, row)
    if problem:
        return [problem]
    if not isinstance(got, (tuple, list)) or len(got) != 4:
        return [_wrong(name, row, got, ("2026-10", "Software", Decimal("1908.62"), None), "Always return exactly 4 values.")]
    if _custom_names(brief):
        got = (got[0], "Software", got[2], got[3])
    expected = ("2026-10", "Software", Decimal("1908.62"), None)
    if tuple(got) != expected:
        problems.append(_wrong(name, row, got, expected,
                               "The group is row.get(GROUP_COL, \"\").strip().title(). The order is month, group, amount, None."))
    if _custom_bad(brief):
        return problems
    for row, reason in [
        (_row(space, "2026-10-05", "Food", None), f"missing {value}"),
        (_row(space, "2026-10-05", "Food", "  "), f"missing {value}"),
        (_row(space, "2026-10-05", "Food", "abc"), f"invalid {value} 'abc'"),
        (_row(space, "2026-11-31", "Food", "5"), f"invalid {date} '2026-11-31'"),
        (_row(space, "2026-10-05", " ", "5"), f"missing {group}"),
    ]:
        got, problem = _call(space, name, row)
        if problem:
            return problems + [problem]
        if not isinstance(got, (tuple, list)) or len(got) != 4 or got[3] != reason:
            problems.append(_wrong(name, row, got, (None, None, None, reason), "The 4th value is the reason text."))
    return problems[:2]


def check_read_rows(brief):
    space, problems = _load()
    if problems:
        return problems
    text = ('﻿day, kind ,price\r\n2026-10-05,Food,"1,200.5"\r\n\r\n2026-10-06,Rent\r\n'
            '   \r\n2026-10-07,Café,7,extra\r\n')
    expected = [(2, {"day": "2026-10-05", "kind": "Food", "price": "1,200.5"}),
                (4, {"day": "2026-10-06", "kind": "Rent"}),
                (6, {"day": "2026-10-07", "kind": "Café", "price": "7"})]
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "test.csv")
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        got, problem = _call(space, "read_rows", path, "a test csv")
    if problem:
        return [problem]
    shown = "a csv with the lines: day, kind ,price / 2026-10-05,Food,\"1,200.5\" / empty / 2026-10-06,Rent / only spaces / 2026-10-07,Café,7,extra"
    if not isinstance(got, list) or not all(isinstance(r, (tuple, list)) and len(r) == 2 and isinstance(r[1], dict) for r in got):
        return [_wrong("read_rows", shown, got, expected, "Return a list of pairs (line number, dict).")]
    if [tuple(r) for r in got] == expected:
        return []
    if [r[1] for r in got] == [r[1] for r in expected]:
        hint = "The line numbers are wrong. Use reader.line_num as the first value of each pair."
    elif got and "﻿day" in got[0][1]:
        hint = 'Open the file with encoding="utf-8-sig".'
    elif got and " kind " in got[0][1]:
        hint = "Strip the header names: header = [h.strip() for h in next(reader, [])]"
    elif len(got) > len(expected):
        hint = "Skip blank lines: if not any(v.strip() for v in values): continue"
    else:
        hint = "Use csv.reader and append (reader.line_num, dict(zip(header, values)))."
    return [_wrong("read_rows", shown, got, expected, hint)]


def check_add_up(brief):
    space, problems = _load()
    if problems:
        return problems
    if _custom_names(brief):
        # names follow the user's own rule, so take them from the tested check_row
        result, problem = _call(space, "check_row", _row(space, "2026-10-05", "Food", "1"))
        food = result[1] if not problem else "Food"
        result, problem = _call(space, "check_row", _row(space, "2026-10-05", "Rent", "1"))
        rent = result[1] if not problem else "Rent"
    else:
        food, rent = "Food", "Rent"
    rows = [(2, _row(space, "2026-10-05", "Food", "10.5")), (3, _row(space, "2026-10-06", "Food", "5")),
            (5, _row(space, "2026-11-01", "Rent", "7"))]
    skipped = []
    if not _custom_bad(brief):
        rows.insert(2, (4, _row(space, "2026-10-07", "Food", "")))
        skipped = [(4, f"missing {space['VALUE_COL']}")]
    expected = ({("2026-10", food): [Decimal("15.5"), 2], ("2026-11", rent): [Decimal("7"), 1]}, 3, skipped)
    got, problem = _call(space, "add_up", rows)
    if problem:
        return [problem]
    if not isinstance(got, (tuple, list)) or len(got) != 3 or not isinstance(got[0], dict) or not isinstance(got[2], list):
        return [_wrong("add_up", rows, got, expected, "End with: return groups, used, skipped")]
    groups = {k: list(v) if isinstance(v, (tuple, list)) else v for k, v in got[0].items()}
    if groups != expected[0]:
        problems.append(_wrong("add_up", rows, groups, expected[0],
                               "This is the 1st returned value. The key is (month, group), the value is [total, count]."))
    if got[1] != 3:
        problems.append(f"add_up: the 2nd returned value, used, is {got[1]!r}, expected 3. Add 1 to used for every good row only.")
    if [tuple(s) if isinstance(s, list) else s for s in got[2]] != skipped:
        problems.append(f"add_up: the 3rd returned value, skipped, is {_short(got[2])}, expected {skipped}. Use skipped.append((line, reason))")
    return problems


# ---------- output and whole script ----------

def _covers(got, want, extra):
    if isinstance(want, dict):
        return (isinstance(got, dict) and all(k in got and _covers(got[k], v, extra) for k, v in want.items())
                and (extra or len(got) == len(want)))
    return got == want


def _compare(got, want, key, extra):
    """'' when fine, otherwise a hint."""
    if not _covers(got, want, extra):
        return "Compare the two and fix the part that differs."
    if [m for m in got if m in want] != list(want):
        return "Months must be in ascending order: loop over sorted(groups)."
    for month in want:
        if list(got[month][key]) != list(want[month][key]):
            return "Groups must be in alphabetical order: loop over sorted(groups)."
    return ""


def check_build_output(brief):
    space, problems = _load()
    if problems:
        return problems
    key = space["GROUPS_KEY"]
    groups = {("2026-11", "Rent"): [Decimal("10.10"), 1], ("2026-10", "Travel"): [Decimal("0.2"), 2],
              ("2026-10", "Food"): [Decimal("0.1"), 1]}
    want = {"2026-10": {"total": 0.3, key: {"Food": {"total": 0.1, "count": 1}, "Travel": {"total": 0.2, "count": 2}}},
            "2026-11": {"total": 10.1, key: {"Rent": {"total": 10.1, "count": 1}}}}
    got, problem = _call(space, "build_output", groups)
    if problem:
        return [problem]
    try:
        json.dumps(got)
    except TypeError as e:
        return [f"build_output returned a value that JSON cannot store ({e}). Got {_short(got)}. "
                "Use float(total) for each group and float(...) for each month total at the end."]
    if not got:
        return [_wrong("build_output", groups, got, want, "End with: return result")]
    if _custom_shape(brief):
        return []
    hint = _compare(got, want, key, _extra_metrics(brief))
    if hint and isinstance(got, dict) and isinstance(got.get("2026-10"), dict) and got["2026-10"].get("total") == 0.1 + 0.2:
        hint = 'Add the month total as Decimal and convert it with float(...) only in the second loop.'
    return [_wrong("build_output", groups, got, want, hint)] if hint else []


def _run(script, args, cwd):
    """Return (stdout, problem)."""
    shown = " ".join(["python", script] + [os.path.basename(a) for a in args])
    try:
        done = subprocess.run([sys.executable, script, *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=30, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    except subprocess.TimeoutExpired:
        return "", f"{shown} did not stop after 30 seconds."
    if done.returncode:
        tail = " | ".join(l.strip() for l in done.stderr.strip().splitlines()[-4:])
        return "", f"{shown} crashed: {tail}"
    return done.stdout, None


def _newline_fix(source):
    """Quote the line of main that writes the file without a final newline, and its replacement."""
    start = "The JSON file does not end with a newline. In main, "
    end = " Change nothing else and save the whole main again with save_function."
    for node in ast.parse(source).body:
        if not (isinstance(node, ast.FunctionDef) and node.name == "main"):
            continue
        for line in source.splitlines()[node.lineno - 1:node.end_lineno]:
            line = line.strip()
            match = re.fullmatch(r"(\w+)\.write\((.+)\)", line)
            if match:
                return f"{start}replace the line   {line}   with the line   print({match[2]}, file={match[1]}){end}"
            if line.startswith("json.dump("):
                new = "print(json.dumps(build_output(groups), indent=2, ensure_ascii=False), file=f)"
                return f"{start}replace the line   {line}   with the line   {new}{end}"
    return f"{start}write the file with   print(text, file=f)   inside   with open(out_path, \"w\", encoding=\"utf-8\") as f:{end}"


def check_main(brief):
    space, problems = _load()
    if problems:
        return problems
    if not callable(space.get("main")):
        return ['The script has no function main. Save it with save_function(name="main", code=...).']
    if not re.search(r"^if\s+__name__\s*==\s*['\"]__main__['\"]\s*:", space["__source__"], re.M):
        return [f"The last lines are missing. Save main again and put below it, not indented: {GUARD} and then, indented, main()"]

    script, key = _script(), space["GROUPS_KEY"]
    date, group, value = space["DATE_COL"], space["GROUP_COL"], space["VALUE_COL"]
    custom_bad, custom_names = _custom_bad(brief), _custom_names(brief)
    slash = "10/24/2026" if MONTH_FIRST in space["DATE_FORMATS"] else "24/10/2026"
    rows = [[date, "zz_note", group, value], ["2026-10-05", "x", "Food", "1,000.25"], [],
            [slash, "x", "Food" if custom_names else " FOOD ", "2.5"], ["2026-09-01", "x", "Café", "10"]]
    skipped = []
    if not custom_bad:
        rows += [["2026-11-31", "x", "Food", "5"], ["2026-09-02", "x"], ["2026-09-02", "x", "Food", "abc"]]
        skipped = [f"  line 6: invalid {date} '2026-11-31'", f"  line 7: missing {group}", f"  line 8: invalid {value} 'abc'"]
    want = {"2026-09": {"total": 10.0, key: {"Café": {"total": 10.0, "count": 1}}},
            "2026-10": {"total": 1002.75, key: {"Food": {"total": 1002.75, "count": 2}}}}
    dumps = "text = json.dumps(build_output(groups), indent=2, ensure_ascii=False)"

    with tempfile.TemporaryDirectory() as tmp:
        shutil.copy(script, os.path.join(tmp, script))
        default_in = os.path.join(tmp, space["INPUT_FILE"])
        os.makedirs(os.path.dirname(default_in), exist_ok=True)
        for path in (default_in, os.path.join(tmp, "other_input.csv")):
            with open(path, "w", encoding="utf-8", newline="") as f:
                csv.writer(f).writerows(rows)
        for args, output in [([], space["OUTPUT_FILE"]), (["other_input.csv", "other_output.json"], "other_output.json")]:
            shown = " ".join(["python", script] + args)
            stdout, problem = _run(script, args, tmp)
            if problem:
                return ["On a small test csv, " + problem]
            target = os.path.join(tmp, output)
            if not os.path.exists(target):
                return [f"{shown} did not write {output}. out_path is sys.argv[2] if given, otherwise OUTPUT_FILE."]
            with open(target, encoding="utf-8") as f:
                text = f.read()
            try:
                got = json.loads(text)
            except ValueError as e:
                return [f"{shown} wrote invalid JSON ({e}). Write it with print(text, file=f)."]
            if not _custom_shape(brief) and not custom_names:
                hint = _compare(got, want, key, _extra_metrics(brief))
                if hint:
                    return [f"On a small test csv, {shown} wrote {_short(got)}, expected {_short(want)}. {hint}"]
            if "\\u00" in text:
                return [f"Letters such as é are not readable in the JSON. In main, make the text with exactly this line: {dumps}"]
            if "\n  " not in text:
                return [f"The JSON is not indented by 2 spaces. In main, make the text with exactly this line: {dumps}"]
            if not text.endswith("\n"):
                return [_newline_fix(space["__source__"])]
            expected = [f"Wrote {output}: 3 rows used, {len(skipped)} skipped"] + skipped
            if not custom_bad and stdout.rstrip().splitlines() != expected:
                return [f"On a small test csv, {shown} printed {_short(stdout)}, expected these lines: {_short(expected)}. "
                        "Print nothing else."]

        fresh = os.path.join(tmp, "fresh.json")
        stdout, problem = _run(script, [space["INPUT_FILE"], fresh], None)
        if problem:
            return ["On the real csv, " + problem]
        real = space["OUTPUT_FILE"]
        again = "Save main again with save_function: that runs the script and writes the file. Then finish."
        if not os.path.exists(real):
            return [f"{real} is missing. {again}"]
        with open(fresh, "rb") as a, open(real, "rb") as b:
            if a.read() != b.read():
                return [f"{real} is out of date. {again}"]
    counts = re.search(r"(\d+) rows used, (\d+) skipped", stdout)
    total = len(_read(space["INPUT_FILE"])[1])
    if counts and not custom_bad and int(counts[1]) + int(counts[2]) != total:
        return [f"On the real csv, {counts[1]} used + {counts[2]} skipped is not {total}, the number of non-blank data rows."]
    return []

"""Check Dreamgrove's generated action lists without building SimulationCraft."""

import argparse
import re
import subprocess
import sys
import tempfile
from difflib import SequenceMatcher
from pathlib import Path

SIMS = Path(__file__).resolve().parent
OUTPUT = Path("engine/class_modules/apl/druid")
SPECS = {"owl": "balance", "cat": "feral", "bear": "guardian", "tree": "restoration"}
# SimC supplies these precombat actions itself.
SKIP = {"flask", "food", "augmentation", "snapshot_stats"}
# Each list becomes a local C++ variable. The generator renames default to def.
CPP_RESERVED = set("""
alignas alignof and and_eq asm auto bitand bitor bool break case catch char char8_t char16_t
char32_t class compl concept const consteval constexpr constinit const_cast continue co_await
co_return co_yield decltype default delete do double dynamic_cast else enum explicit export
extern false float for friend goto if inline int long mutable namespace new noexcept not not_eq
nullptr operator or or_eq private protected public register reinterpret_cast requires return
short signed sizeof static static_assert static_cast struct switch template this thread_local
throw true try typedef typeid typename union unsigned using virtual void volatile wchar_t while
xor xor_eq
""".split())


def annotate(path, line, message):
    if path.is_relative_to(SIMS):
        path = path.relative_to(SIMS.parent)
    print(f"::error file={path.as_posix()},line={line}::{message}")


def check_expression(path, number, key, value, report):
    depth = 0
    for char in value:
        depth += (char == "(") - (char == ")")
        if depth < 0:
            report(path, number, f"Unexpected ) in {key}")
            depth = 0
    if depth:
        report(path, number, f"Missing ) in {key}")
    if re.search(r"\(\)|(^|\()[&|]|&\||\|&|[&|=<>!+*%^-](\)|$)", value):
        report(path, number, f"Incomplete expression in {key}")
    for token in re.findall(r"([\w.]+)\(", value):
        if token.lower() not in ("floor", "ceil"):
            report(path, number, f"Missing operator before ( in {key}")


def read_source(path, report):
    lists = {}
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        match = re.fullmatch(r"actions(?:\.([A-Za-z_]\w*))?(\+?=)(.+)", line)
        if not match:
            report(path, number, "Expected actions[.list]=... or actions[.list]+=/...")
            continue
        name, op, value = match.groups()
        if value.removeprefix("/") in SKIP:
            continue
        actions = lists.setdefault(name or "default", [])
        if op == "=" and actions:
            report(path, number, "Repeated list assignment would reset earlier actions. Use +=/ instead.")
        if op == "+=" and not value.startswith("/") and actions:
            start, previous = actions[-1]
            if value[0].isalpha() and re.search(r"[\w)]$", previous):
                report(path, number, "Possible missing / before a new action")
                actions.append((number, value))
            else:
                actions[-1] = (start, previous + value)
        else:
            actions.append((number, value.removeprefix("/")))

    variables = set()
    references = []
    for name, entries in lists.items():
        for number, text in entries:
            action, *options = text.split(",")
            if not re.fullmatch(r"[A-Za-z_]\w*(?::\w+)?", action):
                report(path, number, f"Invalid action name in {name}")
            for option in options:
                key, _, value = option.partition("=")
                if not re.fullmatch(r"\w+", key) or not value.strip():
                    report(path, number, f"Empty or malformed option on {action}")
                    continue
                if key in ("if", "target_if", "condition", "value", "value_else", "line_cd"):
                    check_expression(path, number, key, value, report)
            if action in ("call_action_list", "run_action_list", "variable", "cycling_variable"):
                target = re.search(r",name=([^,]+)", text)
                if not target:
                    report(path, number, f"Missing name on {action}")
                elif action in ("variable", "cycling_variable"):
                    variables.add(target[1])
                elif target[1] == name:
                    report(path, number, f"Action list {name} calls itself")
                elif target[1] not in lists:
                    report(path, number, f"Unknown action list: {target[1]}")
            for var in re.findall(r"(?<![\w.])variable\.(\w+)", text):
                references.append((number, var))

    if "default" not in lists:
        report(path, 1, "Missing default action list")
    for number, var in references:
        if var not in variables:
            report(path, number, f"Unknown variable: {var}")
    return lists


def check_output(source, expected, output, report):
    # Read the actual C++ calls independently of the generator's internal lists.
    if not output.is_file():
        report(source, 1, f"Missing generated file: {output.name}")
        return
    declared = {}
    actual = {}
    for number, line in enumerate(output.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        decl = re.fullmatch(
            r'action_priority_list_t\s*\*\s*(\w+)\s*=\s*p->get_action_priority_list\(\s*"(\w+)"\s*\);', line
        )
        if decl:
            var, name = decl.groups()
            if var in CPP_RESERVED or var == "p" or var[0].isdigit():
                report(output, number, f"Invalid C++ variable name: {var}")
            if var in declared or name in actual:
                report(output, number, f"Duplicate list declaration: {name}")
                continue
            declared[var] = name
            actual[name] = []
            continue
        call = re.fullmatch(r'(\w+)->add_action\(\s*"([^"\\]+)"(?:,\s*"[^"\\]*")?\s*\);', line)
        if not call:
            report(output, number, "Malformed list declaration or add_action")
            continue
        if call[1] not in declared:
            report(output, number, f"Undeclared list: {call[1]}")
            # Recover a missing declaration once, then keep checking its actions.
            name = "default" if call[1] == "def" else call[1]
            if name not in expected or name in actual:
                continue
            declared[call[1]] = name
            actual[name] = []
        actions = actual[declared[call[1]]]
        if call[2].startswith(("&", "|")):
            report(output, number, "Condition continuation emitted as a separate action")
            # Recover the action for comparison, so the split isn't reported twice.
            if actions:
                actions[-1] += call[2]
            continue
        actions.append(call[2])

    if not actual:
        report(output, 1, "No action lists generated")
        return
    for name, entries in expected.items():
        if name not in actual:
            report(source, entries[0][0], f"{output.name}: missing list {name}")
            continue
        # Align the lists so one deletion doesn't flag every following action.
        diff = SequenceMatcher(None, [text for _, text in entries], actual[name], autojunk=False)
        for tag, i, end, j, stop in diff.get_opcodes():
            if tag == "equal":
                continue
            for index in range(i, end):
                report(source, entries[index][0], f"{output.name}: action {index + 1} in {name} missing or changed")
            extra = (stop - j) - (end - i)
            if extra > 0:
                line = entries[min(end, len(entries) - 1)][0]
                report(source, line, f"{output.name}: {extra} extra action(s) in {name} at position {stop - extra + 1}")
    for name in sorted(actual.keys() - expected.keys()):
        report(output, 1, f"Unexpected action list: {name}")


def validate(root, ptr, generate):
    suffix = "_ptr" if ptr else ""
    errors = []

    def report(path, line, message):
        errors.append((path, line, message))

    for spec, stem in SPECS.items():
        ext = "simc" if spec == "bear" else "txt"
        source = SIMS / spec / f"{stem}{suffix}.{ext}"
        output = root / OUTPUT / f"{'restoration_druid' if spec == 'tree' else stem}_apl{suffix}.inc"
        before = len(errors)
        try:
            expected = read_source(source, report)
            if generate:
                args = [sys.executable, "generate_apl.py", f"--spec={spec}", str(root.resolve())]
                result = subprocess.run(args + (["--ptr"] if ptr else []), cwd=SIMS, capture_output=True, text=True)
                if result.returncode:
                    detail = (result.stderr.strip() or f"exit code {result.returncode}").splitlines()[-1]
                    location = re.search(r":(\d+): ", detail)
                    line = int(location[1]) if location else 1
                    report(source, line, f"Could not generate {output.name}: {detail}")
                    continue
            check_output(source, expected, output, report)
            if len(errors) == before:
                print(f"OK {output.name}: {sum(map(len, expected.values()))} actions")
        except (OSError, UnicodeError) as exc:
            report(source, 1, f"Could not validate {output.name}: {exc}")
    return errors


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--live", type=Path, help="Check existing Live files in a SimC checkout")
    mode.add_argument("--ptr", type=Path, help="Check existing PTR files in a SimC checkout")
    parser.add_argument("--generate", action="store_true", help="Regenerate files in the selected checkout first")
    args = parser.parse_args()
    if args.live or args.ptr:
        errors = validate(args.live or args.ptr, bool(args.ptr), generate=args.generate)
    else:
        errors = []
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / OUTPUT).mkdir(parents=True)
            for ptr in (False, True):
                errors.extend(validate(Path(tmp), ptr, generate=True))
    errors = sorted(dict.fromkeys(errors), key=lambda error: error[:2])
    for path, line, message in errors:
        annotate(path, line, message)
    print(f"APL validation: {len(errors)} error(s)")
    sys.exit(1 if errors else 0)

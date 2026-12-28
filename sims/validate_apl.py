"""Check Dreamgrove's generated action lists without building SimulationCraft."""

import argparse
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from itertools import groupby
from pathlib import Path

SIMS = Path(__file__).resolve().parent
OUTPUT = Path("engine/class_modules/apl/druid")
SPECS = {"owl": "balance", "cat": "feral", "bear": "guardian", "tree": "restoration"}
ACTION_LINE = re.compile(r"actions(?:\.([A-Za-z_]\w*))?(\+?=)(.*)")
INCOMPLETE = re.compile(
    r"\(\)|(^|\()[&|]|&\||\|&"       # Empty group or misplaced logical operator
    r"|[=<>!+*%^-][&|]"               # Missing operand before & or |
    r"|[&|=<>!+*%^-](\)|$)"           # Missing operand at the end
)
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


@dataclass
class Action:
    line: int
    text: str
    # Offset of each continuation in the joined action -> physical source line.
    continuations: dict[int, int] = field(default_factory=dict)

    def line_at(self, offset):
        for start in reversed(self.continuations):
            if start <= offset:
                return self.continuations[start]
        return self.line


def check_expression(key, value):
    """Yield the offset and message for each error in an option value."""
    depth = 0
    for pos, char in enumerate(value):
        depth += (char == "(") - (char == ")")
        if depth < 0:
            yield pos, f"Unexpected ) in {key}"
            depth = 0
    if depth:
        yield len(value) - 1, f"Missing ) in {key}"
    for match in INCOMPLETE.finditer(value):
        yield match.start(), f"Incomplete expression in {key}"
    for token in re.finditer(r"([\w.]+)\(", value):
        if token[1].lower() not in ("floor", "ceil"):
            yield token.start(), f"Missing operator before ( in {key}"


def read_source(path, report):
    lists = {}
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        match = ACTION_LINE.fullmatch(line)
        if not match:
            report(path, number, "Expected actions[.list]=... or actions[.list]+=/...")
            continue
        name, op, value = match.groups()
        if not value.removeprefix("/").strip():
            report(path, number, "Empty action")
            continue
        actions = lists.setdefault(name or "default", [])
        if op == "=" and actions:
            report(path, number, "Repeated list assignment would reset earlier actions. Use +=/ instead.")
        if op == "+=" and not value.startswith("/") and actions:
            previous = actions[-1]
            if previous.text in SKIP and value.startswith(("&", "|")):
                report(path, number, f"Missing condition before {value}")
                continue
            if value[0].isalpha() and re.search(r"[\w)]$", previous.text):
                report(path, number, "Possible missing / before a new action")
                actions.append(Action(number, value))
            else:
                previous.continuations[len(previous.text)] = number
                previous.text += value
        else:
            actions.append(Action(number, value.removeprefix("/")))

    # A continuation like +=food can be the end of variable.food.
    # Drop implicit actions only after joining all fragments.
    for name in list(lists):
        lists[name] = [entry for entry in lists[name] if entry.text not in SKIP]
        if not lists[name]:
            del lists[name]

    check_actions(path, lists, report)
    return lists


def check_actions(path, lists, report):
    variables = set()
    references = []
    for name, entries in lists.items():
        for entry in entries:
            number, text = entry.line, entry.text
            action = text.partition(",")[0]
            if not re.fullmatch(r"[A-Za-z_]\w*(?::\w+)?", action):
                report(path, number, f"Invalid action name in {name}")
            target = None
            for option in re.finditer(r",([^,]*)", text):
                key, _, value = option[1].partition("=")
                start = option.end() - len(value)
                if not re.fullmatch(r"\w+", key) or not value.strip():
                    report(path, entry.line_at(option.start(1)), f"Empty or malformed option on {action}")
                elif key == "name" and target is None:
                    target = value
                    number = entry.line_at(start)
                elif key in ("if", "target_if", "condition", "value", "value_else", "line_cd"):
                    for pos, message in check_expression(key, value):
                        report(path, entry.line_at(start + pos), message)
            if action in ("call_action_list", "run_action_list", "variable", "cycling_variable"):
                if not target:
                    report(path, number, f"Missing name on {action}")
                elif action in ("variable", "cycling_variable"):
                    variables.add(target)
                elif target == name:
                    report(path, number, f"Action list {name} calls itself")
                elif target not in lists:
                    report(path, number, f"Unknown action list: {target}")
            for ref in re.finditer(r"(?<![\w.])variable\.(\w*)", text):
                line = entry.line_at(ref.start(1))
                if ref[1]:
                    references.append((line, ref[1]))
                else:
                    report(path, line, "Missing variable name")

    if "default" not in lists:
        report(path, 1, "Missing default action list")
    for number, var in references:
        if var not in variables:
            report(path, number, f"Unknown variable: {var}")


def read_generated(source, expected, output, report):
    # Read the actual C++ calls independently of the generator's internal lists.
    # Generated files are temporary. Keep the C++ location in the message.
    def output_error(number, message, source_line=0):
        report(source, source_line, f"{output.name}:{number}: {message}")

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
            first = expected[name][0].line if name in expected else 0
            if var in CPP_RESERVED or var == "p" or var[0].isdigit():
                output_error(number, f"Invalid C++ variable name: {var}", first)
            if var in declared or name in actual:
                output_error(number, f"Duplicate list declaration: {name}", first)
                continue
            if name not in expected:
                output_error(number, f"Unexpected action list: {name}")
            declared[var] = name
            actual[name] = []
            continue
        call = re.fullmatch(r'(\w+)->add_action\(\s*"([^"\\]+)"(?:,\s*"[^"\\]*")?\s*\);', line)
        if not call:
            output_error(number, "Malformed list declaration or add_action")
            continue
        if call[1] not in declared:
            output_error(number, f"Undeclared list: {call[1]}")
            # Recover a missing declaration once, then keep checking its actions.
            name = "default" if call[1] == "def" else call[1]
            if name not in expected or name in actual:
                continue
            declared[call[1]] = name
            actual[name] = []
        name = declared[call[1]]
        actions = actual[name]
        if call[2].startswith(("&", "|")):
            entries = expected.get(name, [])
            source_line = 0
            if 0 < len(actions) <= len(entries):
                entry = entries[len(actions) - 1]
                if entry.text.startswith(actions[-1] + call[2]):
                    source_line = entry.continuations.get(len(actions[-1]), 0)
            output_error(number, "Condition continuation emitted as a separate action", source_line)
            # Recover the action for comparison, so the split isn't reported twice.
            if actions:
                actions[-1] += call[2]
            continue
        actions.append(call[2])

    return actual


def check_output(source, expected, output, report):
    if not output.is_file():
        report(source, 0, f"Missing generated file: {output.name}")
        return
    actual = read_generated(source, expected, output, report)
    if not actual:
        report(source, 0, f"{output.name}: no action lists generated")
        return
    for name, entries in expected.items():
        if name not in actual:
            report(source, entries[0].line, f"{output.name}: missing list {name}")
            continue
        # Align the lists so one deletion doesn't flag every following action.
        diff = SequenceMatcher(None, [entry.text for entry in entries], actual[name], autojunk=False)
        for tag, i, end, j, stop in diff.get_opcodes():
            if tag == "equal":
                continue
            for index in range(i, end):
                report(source, entries[index].line, f"{output.name}: action {index + 1} in {name} missing or changed")
            extra = (stop - j) - (end - i)
            if extra > 0:
                line = entries[min(end, len(entries) - 1)].line
                report(source, line, f"{output.name}: {extra} extra action(s) in {name} at position {stop - extra + 1}")


def generate_apl(root, spec, ptr):
    args = [sys.executable, "generate_apl.py", f"--spec={spec}", str(root.resolve())]
    if ptr:
        args.append("--ptr")
    subprocess.run(args, cwd=SIMS, capture_output=True, text=True, check=True)


def validate(root, *, ptr, generate=False):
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
                generate_apl(root, spec, ptr)
            check_output(source, expected, output, report)
            if len(errors) == before:
                print(f"OK {output.name}: {sum(map(len, expected.values()))} actions")
        except subprocess.CalledProcessError as exc:
            detail = (exc.stderr.strip() or f"exit code {exc.returncode}").splitlines()[-1]
            location = re.search(r":(\d+): ", detail)
            line = int(location[1]) if location else 0
            report(source, line, f"Could not generate {output.name}: {detail}")
        except (OSError, UnicodeError) as exc:
            report(source, 0, f"Could not validate {output.name}: {exc}")
    return errors


def table_code(text):
    # Keep operators, backticks and Markdown in the APL inside a single table cell.
    fence = "`" * (1 + max(map(len, re.findall(r"`+", text)), default=0))
    return fence + " " + text.replace("|", r"\|") + " " + fence


def error_count(issues):
    return f"{len(issues)} error" + ("" if len(issues) == 1 else "s")


def report_errors(errors):
    errors = sorted(dict.fromkeys(errors), key=lambda error: error[:2])
    total = f"APL validation: {error_count(errors)}"
    summary = [f"## {total}", ""]
    server = os.getenv("GITHUB_SERVER_URL", "https://github.com")
    repo, sha = os.getenv("GITHUB_REPOSITORY"), os.getenv("GITHUB_SHA")
    for path, group in groupby(errors, key=lambda error: error[0]):
        issues = list(group)
        relative = path.relative_to(SIMS.parent).as_posix()
        spec = SPECS[path.parent.name].title()
        mode = "PTR" if path.stem.endswith("_ptr") else "Live"
        heading = f"{spec} {mode} - {error_count(issues)}"
        print(f"\n{heading}")
        summary.extend([f"### {heading}", "", "| Source | List | Error | APL |", "|---|---|---|---|"])
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeError):
            lines = []

        for _, number, message in issues:
            line = lines[number - 1] if 0 < number <= len(lines) else ""
            match = ACTION_LINE.fullmatch(line)
            name, code = "-", line
            if match:
                name, code = match[1] or "default", match[3].removeprefix("/")
            location = f"{path.name}:{number}" if line else path.name
            attrs = f"file={relative}" + (f",line={number}" if line else "")
            # Actions hides annotation metadata in the log and limits annotations per step.
            detail = f"{location} [{name}] {message}"
            if code:
                detail += f"\n  {code}"
            if os.getenv("GITHUB_ACTIONS"):
                escaped = detail.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
                print(f"::error {attrs}::{escaped}")
            else:
                print(detail)
            if repo and sha:
                anchor = f"#L{number}" if line else ""
                location = f"[{location}]({server}/{repo}/blob/{sha}/{relative}{anchor})"
            summary.append(f"| {location} | {table_code(name)} | {table_code(message)} | {table_code(code)} |")
        summary.append("")

    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as file:
            print("\n".join(summary), file=file)
    print(total)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="Without arguments, generate and check both Live and PTR in a temporary directory.",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--live", type=Path, metavar="SIMC_DIR", help="Check existing Live files")
    mode.add_argument("--ptr", type=Path, metavar="SIMC_DIR", help="Check existing PTR files")
    args = parser.parse_args()
    if args.live:
        errors = validate(args.live, ptr=False)
    elif args.ptr:
        errors = validate(args.ptr, ptr=True)
    else:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / OUTPUT).mkdir(parents=True)
            errors = validate(root, ptr=False, generate=True)
            errors.extend(validate(root, ptr=True, generate=True))
    report_errors(errors)
    sys.exit(1 if errors else 0)

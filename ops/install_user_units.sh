#!/bin/bash -p
# Historical name; this entrypoint can only review unit templates.
set -eu
exec /usr/bin/python3 -I -B - "$0" "$@" <<'PY'
import difflib
import io
import os
import re
import stat
import subprocess
import sys
import tempfile
from contextlib import ExitStack
from pathlib import Path

USAGE = "Usage: ops/install_user_units.sh [--dry-run | --help] (no install mode)"
UNIT_SUFFIXES = {".service", ".timer", ".target", ".socket", ".path", ".slice",
                 ".scope", ".mount", ".automount", ".swap", ".device"}
UNIT_NAME = re.compile(r"(?:[A-Za-z0-9_.@-]|\\x[0-9a-f]{2})+")
LIMIT = 128 * 1024
OPEN_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
OPEN_FILE = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK


class CheckError(Exception):
    pass


def open_dir(stack, path):
    if not path.is_absolute() or ".." in path.parts:
        raise CheckError(f"expected an absolute directory without '..': {str(path)!r}")
    # Anchor every component. A symlink in ~/.config or systemd is just as unsafe
    # for a byte diff as a symlink at the final unit name.
    fd = os.open("/", OPEN_DIR)
    try:
        for part in path.parts[1:]:
            child = os.open(part, OPEN_DIR, dir_fd=fd)
            os.close(fd)
            fd = child
    except OSError as exc:
        os.close(fd)
        if isinstance(exc, FileNotFoundError):
            raise
        raise CheckError(f"refusing directory {str(path)!r} (no symlink traversal): {exc.strerror}") from exc
    stack.callback(os.close, fd)
    return fd


def read_unit(stack, directory, name, label):
    before = os.stat(name, dir_fd=directory, follow_symlinks=False)
    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size > LIMIT:
        raise CheckError(f"{label}: refusing non-regular, linked, or oversized unit (not read)")
    file = stack.enter_context(os.fdopen(os.open(name, OPEN_FILE, dir_fd=directory), "rb"))
    after = os.fstat(file.fileno())
    if not os.path.samestat(before, after) or not stat.S_ISREG(after.st_mode) or after.st_nlink != 1:
        raise CheckError(f"{label}: unit changed during open (not read)")
    data = file.read(LIMIT + 1)
    if len(data) > LIMIT or any(byte < 32 and byte not in (9, 10, 13) or byte == 127 for byte in data):
        raise CheckError(f"{label}: refusing oversized or non-text unit")
    try:
        text = data.decode("utf-8")
    except UnicodeError as exc:
        raise CheckError(f"{label}: not a UTF-8 unit") from exc
    if "\r" in text.replace("\r\n", ""):
        raise CheckError(f"{label}: unsupported line endings")
    return file, text, unit_stamp(after)


def unit_stamp(metadata):
    return metadata.st_size, metadata.st_mtime_ns, metadata.st_ctime_ns, metadata.st_nlink


def assignments(name, text):
    section = None
    for n, raw in enumerate(text.split("\n"), 1):
        line = raw.strip(" \t\r")
        if not line or line.startswith(("#", ";")):
            continue
        # Deliberately reject continuations, rather than risk missing an env or
        # calendar directive hidden in a logical line we did not understand.
        if line.endswith("\\"):
            raise CheckError(f"{name}:{n}: line continuations are outside the verifier's scope")
        if match := re.fullmatch(r"\[([A-Za-z][A-Za-z0-9-]*)\]", line):
            section = match[1]
            yield n, section, None, ""  # keep even empty sections for fallback validation
        elif section and (match := re.fullmatch(r"([A-Za-z][A-Za-z0-9]*)[ \t]*=(.*)", line)):
            yield n, section, match[1], match[2].strip(" \t")
        else:
            raise CheckError(f"{name}:{n}: invalid section header or assignment")


def prerequisites(name, rows, home):
    refs = []
    pattern = rf"-?(?:%h|{re.escape(str(home))})/\.config/oracle/[A-Za-z0-9_-][A-Za-z0-9_.-]*\.env"
    for n, section, key, value in rows:
        if key != "EnvironmentFile":
            continue
        if section != "Service":
            raise CheckError(f"{name}:{n}: EnvironmentFile outside [Service]")
        if not value:
            refs.clear()  # systemd list reset
            continue
        if not re.fullmatch(pattern, value):
            raise CheckError(f"{name}:{n}: expected a literal ~/.config/oracle/*.env reference")
        optional = value.startswith("-")
        path_text = value.removeprefix("-")
        path = home / path_text.removeprefix("%h/") if path_text.startswith("%h/") else Path(path_text)
        refs.append((path, optional))
    missing_required = missing_optional = 0
    for path, optional in refs:
        try:
            path.stat()  # Existence ONLY. Never open, parse, source or expand the file.
        except FileNotFoundError:
            presence = "missing"
            missing_required += not optional
            missing_optional += optional
        else:
            presence = "present"
        print(f"ENV {presence} ({'optional' if optional else 'required'}): {name}: {path}")
    return len(refs), missing_required, missing_optional


PATH_VALUE = r"(?:%h)?/[A-Za-z0-9_./-]+"
DURATION = r"[0-9]{1,8}(?:ms|s|min|h|d)?"
BOOLEAN = r"yes|no|true|false|on|off|0|1"
UNIT_RULES = {
    "Description": r".+",
    "Documentation": rf"file://{PATH_VALUE}",
    "After": r"network-online\.target",
    "Wants": r"network-online\.target",
    "ConditionPathExists": PATH_VALUE,
}
SERVICE_RULES = {
    "Type": r"simple|oneshot",
    "WorkingDirectory": PATH_VALUE,
    "Environment": r"[A-Za-z_][A-Za-z_0-9]*=[A-Za-z0-9_./:+,-]+(?:[ \t]+[A-Za-z_][A-Za-z_0-9]*=[A-Za-z0-9_./:+,-]+)*",
    "EnvironmentFile": r".*",  # independently validated and stat'ed
    "ExecStart": rf"{PATH_VALUE}(?:[ \t]+[A-Za-z0-9_./,:+=@%${{}}-]+)*",
    "Restart": r"no|on-failure",
    "RestartSec": DURATION,
    "TimeoutStartSec": DURATION,
    "TimeoutStopSec": DURATION,
    "UMask": r"0?[0-7]{1,3}",
    "NoNewPrivileges": BOOLEAN,
    "Nice": r"-?(?:[0-9]|1[0-9])|-20",
    "StateDirectory": r"[A-Za-z0-9_-]+",
}
TIMER_RULES = {
    "OnCalendar": r".*",  # independently verified by systemd-analyze calendar
    "Persistent": BOOLEAN,
    "RandomizedDelaySec": DURATION,
    "Unit": r"[A-Za-z0-9_.-]+\.service",
}
REPEATED = {"ConditionPathExists", "Environment", "EnvironmentFile", "ExecStart", "OnCalendar"}


def static_verify(name, rows, names, home):
    # This is a whitelist for the repository's service/timer subset, NOT a
    # general systemd parser. New systemd features need native verification.
    rules = {"Unit": UNIT_RULES}
    if name.endswith(".service"):
        rules.update(Service=SERVICE_RULES, Install={"WantedBy": r"default\.target"})
    elif name.endswith(".timer"):
        rules.update(Timer=TIMER_RULES, Install={"WantedBy": r"timers\.target"})
    else:
        raise CheckError(f"{name}: cannot statically verify this unit type; native verification required")
    values = {}
    for n, section, key, value in rows:
        if section not in rules:
            raise CheckError(f"{name}:{n}: unsupported [{section}]; native verification required")
        if key is None:
            continue
        rule = rules[section].get(key)
        if rule is None or not re.fullmatch(rule, value):
            raise CheckError(f"{name}:{n}: unsupported or invalid [{section}] {key}; native verification required")
        if key in {"WorkingDirectory", "ConditionPathExists", "Documentation"}:
            path = value.removeprefix("file://").removeprefix("%h")
            if str(Path(path)) != path or ".." in Path(path).parts or path.startswith("//"):
                raise CheckError(f"{name}:{n}: unsupported non-normalized path in {key}")
        if key in values and key not in REPEATED:
            raise CheckError(f"{name}:{n}: duplicate scalar directive {key}")
        values.setdefault(key, []).append(value)
    if "Description" not in values:
        raise CheckError(f"{name}: requires a [Unit] Description")
    if "Timer" in rules:
        calendars = values.get("OnCalendar", [])
        if not calendars or not calendars[-1]:
            raise CheckError(f"{name}: no effective OnCalendar schedule")
        target = values.get("Unit", [name.removesuffix(".timer") + ".service"])[0]
        if target not in names:
            raise CheckError(f"{name}: timer target {target} was not verified")
        return
    commands = values.get("ExecStart", [])
    service_type = values.get("Type", ["simple"])[0]
    if not commands or (service_type != "oneshot" and len(commands) != 1):
        raise CheckError(f"{name}: invalid ExecStart count for {service_type}")
    declared = {word.split("=", 1)[0] for row in values.get("Environment", []) for word in row.split()}
    for command in commands:
        executable, *args = command.split()
        if any(re.search(r"%(?![hS])", arg) for arg in args):
            raise CheckError(f"{name}: unsupported ExecStart specifier")
        for arg in args:
            for variable in re.findall(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", arg):
                if variable not in declared:
                    raise CheckError(f"{name}: undeclared ExecStart variable {variable}")
            if re.search(r"[$\{\}]", re.sub(r"\$\{[A-Za-z_][A-Za-z0-9_]*\}", "", arg)):
                raise CheckError(f"{name}: unsupported ExecStart substitution")
        path = Path(executable.replace("%h", str(home), 1))
        if ".." in path.parts or not path.is_file() or not os.access(path, os.X_OK):
            raise CheckError(f"{name}: ExecStart executable missing or not executable: {path}")


# Do not fall back on parser errors, missing executables, permissions, unknown
# failures, or a mixture of environment and unit diagnostics.
NO_RUNTIME = {
    ("Failed to initialize manager: No such device or address",),
    ("Failed to lookup RuntimeDirectory path: No such device or address",
     "Failed to initialize manager: No such device or address"),
}


def analyze(scratch, env, args, fds=()):
    return subprocess.run(
        ["/usr/bin/systemd-analyze", "--no-pager", *args],
        cwd=scratch, env=env, pass_fds=fds, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, encoding="utf-8", errors="replace", timeout=30, check=False,
    )


def verify(sources, home):
    # verify may create its private manager's runtime directory. Give it scratch
    # storage, not the user's runtime, and never run generators or consult local
    # unit trees, live D-Bus endpoints, or inherited SYSTEMD_* settings.
    with tempfile.TemporaryDirectory(prefix="oracle-unit-verify-", dir="/tmp") as scratch:
        env = {
            "HOME": str(home), "LC_ALL": "C", "PATH": os.defpath, "TMPDIR": scratch,
            "SYSTEMD_LOG_COLOR": "0", "SYSTEMD_LOG_TARGET": "console",
            "SYSTEMD_UNIT_PATH": (
                "/usr/local/lib/systemd/user:/usr/lib/systemd/user:/lib/systemd/user:"
                "/usr/local/share/systemd/user:/usr/share/systemd/user"
            ),
        }
        if os.environ.get("XDG_RUNTIME_DIR"):
            env["XDG_RUNTIME_DIR"] = scratch
        calendars = 0
        failures = []
        for name, (_, rows, _, _) in sources.items():
            for n, section, key, value in rows:
                if section != "Timer" or key != "OnCalendar" or not value:
                    continue
                result = analyze(scratch, env, ["calendar", "--", value])
                if result.returncode or "Next elapse: never" in result.stdout:
                    failures.append(f"{name}:{n}: OnCalendar invalid or has no future elapse: {value!r}")
                else:
                    print(f"CALENDAR OK: {name}:{n}: {value}")
                    calendars += 1
        # systemd's FILE:alias form gives verify the exact opened templates under
        # their unit names without rereading mutable pathnames or making copies.
        fds = tuple(file.fileno() for file, _, _, _ in sources.values())
        args = [f"/proc/self/fd/{fd}:{name}" for fd, name in zip(fds, sources)]
        result = analyze(scratch, env, ["--user", "verify", "--generators=no", "--man=no", "--", *args], fds)
        diagnostics = tuple(line.strip() for line in result.stdout.splitlines() if line.strip())
        if result.returncode == 1 and diagnostics in NO_RUNTIME:
            print("VERIFY: native user manager unavailable; checking strict static service/timer subset")
            for name, (_, rows, _, _) in sources.items():
                static_verify(name, rows, sources, home)
            backend = "static fallback (not full native verification)"
        elif result.returncode or diagnostics:
            failures.append(f"native systemd-analyze --user verify failed (exit {result.returncode}):\n{result.stdout.rstrip()}")
            backend = None
        else:
            backend = "systemd-analyze --user verify (offline native)"
        for name, (file, _, _, stamp) in sources.items():
            if unit_stamp(os.fstat(file.fileno())) != stamp:
                failures.append(f"{name}: source changed during review; retry with stable templates")
        if failures:
            raise CheckError("\n".join(failures))
        print(f"VERIFY OK: {len(sources)} units via {backend}; {calendars} OnCalendar expressions")
        return calendars


def config_diff(directory, dest, name, new, label):
    with ExitStack() as stack:
        try:
            if directory is None:
                raise FileNotFoundError
            file, old, stamp = read_unit(stack, directory, name, dest)
        except FileNotFoundError:
            old, old_label, status = "", "/dev/null", "missing"
        else:
            if unit_stamp(os.fstat(file.fileno())) != stamp:
                raise CheckError(f"{dest}: user unit changed during review")
            if old == new:
                print(f"DIFF identical: {dest}")
                return "identical"
            # Never dump an arbitrary text file or unreviewed inline env/credential
            # values. To preserve exactness, withhold the whole diff in these cases.
            old_rows = tuple(assignments(dest, old))
            safe_assignments = {word for _, s, k, v in assignments(label, new)
                                if s == "Service" and k == "Environment" for word in v.split()}
            if not any(key for _, _, key, _ in old_rows) or any(
                key in {"SetCredential", "SetCredentialEncrypted"}
                or (key == "Environment" and not set(value.split()) <= safe_assignments)
                for _, _, key, value in old_rows
            ):
                raise CheckError(f"{dest}: diff withheld; invalid unit or unreviewed inline env/credentials; review locally")
            old_label, status = str(dest), "different"
    print(f"DIFF {status}: {dest}")
    for line in difflib.unified_diff(io.StringIO(old).readlines(), io.StringIO(new).readlines(),
                                     fromfile=old_label, tofile=str(label)):
        if line.endswith("\n"):
            print(line, end="")
        else:
            print(line)
            print(r"\ No newline at end of file")
    return status


def main():
    args = sys.argv[2:]
    if args in (["--help"], ["-h"]):
        print(USAGE)
        print("Compare repository service/timer templates with user unit files; no service actions.")
        return 0
    if args not in ([], ["--dry-run"]):
        print(USAGE, file=sys.stderr)
        return 2
    repo = Path(sys.argv[1]).resolve(strict=True).parents[1]
    trading = repo / "ops/systemd"
    intel = repo.parent / "oracle-intel/scripts/systemd"
    runner = "oracle-intel-runner.service"
    home = Path.home()
    if not home.is_absolute() or ".." in home.parts:
        raise CheckError("HOME must be an absolute path without '..'")
    user_units = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / "systemd/user"
    print(f"DRY RUN: repository templates only; no install, reload, enable or start. Diff: {user_units}", flush=True)
    with ExitStack() as stack:
        trading_fd = open_dir(stack, trading)
        intel_fd = open_dir(stack, intel)
        names = sorted(n for n in os.listdir(trading_fd) if Path(n).suffix in UNIT_SUFFIXES)
        if not names or runner in names:
            raise CheckError("expected Trading templates and a distinct sibling Intel runner template")
        sources = {}
        for name, folder, fd in [(n, trading, trading_fd) for n in names] + [(runner, intel, intel_fd)]:
            if not UNIT_NAME.fullmatch(name) or len(name) > 255:
                raise CheckError(f"invalid unit filename: {name!r}")
            label = folder / name
            file, text, stamp = read_unit(stack, fd, name, label)
            rows = tuple(assignments(name, text))
            if not any(key for _, _, key, _ in rows):
                raise CheckError(f"{name}: has no unit directives")
            sources[name] = (file, rows, text, stamp)
        refs = required = optional = 0
        for name, (_, rows, _, _) in sources.items():
            n, r, o = prerequisites(name, rows, home)
            refs, required, optional = refs + n, required + r, optional + o
        verify(sources, home)
        try:
            user_fd = open_dir(stack, user_units)
        except FileNotFoundError:
            user_fd = None
        differences = {"identical": 0, "different": 0, "missing": 0}
        errors = []
        for name, (_, _, text, _) in sources.items():
            try:
                outcome = config_diff(user_fd, user_units / name, name, text,
                                      (intel if name == runner else trading) / name)
                differences[outcome] += 1
            except (CheckError, OSError) as exc:
                errors.append(str(exc))
        if errors:
            raise CheckError("\n".join(errors))
    print(f"SUMMARY: {len(names)} Trading templates + 1 Intel runner; "
          f"{differences['identical']} identical, {differences['different']} different, "
          f"{differences['missing']} user units missing; {refs} env references checked (existence only), "
          f"{required} required and {optional} optional missing")
    print("Scope: base unit files only; no drop-ins, enablement, credentials or runtime readiness asserted.")
    return 0


try:
    sys.exit(main())
except (CheckError, OSError, subprocess.TimeoutExpired) as exc:
    print(f"ERROR: {exc}", file=sys.stderr)
    sys.exit(1)
PY

#!/usr/bin/env python3
"""auxmem driver — thin forward layer for Bionic auxiliary memory v1.1.

Design: Portable driver contract, version 1.1.
- Forwards call/retry/view/next to common\\bionic_adapter.py (argv array, exact flags).
- No capture: adapter stdout (envelope, one JSON line) and stderr are inherited.
- Exit code = adapter exit code.
- Driver error: stderr one JSON line {"driver_error": ...}, stdout empty, exit 4.
- stdlib only. No state, no logs, no network, no MCP, no resident process.
- Validation is existence checks only (section 4.6); meaning/format validation
  belongs to adapter/core (FR-04, D6). Values are forwarded verbatim.
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

DOMAIN = Path(__file__).resolve().parent.parent
ADAPTER = DOMAIN / "common" / "bionic_adapter.py"
CONFIG = DOMAIN / "config" / "driver.json"
DRIVER_ERROR_EXIT = 4

# Operation options forwarded 1:1 to the adapter (design section 4.3).
STRING_OPTS = [
    "--action", "--id", "--request-id", "--kind", "--provenance", "--state",
    "--part", "--match", "--combine", "--view", "--cursor", "--source-id",
    "--output-parent", "--input-path", "--format", "--mode", "--phase",
    "--source-root", "--source-format", "--review-report-file",
    "--target-store-id", "--binding-store-id", "--binding-workspace-reference",
    "--expected-old-store-id", "--initial-policies-file",
]
INT_OPTS = [
    "--expected-revision", "--revision", "--limit", "--budget-bytes",
    "--priority", "--offset", "--deadline-sec", "--max-errors", "--max-bytes",
]
FILE_OPTS = [
    "--title-file", "--body-file", "--summary-file", "--set-file",
    "--patch-old-file", "--patch-new-file", "--body-replace-file",
    "--expected-body-sha256",
]
REPEAT_OPTS = [
    "--term-file", "--field", "--filter-kind", "--filter-state", "--filter-tag",
    "--alias-file", "--tag-file", "--source-type", "--source-locator-file",
    "--source-note-file",
]


class DriverError(Exception):
    pass


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise DriverError(message)


def add_common(parser):
    parser.add_argument("--project-id")
    parser.add_argument("--job-parent")
    parser.add_argument("--data-home")


def build_parser():
    top = Parser(prog="auxmem_driver.py", description="auxmem v1.1 thin forward driver (design section 4)")
    modes = top.add_subparsers(dest="auxmem_mode", required=True, title="mode")

    call = modes.add_parser("call", help="forward a new operation (call --op ...)")
    add_common(call)
    call.add_argument("--op")
    for flag in STRING_OPTS + INT_OPTS + FILE_OPTS:
        call.add_argument(flag)
    for flag in REPEAT_OPTS:
        call.add_argument(flag, action="append")
    call.add_argument("--required", action="store_true")

    retry = modes.add_parser("retry", help="retry a saved job (same request, same job)")
    add_common(retry)
    retry.add_argument("--job")

    view = modes.add_parser("view", help="display a byte range of a saved response")
    add_common(view)
    view.add_argument("--job")
    view.add_argument("--offset")
    view.add_argument("--max-bytes")

    nxt = modes.add_parser("next", help="continue a saved job via its cursor (new job)")
    add_common(nxt)
    nxt.add_argument("--job")
    return top


def resolve_data_home(cli_value):
    """CLI value wins over config\\driver.json (design section 5, D3)."""
    if cli_value is not None:
        if not cli_value:
            raise DriverError("--data-home is empty")
        return cli_value
    try:
        raw = CONFIG.read_text(encoding="utf-8")
    except OSError as exc:
        raise DriverError("cannot read config %s: %s" % (CONFIG, exc))
    try:
        cfg = json.loads(raw)
    except ValueError as exc:
        raise DriverError("invalid JSON in %s: %s" % (CONFIG, exc))
    if not isinstance(cfg, dict):
        raise DriverError("invalid config in %s: top level must be an object" % CONFIG)
    dh = cfg.get("data_home")
    if not isinstance(dh, str) or not dh:
        raise DriverError("missing non-empty data_home in %s" % CONFIG)
    return dh


def build_argv(ns):
    argv = ["--data-home", ns.data_home, "--project-id", ns.project_id,
            "--job-parent", ns.job_parent]
    mode = ns.auxmem_mode
    if mode == "call":
        argv += ["--op", ns.op]
        for flag in STRING_OPTS + INT_OPTS + FILE_OPTS:
            value = getattr(ns, flag[2:].replace("-", "_"))
            if value is not None:
                argv += [flag, value]
        if ns.required:
            argv += ["--required"]
        for flag in REPEAT_OPTS:
            for value in getattr(ns, flag[2:].replace("-", "_")) or []:
                argv += [flag, value]
    elif mode == "retry":
        argv += ["--retry-job", ns.job]
    elif mode == "view":
        argv += ["--view-job", ns.job]
        if ns.offset is not None:
            argv += ["--offset", ns.offset]
        if ns.max_bytes is not None:
            argv += ["--max-bytes", ns.max_bytes]
    elif mode == "next":
        argv += ["--next-from-job", ns.job]
    else:  # unreachable: argparse guarantees one of the four modes
        raise DriverError("unknown mode %r" % (mode,))
    return argv


def main(argv=None):
    try:
        ns = build_parser().parse_args(argv)
        if not ns.project_id:
            raise DriverError("--project-id is required (official self-reference value, verbatim)")
        if not ns.job_parent:
            raise DriverError("--job-parent is required (session scratchpad)")
        if ns.auxmem_mode == "call" and not ns.op:
            raise DriverError("call requires --op")
        if ns.auxmem_mode in ("retry", "view", "next") and not ns.job:
            raise DriverError("%s requires --job" % ns.auxmem_mode)
        ns.data_home = resolve_data_home(ns.data_home)
        if not ADAPTER.is_file():
            raise DriverError("adapter not found: %s" % ADAPTER)
        cmd = [sys.executable, "-I", "-B", "-X", "utf8", str(ADAPTER), *build_argv(ns)]
        proc = subprocess.run(cmd)  # stdout/stderr inherited: no capture (section 4.5)
        return proc.returncode
    except DriverError as exc:
        sys.stderr.write(json.dumps({"driver_error": str(exc)}, ensure_ascii=True) + "\n")
        return DRIVER_ERROR_EXIT
    except Exception as exc:  # any unforeseen failure keeps the error contract (section 4.6)
        sys.stderr.write(json.dumps({"driver_error": "unexpected: %s: %s" % (type(exc).__name__, exc)},
                                    ensure_ascii=True) + "\n")
        return DRIVER_ERROR_EXIT


if __name__ == "__main__":
    raise SystemExit(main())

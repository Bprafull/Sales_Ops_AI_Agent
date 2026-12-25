"""Standalone sandbox worker. Runs in a SEPARATE Python process (python -I).

It imports nothing from the project. It reads {"code", "env"} as JSON on stdin,
re-validates nothing (the parent already did), evaluates one expression with an
empty __builtins__ plus a small whitelist, and writes {"ok", "value"|"error"} to stdout.

On POSIX it also sets hard CPU-time and address-space limits before evaluating.
Windows has no `resource` module, so there the only hard stop is the parent
killing this process on timeout; memory is NOT capped on Windows.
"""

import builtins
import json
import sys

SAFE_FUNCS = ("len", "sum", "min", "max", "sorted", "round", "abs", "set", "list", "dict",
              "tuple", "any", "all", "float", "int", "str")


def _limit(cpu_s: int, mem_mb: int) -> None:
    try:
        import resource
    except ImportError:  # Windows
        return
    resource.setrlimit(resource.RLIMIT_CPU, (cpu_s, cpu_s))
    limit = mem_mb * 1024 * 1024
    try:
        resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
    except (ValueError, OSError):
        pass


def main() -> None:
    req = json.loads(sys.stdin.read())
    _limit(int(req.get("cpu_s", 3)), int(req.get("mem_mb", 512)))
    scope = {"__builtins__": {}, **{n: getattr(builtins, n) for n in SAFE_FUNCS}}
    try:
        value = eval(compile(req["code"], "<sandbox>", "eval"), scope, req["env"])
        out = {"ok": True, "value": value}
        text = json.dumps(out, default=str)
    except MemoryError:
        text = json.dumps({"ok": False, "error": "memory limit exceeded"})
    except Exception as exc:  # noqa: BLE001 - reported to the parent as data
        text = json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"[:300]})
    sys.stdout.write(text[:200_000])


if __name__ == "__main__":
    main()

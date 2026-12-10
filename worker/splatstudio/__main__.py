"""JSON command-line interface used by both applications."""

import json
import sys

from . import PROTOCOL
from .jobs import Jobs, run_engine, supervise
from .paths import data_root, register_installation


def handle(action: str, arguments: dict) -> dict:
    root = data_root()
    if action == "info":
        worker = register_installation(root)
        return {"protocol": PROTOCOL, "worker": str(worker) if worker else None, "data_root": str(root)}
    if action == "health":
        import pycolmap

        pycolmap.Reconstruction()
        return {"protocol": PROTOCOL, "pycolmap": pycolmap.__version__,
                "pycolmap_has_cuda": bool(pycolmap.has_cuda)}
    jobs = Jobs(root)
    if action == "list":
        return {"jobs": jobs.list()}
    if action == "sources":
        return {"media": jobs.sources(arguments.get("id"))}
    if action == "submit":
        return {"job": jobs.submit(arguments)}
    if action in ("get", "cancel", "retry"):
        return {"job": getattr(jobs, action)(arguments.get("id"))}
    raise ValueError(f"Unknown command: {action}")


def main() -> int:
    try:
        action = sys.argv[1] if len(sys.argv) > 1 else ""
        if action in ("_supervise", "_engine"):
            if len(sys.argv) != 4:
                raise ValueError("Internal command needs a job and attempt.")
            implementation = supervise if action == "_supervise" else run_engine
            return implementation(Jobs(data_root()), sys.argv[2], sys.argv[3])
        raw = b"" if sys.stdin.isatty() else sys.stdin.buffer.read()
        arguments = json.loads(raw) if raw.strip() else {}
        if not isinstance(arguments, dict):
            raise ValueError("Expected a JSON object on stdin.")
        result = handle(action, arguments)
        print(json.dumps(result, allow_nan=False))
        return 0
    except Exception as error:
        print(json.dumps({"error": str(error) or error.__class__.__name__}))
        return 1


if __name__ == "__main__":
    sys.exit(main())

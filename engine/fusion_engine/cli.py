"""Command line: `fusion <command>`.

  fusion probe                         hardware, tools and performance profile
  fusion inspect FILE                  list tracks
  fusion extract FILE -t 1 2 -o DIR    extract tracks bit for bit
  fusion mux SPEC.json                 combine tracks into a new MKV
  fusion drift T1 OFF1 T2 OFF2         delay and stretch from two measured offsets
  fusion run JOB.json [-w WORK_DIR]    run a fusion job
  fusion serve [--host H] [--port P]   start the web app and API
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from pathlib import Path

from . import __version__, hw
from .jobspec import JobSpec
from .mkvtools import MuxSpec, drift_from_two_points, extract_tracks, inspect, mux
from .tools import ToolError, tool_versions


def _print(obj: object) -> None:
    print(json.dumps(obj, indent=2, default=str))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="fusion", description="AUDIO FUSION")
    ap.add_argument("--version", action="version", version=f"AUDIO FUSION {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("probe")
    p = sub.add_parser("inspect")
    p.add_argument("file")
    p = sub.add_parser("extract")
    p.add_argument("file")
    p.add_argument("-t", "--tracks", type=int, nargs="+", required=True)
    p.add_argument("-o", "--out", default=".")
    p = sub.add_parser("mux")
    p.add_argument("spec")
    p = sub.add_parser("drift")
    for a in ("t1", "off1", "t2", "off2"):
        p.add_argument(a, type=float)
    p = sub.add_parser("run")
    p.add_argument("job")
    p.add_argument("-w", "--work", default=None)
    p = sub.add_parser("serve")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8765)

    a = ap.parse_args(argv)
    try:
        if a.cmd == "probe":
            _print({**hw.report(), "tools": tool_versions()})
        elif a.cmd == "inspect":
            _print(inspect(a.file).model_dump())
        elif a.cmd == "extract":
            _print(extract_tracks(a.file, a.tracks, a.out, on_progress=lambda p: print(f"\r{p:5.1f}%", end="",
                                                                                         file=sys.stderr)))
        elif a.cmd == "mux":
            spec = MuxSpec.model_validate_json(Path(a.spec).read_text(encoding="utf-8"))
            _print(mux(spec))
        elif a.cmd == "drift":
            d, s = drift_from_two_points(a.t1, a.off1, a.t2, a.off2)
            _print({"delay_ms": round(d, 3), "stretch": s, "mkvmerge_sync": f"TID:{d:.3f},{s:.9f}"})
        elif a.cmd == "run":
            from .pipeline import Pipeline

            spec = JobSpec.model_validate_json(Path(a.job).read_text(encoding="utf-8"))
            work = a.work or spec.execution.work_dir or str(Path("work") / uuid.uuid4().hex[:8])

            def show(e: dict) -> None:
                if e["type"] == "stage":
                    print(f"\r[{e['overall']:5.1f}%] {e['label']}: {e['status']} {e['message'][:50]:<50}",
                          end="", file=sys.stderr)
                else:
                    print(file=sys.stderr)

            state = Pipeline(spec, work, on_event=show).run()
            _print({"status": state["status"], "error": state["error"], "warnings": state.get("warnings", []),
                    "outputs": state["outputs"],
                    "qc": state["data"].get("qc"), "work_dir": work})
            return 0 if state["status"] == "done" else 1
        elif a.cmd == "serve":
            import uvicorn

            uvicorn.run("fusion_api.app:app", host=a.host, port=a.port)
    except (ToolError, FileNotFoundError, ValueError, KeyError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

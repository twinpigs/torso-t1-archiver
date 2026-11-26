from __future__ import annotations
import argparse
import sys
from datetime import datetime
from pathlib import Path

from . import __version__
from .plan import build_plan, print_table, write_json


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="t1archiver", description="Torso T-1 performance archiver")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("plan", help="build a session plan from a project.zip")
    p.add_argument("project", nargs="?", help="project zip (default: project.zip)")
    p.add_argument("--sets", type=int, default=12, help="full cycle sets per pattern (default 12)")
    p.add_argument("--include-empty", action="store_true", help="include patterns with no pulses")
    p.add_argument("--limit", type=int, help="only first N patterns (testing)")
    p.add_argument("--json", default="plan.json", help="write plan JSON (default plan.json)")
    p.add_argument("--quiet", action="store_true")

    r = sub.add_parser("run", help="record and export per-pattern MIDI files")
    r.add_argument("project", nargs="?", help="project zip (default: project.zip)")
    r.add_argument("--sets", type=int, default=12, help="full cycle sets per pattern (default 12)")
    r.add_argument("--out", help="output directory (default archives/<timestamp>)")
    r.add_argument("--limit", type=int, help="only first N patterns (testing)")
    r.add_argument("--include-empty", action="store_true", help="include patterns with no pulses")
    r.add_argument("--port", default="T-1", help="MIDI port name substring (default T-1)")
    r.add_argument("--force", action="store_true", help="run even if critical settings look wrong")
    r.add_argument("--dry-run", action="store_true", help="print plan and exit")
    r.add_argument("--quiet", action="store_true")

    c = sub.add_parser("convert", help="rebuild per-pattern MIDI files from raw.jsonl + progress.json")
    c.add_argument("dir", help="session output directory")

    d = sub.add_parser("doctor", help="check port, settings and plan without sending MIDI")
    d.add_argument("project", nargs="?", help="project zip (default: project.zip)")
    d.add_argument("--sets", type=int, default=12)

    s = sub.add_parser("status", help="show progress of a running or finished session")
    s.add_argument("dir", nargs="?", help="session folder (default: newest archives/* with progress.json)")

    args = ap.parse_args(argv)
    if args.cmd == "plan":
        plan = build_plan(args.project, sets=args.sets, include_empty=args.include_empty, limit=args.limit)
        if not args.quiet:
            print_table(plan)
        write_json(plan, args.json)
        if not args.quiet:
            print(f"\nplan written: {args.json}")
        return 0

    if args.cmd == "run":
        plan = build_plan(args.project, sets=args.sets, include_empty=args.include_empty, limit=args.limit)
        outdir = Path(args.out) if args.out else Path("archives") / datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        outdir.mkdir(parents=True, exist_ok=True)
        write_json(plan, outdir / "plan.json")
        if not args.quiet:
            print_table(plan)
            print(f"\noutput: {outdir}")
        if args.dry_run:
            return 0
        from .session import run_session
        session = run_session(plan, outdir, port_name=args.port, force=args.force)
        if not args.quiet:
            print(f"pattern files: {len(session['pattern_files'])}")
            print(f"native project: {session['source_project']}")
            print(f"progress: {outdir / 'progress.json'}")
            print(f"total: {session['total_seconds']/60:.1f} min")
        return 0

    if args.cmd == "convert":
        from .session import convert_session
        session = convert_session(args.dir)
        print(f"pattern files: {len(session['pattern_files'])}")
        print(f"native project: {session['source_project']}")
        print(f"total: {session['total_seconds']/60:.1f} min")
        return 0

    if args.cmd == "doctor":
        from . import winmidi
        plan = build_plan(args.project, sets=args.sets)
        ins, outs = winmidi.list_ports()
        in_id, out_id = winmidi.find("T-1")
        print("MIDI inputs :", ins)
        print("MIDI outputs:", outs)
        print("T-1        :", "found" if in_id is not None and out_id is not None else "NOT FOUND")
        print(f"project    : {plan.project}")
        print(f"patterns   : {len(plan.patterns)}")
        print(f"plan       : {plan.total_minutes:.1f} min, {plan.total_ticks} ticks")
        if plan.warnings:
            print("warnings:")
            for w in plan.warnings:
                print("  !", w)
        else:
            print("settings   : OK")
        return 0

    if args.cmd == "status":
        from .status import session_status
        st = session_status(args.dir)
        print(f"session   : {st['dir']}")
        print(f"patterns  : {st['done']}/{st['total']} done")
        print(f"completed : {st['done_seconds']/60:.1f}/{st['total_seconds']/60:.1f} min")
        if st['current']:
            c = st['current']
            left = st['current_left']/60
            ticks = c.get('total_ticks')
            if ticks is None:
                ticks = int(round(c.get('bars', 0) * 384))
            print(f"current   : Bank {c['bank']:02d} Pattern {c['pattern']:02d} "
                  f"{c['bpm']} BPM {ticks} ticks, ~{left:.1f} min left")
        else:
            print("current   : complete")
        print(f"remaining : ~{st['remaining']/60:.1f} min")
        print(f"raw       : {st['raw_bytes']/1024/1024:.1f} MB")
        return 0
    return 2

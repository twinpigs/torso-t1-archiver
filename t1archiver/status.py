from __future__ import annotations

import json
import time
from pathlib import Path


def find_session(path: str | Path | None = None) -> Path:
    if path:
        p = Path(path)
        if not (p / "progress.json").exists():
            raise FileNotFoundError(f"{p}: progress.json not found")
        return p
    candidates = [
        p for p in Path("archives").glob("*")
        if p.is_dir() and (p / "progress.json").exists()
    ]
    if not candidates:
        raise FileNotFoundError("no session with progress.json found under archives/")
    return max(candidates, key=lambda p: (p / "progress.json").stat().st_mtime)


def session_status(path: str | Path | None = None) -> dict:
    out = find_session(path)
    plan = json.loads((out / "plan.json").read_text(encoding="utf-8"))
    progress = json.loads((out / "progress.json").read_text(encoding="utf-8"))
    patterns = plan["patterns"]
    done = len(progress.get("segments", []))
    total_seconds = sum(p["seconds"] for p in patterns)
    done_seconds = sum(p["seconds"] for p in patterns[:done])
    current = patterns[done] if done < len(patterns) else None
    elapsed = max(0.0, time.time() - (out / "progress.json").stat().st_mtime)
    current_left = max(0.0, current["seconds"] - elapsed) if current else 0.0
    consumed_current = min(elapsed, current["seconds"]) if current else 0.0
    remaining = max(0.0, total_seconds - done_seconds - consumed_current)
    raw = out / "raw.jsonl"
    return {
        "dir": str(out),
        "done": done,
        "total": len(patterns),
        "total_seconds": total_seconds,
        "done_seconds": done_seconds,
        "current": current,
        "elapsed": elapsed,
        "current_left": current_left,
        "remaining": remaining,
        "raw_bytes": raw.stat().st_size if raw.exists() else 0,
    }

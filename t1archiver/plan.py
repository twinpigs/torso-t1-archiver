"""Build a repeatable session plan from an official T-1 project backup.

Bank file names in the project zip are 0-based: 0.t1 is UI Bank 1,
1.t1 is UI Bank 2, ... 15.t1 is UI Bank 16.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import zipfile
from dataclasses import dataclass, asdict, field
from datetime import datetime
from pathlib import Path
from typing import Any

from . import t1format


BANK_RE = re.compile(r"^(?:\./)?(\d+)\.t1$")
PPQN = 96
# T-1 Length is a device loop-length parameter in its internal 4-beat units.
# It is only used when Length is finite; the tool assumes no musical meter.
DEVICE_LENGTH_TICKS = PPQN * 4


def find_project(path: str | os.PathLike | None = None) -> Path:
    if path:
        p = Path(path)
        if not p.exists():
            raise FileNotFoundError(p)
        return p
    p = Path.cwd() / "project.zip"
    if not p.exists():
        raise FileNotFoundError(
            "project.zip not found in current directory; "
            "name the T-1 Config project backup project.zip or pass its path explicitly"
        )
    return p


def tempo_from_bytes(d: bytes) -> int | None:
    """2.1.4/2.1.5 bank summary has a variable leading byte.

    The real BPM is one of the two u16 candidates before the trailing 'os|t'.
    Accept only the musically plausible one.
    """
    for slen in (11, 12):
        s = len(d) - 4 - slen
        if s < 0:
            continue
        v = d[s] | (d[s + 1] << 8)
        if 24 <= v <= 280:
            return v
    return None


def _settings(z: zipfile.ZipFile) -> dict[str, Any]:
    for n in z.namelist():
        if n.rstrip("/").endswith("Settings.json"):
            try:
                return json.loads(z.read(n))
            except Exception:
                return {}
    return {}


def _bank_entries(z: zipfile.ZipFile) -> list[tuple[int, str]]:
    out: list[tuple[int, str]] = []
    for n in z.namelist():
        m = BANK_RE.match(n)
        if m:
            out.append((int(m.group(1)), n))
    return sorted(out)


def _track_loop_ticks(t: dict[str, Any]) -> int:
    lb = t.get("length_bars")
    if lb is not None:
        return int(round(float(lb) * DEVICE_LENGTH_TICKS))
    steps = t.get("steps") or 16
    div = t.get("division_ticks") or 24
    return int(steps * div)


def _warnings(settings: dict[str, Any]) -> list[str]:
    w: list[str] = []
    if settings.get("usb/in/program-change") != 1:
        w.append("USB MIDI Program Change In is off: T-1 will ignore PC pattern changes")
    if settings.get("usb/in/clock") != 1:
        w.append("USB MIDI Clock In is off: host-master clock will not drive T-1")
    if settings.get("usb/in/start-stop") != 1:
        w.append("USB MIDI Start/Stop In is off: host cannot start/stop T-1")
    if settings.get("usb/out/clock") != 0:
        w.append("USB MIDI Clock Out is on: disable it for host-master to avoid a second clock")
    if settings.get("usb/out/start-stop") != 0:
        w.append("USB MIDI Start/Stop Out is on: disable it for host-master")
    if settings.get("link/enable") != 0:
        w.append("Ableton Link is on: disable it for a deterministic session")
    if settings.get("link/start-stop") != 0:
        w.append("Link Start/Stop sync is on: disable it for a deterministic session")
    return w


@dataclass
class PatternPlan:
    bank: int                 # UI bank 1..16
    pattern: int              # 1..16
    bpm: int | None
    tracks: int
    max_cycles: int
    max_loop_ticks: int
    cycle_set_ticks: int
    total_ticks: int
    seconds: float | None
    pulses: int
    channels: list[int]
    empty: bool
    pc: int                   # Program Change value 0..127
    pc_channel: int           # 1 or 2


@dataclass
class SessionPlan:
    project: str
    sets: int
    created: str
    settings: dict[str, Any]
    warnings: list[str]
    patterns: list[PatternPlan] = field(default_factory=list)
    total_ticks: int = 0
    total_seconds: float = 0.0

    @property
    def total_minutes(self) -> float:
        return self.total_seconds / 60.0

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["total_minutes"] = self.total_minutes
        return d


def build_plan(
    project: str | os.PathLike | None = None,
    sets: int = 12,
    include_empty: bool = False,
    limit: int | None = None,
) -> SessionPlan:
    if sets < 1:
        raise ValueError("sets must be >= 1")
    path = find_project(project)
    warnings: list[str] = []
    patterns: list[PatternPlan] = []

    with zipfile.ZipFile(path) as z:
        settings = _settings(z)
        warnings.extend(_warnings(settings))
        entries = _bank_entries(z)
        if not entries:
            raise ValueError(f"no N.t1 bank files in {path}")

        with tempfile.TemporaryDirectory(prefix="t1plan_") as td:
            for idx, name in entries:
                ui_bank = idx + 1
                data = z.read(name)
                bpm = tempo_from_bytes(data)
                if bpm is None:
                    warnings.append(f"Bank {ui_bank}: could not read tempo; session cannot run this bank")
                local = Path(td) / f"{idx}.t1"
                local.write_bytes(data)
                try:
                    bank = t1format.parse_bank(str(local))
                except Exception as e:
                    warnings.append(f"Bank {ui_bank}: parse failed: {e}")
                    continue
                for pi, pat in enumerate(bank["patterns"], 1):
                    cycles = [max(1, int(t.get("cycles") or 1)) for t in pat]
                    loops = [_track_loop_ticks(t) for t in pat]
                    max_cycles = max(cycles) if cycles else 0
                    max_loop = max(loops) if loops else 0
                    cycle_set = max((c * l for c, l in zip(cycles, loops)), default=0)
                    total_ticks = sets * cycle_set
                    seconds = (total_ticks / PPQN * 60.0 / bpm) if bpm else None
                    pulses = sum(len(t.get("active_steps") or []) for t in pat)
                    channels = sorted({ch for t in pat for ch in (t.get("midi_channels") or [])})
                    empty = pulses == 0
                    if empty and not include_empty:
                        continue
                    pc = ((ui_bank - 1) % 8) * 16 + (pi - 1)
                    pc_ch = 1 if ui_bank <= 8 else 2
                    patterns.append(PatternPlan(
                        bank=ui_bank, pattern=pi, bpm=bpm, tracks=len(pat),
                        max_cycles=max_cycles, max_loop_ticks=max_loop,
                        cycle_set_ticks=cycle_set, total_ticks=total_ticks, seconds=seconds,
                        pulses=pulses, channels=channels, empty=empty,
                        pc=pc, pc_channel=pc_ch,
                    ))
                    if limit and len(patterns) >= limit:
                        break
                if limit and len(patterns) >= limit:
                    break

    p = SessionPlan(
        project=str(path), sets=sets,
        created=datetime.now().isoformat(timespec="seconds"),
        settings={k: v for k, v in settings.items() if any(x in k for x in ("midi", "usb", "trs", "clock", "link", "autosave"))},
        warnings=warnings, patterns=patterns,
    )
    p.total_ticks = sum(x.total_ticks for x in p.patterns)
    p.total_seconds = sum(x.seconds or 0.0 for x in p.patterns)
    return p


def print_table(plan: SessionPlan) -> None:
    print(f"project : {plan.project}")
    print(f"sets    : {plan.sets}")
    print(f"patterns: {len(plan.patterns)}")
    print(f"total   : {plan.total_minutes:.1f} min ({plan.total_ticks} ticks)")
    if plan.warnings:
        print("warnings:")
        for w in plan.warnings:
            print("  !", w)
    print()
    print(f"{'bank':>4} {'pat':>3} {'bpm':>4} {'trk':>3} {'cyc':>3} {'loop_t':>7} {'total_t':>8} {'min':>5} {'pul':>4} channels")
    for x in plan.patterns:
        print(f"{x.bank:4d} {x.pattern:3d} {str(x.bpm):>4} {x.tracks:3d} {x.max_cycles:3d} "
              f"{x.max_loop_ticks:7d} {x.total_ticks:8d} {(x.seconds or 0)/60:5.1f} {x.pulses:4d} "
              f"{','.join(map(str, x.channels))}")


def write_json(plan: SessionPlan, path: str | os.PathLike) -> None:
    Path(path).write_text(json.dumps(plan.to_dict(), indent=2), encoding="utf-8")

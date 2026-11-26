"""Execute a session plan: host-master clock, PC changes, one long SMF."""
from __future__ import annotations

import json
import math
import os
import queue
import shutil
import threading
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

import mido
from mido import MidiFile, MidiTrack, Message, MetaMessage

from . import winmidi
from .plan import SessionPlan, PatternPlan

TPB = 96
SMF_TICKS_PER_CLOCK = 4  # 96 PPQN SMF ticks / 24 PPQN MIDI clock


def _seg_total_ticks(seg: dict[str, Any]) -> int:
    if 'total_ticks' in seg:
        return int(seg['total_ticks'])
    # legacy 0.1.x sessions stored bars; 4 beats per bar was their unit
    return int(round(seg['bars'] * 4 * TPB))


def _seg_cycle_ticks(seg: dict[str, Any]) -> int:
    if 'cycle_set_ticks' in seg:
        return int(seg['cycle_set_ticks'])
    return int(round(seg['cycle_set_bars'] * 4 * TPB))


class SafeOut:
    def __init__(self, out):
        self.out = out
        self.lock = threading.Lock()

    def send(self, status: int, d1: int = 0, d2: int = 0) -> None:
        with self.lock:
            self.out.send(status, d1, d2)


class Clock(threading.Thread):
    """24 PPQN host clock. tick_times[0] is the start; tick_times[n] is tick n."""

    def __init__(self, out: SafeOut, bpm: float):
        super().__init__(daemon=True)
        self.out = out
        self._bpm = float(bpm)
        self._lock = threading.Lock()
        self._dirty = True
        self.stop_evt = threading.Event()
        self.ticks = 0
        self.tick_times: list[float] = []

    def set_bpm(self, bpm: float) -> None:
        with self._lock:
            self._bpm = float(bpm)
            self._dirty = True

    def run(self) -> None:
        with self._lock:
            bpm = self._bpm
        interval = 60.0 / (bpm * 24.0)
        t0 = time.perf_counter()
        with self._lock:
            self.tick_times = [t0]
        next_t = t0 + interval
        while not self.stop_evt.is_set():
            now = time.perf_counter()
            if next_t > now:
                time.sleep(max(0.0, next_t - now - 0.0005))
                while time.perf_counter() < next_t and not self.stop_evt.is_set():
                    pass
            self.out.send(0xF8)
            t = time.perf_counter()
            with self._lock:
                self.ticks += 1
                self.tick_times.append(t)
                dirty = self._dirty
                bpm = self._bpm
                self._dirty = False
            interval = 60.0 / (bpm * 24.0)
            if dirty:
                next_t = t + interval
            else:
                next_t += interval
            if next_t < t:
                next_t = t + interval

    def wait(self, tick: float) -> float:
        """Wait until the clock reaches `tick` and return the nearest host time."""
        n = math.ceil(max(0.0, float(tick)))
        while True:
            with self._lock:
                if len(self.tick_times) > n:
                    return self.tick_times[n]
            if self.stop_evt.is_set():
                with self._lock:
                    return self.tick_times[-1] if self.tick_times else time.perf_counter()
            time.sleep(0.002)

    def stop(self) -> None:
        self.stop_evt.set()
        self.join(timeout=1.0)


def _msg_for(status: int, d1: int, d2: int) -> Message | None:
    typ = status & 0xF0
    ch = status & 0x0F
    if typ == 0x90 and d2 != 0:
        return Message('note_on', channel=ch, note=d1, velocity=d2, time=0)
    if typ == 0x80 or (typ == 0x90 and d2 == 0):
        return Message('note_off', channel=ch, note=d1, velocity=d2, time=0)
    if typ == 0xB0:
        return Message('control_change', channel=ch, control=d1, value=d2, time=0)
    if typ == 0xE0:
        return Message('pitchwheel', channel=ch, pitch=((d2 << 7) | d1) - 8192, time=0)
    if typ == 0xD0:
        return Message('aftertouch', channel=ch, value=d1, time=0)
    if typ == 0xA0:
        return Message('polytouch', channel=ch, note=d1, value=d2, time=0)
    return None


def _priority(msg: Message) -> int:
    if msg.type == 'note_off':
        return 0
    if msg.type == 'note_on':
        return 1
    return 2


def _abs_to_delta(track: MidiTrack, abs_events: list[tuple[int, int, Any]]) -> None:
    last = 0
    for tick, _prio, msg in sorted(abs_events, key=lambda x: (x[0], x[1])):
        tick = max(tick, last)
        msg.time = tick - last
        last = tick
        track.append(msg)


def _replace_with_retry(src: Path, dst: Path, attempts: int = 20, delay: float = 0.1) -> None:
    last: Exception | None = None
    for _ in range(attempts):
        try:
            os.replace(src, dst)
            return
        except PermissionError as e:
            last = e
            time.sleep(delay)
    if last is not None:
        raise last


def build_pattern_smf(seg: dict[str, Any], events: list[tuple[float, int, int, int]], out_path: Path) -> dict[str, Any]:
    """One Type-1 SMF for one recorded pattern segment, starting at tick 0.

    Notes that start inside the segment and whose note-off falls after the
    boundary are closed at the segment end, so a pattern file never hangs.
    """
    bpm = seg['bpm']
    sets = int(seg['sets'])
    total_tick = _seg_total_ticks(seg)
    cycle_set_ticks = _seg_cycle_ticks(seg)
    start_t = seg['start_t']
    end_t = seg['end_t']

    by_ch: dict[int, list[tuple[int, int, Message]]] = defaultdict(list)
    active: dict[tuple[int, int], int] = {}
    channels: set[int] = set()
    notes = 0
    cc = 0
    for t, st, d1, d2 in events:
        if t < start_t or t >= end_t:
            continue
        msg = _msg_for(st, d1, d2)
        if msg is None:
            continue
        tick = int(round((t - start_t) * bpm / 60.0 * TPB))
        tick = max(0, min(total_tick, tick))
        key = (msg.channel, getattr(msg, 'note', -1))
        if msg.type == 'note_on' and msg.velocity > 0:
            by_ch[msg.channel].append((tick, _priority(msg), msg))
            active[key] = tick
            channels.add(msg.channel + 1)
            notes += 1
        elif msg.type in ('note_off', 'note_on'):
            if key in active:
                del active[key]
                by_ch[msg.channel].append((tick, _priority(msg), msg))
            # note-offs for notes started before this segment are ignored
        else:
            by_ch[msg.channel].append((tick, _priority(msg), msg))
            channels.add(msg.channel + 1)
            if msg.type == 'control_change':
                cc += 1
    for (ch, note), _tick in active.items():
        by_ch[ch].append((total_tick, 0, Message(
            'note_off', channel=ch, note=note, velocity=0, time=0)))

    mf = MidiFile(type=1, ticks_per_beat=TPB)
    cond = MidiTrack()
    mf.tracks.append(cond)
    cond.append(MetaMessage('track_name', name=f"B{seg['bank']:02d} P{seg['pattern']:02d}", time=0))
    cond.append(MetaMessage('set_tempo', tempo=mido.bpm2tempo(bpm), time=0))
    meta: list[tuple[int, int, Any]] = [
        (0, 0, MetaMessage('marker', text=f"B{seg['bank']:02d} P{seg['pattern']:02d} {bpm}bpm {total_tick} ticks", time=0))
    ]
    for s in range(sets):
        tick = int(round(s * cycle_set_ticks))
        meta.append((tick, 1, MetaMessage(
            'marker', text=f"B{seg['bank']:02d} P{seg['pattern']:02d} set {s+1:02d}/{sets}", time=0)))
    meta.append((total_tick, 2, MetaMessage('marker', text='END', time=0)))
    _abs_to_delta(cond, meta)
    cond.append(MetaMessage('end_of_track', time=0))

    for ch in sorted(by_ch):
        tr = MidiTrack()
        mf.tracks.append(tr)
        tr.append(MetaMessage('track_name', name=f'ch{ch+1:02d}', time=0))
        _abs_to_delta(tr, by_ch[ch])
        tr.append(MetaMessage('end_of_track', time=0))
    tmp = out_path.with_name(out_path.name + '.tmp')
    last: Exception | None = None
    for _ in range(5):
        try:
            mf.save(tmp)
            break
        except PermissionError as e:
            last = e
            time.sleep(0.2)
    else:
        if last is not None:
            raise last
    _replace_with_retry(tmp, out_path)
    return {
        'tick': total_tick,
        'seconds': total_tick / TPB * 60.0 / bpm,
        'channels': sorted(channels),
        'notes': notes,
        'cc': cc,
    }


def write_pattern_files(out: Path, segments: list[dict[str, Any]], events: list[tuple[float, int, int, int]]) -> list[Path]:
    written: list[Path] = []
    for seg in segments:
        base = f"BANK{seg['bank']:02d}_PATT{seg['pattern']:02d}"
        midi = out / f"{base}.mid"
        res = build_pattern_smf(seg, events, midi)
        meta = {
            'bank': seg['bank'], 'pattern': seg['pattern'], 'bpm': seg['bpm'],
            'total_ticks': _seg_total_ticks(seg), 'sets': seg['sets'], 'cycle_set_ticks': _seg_cycle_ticks(seg),
            'max_cycles': seg.get('max_cycles'), 'max_loop_ticks': seg.get('max_loop_ticks'),
            'channels': res['channels'], 'notes': res['notes'], 'cc': res['cc'],
            'pulses': seg.get('pulses'),
            'pc': seg.get('pc'), 'pc_channel': seg.get('pc_channel'),
            'midi': midi.name,
        }
        _save_json(out / f"{base}.json", meta)
        written.append(midi)
    return written


def _save_json(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(data, indent=2), encoding='utf-8')
    _replace_with_retry(tmp, path)


def run_session(plan: SessionPlan, outdir: str | os.PathLike, port_name: str = 'T-1', force: bool = False) -> dict[str, Any]:
    out = Path(outdir)
    out.mkdir(parents=True, exist_ok=True)
    log_f = (out / 'run.log').open('w', encoding='utf-8')

    def log(msg: str) -> None:
        line = f"{datetime.now().isoformat(timespec='seconds')} {msg}"
        print(line, flush=True)
        log_f.write(line + '\n')
        log_f.flush()

    if not plan.patterns:
        log('ERROR: plan has no patterns')
        log_f.close()
        raise RuntimeError('plan has no patterns')
    critical = []
    if plan.settings.get('usb/in/program-change') != 1:
        critical.append('USB MIDI Program Change In is off')
    if plan.settings.get('usb/in/clock') != 1:
        critical.append('USB MIDI Clock In is off')
    if plan.settings.get('usb/in/start-stop') != 1:
        critical.append('USB MIDI Start/Stop In is off')
    if critical and not force:
        msg = '; '.join(critical) + ' (use --force to override)'
        log(f"ERROR: {msg}")
        log_f.close()
        raise RuntimeError(msg)

    in_id, out_id = winmidi.find(port_name)
    if in_id is None or out_id is None:
        msg = f'MIDI port {port_name!r} not found'
        log(f"ERROR: {msg}")
        log_f.close()
        raise RuntimeError(msg)
    mi = winmidi.MidiIn(in_id)
    mo = winmidi.MidiOut(out_id)
    safe = SafeOut(mo)
    q: queue.Queue = queue.Queue()
    raw_path = out / 'raw.jsonl'
    raw_f = raw_path.open('w', encoding='utf-8')
    writer_stop = threading.Event()

    def writer():
        last_flush = time.time()
        while True:
            if writer_stop.is_set() and q.empty():
                break
            try:
                item = q.get(timeout=0.2)
            except queue.Empty:
                raw_f.flush()
                continue
            raw_f.write(json.dumps({'t': item[0], 'status': item[1], 'd1': item[2], 'd2': item[3]}) + '\n')
            if time.time() - last_flush > 0.5:
                raw_f.flush()
                last_flush = time.time()
        raw_f.flush()
        raw_f.close()

    def on_msg(st, d1, d2, t):
        q.put_nowait((t, st, d1, d2))

    mi._user_cb = on_msg
    wt = threading.Thread(target=writer, daemon=True)
    mi.start()
    wt.start()
    log(f"start: {len(plan.patterns)} patterns, {plan.total_minutes:.1f} min, project={plan.project}")
    clock = None
    segments: list[dict[str, Any]] = []
    pattern_files: list[Path] = []
    try:
        first = plan.patterns[0]
        safe.send(0xC0 | (first.pc_channel - 1), first.pc, 0)
        time.sleep(0.25)
        safe.send(0xFA)
        clock = Clock(safe, first.bpm or 120)
        clock.start()
        cursor_ticks = 0
        prev_end_t = clock.wait(0)
        for idx, p in enumerate(plan.patterns):
            total_ticks = int(p.total_ticks)
            start_tick = cursor_ticks
            end_tick = start_tick + total_ticks
            start_clock = start_tick / SMF_TICKS_PER_CLOCK
            end_clock = end_tick / SMF_TICKS_PER_CLOCK
            start_t = prev_end_t
            log(f"[{idx+1:02d}/{len(plan.patterns):02d}] start B{p.bank:02d} P{p.pattern:02d} "
                f"{p.bpm}bpm {total_ticks} ticks")
            clock.set_bpm(p.bpm or 120)
            if idx + 1 < len(plan.patterns):
                # PC changes T-1 immediately; send it one clock before the boundary.
                pc_clock = max(start_clock, end_clock - 1)
                clock.wait(pc_clock)
                nxt = plan.patterns[idx + 1]
                safe.send(0xC0 | (nxt.pc_channel - 1), nxt.pc, 0)
            end_t = clock.wait(end_clock)
            seg = {
                'bank': p.bank, 'pattern': p.pattern, 'bpm': p.bpm,
                'total_ticks': total_ticks, 'cycle_set_ticks': p.cycle_set_ticks,
                'sets': plan.sets,
                'max_cycles': p.max_cycles, 'max_loop_ticks': p.max_loop_ticks,
                'pc': p.pc, 'pc_channel': p.pc_channel,
                'start_tick': start_tick, 'end_tick': end_tick,
                'start_clock': start_clock, 'end_clock': end_clock,
                'start_t': start_t, 'end_t': end_t,
                'channels': p.channels, 'pulses': p.pulses,
            }
            segments.append(seg)
            _save_json(out / 'progress.json', {
                'project': plan.project, 'sets': plan.sets, 'segments': segments,
                'total_planned': len(plan.patterns), 'done': len(segments),
            })
            snap = [(t, st, d1, d2) for (t, st, d1, d2, _p2) in mi.snapshot()]
            pattern_files.extend(write_pattern_files(out, [seg], snap))
            log(f"[{idx+1:02d}/{len(plan.patterns):02d}] done B{p.bank:02d} P{p.pattern:02d} "
                f"({len(pattern_files)} files)")
            prev_end_t = end_t
            cursor_ticks = end_tick
        safe.send(0xFC)
        time.sleep(0.35)
    except Exception as e:
        log(f"ERROR: {e}")
        log_f.close()
        raise
    finally:
        if clock is not None:
            clock.stop()
        mi.stop()
        writer_stop.set()
        wt.join(timeout=3.0)
        mi.close()
        mo.close()

    events = [(t, st, d1, d2) for (t, st, d1, d2, _p2) in mi.snapshot()]
    total_seconds = sum(_seg_total_ticks(s) / TPB * 60.0 / s['bpm'] for s in segments)
    source = Path(plan.project)
    source_dest = out / "project.zip"
    if source.exists() and source.resolve() != source_dest.resolve():
        shutil.copy2(source, source_dest)
    if not source_dest.exists():
        source_dest = None
    session = {
        'project': plan.project, 'source_project': str(source_dest) if source_dest else None,
        'sets': plan.sets, 'created': datetime.now().isoformat(timespec='seconds'),
        'settings': plan.settings, 'warnings': plan.warnings,
        'patterns': [p.__dict__ for p in plan.patterns],
        'segments': segments,
        'total_ticks': sum(_seg_total_ticks(s) for s in segments),
        'total_seconds': total_seconds,
        'raw': str(raw_path),
        'pattern_files': [str(p) for p in pattern_files],
        'events': len(events),
    }
    log(f"complete: {len(pattern_files)} pattern files, {total_seconds/60:.1f} min")
    readme = (
        "Torso T-1 session archive\n"
        f"project: {plan.project}\n"
        f"sets: {plan.sets}\n"
        "MIDI: BANKxx_PATTyy.mid (one per pattern, same folder)\n"
        f"native project: {source_dest.name if source_dest else 'not copied'}\n"
        "plan: plan.json\nprogress: progress.json\nraw: raw.jsonl\n"
    )
    (out / 'README.txt').write_text(readme, encoding='utf-8')
    log_f.close()
    return session


def convert_session(outdir: str | os.PathLike) -> dict[str, Any]:
    """Rebuild the per-pattern MIDI files from raw.jsonl + progress.json.

    This is the crash-recovery path: the raw log is flushed during recording,
    so an interrupted session can still be turned into per-pattern MIDI files.
    """
    out = Path(outdir)
    progress = json.loads((out / 'progress.json').read_text(encoding='utf-8'))
    segments = progress['segments']
    events: list[tuple[float, int, int, int]] = []
    for line in (out / 'raw.jsonl').read_text(encoding='utf-8').splitlines():
        if not line.strip():
            continue
        e = json.loads(line)
        events.append((e['t'], e['status'], e['d1'], e['d2']))
    total_seconds = sum(_seg_total_ticks(s) / TPB * 60.0 / s['bpm'] for s in segments)
    pattern_files = write_pattern_files(out, segments, events)
    plan_path = out / 'plan.json'
    plan_data = json.loads(plan_path.read_text(encoding='utf-8')) if plan_path.exists() else {}
    project = plan_data.get('project')
    source_dest = out / "project.zip"
    if not source_dest.exists():
        if project and Path(project).exists():
            shutil.copy2(Path(project), source_dest)
        else:
            candidates = sorted(out.glob("project*.zip"))
            if candidates:
                shutil.copy2(candidates[0], source_dest)
            else:
                source_dest = None
    session = {
        'project': project,
        'source_project': str(source_dest) if source_dest else None,
        'sets': plan_data.get('sets', progress.get('sets')),
        'created': datetime.now().isoformat(timespec='seconds'),
        'settings': plan_data.get('settings', {}),
        'warnings': plan_data.get('warnings', []),
        'patterns': plan_data.get('patterns', []),
        'segments': segments,
        'total_ticks': sum(_seg_total_ticks(s) for s in segments),
        'total_seconds': total_seconds,
        'raw': str(out / 'raw.jsonl'),
        'pattern_files': [str(p) for p in pattern_files],
        'events': len(events),
    }
    return session

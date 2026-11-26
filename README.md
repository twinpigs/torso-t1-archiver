# t1archiver

Unofficial per-pattern MIDI archiver for the **Torso T-1**. It reads an official
T-1 Config Project backup (`project.zip`) and turns each pattern into its own
MIDI file, with that pattern's own tempo and MIDI channels.

The result is a folder of flat `BANKxx_PATTyy.mid` files: one file per pattern,
all cycle sets included, ready to load into Ableton or any other DAW.

## Install

```bash
pip install t1archiver
```

From source:

```bash
python -m pip install -e .
```

PyPI: https://pypi.org/project/t1archiver/

## What it does

1. Reads `project.zip` from T-1 Config (Project → Save).
2. Builds a cycle-aware plan: every non-empty pattern, its cycles, track loop
   lengths, and bank BPM.
3. Computes how many bars to play so that every full cycle set runs `--sets`
   times.
4. Drives the T-1 as a follower: host-master MIDI clock, Program Change at
   segment boundaries, Start/Stop.
5. Writes one `BANKxx_PATTyy.mid` per pattern — Type 1, 96 PPQN, all `--sets`
   full cycle sets, own tempo, own MIDI channels — plus a small
   `BANKxx_PATTyy.json` sidecar. The file is written as soon as that pattern
   finishes, so the session folder fills up during the take.
6. Copies the source project backup into the session folder and writes
   `plan.json`, `raw.jsonl`, `progress.json`, `run.log`, and `README.txt`.
7. Rebuilds the per-pattern MIDI files from `raw.jsonl` + `progress.json` after
   an interrupted session, or to regenerate them:
   `t1archiver convert archives/2026-01-01_00-00-00`.

Recording is continuous. Each pattern is exported as soon as it finishes; the
T-1 is not restarted between patterns.

## Requirements

- Windows 10/11, Python 3.10+.
- [`mido`](https://mido.readthedocs.io/) for Standard MIDI File writing.
  Realtime MIDI uses Windows `winmm` through `ctypes`; no `python-rtmidi`.
- Torso T-1 connected over USB.
- The default project path is `project.zip` in the current directory. Pass an
  explicit path to override it.
- T-1 Config is needed only to create the Project backup. Close it during
  recording.
- The Project backup also contains `Settings.json`. If MIDI settings were
  changed after saving, make a new Project backup; otherwise `doctor`/`run` see
  the old settings.

## T-1 settings (host-master)

In T-1 Config → MIDI I/O:

| Port | Notes | Clock | Start/stop | Prg. Change |
|---|---|---|---|---|
| MIDI USB In | On | **On** | **On** | **On** |
| MIDI USB Out | On | **Off** | **Off** | On |

Disable Ableton Link and Link Start/Stop sync for a deterministic session.
`autosave` may stay enabled; it does not affect the recording.

## Usage

```bash
# check port, settings, and plan without sending MIDI
t1archiver doctor project.zip --sets 12

# inspect the plan and time estimate
t1archiver plan project.zip --sets 12

# record the full session (~58 minutes for the current project)
t1archiver run project.zip --sets 12

# short test: first 2 patterns, one cycle set each
t1archiver run project.zip --sets 1 --limit 2 --out test_run

# inspect a running or finished session
t1archiver status archives/2026-01-01_00-00-00

# rebuild per-pattern MIDI files from raw.jsonl + progress.json
t1archiver convert archives/2026-01-01_00-00-00
```

If `project` is omitted, `project.zip` in the current directory is used. The
MIDI port is found by the substring `T-1`; use `--port` to override. Other
useful flags: `--out`, `--limit`, `--include-empty`, `--force`.
`t1archiver status` without a folder uses the newest session under `archives/`.

## Output

All files live in one session folder, with no subdirectories.

- `BANKxx_PATTyy.mid` — **the main result**: one pattern, `--sets` full cycle
  sets (12 by default), its own tempo, its own MIDI channels. The file contains
  `set NN/12` markers so each pass can be found. It is written as soon as that
  pattern finishes.
- `BANKxx_PATTyy.json` — bank, pattern, BPM, bars, sets, channels, cycle
  metadata.
- `project.zip` — a copy of the source Project backup for restore and
  traceability. It is not needed for playback. Written at the end of the take
  (or by `convert`).
- `plan.json` — the input plan used for this session.
- `raw.jsonl` — raw MIDI events; the source for `convert`. Updated live.
- `progress.json` — recorded segments; updated after every pattern.
- `run.log` — timestamped start/end lines for every pattern; useful for
  tailing a running session.
- `README.txt` — short archive notes.

There is no combined MIDI file. Each pattern is a separate file. During the
session, `.mid` files appear one by one, `run.log` updates live, and the native
backup copy appears at the end. `t1archiver status` prints the same progress
from `progress.json`. If the session is interrupted, `t1archiver convert`
rebuilds the `.mid` files from `raw.jsonl` + `progress.json`.

## How the length is calculated

Bank files in a Project zip are zero-based: `0.t1` is UI Bank 1, `1.t1` is
Bank 2, and so on.

The bar grid is 4/4: four beats = 384 ticks at 96 PPQN, and the MIDI clock uses
96 clocks per bar. The T-1 Length/Quantize bar is treated as 4/4. If a pattern
does not fill a whole number of 4/4 bars, `run` rounds the segment to the
nearest whole bar; notes are still captured, but pass and marker boundaries may
not match the intended meter.

- `L` — track loop length in bars: `steps × division / 384`; if `Length` is
  finite, that value is used instead.
- `C` — number of cycles on the track.
- A full cycle set for the pattern is `max(C × L)` across its tracks, because
  tracks play in parallel.
- `bars = sets × max(C × L)`.

Examples:

- 4 cycles × 1 bar = 4 bars per set → 48 bars for 12 sets.
- 4 cycles × 2 bars = 8 bars per set → 96 bars for 12 sets.

## Limitations

- This is a performance capture, not a parameter dump. Probability, voicing,
  harmony, style, and random modulation are captured as performed; they cannot
  be reconstructed as T-1 settings. Repeated passes may differ.
- MIDI channel is not the same as a T-1 track. Several tracks can share a
  channel, and one track can be routed to several channels. Use the native
  backup for routing information.
- CV and Gate outputs are not captured.
- Muted tracks are not captured; unmute them before recording.
- A non-default Quantize setting can shift Program Change boundaries away from
  the planned segment boundary. Markers and notes show what actually happened.
- The plan is built from the saved Project. Unsaved channel, length, or cycle
  edits on the device may not match the plan; save the banks before recording.

## Assumptions

- Program Change selects a pattern immediately. The plan schedules changes at
  segment boundaries (verified on firmware 2.1.5).
- The T-1 is configured as a MIDI follower: USB In clock, start/stop, and
  Program Change on; USB Out clock and start/stop off; Ableton Link off.

## Disclaimer

This is an unofficial project, not affiliated with or endorsed by Torso
Electronics. Use it at your own risk. Back up the T-1 project before restoring
or wiping the device. The software is provided "as is", without warranty; see
the MIT License.

## Safety

The tool does not send SysEx, update firmware, restore backups, or erase banks.
It only sends MIDI Clock, Start/Stop, and Program Change, and receives MIDI.
Banks and settings on the T-1 are not modified.

## Credits

The `.t1` format knowledge comes from
[pizboese/t1-backup-file-format](https://github.com/pizboese/t1-backup-file-format)
(MIT). See `THIRD_PARTY_NOTICES.md`.

## License

MIT. See [LICENSE](LICENSE). Third-party notices are in
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

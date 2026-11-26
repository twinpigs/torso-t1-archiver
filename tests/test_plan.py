import json
import tempfile
import unittest
from pathlib import Path

import mido

from t1archiver.plan import build_plan
from t1archiver.session import build_pattern_smf, write_pattern_files

ROOT = Path(__file__).resolve().parents[1]
PROJECT = ROOT / "project.zip"


class PlanTests(unittest.TestCase):
    def test_project_plan(self):
        if not PROJECT.exists():
            self.skipTest("project.zip not present")
        plan = build_plan(PROJECT, sets=12)
        self.assertEqual(len(plan.patterns), 29)
        self.assertAlmostEqual(plan.total_minutes, 58.1, delta=0.5)
        b2p1 = next(p for p in plan.patterns if p.bank == 2 and p.pattern == 1)
        self.assertEqual(b2p1.bpm, 92)
        self.assertEqual(b2p1.max_cycles, 4)
        self.assertEqual(b2p1.channels, [9])
        self.assertEqual(b2p1.max_loop_ticks, 384)
        self.assertEqual(b2p1.cycle_set_ticks, 1536)
        self.assertEqual(b2p1.total_ticks, 18432)


class SmfTests(unittest.TestCase):
    def test_pattern_file_contains_all_sets_and_own_tempo(self):
        seg = dict(bank=1, pattern=1, bpm=120, total_ticks=18432, cycle_set_ticks=1536,
                   sets=12, start_t=0.0, end_t=96.0, channels=[10], pulses=5)
        events = [
            (0.1, 0x99, 60, 100),
            (0.2, 0x89, 60, 0),
            (95.9, 0x99, 62, 90),
        ]
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "pattern.mid"
            build_pattern_smf(seg, events, out)
            mf = mido.MidiFile(out)
            self.assertEqual(mf.type, 1)
            self.assertEqual(mf.ticks_per_beat, 96)
            self.assertAlmostEqual(mf.length, 96.0, places=2)
            cond = mf.tracks[0]
            t = 0
            markers = []
            tempo = None
            for m in cond:
                t += m.time
                if m.type == "marker":
                    markers.append((t, m.text))
                elif m.type == "set_tempo":
                    tempo = m.tempo
            self.assertEqual(tempo, mido.bpm2tempo(120))
            self.assertEqual(len([x for x in markers if "set " in x[1]]), 12)
            self.assertIn((18432, "END"), markers)
            # a hanging note must be closed by the end of the file
            ch = mf.tracks[1]
            t = 0
            ons = offs = 0
            for m in ch:
                t += m.time
                if m.type == "note_on" and m.velocity:
                    ons += 1
                if m.type == "note_off":
                    offs += 1
            self.assertEqual(ons, 2)
            self.assertEqual(offs, 2)

    def test_pattern_paths_name_bank_and_pattern(self):
        seg = dict(bank=6, pattern=15, bpm=120, total_ticks=36864, cycle_set_ticks=3072,
                   sets=12, start_t=0.0, end_t=192.0, channels=[4, 7, 9], pulses=12)
        events = [(0.1, 0x90, 60, 100), (0.2, 0x80, 60, 0)]
        with tempfile.TemporaryDirectory() as td:
            out = Path(td)
            paths = write_pattern_files(out, [seg], events)
            self.assertEqual(paths[0].name, "BANK06_PATT15.mid")
            self.assertTrue((out / "BANK06_PATT15.mid").exists())
            meta = json.loads((out / "BANK06_PATT15.json").read_text())
            self.assertEqual(meta["bank"], 6)
            self.assertEqual(meta["pattern"], 15)
            self.assertEqual(meta["midi"], "BANK06_PATT15.mid")


if __name__ == "__main__":
    unittest.main()

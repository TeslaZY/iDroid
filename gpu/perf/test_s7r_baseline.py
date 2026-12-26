# SPDX-License-Identifier: GPL-3.0-or-later

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import s7r_baseline as baseline


def moves(t):
    return [str(t)] + [f"{i} {n} {n + 1}" for i in range(1, 1441)
                       for n in [t + i * baseline.SECOND // 120]]


def samples(t):
    # 34 overlapping SF windows. Each 120 Hz panel sample holds a 60 FPS workload.
    data = []
    for i in range(34):
        data += ["8333333", ""]
        for j in range(22 * i - 1, 22 * i + 32):
            p = t + j * baseline.SECOND // 60
            data.append(f"{p - 2} {p} {p - 1}")
    return data


TEMPS = """Thermal Status: 0
Temperature{mValue=59.125, mType=-1, mName=gpu-ss-max, mStatus=0}
Current temperatures from HAL:
Temperature{mValue=42.0, mType=-1, mName=gpu-ss-max, mStatus=0}
""" * 5


class BaselineTest(unittest.TestCase):
    t = 1_000_000_000

    def test_half_open_windows_and_no_boundary_gap(self):
        self.assertEqual(baseline.input_start(moves(self.t)), self.t)
        bins, gaps = baseline.window(samples(self.t), self.t)
        self.assertEqual(bins, [60] * 12)
        self.assertEqual(len(gaps), 719)
        report = baseline.summarize([(bins, gaps, [42.])] * 4)
        self.assertEqual((report["fps"], report["intervals"], report["over20"]), (60, 2876, 0))

    def test_bad_clock_or_missing_move(self):
        rows = moves(self.t)
        with self.assertRaises(ValueError):
            baseline.input_start(rows[:-1])
        rows[12] = "12 1110000000 1110000001"
        with self.assertRaises(ValueError):
            baseline.input_start(rows)

    def test_mode_change_and_missing_overlap(self):
        for replacement in ("16666666", "8333333"):
            with self.assertRaises(ValueError):
                baseline.window(["8333333", "1 2 1", replacement, "3 14000000000 3"], self.t)
        rows = samples(self.t)
        rows[35] = "16666666"
        with self.assertRaisesRegex(ValueError, "period changed"):
            baseline.window(rows, self.t)
        with self.assertRaisesRegex(ValueError, "cover"):
            baseline.window(rows[70:], self.t)

    def test_thermal_cache_ignored(self):
        self.assertEqual(baseline.temperatures(TEMPS), [42.] * 5)
        for change in ("Status: 1", "Status: "):
            with self.assertRaises(ValueError):
                baseline.temperatures(TEMPS.replace("Status: 0", change))
        with self.assertRaises(ValueError):
            baseline.temperatures(TEMPS.replace("42.0", "NaN"))

    def test_reject_incomplete_or_mismatched_runs(self):
        with TemporaryDirectory() as temp, patch.object(baseline, "GOLD", Path(temp) / "gold"):
            root = Path(temp) / "run"
            anchor = "0.62 0.54 0.329 0.081"
            for i, tag in enumerate(baseline.ORDER):
                t = self.t + i * 20 * baseline.SECOND
                part = root / ("B-" + tag)
                ref = baseline.GOLD / part.name
                ref.mkdir(parents=True)
                part.mkdir(parents=True)
                (ref / "start.xy").write_text(anchor)
                (part / "start.xy").write_text(anchor)
                (part / "local.input").write_text("\n".join(moves(t)))
                (part / "temp").write_text(TEMPS)
                (part / "gpu.txt").write_text("")
                (part / "run.sf").write_text("\n".join(samples(t)))
            self.assertEqual(len(baseline.load(root)), 4)
            for name, value in [("gpu.txt", "VK_ERROR_DEVICE_LOST"), ("start.xy", "0.52 0.54 0.33 0.08"),
                                ("local.input", "\n".join(moves(self.t))), ("run.sf", "8333333\n")]:
                file = part / name
                old = file.read_text()
                file.write_text(value)
                with self.subTest(name=name), self.assertRaises(ValueError):
                    baseline.load(root)
                file.write_text(old)


if __name__ == "__main__":
    unittest.main()

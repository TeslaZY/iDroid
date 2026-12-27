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

    def test_dynamic_capture_keeps_original_headers_and_overlap_checks(self):
        rows = samples(self.t)
        expected = baseline.window(rows, self.t)
        rows[0] = "16666667"
        self.assertEqual(baseline.window(rows, self.t, dynamic=True), expected)
        self.assertEqual(rows[0], "16666667")
        with self.assertRaisesRegex(ValueError, "period changed"):
            baseline.window(rows, self.t)
        with self.assertRaisesRegex(ValueError, "unexpected display period"):
            baseline.window(["11111111", *rows[1:]], self.t, dynamic=True)
        with self.assertRaisesRegex(ValueError, "no 120 Hz"):
            baseline.window(["16666667" if s == "8333333" else s for s in rows],
                            self.t, dynamic=True)
        with self.assertRaisesRegex(ValueError, "non-overlapping"):
            baseline.window(["16666667", "1 2 1", "8333333", "3 14000000000 3"],
                            self.t, dynamic=True)

    def test_thermal_cache_ignored(self):
        self.assertEqual(baseline.temperatures(TEMPS), [42.] * 5)
        for change in ("Status: 1", "Status: "):
            with self.assertRaises(ValueError):
                baseline.temperatures(TEMPS.replace("Status: 0", change))
        with self.assertRaises(ValueError):
            baseline.temperatures(TEMPS.replace("42.0", "NaN"))

    def test_routes_require_same_build_and_measured_order(self):
        with TemporaryDirectory() as temp, patch.object(baseline, "load", return_value={}):
            root = Path(temp)
            identity = "a" * 64 + "\n" + "b" * 40 + "\n"
            t = self.t
            for name in ("R1", "D1", "D2", "R2"):
                folder = root / "raw" / name
                folder.mkdir(parents=True)
                (folder / "version").write_text(identity)
                route = "AImageReader" if name[0] == "R" else "direct AHB"
                log = root / (name + ".log")
                log.write_text(f"gpu-host: the display: delivered seq=1 swap=1 via {route}\n")
                for key in baseline.ORDER:
                    part = folder / ("B-" + key)
                    part.mkdir()
                    (part / "local.input").write_text(str(t))
                    t += 20 * baseline.SECOND
            self.assertEqual(list(baseline.routes(root)), ["R1", "D1", "D2", "R2"])
            for file, value, reason in [
                (log, "", "expected AImageReader"),
                (log, log.read_text().replace("AImageReader", "direct AHB"), "expected AImageReader"),
                (folder / "version", identity.replace("a", "c"), "APK changed"),
                (folder / "B-h1/local.input", str(self.t), "order changed"),
            ]:
                old = file.read_text()
                file.write_text(value)
                with self.subTest(file=file), self.assertRaisesRegex(ValueError, reason):
                    baseline.routes(root)
                file.write_text(old)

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

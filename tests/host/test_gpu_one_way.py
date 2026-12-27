# SPDX-License-Identifier: GPL-3.0-or-later
"""Verify gpu-host advertises kOpenOneWay and handles kMethodNoReply without a reply packet."""

from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[2]
GPU_HOST = ROOT / "gpu/host/gpu-host.cpp"
GPU_LINK = ROOT / "kernel/gpu_link.h"


class GpuOneWayProtocolTest(unittest.TestCase):
    def test_gpu_link_defines_one_way_op_and_capability(self):
        text = GPU_LINK.read_text(encoding="utf-8")
        self.assertRegex(text, r"\bkMethodNoReply\s*=\s*21\s*,")
        self.assertRegex(text, r"\bkOpenOneWay\s*=\s*1u\s*;")

    def test_gpu_host_advertises_kopen_one_way(self):
        text = GPU_HOST.read_text(encoding="utf-8")
        open_case = re.search(r"case gpulink::kOpen:(.*?)case gpulink::kAttach:", text, re.S)
        self.assertIsNotNone(open_case)
        self.assertIn("gpulink::kOpenOneWay", open_case.group(1))
        self.assertIn("rp.scalars_out = 1;", open_case.group(1))

    def test_gpu_host_serves_kmethod_noreply_without_send_packet(self):
        text = GPU_HOST.read_text(encoding="utf-8")
        method_case = re.search(
            r"case gpulink::kMethod:\s*case gpulink::kMethodNoReply:(.*?)default:",
            text,
            re.S,
        )
        self.assertIsNotNone(method_case)
        body = method_case.group(1)
        self.assertIn("if (rq.op == gpulink::kMethodNoReply) continue;", body)
        self.assertIn("rq.op != gpulink::kMethod && rq.op != gpulink::kMethodNoReply", text)


if __name__ == "__main__":
    unittest.main()

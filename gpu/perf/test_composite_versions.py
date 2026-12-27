# SPDX-License-Identifier: GPL-3.0-or-later
import unittest

from composite_versions import match, report


def fixture():
    targets = ['1.8.1', '2.1.2', '3.1.2', '4.1.2', '5.1.2',
               '6.1.1', '7.1.1', '6.2.1', '5.2.2', '8.7.1']
    reads = [[], [0], [1], [2], [3, 0], [0], [5, 0], [6, 0], [7, 0], [8]]
    result = []
    for i, target in enumerate(targets):
        fmt = "RG16Uint" if 5 <= i <= 7 else "BGRA8Unorm"
        op = "Load+Store>0" if i >= 8 else "Clear+Store>1"
        sources = [targets[k] for k in reads[i]] or ['42.0.3']
        bindings = ''.join(f',5:10x20:{src}' for src in sources)
        result.append(f"R10x20:10x20+0+0/0#5:{target},{fmt},Private,{op}+0"
                      f";0,0,10,20,a/1/false/false/false/false{bindings}@0=100")
    return result


def log(tokens):
    return ("m2v-passes start=10 ns=1000 truncated=false recording=1 commit=3 "
            "scheduled=6 retiring=1100 cb=1 " + " ".join(tokens))


class CompositeVersions(unittest.TestCase):
    def test_blur_return_load_requires_consecutive_writes_to_same_image(self):
        ops = fixture()
        ops[3] = ops[3].replace('Clear+Store>1', 'Load+Store>0')
        self.assertIsNone(match(ops))
        for target in ['2.3.2', '2.2.1', '2.2.2']:
            seq = [op.replace('4.1.2', target) for op in ops]
            self.assertEqual(match(seq) is not None, target == '2.2.2')
        load = [op.replace('4.1.2', '2.2.2') for op in ops]
        clear_row, load_row = report([log(fixture()), log(load)])
        self.assertIn("blur_return=clear", clear_row)
        self.assertIn("blur_return=load", load_row)

    def test_same_slot_different_images(self):
        row, = report([log(fixture())])
        self.assertIn("count=1", row)
        self.assertIn("heap_or_external=1", row)

    def test_stale_or_different_write(self):
        for src in ['6.1.1', '9.2.1', '6.2.3', '0.2.1']:
            ops = fixture()
            ops[8] = ops[8].replace('6.2.1', src)
            self.assertIsNone(match(ops))

    def test_draw_state_is_not_content_identity(self):
        def run(offset):
            ops = fixture()
            extra = (f"/0.12ef.J6_0_3_0_2.0_2_B42_{offset}_0.1_2_I32_0_a3"
                     ".T1_3_0_1_61")
            ops[0] = ops[0].replace(",5:10x", extra + ",5:10x")
            ops[8] = ops[8].replace(";0,", "~Q32x32-1-1-0~P10x20;0,")
            return log(ops)
        row, = report([run(32), run(48)])
        self.assertIn("base_input_sets=1", row)
        self.assertIn("base_draw_records=2", row)
        self.assertIn("base_with_buffer_refs=2", row)

    def test_bad_parameters_or_unexpected_draw_still_rejected(self):
        for meta in ["/0.a.0_2_B12_", "/1.12.T1_4_2_1_3", "/0.a.J1_0_3_0_8"]:
            ops = fixture()
            ops[0] = ops[0].replace(",5:10x", meta + ",5:10x")
            self.assertIsNone(match(ops))

    def test_intervening_write_even_when_consumer_agrees(self):
        ops = [x.replace('5.2.2', '5.3.2') for x in fixture()]
        self.assertIsNone(match(ops))

    def test_each_blur_reads_its_immediate_predecessor(self):
        for i in (2, 3):
            ops = fixture()
            ops[i] = ops[i].replace(f'10x20:{i}.1.2', '10x20:99.1.2')
            self.assertIsNone(match(ops))

    def test_missing_base_read_in_jump(self):
        ops = fixture()
        ops[7] = ops[7].replace(',5:10x20:1.8.1', '')
        self.assertIsNone(match(ops))

    def test_incomplete_records_not_joined(self):
        ops = fixture()
        for line in [log(ops).replace('truncated=false', 'truncated=true'),
                     log(ops).replace('@0=', '@1=', 1), log(ops[:9]),
                     log(ops).replace('ns=1000', 'ns=800'),
                     log(ops[:4] + ['C@0=3'] + ops[4:]), log(ops + ops)]:
            self.assertEqual(list(report([line])), [])

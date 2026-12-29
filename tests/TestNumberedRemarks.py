import unittest
from types import SimpleNamespace

from src.tasks.onetime import numbered_remarks as numbered
from src.tasks.onetime.numbered_remarks import RemovalRule


class NumberedRemarkTests(unittest.TestCase):
    def test_off_by_default_and_first_written_tag(self):
        for tw in (True, False):
            t = SimpleNamespace(default_config={}, config_type={}, config_description={})
            numbered.configure(t, tw)
            self.assertIs(t.default_config[numbered.ENABLED], False)
            self.assertIsNone(RemovalRule.read(t.default_config))
            self.assertEqual(t.default_config[numbered.TODAY], -1)
            self.assertEqual(t.default_config[numbered.GAP], 3)
            options = {**t.default_config, numbered.ENABLED: True}
            for prefix in 'XYZxyz':
                self.assertEqual(RemovalRule.read(options, prefix + '18，z19'), RemovalRule(18, 3))
                self.assertEqual(RemovalRule.read(options, prefix + '00'), RemovalRule(0, 3))
            self.assertEqual(RemovalRule.read({**options, numbered.TODAY: 19}, 'x18,y19'), RemovalRule(19, 3))
            for text in ('', 'W18', 'Z1', 'Y1O', 'X001', 'XY18', 'abc,z19'):
                with self.assertRaises(ValueError):
                    RemovalRule.read(options, text)

    def test_global_descending_ignores_prefix_and_preserves_ties(self):
        rule = RemovalRule(19, 3)
        marks = {'甲': 'Z22', '乙': 'Y21', '丙': 'y28', '丁': 'z25', '戊': 'X25',
                 '己': 'X18', '庚': 'W30', '辛': 'Y25'}
        self.assertEqual(rule.rank(marks), [('丙', 'Y28', 9), ('丁', 'Z25', 6), ('戊', 'X25', 6),
                                            ('辛', 'Y25', 6), ('甲', 'Z22', 3)])
        self.assertIsNone(rule.age('Y69'))
        self.assertIsNone(rule.age('X99'))
        self.assertEqual(rule.age('Z68'), 49)

    def test_wrap_and_every_endpoint_for_each_prefix(self):
        self.assertEqual(RemovalRule(98, 3).rank({'a': 'X00', 'b': 'Y01', 'c': 'Z99', 'd': 'Z03'}),
                         [('d', 'Z03', 5), ('b', 'Y01', 3)])
        self.assertEqual(RemovalRule(99, 1).age('X00'), 1)
        self.assertIsNone(RemovalRule(0, 1).age('Y99'))
        for today in range(100):
            for minimum in (1, 3, 49):
                rule = RemovalRule(today, minimum)
                for prefix in 'XYZ':
                    result = rule.rank({i: f'{prefix}{i:02d}' for i in range(100)})
                    self.assertEqual([(i, d) for i, _, d in result],
                                     [((today+d) % 100, d) for d in range(49, minimum-1, -1)])

    def test_exact_remark_and_name_and_color_required(self):
        row = dict(blank=False, yellow=True, key='明#0123', label='z22（明#0123）')
        for prefix in 'xyzXYZ':
            self.assertEqual(numbered.row_mark(dict(row, label=f'{prefix}22（明#0123）')), prefix.upper()+'22')
            self.assertEqual(numbered.row_mark(dict(row, label=f'{prefix}00(明＃0123)')), prefix.upper()+'00')
        self.assertEqual(numbered.row_mark(dict(row, label='Y22（明#0123)')), 'Y22')
        self.assertEqual(numbered.row_mark(dict(row, label='x22(明#0123）')), 'X22')
        for label in ('W22（明#0123）', '朋友z22（明#0123）', 'x22a（明#0123）', 'Y2O（明#0123）',
                      'X２２（明#0123）', 'Z22（明#0124）', 'Y22（明#0123', 'X22（明#0123）!',
                      'Y22（明#0123(', 'z022（明#0123）', '22（明#0123）', 'X.22（明#0123）'):
            self.assertIsNone(numbered.row_mark(dict(row, label=label)))
        self.assertIsNone(numbered.row_mark(dict(row, blank=True)))
        self.assertIsNone(numbered.row_mark(dict(row, yellow=False)))
        for today, minimum in [(-1, 1), (100, 1), (True, 3), (2, 0), (2, 50), (2, True)]:
            with self.assertRaises(ValueError):
                RemovalRule(today, minimum)

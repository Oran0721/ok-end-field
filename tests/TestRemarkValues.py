import unittest
from unittest.mock import Mock
from src.tasks.onetime.BatchRemarkFriendsTask import BatchRemarkFriendsTask
from src.tasks.onetime.VisitorExchangeRemarkTask import VisitorExchangeRemarkTask


class TestRemarkValues(unittest.TestCase):
    def test_no_click_for_existing(self):
        t = object.__new__(VisitorExchangeRemarkTask)
        t._remark_targets = dict(add='z18,z19',update='y18')
        t._detail = Mock(side_effect=AssertionError('unexpected expansion'))
        t._audit = Mock()
        t._profile_and_remark = Mock()
        for label in ('z18(名字#1234)', 'Z19（名字#1234）','y18(名字#1234)✨'):
            result = t._process_visitor({}, dict(keys=['名字#1234'], has_remark=True, label=label), 'today')
            self.assertTrue(result['already_target'])
            self.assertNotEqual(result['validity'],'valid')
        t._detail.assert_not_called()
        t._profile_and_remark.assert_not_called()
        for label in ('z190(名字#1234)','名字#1234','y24(名字#1234)'):
            self.assertFalse(t._skip_label(dict(label=label)))

    def test_values(self):
        pick = BatchRemarkFriendsTask.remark_target
        for add in ('z18,z19', 'z18， z19'):
            for current in ('z18','z19','Z19','Z18','y18','y19'):
                self.assertEqual(pick(dict(remark=True,remark_text=current),add,'y18,y19'),'')
                task = object.__new__(VisitorExchangeRemarkTask)
                task._remark_targets = dict(add=add,update='y18,y19')
                task._read_editor = Mock(return_value=current)
                task._check_owner = Mock()
                result = {}
                task._write_remark(result, True)
                self.assertEqual(result['remark_status'],'already_target')
                task._check_owner.assert_not_called()
            self.assertEqual(pick(dict(remark=False),add,'y18,y19'),'z18')
            self.assertEqual(pick(dict(remark=True,remark_text='z190'),add,'y18,y19'),'y18')

"""Real 720p terminal crops plus bounded recovery. No game or device input."""
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call

import cv2
import numpy as np
from ok import TaskDisabledException

from src.tasks.onetime.FriendFlowTask import FriendFlowTask
from src.tasks.onetime.visitor_route import VisitorPositionLost


FIXTURES = Path(__file__).parent / 'fixtures' / 'visitor_prompt'


def frame(name):
    result = np.zeros((720, 1280, 3), dtype=np.uint8)
    result[450:520, 805:1025] = cv2.imread(str(FIXTURES / (name + '.png')))
    return result


def offline_task():
    t = object.__new__(FriendFlowTask)
    t._executor = SimpleNamespace(frame=frame('dec29_stop'), get_all_tasks=lambda: [])
    for method in ('send_key', 'press_key', 'click', 'sleep', 'next_frame', '_audit', '_check_owner',
                   'active_and_send_mouse_delta', '_open_ship_map', '_route_transfer'):
        setattr(t, method, Mock())
    t.ocr = Mock(return_value=[])
    t._wait_for = lambda condition, timeout: condition()
    return t


class TestVisitorPromptRecovery(unittest.TestCase):
    def test_known_prompts_and_other_consoles_with_ocr_unavailable(self):
        t = offline_task()
        for name in ('dec29_wait', 'dec29_stop', 'dec28_wait', 'dec28_stop',
                     'zh_cn', 'zh_tw', 'low_contrast', 'bright', 'shadow'):
            with self.subTest(name=name):
                t._executor.frame = frame(name)
                self.assertTrue(t._entry_prompt())
        for name in ('friend', 'friend_transition', 'console', 'console_transition', 'look'):
            with self.subTest(name=name):
                t._executor.frame = frame(name)
                self.assertFalse(t._entry_prompt())
        t.send_key.assert_not_called()

    def test_missing_prompt_at_150_degrees_never_walks_forward_or_retries_twice(self):
        t = offline_task()
        t._executor.frame = frame('friend')
        t._wait_for_platform = Mock()
        t._route_hud = Mock(return_value=True)
        t.get_arrow_angle = Mock(side_effect=[(v, .94) for v in (85, 98.5, 98.5, 85, 98.5, 98.5, 150) * 2])
        t._route_state = Mock(side_effect=['platform', 'world', 'world'] * 2)
        with self.assertRaisesRegex(VisitorPositionLost, '停止前進'):
            t._open_visitor()
        self.assertEqual(t.send_key.call_args_list, ([call('w', down_time=.14)] + [call('w', down_time=.3)] * 6) * 2)
        self.assertEqual(t.get_arrow_angle.call_count, 14)
        t._open_ship_map.assert_called_once()
        self.assertEqual(t._route_transfer.call_count, 2)
        t.click.assert_not_called()

    def test_unaligned_missing_key_and_missing_caption_do_not_trigger(self):
        t = offline_task()
        for dx, dy in ((0, 13), (9, 0), (0, -12)):
            t._executor.frame = frame('dec29_stop')
            key = t.frame[475:493, 815:833].copy()
            t.frame[475:493, 815:833] = 0
            self.assertFalse(t._entry_prompt())
            t.frame[475+dy:493+dy, 815+dx:833+dx] = key
            self.assertFalse(t._entry_prompt())
        t._executor.frame = frame('dec29_stop')
        t.frame[470:498, 869:955] = 0
        self.assertFalse(t._entry_prompt())

    def test_real_terminal_ends_walking_before_seventh_heading_check(self):
        t = offline_task()
        t._wait_for_platform = Mock()
        t._route_hud = Mock(return_value=True)
        t.get_arrow_angle = Mock(side_effect=[(v, .94) for v in (85, 98.5, 98.5, 85, 98.5, 98.5, 150)])
        sequence = iter([frame('friend')] * 6 + [frame('dec29_wait')])
        t.next_frame.side_effect = lambda: setattr(t._executor, 'frame', next(sequence))
        t._walk_west()
        self.assertEqual(t.get_arrow_angle.call_count, 6)
        self.assertEqual(t.send_key.call_args_list, [call('w', down_time=.14)] + [call('w', down_time=.3)] * 6)
        t._open_ship_map.assert_not_called()

    def test_delayed_records_do_not_get_an_extra_f(self):
        t = offline_task()
        t._route_state = Mock(side_effect=['prompt', 'unknown', 'records', 'records'])
        t._in_visitor = Mock(side_effect=[False, False])
        self.assertTrue(t._open_visitor())
        t.send_key.assert_called_once_with('f')
        t._open_ship_map.assert_not_called()

    def test_missed_f_is_retried_only_after_two_prompt_checks(self):
        for opened in (True, False):
            t = offline_task()
            t._route_state = Mock(side_effect=['prompt', 'prompt', 'prompt'])
            t._in_visitor = Mock(side_effect=[False, False, False, opened])
            self.assertEqual(t._open_visitor(), opened)
            self.assertEqual(t.send_key.call_args_list, [call('f'), call('f')])
            t._check_owner.assert_called_once()

    def test_wrong_or_unknown_page_does_not_repeat_entry(self):
        t = offline_task()
        t._route_state = Mock(side_effect=['prompt', 'unknown', 'prompt', 'map', 'prompt', 'world'])
        t._in_visitor = Mock(return_value=False)
        with self.assertRaisesRegex(RuntimeError, '页面未确认'):
            t._open_visitor()
        t.send_key.assert_called_once_with('f')
        t._open_ship_map.assert_not_called()

    def test_position_recovery_never_restarts_the_whole_task(self):
        for recovers in (True, False):
            t = offline_task()
            t._route_state = Mock(side_effect=['platform', 'world', 'world', 'platform',
                                               'records' if recovers else 'world', 'world'])
            t._in_visitor = Mock(return_value=True)
            t._walk_west = Mock(side_effect=[VisitorPositionLost('west'), None if recovers else VisitorPositionLost('west')])
            if recovers:
                self.assertTrue(t._open_visitor())
            else:
                with self.assertRaises(VisitorPositionLost):
                    t._open_visitor()
            t._open_ship_map.assert_called_once()
            self.assertEqual(t._walk_west.call_count, 2)
            t.send_key.assert_not_called()

    def test_cancellation_and_owner_change_never_replan(self):
        for err in (TaskDisabledException(), RuntimeError('账号切换')):
            t = offline_task()
            t._route_state = Mock(return_value='platform')
            t._walk_west = Mock(side_effect=err)
            with self.assertRaises(type(err)):
                t._open_visitor()
            t._open_ship_map.assert_not_called()
            t.send_key.assert_not_called()

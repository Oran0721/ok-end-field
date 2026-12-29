import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from src.tasks.onetime.SwitchOtherAccountTask import SwitchOtherAccountTask


class SwitchMonthlyRewardTests(unittest.TestCase):
    def test_monthly_prompt_requires_exact_title_and_instruction(self):
        for message, title, confidence, expected in [
            ('- 点击确认今日月卡奖励 -', '今日月卡奖励', .98, True),
            ('點擊確認今日月卡獎勵', '今日月卡獎勵', .99, True),
            ('点击确认今日月卡奖励', '购买月卡', .99, False),
            ('今日月卡奖励', '今日月卡奖励', .99, False),
            ('点击确认今日月卡奖励', '今日月卡奖励', .6, False),
        ]:
            t = Mock(spec=SwitchOtherAccountTask)
            t.ocr.side_effect = [[SimpleNamespace(name=message, confidence=confidence)],
                                 [SimpleNamespace(name=title, confidence=.99)]]
            self.assertEqual(SwitchOtherAccountTask._monthly_reward(t), expected)
            t.click.assert_not_called()

    def test_monthly_prompt_confirmed_once_and_never_over_login_dialog(self):
        for frames, has_dialog, clicks in [([True, True], False, 1), ([True, False], False, 0),
                                           ([True], True, 0)]:
            t = Mock(spec=SwitchOtherAccountTask)
            t._owner = {'account_tail': '0001'}
            t._owner_uid.return_value = '1000000002'
            t._owner_fields.return_value = {'account_tail': '0002'}
            t._monthly_reward.side_effect = frames
            t._world_ready.side_effect = [False, True, True] if clicks else [False, True, True]
            t._qt.side_effect = [None, has_dialog, None, None] if clicks else [None, has_dialog, None, None]

            def wait(check, seconds):
                for _ in range(4):
                    if result := check():
                        return result
                self.fail('did not reach world')

            t._wait.side_effect = wait
            self.assertEqual(SwitchOtherAccountTask._wait_for_character(t), '0002')
            self.assertEqual(t.click.call_count, clicks)
            self.assertEqual(t._owner_uid.call_count, 2)

    def test_uid_crop_requires_three_agreeing_full_length_reads(self):
        for values, expected in [(['1000000001'] * 4, '1000000001'),
                                 (['1000000001', '1000000002'] * 6, None),
                                 (['100000001'] * 12, None)]:
            t = Mock(spec=SwitchOtherAccountTask)
            t.screen_width, t.screen_height = 1280, 720
            t.ocr.side_effect = [[SimpleNamespace(name=v, confidence=.99)] for v in values]
            if expected:
                self.assertEqual(SwitchOtherAccountTask._owner_uid(t), expected)
            else:
                with self.assertRaisesRegex(RuntimeError, '未確認'):
                    SwitchOtherAccountTask._owner_uid(t)
            self.assertEqual(t.ocr.call_args.kwargs['box'].y, 683)

    def test_world_ready_uses_framework_icon_without_ocr(self):
        for matched in (None, object()):
            t = Mock(spec=SwitchOtherAccountTask)
            t.find_one.return_value = matched
            self.assertEqual(SwitchOtherAccountTask._world_ready(t), matched is not None)
            t.find_one.assert_called_once_with('esc', vertical_variance=.01, horizontal_variance=.02)
            t.ocr.assert_not_called()

    def test_entry_requires_two_consecutive_same_states_without_input(self):
        for values, expected in [([(False, False), (False, True), (False, True)], 'world'),
                                 ([(True, False), (False, True), (True, False), (True, False)], 'menu')]:
            t = Mock(spec=SwitchOtherAccountTask)
            frames = iter(values)
            frame = [None]
            def menu():
                frame[0] = next(frames)
                return frame[0][0]
            t._menu.side_effect = menu
            t._world_ready.side_effect = lambda: frame[0][1]
            def wait(check, seconds):
                self.assertEqual(seconds, 8)
                for _ in values:
                    if result := check():
                        return result
                return None
            t._wait.side_effect = wait
            self.assertEqual(SwitchOtherAccountTask._entry_screen(t), expected)
            t.click.assert_not_called()
            t.send_key.assert_not_called()

    def test_original_account_never_counts_as_switched(self):
        t = Mock(spec=SwitchOtherAccountTask)
        t._owner = {'account_tail': '0001'}
        t._owner_uid.return_value = '1000000001'
        t._owner_fields.return_value = t._owner
        t._qt.return_value = None
        t._world_ready.return_value = True
        def wait(check, seconds):
            for _ in range(3):
                self.assertIsNone(check())
            raise RuntimeError('等待目標帳號超時')
        t._wait.side_effect = wait
        with self.assertRaisesRegex(RuntimeError, '超時'):
            SwitchOtherAccountTask._wait_for_character(t)
        t._audit.assert_not_called()

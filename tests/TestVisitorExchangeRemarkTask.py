"""Contract tests for direct visitor remark writing; no game interaction."""
import unittest
from unittest.mock import MagicMock, PropertyMock, mock_open, patch

from ok import Box
from src.tasks.onetime.VisitorExchangeAuditTask import VisitorExchangeAuditTask, VisitorTraversalError
from src.tasks.onetime.VisitorExchangeRemarkTask import VisitorExchangeRemarkTask, account_remark_observation


class TestVisitorExchangeRemark(unittest.TestCase):
    def task(self):
        task = object.__new__(VisitorExchangeRemarkTask)
        task._begin_account_log = MagicMock()
        task._audit_path = '0123_test.jsonl'
        task._check_owner = MagicMock()
        for name in ("_audit", "next_frame", "click", "send_key_down", "send_key_up", "send_key", "input_text", "sleep"):
            setattr(task, name, MagicMock())
        task._remark_targets = {"add": "z19", "update": "y19"}
        task._in_editor = MagicMock(return_value=True)
        task._in_profile = MagicMock(return_value=True)
        task._wait_for = MagicMock(return_value=True)
        task._wait_profile_identity = MagicMock(side_effect=AssertionError('strict UID path called'))
        task._profile_name = MagicMock(return_value="访客#1234")
        task._open_remark_editor = MagicMock(return_value=True)
        task._confirm_button = MagicMock(return_value=Box(700, 450, 40, 20, 0.99, "确认"))
        return task

    @staticmethod
    def profile():
        return {"identity": "访客#1234"}

    def test_today_only_is_default_and_can_be_disabled(self):
        task = self.task()
        task.config = {}
        self.assertEqual(task._selected_tabs(), ("today",))
        task.config[task.CFG_TODAY_ONLY] = True
        self.assertEqual(task._selected_tabs(), ("today",))
        task.config[task.CFG_TODAY_ONLY] = False
        self.assertEqual(task._selected_tabs(), ("today", "yesterday"))

    def test_run_never_selects_yesterday_when_today_only(self):
        for today_only, expected in ((True, ["today"]), (False, ["today", "yesterday"])):
            task = self.task()
            task._init_topmost_mixin()
            task.config = {task.CFG_TODAY_ONLY: today_only}
            task._load_remark_targets = MagicMock(return_value={"add": "z19", "update": "y19"})
            task._open_visitor = MagicMock(return_value=True)
            task._select_tab = MagicMock(return_value=True)
            task._scroll_top = MagicMock(return_value=True)
            task.screenshot = MagicMock()
            task.log_info = MagicMock()
            with patch.object(VisitorExchangeRemarkTask, "screen_width", new_callable=PropertyMock, return_value=1280), \
                 patch.object(VisitorExchangeRemarkTask, "screen_height", new_callable=PropertyMock, return_value=720), \
                 patch("src.tasks.onetime.VisitorExchangeRemarkTask.Path"), \
                 patch("src.tasks.onetime.VisitorExchangeRemarkTask.range", return_value=[], create=True):
                with self.assertRaises(VisitorTraversalError):
                    task.run()
            self.assertEqual([call.args[0] for call in task._select_tab.call_args_list], expected)

    def test_empty_write_and_verify(self):
        task = self.task()
        task._read_editor = MagicMock(side_effect=["", "z19", "z19"])
        profile = self.profile()
        task._write_remark(profile, False)
        task.input_text.assert_called_once_with("z19")
        task.send_key_down.assert_called_once_with("ctrl")
        task.send_key_up.assert_called_once_with("ctrl")
        task._open_remark_editor.assert_called_once_with()
        logged = {call.args[0]: call.kwargs for call in task._audit.call_args_list}
        self.assertEqual(logged['remark_confirm']['status'], 'before_click')
        self.assertEqual(logged['remark_verified']['verified'], 'remark_text_readback')
        self.assertNotIn('uid', logged['remark_verified'])
        self.assertEqual((profile["old_remark"], profile["new_remark"], profile["remark_status"]),
                         ("", "z19", "saved_verified"))

    def test_existing_z_is_not_upgraded_same_day(self):
        task = self.task()
        task._read_editor = MagicMock(return_value="z19")
        profile = self.profile()
        task._write_remark(profile, True)
        self.assertEqual(profile["remark_status"], "already_target")
        task.input_text.assert_not_called()

    def test_stale_blank_list_still_skips_today_target(self):
        task = self.task()
        task._read_editor = MagicMock(return_value="z19")
        profile = self.profile()
        task._write_remark(profile, False)
        self.assertEqual(profile["remark_status"], "already_target")
        task.input_text.assert_not_called()

    def test_uid_reading_is_optional_once_per_card_and_never_checked_on_menu(self):
        for raw, expected in [(None, None), ('12345678901', '12345678901'), ('?', None),
                              ('1234567890', '1234567890'), (RuntimeError('no OCR'), None)]:
            with self.subTest(raw=raw):
                task = self.task()
                del task._open_remark_editor
                menu = [Box(192, 345, 55, 19, 0.99, '修改备注'), Box(192, 377, 55, 19, 0.99, '移除好友')]
                hint = raw if isinstance(raw, Exception) else ([Box(295, 241, 87, 25, .99, raw)] if raw else [])
                task.ocr = MagicMock(side_effect=[hint, menu, menu])
                task._read_editor = MagicMock(side_effect=['', 'z19', 'z19'])
                result = task._remark_open_profile(['访客#1234'], 'today', False)
                self.assertEqual(result['uid_ocr_hint'], expected)
                self.assertNotIn('uid', result)
                self.assertEqual(result['remark_status'], 'saved_verified')
                self.assertEqual([c.kwargs['box'].x for c in task.ocr.call_args_list], [295, 182, 182])
                task._profile_name.assert_called_once_with(['访客#1234'])
                task.input_text.assert_called_once_with('z19')
                task._check_owner.assert_called_once()
                task._wait_profile_identity.assert_not_called()

    def test_existing_old_value_updates_to_y(self):
        task = self.task()
        task._read_editor = MagicMock(side_effect=["z18", "y19", "y19"])
        task._write_remark(self.profile(), True)
        task.input_text.assert_called_once_with("y19")

    def test_existing_y_and_empty_branch_skip(self):
        task = self.task()
        task._read_editor = MagicMock(return_value="y19")
        profile = self.profile()
        task._write_remark(profile, True)
        self.assertEqual(profile["remark_status"], "already_target")
        task._remark_targets["update"] = ""
        task._read_editor.return_value = "other"
        task._write_remark(profile, True)
        self.assertEqual(profile["remark_status"], "branch_disabled")
        task.input_text.assert_not_called()

    def test_failed_input_never_confirms(self):
        task = self.task()
        task._read_editor = MagicMock(side_effect=["", "wrong"])
        with self.assertRaises(VisitorTraversalError):
            task._write_remark(self.profile(), False)
        task._confirm_button.assert_not_called()
        self.assertEqual([c.args for c in task.click.call_args_list], [(640, 368), (650, 312)])

    def test_dropped_tag_prefix_retries_unsaved_text_once(self):
        task = self.task()
        task._read_editor = MagicMock(side_effect=['', '19', '19', 'Z19', 'Z19'])
        task.ocr = MagicMock(return_value=[Box(620, 350, 30, 18, .94, 'z19')])
        result = self.profile()
        task._write_remark(result, False)
        self.assertEqual(result['remark_status'], 'saved_verified')
        self.assertEqual(task.input_text.call_count, 2)
        self.assertEqual(task.send_key_up.call_count, 2)
        task._confirm_button.assert_called_once()
        self.assertEqual(task.ocr.call_count, 2)

    def test_tag_retry_rejects_changed_editor_missing_prefix_and_conflicting_ocr(self):
        for values in (['', '19', '18'], ['', '19', '19', '19'], ['', 'Z19'], ['', 'z18']):
            with self.subTest(values=values):
                task = self.task()
                task._read_editor = MagicMock(side_effect=values)
                task.ocr = MagicMock(return_value=[Box(620, 350, 30, 18, .99, 'z18')])
                with self.assertRaises(VisitorTraversalError):
                    task._write_remark(self.profile(), False)
                self.assertLessEqual(task.input_text.call_count, 2)
                task._confirm_button.assert_not_called()

    def test_save_does_not_reread_profile_identity(self):
        task = self.task()
        task._read_editor = MagicMock(side_effect=["", "z19", "z19"])
        profile = self.profile()
        task._write_remark(profile, False)
        self.assertEqual(profile["remark_status"], "saved_verified")
        task._wait_profile_identity.assert_not_called()
        task._profile_name.assert_not_called()
        task._open_remark_editor.assert_called_once_with()

    def test_save_must_be_reopened_and_verified(self):
        task = self.task()
        task._read_editor = MagicMock(side_effect=["", "z19", "wrong"])
        with self.assertRaises(VisitorTraversalError):
            task._write_remark(self.profile(), False)
        task._open_remark_editor.assert_called_once()

    def test_unsafe_menu_stops_without_retry_or_input(self):
        task = self.task()
        task._remark_uid_hint = MagicMock(return_value='1234567890')
        task._open_remark_editor.return_value = False
        with self.assertRaisesRegex(VisitorTraversalError, '選單'):
            task._remark_open_profile(['访客#1234'], 'today', False)
        task._open_remark_editor.assert_called_once_with()
        task.input_text.assert_not_called()
        task.sleep.assert_not_called()

    def test_confirm_requires_unique_exact_text_in_box(self):
        task = self.task()
        task.ocr = MagicMock(return_value=[Box(700, 450, 40, 20, 0.99, "确认")])
        self.assertEqual(VisitorExchangeRemarkTask._confirm_button(task).name, "确认")
        task.ocr.return_value = [Box(700, 450, 40, 20, 0.99, "确认删除")]
        self.assertIsNone(VisitorExchangeRemarkTask._confirm_button(task))
        task.ocr.return_value = [Box(700, 450, 40, 20, 0.99, "確認"), Box(760, 450, 40, 20, 0.99, "確認")]
        self.assertIsNone(VisitorExchangeRemarkTask._confirm_button(task))

    def test_nonvalid_never_opens_profile(self):
        for validity in ("invalid", "unknown"):
            task = self.task()
            task._detail = MagicMock(return_value=({"validity": validity}, {"top": 117}))
            task._collapse = MagicMock(return_value=True)
            task._profile_and_remark = MagicMock()
            identity = {"keys": ["访客#1234"], "has_remark": False}
            task.screenshot = MagicMock()
            result = task._process_visitor({"top": 117}, identity, "today")
            task._profile_and_remark.assert_not_called()
            self.assertEqual(result["validity"], validity)
            counts = {"valid": 0, "invalid": 0, "unknown": 0, "errors": 0}
            seen = set()
            self.assertEqual(account_remark_observation(counts, seen, "today", result), "new")
            self.assertEqual(account_remark_observation(counts, seen, "today", result), "duplicate")
            self.assertEqual(counts[validity], 1)

    def test_split_profile_action_requires_exact_recheck_on_same_line(self):
        for start, label, y, success in [('查看个人', '查看个人名片', 361, True),
                                          ('查看個人', '查看個人名片', 361, True),
                                          ('查看个人', '查看个人名片', 393, False),
                                          ('查看个人', '移除好友', 361, False)]:
            with self.subTest(label=label, y=y):
                t = self.task()
                t._find_row = MagicMock(return_value=({'top': 303}, {}))
                t._in_visitor = t._return_visitor = MagicMock(return_value=True)
                t._selected_tab = MagicMock(return_value='today')
                t._remark_open_profile = MagicMock(return_value=self.profile())
                menu = [Box(146, 362, 49, 14, .99, start), Box(190, 364, 31, 10, .99, '人名片')]
                item = Box(144, y, 80, 17, .99, label)
                t.ocr = MagicMock(side_effect=[menu, [item]])
                if success:
                    t._profile_and_remark(['访客#1234'], 'today', False)
                    self.assertIs(t.click.call_args.args[0], item)
                else:
                    with self.assertRaisesRegex(VisitorTraversalError, '名片選單'):
                        t._profile_and_remark(['访客#1234'], 'today', False)
                    t._remark_open_profile.assert_not_called()
                    self.assertEqual(t.click.call_count, 1)

    def test_profile_name_must_match_before_editor(self):
        task = self.task()
        task._find_row = MagicMock(return_value=({"top": 117}, {}))
        task._in_visitor = MagicMock(return_value=True)
        task._selected_tab = MagicMock(return_value="today")
        task.ocr = MagicMock(return_value=[Box(140, 165, 80, 20, 0.99, "查看个人名片")])
        task._profile_name.return_value = '其他#1234'
        task._remark_uid_hint = MagicMock()
        with self.assertRaisesRegex(VisitorTraversalError, '暱稱'):
            task._profile_and_remark(["访客#1234"], "today", False)
        task._remark_uid_hint.assert_not_called()
        task._open_remark_editor.assert_not_called()
        task.input_text.assert_not_called()

    def test_count_visitors_by_tab_and_name_even_when_uid_readings_collide_or_change(self):
        counts = dict(valid=0, errors=0, unknown=0)
        seen = set()
        for tab, name, hint, expected in [('today', '访客#1234', '1234567890', 'new'),
                                          ('today', '访客#1235', '1234567890', 'new'),
                                          ('today', '访客#1234', '12345678901', 'duplicate'),
                                          ('yesterday', '访客#1234', None, 'new')]:
            profile = dict(identity=name, identity_matches_list=True, uid_ocr_hint=hint)
            result = dict(validity='valid', profile=profile)
            self.assertEqual(account_remark_observation(counts, seen, tab, result), expected)
        self.assertEqual(counts, dict(valid=3, errors=0, unknown=0))

    def test_waits_for_scrollbar_during_initial_loading(self):
        task = self.task()
        task._guard_visitor = MagicMock()
        with patch.object(VisitorExchangeRemarkTask, "frame", new_callable=PropertyMock, return_value=object()), \
             patch("src.tasks.onetime.VisitorExchangeRemarkTask.visitor_scrollbar", side_effect=[None, None, {"at_top": True}]), \
             patch.object(VisitorExchangeAuditTask, "_scroll_top", return_value=True) as parent:
            self.assertTrue(task._scroll_top())
        self.assertEqual(task.sleep.call_count, 2)
        parent.assert_called_once()

    def test_run_starts_before_entry_guard(self):
        task = self.task()
        task._init_topmost_mixin()
        task._load_remark_targets = MagicMock(return_value={"add": "z19", "update": "y19"})
        task._open_visitor = MagicMock(return_value=False)
        task.screenshot = MagicMock()
        with patch.object(VisitorExchangeRemarkTask, "screen_width", new_callable=PropertyMock, return_value=1280), \
             patch.object(VisitorExchangeRemarkTask, "screen_height", new_callable=PropertyMock, return_value=720), \
             patch("src.tasks.onetime.VisitorExchangeRemarkTask.Path"):
            with self.assertRaisesRegex(RuntimeError, "F"):
                task.run()
        task._open_visitor.assert_called_once()

    def test_read_real_configuration_and_missing_file(self):
        task = self.task()
        with patch("src.tasks.onetime.VisitorExchangeRemarkTask.Path") as path:
            path.return_value.__truediv__.return_value.exists.return_value = False
            self.assertEqual(task._load_remark_targets(), {"add": "", "update": ""})
            config_file = path.return_value.__truediv__.return_value
            config_file.exists.return_value = True
            config_file.open = mock_open(read_data='{"未备注时写入的备注":"z19","已有备注时更新为":"y19"}')
            self.assertEqual(task._load_remark_targets(), {"add": "z19", "update": "y19"})


if __name__ == "__main__":
    unittest.main()

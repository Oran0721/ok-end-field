import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch, call

import cv2
import numpy as np
from ok import Box, TaskDisabledException
from ok.core.config_schema import build_config_fields
from ok.util.config import Config
from src.tasks.mixin.common import Common
from src.tasks.onetime.BatchAddFriendsTask import BatchAddFriendsTask
from src.tasks.onetime.friend_flow_removal import surviving_rows, yellow_confirm
from src.tasks.onetime import friend_flow_vision as vision
from src.tasks.onetime.BatchRemoveFriendsTask import BatchRemoveFriendsTask
from src.tasks.onetime.FriendExchangeRemarkTask import FriendExchangeRemarkTask
from src.tasks.onetime.FriendFlowTask import FriendFlowTask, RequestReceiptMissing
from src.tasks.onetime.VisitorExchangeAuditTask import VisitorTraversalError


class FriendFlowTests(unittest.TestCase):
    def task(self, **settings):
        t = object.__new__(FriendFlowTask)
        t._app = SimpleNamespace(locale=SimpleNamespace(name=lambda: 'zh_CN'))
        t._executor = SimpleNamespace(frame=np.zeros((720, 1280, 3), dtype=np.uint8))
        defaults = {'未备注时写入的备注': 'z18,z19', '已有备注时更新为': 'y18', '权限等级下限': 57}
        with patch.object(FriendExchangeRemarkTask, '__init__', return_value=None), \
             patch('src.tasks.onetime.FriendFlowTask._initial_settings', return_value=defaults):
            t.__init__()
        t.config = dict(t.default_config, **settings)
        t._window_identity = Mock(return_value=(123, 456))
        t._owner = {'account_tail': '0001', 'account_key': 'fixture'}
        for method in ('_begin_account_log', '_audit', '_capture_delay', '_check_owner', 'click', 'next_frame', 'screenshot',
                       'sleep', 'send_key', 'log_info', 'info_set', '_sort_newest', '_remove_one', '_count_friends',
                       '_removal_candidates', '_navigate', '_open_visitor', '_visit_records', '_exchange_entry',
                       '_swipe_friends', 'scroll_relative', 'input_text'):
            setattr(t, method, Mock())
        t._prepare()
        t.enter_friend_page = Mock(return_value=True)
        t._count_friends.return_value = 100
        t._remove_one.side_effect = lambda row, count: count - 1
        t.adv_box = lambda roi: Box(*roi)
        t.adv_scale = lambda: 1
        t._name_words = lambda roi, scale, strip=None: (t._zoom_words(roi, scale, strip)
                                                        if strip is not None else t._zoom_words(roi, scale))
        self.candidates(t, [dict(key='甲#0001', uid='1000000001', blank=True)])
        t._visit_records.return_value = 3
        t._exchange_entry.return_value = 'inactive'
        return t

    @staticmethod
    def candidates(t, rows):
        def scan(count):
            t._report['anchor'] = '锚点#0000'
            return iter(rows)
        t._removal_candidates.side_effect = scan

    def test_unremarked_profile_top_name_requires_consensus(self):
        for words, expected in [(['样例#1234'] * 3, '样例#1234'),
                                (['样例#1234', '样例#1234', '别人#1234'], None),
                                (['样例#123', '样例#123', '样例#123'], None)]:
            t = self.task()
            t._last_identity_samples = []
            t._zoom_words = Mock(side_effect=[[Box(0, 0, 90, 20, .99, word)] for word in words])
            self.assertEqual(t._profile_top_identity(), expected)

    def test_removal_reference_requires_exact_full_name_or_real_uid(self):
        from src.tasks.onetime.friend_flow_removal import valid_identity_ref
        self.assertTrue(valid_identity_ref('name:样例#1234', '样例#1234'))
        self.assertTrue(valid_identity_ref('1000000001', '样例#1234'))
        self.assertFalse(valid_identity_ref('name:别人#1234', '样例#1234'))
        self.assertFalse(valid_identity_ref('name:样例', '样例'))
        self.assertFalse(valid_identity_ref('123', '样例#1234'))

    def test_blank_candidate_uses_name_and_editor_not_target_uid(self):
        key = '样例#1234'
        for names, expected in [([key, key], 'name:' + key), (['别人#1234'], None)]:
            t = self.task()
            t._open_card = Mock()
            t._wait_profile_name = Mock(side_effect=names)
            t._remark_menu_item = Mock(return_value=Box(1, 1, 10, 10))
            t._click_remark_item = Mock(return_value=True)
            t._ten_digit_uid = Mock(side_effect=AssertionError('UID is unnecessary'))
            t._wait_for = Mock(return_value=True)
            t._in_profile = Mock(return_value=True)
            t._on_friend_page = Mock(return_value=True)
            t._guard_sort = Mock()
            with patch('src.tasks.onetime.FriendFlowTask.editor_matches', return_value=True):
                self.assertEqual(FriendFlowTask._verified_removal_uid(t, {'key': key, 'blank': True}), expected)
            t._ten_digit_uid.assert_not_called()

    def test_profile_removal_checks_exact_name_and_editor_without_uid(self):
        from src.tasks.onetime.friend_flow_removal import FlowRemovalMixin
        from src.tasks.onetime.BatchRemoveFriendsTask import FriendRemovalBase
        key = '样例#1234'
        row = {'key': key, 'uid': 'name:' + key, 'blank': True}
        for observed, expected in [(key, 92), ('别人#1234', None)]:
            with self.subTest(observed=observed):
                t = self.task()
                t._stable_list_count = Mock(return_value=93)
                t._page = Mock(return_value=[{'key': key, 'blank': True}])
                t._open_card = Mock()
                t._wait_profile_name = Mock(return_value=observed)
                t._remark_menu_item = Mock(return_value=Box(190, 300, 80, 20))
                t._click_remark_item = Mock(return_value=True)
                t._wait_for = Mock(return_value=True)
                t._in_profile = Mock(return_value=True)
                t._ten_digit_uid = Mock(side_effect=AssertionError('UID is unnecessary'))
                remark = Box(190, 300, 80, 20, .99, '修改备注')
                action = Box(190, 333, 80, 20, .99, '移除好友')
                t.ocr = Mock(return_value=[remark, action])
                with patch('src.tasks.onetime.friend_flow_removal.editor_matches', return_value=True), \
                     patch('src.tasks.onetime.friend_flow_removal.safe_remark_menu_item', return_value=remark), \
                     patch.object(FriendRemovalBase, '_finish_removal', return_value=92) as finish:
                    if expected is None:
                        with self.assertRaisesRegex(RuntimeError, '名片身份'):
                            FlowRemovalMixin._remove_by_profile_name(t, row, 93)
                        finish.assert_not_called()
                    else:
                        self.assertEqual(FlowRemovalMixin._remove_by_profile_name(t, row, 93), expected)
                        finish.assert_called_once()
                t._ten_digit_uid.assert_not_called()

    def test_owner_uid_is_optional_after_task_start(self):
        t = self.task()
        t._owner_uid = Mock(side_effect=AssertionError('UID should not be re-read'))
        FriendFlowTask._check_owner(t)
        t._window_identity.return_value = (123, 999)
        with self.assertRaisesRegex(RuntimeError, '窗口或进程'):
            FriendFlowTask._check_owner(t)
        t._owner_uid.assert_not_called()

    def test_unreadable_owner_uid_uses_isolated_run_scope(self):
        import tempfile
        from pathlib import Path
        from src.tasks.onetime.ExchangeRemarkFriendsTask import OwnerReadError
        t = self.task()
        t._owner_uid = Mock(side_effect=OwnerReadError('unreadable'))
        with tempfile.TemporaryDirectory() as folder:
            FriendFlowTask._begin_account_log(t, Path(folder))
            first = t._owner.copy()
            self.assertEqual(first['account_tail'], 'session')
            self.assertTrue(t._audit_path.parent.is_dir())
            FriendFlowTask._begin_account_log(t, Path(folder))
            self.assertNotEqual(t._owner['account_key'], first['account_key'])

    def test_direct_execution_defaults(self):
        t = self.task()
        self.assertNotIn('仅预览', t.default_config)
        self.assertNotIn('仅预览', t.config_description)
        self.assertNotIn('preview', t._report)
        self.assertNotIn('planned_remarks', t._report)
        self.assertTrue(t.config[t.CLUE])
        self.assertEqual(t._selected_tabs(), ('today',))
        self.assertEqual(t.config[t.LIMIT], 15)
        self.assertNotIn('保留好友数', t.config)
        self.assertNotIn('保留好友数', t.config_type)
        self.assertEqual(t.config[t.CFG_AUTHORITY_MIN], 57)
        self.assertEqual(t._remark_targets, {'add': 'z18,z19', 'update': 'y18'})
        self.assertEqual(self.task(今日访客=False, 昨日访客=True)._selected_tabs(), ('yesterday',))
        self.assertEqual(self.task(昨日访客=True)._selected_tabs(), ('today', 'yesterday'))

    def test_legacy_flow_config_keeps_limits_and_drops_the_preview_switch(self):
        t = self.task()
        for old in (False, True):
            config = Config.__new__(Config)
            config.validator = None
            legacy = dict(t.default_config, 仅预览=old, 单次最多删除=7, 最大添加数量=3)
            self.assertTrue(config.verify_config(legacy, t.default_config))
            self.assertNotIn('仅预览', config)
            t.config = config
            t._prepare()
            self.assertNotIn('仅预览', t._options)
            self.assertEqual((t._options[t.LIMIT], t._options[t.CFG_MAX_COUNT]), (7, 3))

    def test_only_standalone_removal_has_preview_in_both_languages(self):
        removal = {'单次最多删除': 15, '启用序号补删': False, '当日备注序号': -1, '补删最小间隔': 3}
        other = {'线索交流页', '今日访客', '昨日访客', '未备注时写入的备注', '已有备注时更新为',
                 '最大添加数量', '最多判定人数', '权限等级下限', '权限等级上限', '四号谷地等级下限',
                 '四号谷地等级上限', '武陵等级下限', '武陵等级上限', '要求战争回响增辉'}
        for locale in ('zh_CN', 'zh_TW'):
            with self.subTest(locale=locale), patch.object(FriendExchangeRemarkTask, '__init__', return_value=None), \
                    patch('src.tasks.onetime.FriendFlowTask._initial_settings', return_value={}):
                batch, flow = object.__new__(BatchRemoveFriendsTask), object.__new__(FriendFlowTask)
                for task in (batch, flow):
                    task._app = SimpleNamespace(locale=SimpleNamespace(name=lambda: locale))
                    task.__init__()
                    self.assertEqual(set(task.config_type), {k for k, v in task.default_config.items() if type(v) is int})
                    self.assertLessEqual(task.config_description.keys(), task.default_config.keys())
                self.assertEqual(batch.default_config, dict(removal, 仅预览=True))
                self.assertIn('直接', flow.description)
                self.assertNotIn('仅预览', flow.config_description)
                self.assertEqual(flow.default_config.keys(), other | removal.keys())
                self.assertEqual({k: flow.default_config[k] for k in removal}, removal)
                for key, bounds in batch.config_type.items():
                    self.assertEqual(flow.config_type[key], bounds)
                    self.assertEqual(flow.config_description[key], batch.config_description[key])
                flow.default_config[flow.LIMIT] = 20
                self.assertEqual(batch.default_config[batch.LIMIT], 15)

    def test_removal_and_request_limits_are_independent(self):
        t = self.task(保留好友数=35, 单次最多删除=10, 最大添加数量=35)
        self.assertNotIn('保留好友数', t._options)
        self.assertEqual(t._options[t.CFG_MAX_COUNT], 35)
        self.assertEqual(t._options[t.LIMIT], 10)
        self.assertIn('空位', t.config_description[t.LIMIT])
        t._count_friends.return_value = 90
        t._removals()
        t._removal_candidates.assert_not_called()
        t._remove_one.assert_not_called()

    def test_inactive_exchange_continues_in_order(self):
        for state in ('inactive', 'settlement', 'details_unavailable', 'room_not_found'):
            with self.subTest(state=state):
                t = self.task()
                t._exchange_entry.return_value = state
                t._count_friends.side_effect = [100, 100, 99]
                t._additions = Mock()
                timeline = Mock()
                timeline.attach_mock(t._exchange_entry, 'exchange')
                timeline.attach_mock(t._visit_records, 'visitors')
                timeline.attach_mock(t._removal_candidates, 'plan')
                timeline.attach_mock(t._additions, 'add')
                report = FriendFlowTask.run.__wrapped__(t)
                self.assertEqual(timeline.mock_calls, [call.exchange(), call.visitors('today'),
                                                       call.plan(100), call.add()])
                self.assertEqual(report['exchange'], state)
                self.assertEqual(report['visitors'], {'today': 3})
                t._remove_one.assert_called_once_with(dict(key='甲#0001', uid='1000000001', blank=True), 100)
                self.assertEqual(report['removed'], 1)
                t.input_text.assert_not_called()

    def test_disabling_pages_and_no_vacancies(self):
        t = self.task(线索交流页=False, 今日访客=False, 单次最多删除=0)
        t.enter_friend_add_page = Mock()
        FriendFlowTask.run.__wrapped__(t)
        for method in (t._exchange_entry, t._open_visitor, t._visit_records, t._removal_candidates, t.enter_friend_add_page):
            method.assert_not_called()

    def test_disabled_options_do_not_block_active_stages(self):
        t = self.task(单次最多删除=0, 启用序号补删=True, 未备注时写入的备注='', 当日备注序号=-1,
                      最大添加数量=0, 权限等级下限=60, 权限等级上限=59)
        self.assertIsNone(t._number_rule)
        with patch('src.tasks.onetime.friend_flow_removal.known_participants') as history:
            t._removals()
        history.assert_not_called()
        t._sort_newest.assert_not_called()
        t._removal_candidates.assert_not_called()
        t._remove_one.assert_not_called()
        self.assertIsNone(self.task(启用序号补删=False, 补删最小间隔=0)._number_rule)
        with self.assertRaisesRegex(ValueError, '当日备注序号'):
            self.task(单次最多删除=15, 启用序号补删=True, 未备注时写入的备注='')
        with self.assertRaisesRegex(ValueError, '补删最小间隔'):
            self.task(启用序号补删=True, 补删最小间隔=0)
        self.task(最大添加数量=1, 最多判定人数=0, 权限等级下限=60, 权限等级上限=59)
        with self.assertRaisesRegex(ValueError, '下限大于上限'):
            self.task(最大添加数量=1, 最多判定人数=-1, 权限等级下限=60, 权限等级上限=59)
        for bad in (-2, 1000, False, '-1'):
            with self.assertRaisesRegex(ValueError, '最多判定人数'):
                self.task(最多判定人数=bad)
        for bad in (-1, 101, False, '15'):
            with self.assertRaisesRegex(ValueError, '单次最多删除'):
                self.task(单次最多删除=bad)

    def test_back_waits_and_screenshots_before_retry(self):
        t = self.task()
        t.active_time = Mock(side_effect=range(100))
        t._screen = Mock(side_effect=['inactive'] * 7 + ['rooms', 'rooms'])
        self.assertEqual(t._back('inactive'), 'rooms')
        t._capture_delay.assert_called_once_with('back_inactive')
        t.send_key.assert_called_once_with('esc', down_time=.15)
        t.click.assert_not_called()

    def test_back_never_uses_generic_confirm(self):
        t = self.task()
        t._stable = Mock(return_value=None)
        t._screen = Mock(return_value='settlement')
        t._words = Mock(return_value='确认删除')
        with self.assertRaises(RuntimeError):
            t._back('settlement')
        t.click.assert_not_called()

    def test_settlement_requires_exact_labels_and_execution(self):
        for title, label in [('参与好友(19)', '确认'), ('參與好友(19)', '確認')]:
            t = self.task()
            t._stable = Mock(side_effect=[None, 'inactive'])
            t._screen = Mock(return_value='settlement')
            t._words = Mock(return_value=title)
            button = SimpleNamespace(name=label, confidence=.98)
            t.ocr = Mock(return_value=[button])
            self.assertEqual(t._back('settlement'), 'inactive')
            t.click.assert_called_once_with(button, down_time=.15)

    def test_rooms_retry_only_on_ship_hud_and_only_once(self):
        for current in ('world', 'prompt', 'unknown', 'rooms', 'menu'):
            with self.subTest(current=current):
                t = self.task()
                t._navigate.return_value = 'world'
                t._stable = Mock(return_value=None)
                t.press_key = Mock()
                t._screen = Mock(return_value=current)
                FriendFlowTask._exchange_entry(t)
                t._check_owner.assert_called_once()
                self.assertEqual(t.press_key.call_count, 2 if current in ('world', 'prompt') else 1)
                t.click.assert_not_called()

    def test_rooms_retry_rechecks_owner_before_sending_shortcut(self):
        t = self.task()
        t._navigate.return_value = 'world'
        t._stable = Mock(return_value=None)
        t.press_key = Mock()
        t._check_owner.side_effect = RuntimeError('account changed')
        with self.assertRaisesRegex(RuntimeError, 'account changed'):
            FriendFlowTask._exchange_entry(t)
        t.press_key.assert_called_once_with('i', down_time=.15)

    def test_only_read_title_beside_matched_reception_icon(self):
        t = self.task()
        t._navigate.return_value = 'rooms'
        t._stable = Mock(side_effect=lambda read, *a, **kw: read())
        t._screen = Mock(return_value='inactive')
        t.ocr = Mock(return_value=[SimpleNamespace(name='會客室', confidence=.99)])
        self.assertEqual(FriendFlowTask._exchange_entry(t), 'room_not_found')
        t.ocr.assert_not_called()
        t.frame[494:516, 501:523] = (253, 138, 161)
        t.frame[500:510, 504:520] = 0
        self.assertEqual(FriendFlowTask._exchange_entry(t), 'inactive')
        box = t.ocr.call_args.kwargs['box']
        self.assertEqual((box.x, box.y, box.width, box.height), (523, 491, 71, 28))
        t.click.assert_called_once_with(t.ocr.return_value[0], down_time=.15)

    def test_profile_filters_are_frozen_and_omit_unrestricted_regions(self):
        t = self.task(四号谷地等级下限=9, 武陵等级上限=99)
        t.read_authority_level = Mock(return_value=58)
        t.read_valley_level = Mock(return_value=None)
        t.read_wuling_level = Mock(side_effect=AssertionError('unused region'))
        t.config[t.CFG_VALLEY_MIN] = 0
        self.assertFalse(t.profile_matches_filters()[0])
        t.read_valley_level.return_value = 12
        self.assertTrue(t.profile_matches_filters()[0])
        t.read_authority_level.return_value = 53
        self.assertFalse(t.profile_matches_filters()[0])
        t.read_wuling_level.assert_not_called()

    def test_second_line_profile_name_accepts_five_pixel_closing_bracket(self):
        frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        frame[187:196, 299:301] = 120
        self.assertIsNone(vision.bracket_name_box(frame))
        frame[187:196, 381:383] = 120
        frame[187:189, 379:383] = 120
        frame[194:196, 379:384] = 120
        self.assertEqual(vision.bracket_name_box(frame), (304, 182, 74, 19))

    def test_profile_background_fallback_requires_full_identity_in_both_readings(self):
        t = self.task()
        frame = t.frame
        frame[187:196, 299:301] = 120
        frame[187:196, 377:379] = 110
        frame[187:189, 375:379] = 110
        frame[194:196, 375:379] = 110
        frame[178:194, 379] = 45  # Wallpaper connected to the bracket
        self.assertIsNone(vision.bracket_name_box(frame))
        roi, raw, clean = vision.profile_name_strips(frame)
        self.assertEqual(roi, (304, 185, 70, 14))
        self.assertEqual(raw.shape, clean.shape)
        key = '样例#1234'
        for value, score, expected in [(key, .97, key), ('别名#1234', .99, None),
                                       ('样例#1235', .98, None), (key, .8, None)]:
            t._last_identity_samples = []
            t._zoom_words = Mock(side_effect=[[Box(0, 0, 80, 19, .99, key)],
                                             [Box(0, 0, 80, 19, score, value)]])
            self.assertEqual(t._profile_second_line([key]), expected)
        frame[187:196, 299:301] = 0
        self.assertIsNone(vision.profile_name_strips(frame))

    def test_recover_missing_letter_from_two_full_visitor_labels(self):
        old = '样名#1234'
        full = '样例名#1234'
        for alternative in (full, '样例名#5678', '另一个#1234', '样名#1234'):
            t = self.task()
            item = dict(keys=[old], label=f'y21({old})', list_ocr_samples=[])
            t._zoom_words = Mock(side_effect=[[Box(1, 1, 110, 19, .99, f'y21({k})')] for k in (full, alternative)])
            t._check_visitor_label(item, (135, 524, 170, 24))
            self.assertEqual(item['keys'], [full if alternative == full else old])
            if alternative == full:
                self.assertEqual(t._protect_keys, {old, full})
            t.input_text.assert_not_called()

    def test_visitor_identity_overlap_requires_unique_ordered_names_and_scroll(self):
        before = [(190, '甲#1001'), (293, '乙#1002'), (396, '丙#1003'), (499, '丁#1004')]
        after = [(150, '乙#1002'), (253, '丙#1003'), (356, '丁#1004'), (459, '戊#1005')]
        self.assertEqual(vision.visitor_identity_overlap(before, after), 3)
        self.assertEqual(vision.visitor_identity_overlap(before, [(150, 'skip:y17(乙#1002)'), *after[1:]]), 3)
        self.assertEqual(vision.visitor_identity_overlap(before, [(150, 'skip:y17(乙#9999)'), *after[1:]]), 0)
        self.assertEqual(vision.visitor_identity_overlap(before, [after[1], after[0], *after[2:]]), 0)
        self.assertEqual(vision.visitor_identity_overlap(before, [(150, '乙#1002'), (270, '丙#1003')]), 0)
        self.assertEqual(vision.visitor_identity_overlap([(1, 'skip:x'), (104, 'skip:x')],
                                                         [(1, 'skip:x'), (104, 'skip:x')]), 0)
        self.assertEqual(vision.visitor_identity_overlap([(1, '甲#1001')], [(1, '甲#1001')]), 0)

    def test_find_visitor_row_retries_only_observation(self):
        from src.tasks.onetime.VisitorExchangeAuditTask import VisitorExchangeAuditTask
        t = self.task()
        located = ({'arrow_x': 1190, 'arrow_y': 373}, {})
        with patch.object(VisitorExchangeAuditTask, '_find_row', side_effect=[None, None, located]) as base:
            self.assertEqual(t._find_row(['样例#1234'], 'collapsed'), located)
            self.assertEqual(base.call_count, 3)
        t.click.assert_not_called()
        t.send_key.assert_not_called()

    def test_collapse_retries_reads_but_clicks_only_once(self):
        row = {'arrow_x': 1190, 'arrow_y': 373}
        for before, after, expected in [([None, (row, {})], [None, (row, {})], True),
                                        ([None, None, None], [], False),
                                        ([(row, {})], [None, None, None], False)]:
            with self.subTest(before=before, after=after):
                t = self.task()
                t._find_row = Mock(side_effect=before + after)
                self.assertEqual(t._collapse(['样例#1234']), expected)
                self.assertEqual(t.click.call_count, 0 if before[-1] is None else 1)
                t.input_text.assert_not_called()

    def test_wide_visitor_name_requires_consensus_and_protects_similar_readings(self):
        for values, expected in [(['甲|乙#1234', '甲1乙#1234', '甲1乙#1234', '甲1乙#1234'], '甲1乙#1234'),
                                 (['甲|乙#1234', '甲1乙#1234', '甲1乙#1234', '甲2乙#1234'], None),
                                 (['甲|乙#1234', '甲1乙#1234', '甲1乙#5678', '甲1乙#1234'], None),
                                 (['甲|乙#1234', '甲1乙#1234', '甲|乙#1234', '甲1乙#1234'], None)]:
            t = self.task()
            t._zoom_words = Mock(side_effect=[[Box(0, 0, 130, 24, .95, v)] for v in values])
            result = t._wide_visitor_name({'top': 323}, [])
            self.assertEqual(result[1] if result else None, expected)
            self.assertEqual(t._protect_keys, set(values))
            t.input_text.assert_not_called()

    def test_visitor_name_conflict_requires_two_full_matching_rereads(self):
        short, full = '样名#1234', '样例名#1234'
        for alternative, confidence, expected in [(full, .95, full), (short, .99, None),
                                                   ('样例名#1235', .99, None), (full, .7, None)]:
            with self.subTest(alternative=alternative, confidence=confidence):
                t = self.task()
                t._zoom_words = Mock(side_effect=[
                    [Box(0, 0, 20, 10, .99, 'y22'), Box(21, 0, 70, 10, .95, f'({full})')],
                    [Box(0, 0, 20, 10, .99, 'y22'), Box(21, 0, 70, 10, confidence, f'({alternative})')],
                ])
                samples = []
                self.assertEqual(t._resolve_visitor_name({short, full}, (135, 434, 204, 24), samples), expected)
                self.assertEqual(t._protect_keys, {short, full} if expected else set())
                t.input_text.assert_not_called()
        t = self.task()
        t._zoom_words = Mock(side_effect=[[Box(0, 0, 90, 10, .95, 'y22(甲乙丙丁#1234)')]] * 2)
        self.assertEqual(t._resolve_visitor_name({'甲丙丁#1234', '甲丙#1234'}, (0, 0, 120, 24), []), '甲乙丙丁#1234')
        self.assertEqual(t._protect_keys, {'甲丙丁#1234', '甲丙#1234', '甲乙丙丁#1234'})
        t = self.task()
        t._zoom_words = Mock()
        self.assertIsNone(t._resolve_visitor_name({'样名#1234', '样例名#9999'}, (0, 0, 20, 20), []))
        t._zoom_words.assert_not_called()

    def test_repeat_visitor_is_not_written_twice_even_if_another_page_is_stale(self):
        t = self.task()
        t._read_editor = Mock(side_effect=['', 'z18', 'z18', 'z19', 'y21', 'y18', 'y18'])
        t._in_editor = t._in_profile = t._wait_for = t._open_remark_editor = Mock(return_value=True)
        t.send_key_down, t.send_key_up = Mock(), Mock()
        t._confirm_button = Mock(return_value=Box(760, 466, 39, 18))
        for key, old, want in [('甲#0001', False, 'z18'), ('乙#0002', True, 'z19'), ('丙#0003', True, 'y18')]:
            result = dict(identity=key, uid_ocr_hint='1000000001')
            t._write_remark(result, old)
            self.assertEqual(result['new_remark'], want)
            repeated = dict(identity=key, uid_ocr_hint=None)
            t._write_remark(repeated, old)
            self.assertEqual(repeated['remark_status'], 'already_checked')
        self.assertEqual(t._report['saved'], 2)
        self.assertEqual(t._protect_keys, {'甲#0001', '乙#0002', '丙#0003'})
        self.assertFalse(t._protected)
        self.assertEqual(t.input_text.call_args_list, [call('z18'), call('y18')])

    def test_write_counts_only_after_editor_reopen_and_readback(self):
        for last in ('z18', 'unconfirmed'):
            with self.subTest(last=last):
                t = self.task()
                key = '丙#0003'
                t._read_editor = Mock(side_effect=['', 'z18', last])
                t._in_editor = Mock(return_value=True)
                t._in_profile = Mock(return_value=True)
                t._wait_for = Mock(return_value=True)
                t.send_key_down = Mock()
                t.send_key_up = Mock()
                t._confirm_button = Mock(return_value=SimpleNamespace(x=760, y=466, width=39, height=18))
                t._wait_profile_identity = Mock(side_effect=AssertionError('strict UID path called'))
                t._open_remark_editor = Mock(return_value=True)
                result = {'uid_ocr_hint': None, 'identity': key}
                if last == 'z18':
                    t._write_remark(result, False)
                    self.assertEqual(result['remark_status'], 'saved_verified')
                    self.assertEqual(t._report['saved'], 1)
                else:
                    with self.assertRaisesRegex(VisitorTraversalError, '保存後備註'):
                        t._write_remark(result, False)
                    self.assertEqual(t._report['saved'], 0)
                t._open_remark_editor.assert_called_once_with()
                t.input_text.assert_called_once_with('z18')
                self.assertIn(key, t._protect_keys)
                self.assertFalse(t._protected)

    def test_repeat_profiles_and_removal_candidates_are_never_requested(self):
        t = self.task()
        t._open_card = Mock()
        t._request_profile_name = Mock(return_value='甲#0001')
        t._ten_digit_uid = Mock(return_value=(None, []))
        t.profile_matches_filters = Mock(return_value=(True, ''))
        t._request_button = Mock(return_value=True)
        t._request = Mock()
        t._in_profile = Mock(return_value=True)
        t._stable = Mock(return_value='add')
        seen = {'甲#0001'}
        t._screen_profile(195, seen)
        t.profile_matches_filters.assert_not_called()
        t._request.assert_not_called()
        seen.clear()
        t._screen_profile(195, seen)
        t._screen_profile(300, seen)
        t._request.assert_called_once_with('甲#0001')

    def test_only_removal_setting_controls_the_stop_point(self):
        rows = [dict(key=f'候选#{i:04d}', uid=str(1000000000+i), blank=True) for i in range(36)]
        for count, maximum, limit in ((87, 15, 2), (93, 15, 8), (100, 15, 15), (97, 5, 2), (100, 35, 35)):
            with self.subTest(count=count, maximum=maximum):
                t = self.task(单次最多删除=maximum, 保留好友数=99)
                self.candidates(t, rows)
                t._count_friends.side_effect = [count, *range(count, count-limit, -1), count-limit]
                t._removals()
                t._removal_candidates.assert_called_once_with(count)
                self.assertEqual(t._remove_one.call_args_list, [call(r, count-i) for i, r in enumerate(rows[:limit])])
                self.assertEqual(t._report['removed'], limit)
                self.assertEqual(t._report['remaining'], count-limit)
                self.assertEqual(t._excluded_uids, {r['uid'] for r in rows[:limit]})

    def test_invalid_anchor_blank_and_uid_are_rejected(self):
        for key, uid, blank in [('锚点#0000', '1000000000', True), ('甲#1001', '12', True),
                                ('甲#1001', '1000000001', False), ('甲#101', '1000000001', True)]:
            with self.subTest(key=key):
                t = self.task()
                self.candidates(t, [dict(key=key, uid=uid, blank=blank)])
                with self.assertRaisesRegex(RuntimeError, '名单'):
                    t._removals()
                t._remove_one.assert_not_called()

    def test_duplicate_uid_never_gets_a_second_click(self):
        t = self.task()
        self.candidates(t, [dict(key=k, uid='1000000001', blank=True) for k in ('甲#1001', '乙#1002')])
        with self.assertRaisesRegex(RuntimeError, '名单'):
            t._removals()
        self.assertEqual(t._remove_one.call_count, 1)
        self.assertEqual(t._report['remaining'], 99)

    def test_surviving_rows_match_half_pixel_shift_without_accepting_reordered_rows(self):
        rng = np.random.default_rng(19)
        noise = rng.normal(0, 25, (68, 291))
        image = cv2.GaussianBlur(rng.normal(0, 1, (68, 291)), (5, 5), 1.2)
        portrait = np.clip(128 + image * (25 / image.std()) + noise * .65, 0, 255).astype(np.uint8)
        shifted = ((portrait.astype(float) + np.roll(portrait, -1, 0)) * .5).astype(np.uint8)
        first, deleted, new = rng.integers(0, 256, (3, 68, 291), dtype=np.uint8)
        before = [(234, first), (339, deleted), (444, portrait)]
        after = [(234, first), (339, shifted), (444, new)]
        self.assertEqual(surviving_rows(before, after, 1), 0)
        self.assertIsNone(surviving_rows(before, after[::-1], 1))
        self.assertIsNone(surviving_rows(before, after, 0))
        self.assertIsNone(surviving_rows(before[1:], after[1:], 0))
        self.assertIsNone(surviving_rows(before, after[:2] * 2, 1))

    def test_short_scroll_accepts_subpixel_shift_only_for_aligned_neighbours(self):
        rng = np.random.default_rng(19)
        noise = rng.normal(0, 25, (68, 291))
        image = cv2.GaussianBlur(rng.normal(0, 1, (68, 291)), (5, 5), 1.2)
        middle = np.clip(128 + image * (25 / image.std()) + noise * .65, 0, 255).astype(np.uint8)
        shifted = ((middle.astype(float) + np.roll(middle, -1, 0)) * .5).astype(np.uint8)
        a, b, c = rng.integers(0, 256, (3, 68, 291), dtype=np.uint8)
        previous = [(182, a), (286, middle), (392, b)]
        current = [(150, a), (254, shifted), (360, b), (464, c)]
        self.assertEqual(vision.visual_overlap(previous, current), 0)
        self.assertEqual(vision.friend_overlap(previous, current), 3)
        self.assertEqual(vision.friend_overlap(previous, current[::-1]), 0)
        self.assertEqual(vision.friend_overlap(previous[:2], current[:2]), 0)
        current[2] = (370, b)
        self.assertEqual(vision.friend_overlap(previous, current), 0)

    def test_verified_reverse_overlap_retries_last_scroll_without_double_counting(self):
        t = self.task()
        rng = np.random.default_rng(27)
        images = rng.integers(0, 256, (10, 68, 40), dtype=np.uint8)
        def page(i):
            return list(zip((170, 274, 378, 482), images[i:i+4]))
        t._friend_views = Mock(side_effect=[page(i) for i in (0, 1, 6, 6, 6, 0, 1, 2, 2)])
        t._reset_friend_list = t._freeze = Mock()
        # The last known row is read again after backing up. Its identity is unchanged.
        t._friend_row = Mock(side_effect=[dict(key=f'好友#{n:04d}', blank=False) for n in (0, 1, 2, 3, 4, 4, 5)])
        t._offline_anchor = Mock(return_value=False)
        t._on_friend_page = t.adv_list_at_bottom = Mock(return_value=True)
        self.assertEqual(list(FriendFlowTask._removal_candidates(t, 6)), [])
        self.assertEqual(t._friend_row.call_count, 7)
        self.assertEqual([c.kwargs['covered'] for c in t._audit.call_args_list if c.args[0] == 'scan_page'],
                         [4, 5, 5, 6, 6])
        t.scroll_relative.assert_called_once_with(.55, .55, 1)
        t._remove_one.assert_not_called()

    def test_remaining_gap_survives_arrivals_without_reusing_confirmed_receipts(self):
        t = self.task()
        receipts = {f'旧#{i:04d}': str(1000000000+i) for i in range(14)}
        t._report.update(before=100, remaining=87, removed=14, candidates=list(receipts),
                         anchor='界#1234', supplement_candidates=[])
        t._excluded_uids.update(receipts.values())
        self.candidates(t, [dict(key=f'余#{i:04d}', uid=str(1100000000+i), blank=True) for i in range(2)])
        t._count_friends.side_effect = [87, 86, 85]
        t._remove_to_limit(receipts.copy())
        self.assertEqual(t._report['candidates'], [*receipts, '余#0000', '余#0001'])
        self.assertEqual(len(t._excluded_uids), 16)
        self.assertEqual(t._report['remaining'], 85)
        self.assertEqual(t._remove_one.call_count, 2)
        with self.assertRaisesRegex(RuntimeError, '回执'):
            t._remove_to_limit(receipts.copy())
        self.assertEqual(t._remove_one.call_count, 2)

    def test_hundred_rows_seven_removals_in_one_pass(self):
        self.simulate_hundred_rows(supplement=False)

    def test_hundred_rows_seven_blank_then_eight_numbered_reach_85(self):
        self.simulate_hundred_rows(supplement=True)

    def simulate_hundred_rows(self, supplement):
        t = self.task(启用序号补删=supplement, 当日备注序号=19)
        del t._removal_candidates
        t._reset_friend_list = Mock()
        rng = np.random.default_rng(28)
        portraits = rng.integers(0, 256, size=(100, 68, 40), dtype=np.uint8)
        roster = list(range(100))
        start = 0
        centers = (158, 262, 366, 470, 574)
        targets = {46, 47, 48, 54, 76, 97, 99}
        marks = {17: 'X46', 49: 'y22', 55: 'Z29', 56: 'X31', 58: 'Y25', 67: 'x23',
                 69: 'X21', 71: 'z25', 79: 'Y36', 82: 'z30', 90: 'Y27', 96: 'X26'}
        t._protected.add('1000000050')
        t._protect_keys.add('好友#0051')

        def views():
            return list(zip(centers, portraits[roster[start:start+5]]))

        def row(y):
            i = roster[start+centers.index(y)]
            key = f'好友#{i:04d}'
            if i in marks:
                return dict(key=key, label=f'{marks[i]}（{key}）', blank=False, yellow=True, y=y, status='在线')
            return dict(key=key, blank=i <= 45 or i in targets | {50, 51}, y=y, status='在线')

        def slide(*args):
            nonlocal start
            start = min(start + 3, len(roster) - 5)

        def reset(*args, **kwargs):
            nonlocal start
            start = 0

        def remove(r, count):
            nonlocal start
            self.assertEqual(count, len(roster))
            self.assertEqual(row(r['y'])['key'], r['key'])
            roster.pop(start + centers.index(r['y']))
            start = min(start, len(roster) - 5)
            return len(roster)

        t._friend_views = Mock(side_effect=views)
        t._friend_row = Mock(side_effect=row)
        t._count_friends.side_effect = lambda: len(roster)
        t._offline_anchor = Mock(side_effect=lambda r: r['key'] == '好友#0045')
        t._verified_removal_uid = Mock(side_effect=lambda r: '100000' + r['key'][-4:])
        t._swipe_friends.side_effect = slide
        t._remove_one.side_effect = remove
        t._sort_label = Mock(return_value='添加好友时间升序')
        t._guard_sort = Mock()
        t._page = Mock(side_effect=lambda: [row(y) for y in centers])
        t.scroll_relative.side_effect = slide
        t.click.side_effect = reset
        t._removals()
        extra = [79, 56, 82, 55, 90, 96, 58, 71] if supplement else []
        self.assertEqual(set(range(100)) - set(roster), targets.union(extra))
        self.assertEqual(t._report['candidates'], [f'好友#{i:04d}' for i in sorted(targets) + extra])
        self.assertEqual(t._report['supplement_candidates'], [f'好友#{i:04d}' for i in extra])
        self.assertEqual(t._report['remaining'], 93 - len(extra))
        self.assertEqual(t._report['removed'], 7 + len(extra))
        self.assertEqual(t._verified_removal_uid.call_count, 8 + len(extra))
        t._reset_friend_list.assert_called_once()
        self.assertEqual(t._offline_anchor.call_count, 46)
        t._capture_delay.assert_not_called()
        if not supplement:
            t._sort_newest.assert_called_once()
            t.scroll_relative.assert_not_called()

    def test_head_insert_recomputes_quota_without_a_second_scan(self):
        t = self.task()
        rows = [dict(key=f'好友#{i:04d}', uid=str(1000000000+i), blank=True) for i in range(4)]
        self.candidates(t, rows)
        t._count_friends.side_effect = [87, 87, 87, 86, 85]
        t._stable_list_count = Mock(return_value=87)
        t._removals()
        self.assertEqual(t._report['remaining'], 85)
        self.assertEqual(t._report['removed'], 3)
        t._removal_candidates.assert_called_once_with(87)
        self.assertEqual(t._remove_one.call_args_list, [call(rows[0],87), call(rows[1],87), call(rows[2],86)])

    def test_numbered_supplement_never_replaces_unresolved_ordinary_rows(self):
        for field in ('unreadable_rows', 'unverified_blank'):
            t = self.task(启用序号补删=True, 当日备注序号=19)
            t._report[field] = 1
            t._count_friends.side_effect = lambda: 100 - t._report['removed']
            t._numbered_pool = {'候选#1234': 'Z27'}
            t._supplement_candidates = Mock()
            t._removals()
            self.assertEqual(t._report['candidates'], ['甲#0001'])
            t._supplement_candidates.assert_not_called()

    def test_numbered_supplement_runs_only_after_ordinary_scan_and_shares_limits(self):
        cases = [(False, 15, 100, 0), (True, 1, 100, 0), (True, 15, 86, 0),
                 (True, 2, 100, 1), (True, 15, 88, 2), (True, 15, 90, 3)]
        for enabled, cap, count, supplement_count in cases:
            with self.subTest(enabled=enabled, cap=cap, count=count):
                t = self.task(启用序号补删=enabled, 当日备注序号=19, 单次最多删除=cap)
                t._numbered_pool = {'近#0002': 'X21', '小#0003': 'Z22', '大#0004': 'Y28', '中#0005': 'X25',
                                    '保护#0006': 'X31', '访客#0007': 'Y32', '重复#0008': 'Z33'}
                t._protect_keys.add('保护#0006')
                t._protected.add('1000000007')
                def locate(limit, anchor, wanted, *, pinned, expected_mark):
                    self.assertTrue(pinned)
                    key, = wanted
                    return anchor, [dict(key=key, label=f'{expected_mark}（{key}）', blank=False, yellow=True, y=160)]
                t._scan = Mock(side_effect=locate)
                t._verified_removal_uid = Mock(side_effect=lambda r: '1000000001' if r['key']=='重复#0008' else '100000'+r['key'][-4:])
                t._count_friends.side_effect = lambda: count - t._report['removed']
                t._removals()
                expected = ['甲#0001', '大#0004', '中#0005', '小#0003'][:1 + supplement_count]
                self.assertEqual(t._report['candidates'], expected)
                self.assertEqual(t._report['supplement_candidates'], expected[1:])
                self.assertEqual(t._report['removed'], len(expected))
                self.assertEqual([c.args[0]['key'] for c in t._remove_one.call_args_list], expected)
                if not supplement_count:
                    t._scan.assert_not_called()
                self.assertEqual(t._report['remaining'], count - len(expected))

    def test_initial_zero_quota_rechecks_for_arrival_before_skipping_the_scan(self):
        t = self.task()
        t._count_friends.side_effect = [85, 86, 86, 85]
        t._stable_list_count = Mock(return_value=86)
        t._removals()
        t._removal_candidates.assert_called_once_with(86)
        self.assertEqual(t._report['candidates'], ['甲#0001'])
        t._remove_one.assert_called_once()
        self.assertEqual(t._report['remaining'], 85)
        self.assertEqual(t._audit.call_args.kwargs['limit'], 1)

    def test_arrival_at_original_floor_makes_one_more_slot_in_same_scan(self):
        t = self.task(启用序号补删=True, 未备注时写入的备注='y19,z18')
        self.assertEqual(t._number_rule.today, 19)
        t._numbered_pool = {'补#0003': 'Y28'}
        t._scan = Mock(return_value=('锚点#0000', [dict(key='补#0003', label='Y28（补#0003）',
                                                      blank=False, yellow=True)]))
        t._verified_removal_uid = Mock(return_value='1000000003')
        t._count_friends.side_effect = [86, 86, 86, 86, 85]
        t._stable_list_count = Mock(return_value=86)
        t._removals()
        self.assertEqual(t._report['candidates'], ['甲#0001', '补#0003'])
        self.assertEqual(t._report['remaining'], 85)
        self.assertEqual(t._audit.call_args.args, ('removal_summary',))
        self.assertEqual(t._audit.call_args.kwargs['limit'], 2)
        self.assertEqual(t._remove_one.call_count, 2)
        t._removal_candidates.assert_called_once_with(86)

    def test_both_list_readers_preserve_exact_prefix_and_ignore_punctuation_noise(self):
        from src.tasks.onetime import numbered_remarks as numbered
        t = self.task(启用序号补删=True, 当日备注序号=19)
        t._guard_sort = Mock()
        t._words = Mock(return_value='在线')
        t.frame.fill(40)
        t.frame[114:128, 139:165] = (0, 185, 230)
        for label, expected in [('x22（甲#1000)', 'X22'), ('Y25(甲＃1000）', 'Y25'),
                                ('z28(甲#1000)', 'Z28'), ('Y.25(甲#1000)', None), ('A30(甲#1000)', None)]:
            t.ocr = Mock(return_value=[Box(138, 112, 120, 19, .99, label)])
            with patch.object(vision, 'friend_centers', return_value=[150]), \
                 patch.object(vision, 'name_box', return_value=(135, 110, 125, 24)):
                for reader in (BatchRemoveFriendsTask._page, FriendFlowTask._page):
                    row, = reader(t)
                    self.assertFalse(row['blank'])
                    self.assertEqual(numbered.row_mark(row), expected)

    def test_supplement_setting_change_prevents_action(self):
        t = self.task(启用序号补删=True, 当日备注序号=19)
        self.assertEqual(t._number_rule.today, 19)
        t._guard_supplement('Z22')
        t.config['启用序号补删'] = False
        with self.assertRaises(RuntimeError):
            t._guard_supplement('Z22')
        t._remove_one.assert_not_called()

    def test_numbered_removal_reaches_confirmation_without_a_preview_setting(self):
        for changed in (False, True):
            with self.subTest(changed=changed):
                t = self.task(启用序号补删=True, 当日备注序号=19)
                del t._remove_one
                self.assertNotIn('仅预览', t.config)
                t._report['anchor'] = '锚点#0000'
                row = dict(key='甲#1000', uid='1000000001', label='Z27（甲#1000）',
                           blank=False, yellow=True, expected_mark='Z27')
                t._count_friends.side_effect = [87, 86]
                t._page = Mock(return_value=[row])
                t._open_card = Mock()
                t._last_uid_samples = [dict(scale=n, uid=row['uid']) for n in (2, 3)]
                t._wait_profile_identity = Mock(return_value=(row['key'], row['uid']))
                t._open_editor = t._in_editor = t._wait_for = Mock(return_value=True)
                t._read_editor = Mock(side_effect=['Z27', 'z27'])
                t._in_profile = Mock(return_value=False)
                t.ocr = Mock(return_value=[Box(192, 345, 56, 19, .99, '修改備註'),
                                           Box(192, 377, 56, 19, .99, '移除好友')])
                t._words = Mock(return_value='是否確認移除該好友Z27（甲＃1000）')

                def confirm():
                    if changed:
                        t.config[t.LIMIT] = 0
                    return 'confirm'

                t._confirm_button = Mock(side_effect=confirm)
                if changed:
                    with self.assertRaisesRegex(RuntimeError, '單次移除數量'):
                        t._remove_one(row, 87)
                else:
                    self.assertEqual(t._remove_one(row, 87), 86)
                self.assertEqual(sum(c.args == ('confirm',) for c in t.click.call_args_list), int(not changed))
                self.assertEqual(t._read_editor.call_count, 2)

    def test_direct_delete_uses_list_menu_then_confirms_only_once(self):
        r = dict(key='甲#0001', uid='1000000001', blank=True, y=158)
        for failure, clicks in ((None, 3), ('count', 3), ('changed', 0), ('name', 2), ('limit', 2), ('protected', 0)):
            with self.subTest(failure=failure):
                t = self.task()
                if failure == 'protected':
                    t._protect_keys.add(r['key'])
                del t._remove_one
                t._report['anchor'] = '锚点#0000'
                t._page = Mock(return_value=[dict(r, blank=failure != 'changed')])
                t._open_card = t._open_editor = Mock(side_effect=AssertionError('unexpected profile visit'))
                t._wait_for = Mock(side_effect=lambda fn: bool(fn()))
                t.wait_ui_stable = Mock(return_value=True)
                t._match_ui = Mock(return_value=True)
                t._count_friends.side_effect = [100, 100 if failure == 'count' else 99, 99]
                t.frame.fill(52)
                t.frame[173:192, 137:257] = 25
                item = Box(144, 263, 52, 16, .99, '移除好友')
                question = Box(550, 300, 180, 24, .99, '是否确认移除该好友？')
                target = Box(822, 454, 21, 21, .99, 'confirm')
                t.ocr = Mock(side_effect=[[item], [item], [question]])
                def dialog(key):
                    if failure == 'limit':
                        t.config[t.LIMIT] = 20
                    return None if failure == 'name' else target

                t._remove_dialog = Mock(side_effect=dialog)
                if failure:
                    with self.assertRaises(RuntimeError):
                        t._remove_one(r, 100)
                else:
                    t._remove_one(r, 100)
                    self.assertIn(call('removed', key=r['key'], uid=r['uid'], count=99), t._audit.call_args_list)
                    avatar = t.click.call_args_list[0].args[0]
                    self.assertEqual((avatar.x, avatar.y, avatar.width, avatar.height), (92, 132, 32, 21))
                    self.assertEqual([a.args[0] for a in t.click.call_args_list[1:]], [item, target])
                    menu = t.ocr.call_args_list[0].kwargs['box']
                    self.assertEqual((menu.x, menu.y, menu.width, menu.height), (92, 142, 232, 201))
                self.assertEqual(t.click.call_count, clicks)
                t._open_card.assert_not_called()

    def test_status_obscured_enters_profile_without_opening_or_cancelling_a_menu(self):
        t = self.task()
        del t._remove_one
        t._report['anchor'] = '界#1234'
        row = dict(key='候选#1000', uid='1000000001', blank=True, y=462)
        t._page = Mock(return_value=[row])
        t._returned_to_list = Mock(return_value=True)
        t._retry_from_profile = Mock(return_value=82)
        with patch.object(vision, 'status_box', return_value=None):
            self.assertEqual(t._remove_one(row, 83), 82)
        t._retry_from_profile.assert_called_once_with(row, 83, dialog_open=False)
        t.click.assert_not_called()
        t.send_key.assert_not_called()

    def test_retry_from_profile_only_after_cancel_and_stable_count(self):
        from src.tasks.onetime.BatchRemoveFriendsTask import FriendRemovalBase, RemovalTargetMismatch
        row = dict(key='候选#1000', uid='1000000001', blank=True)
        for reason in ('success', 'count', 'name', 'pending'):
            with self.subTest(reason=reason), patch.object(FriendRemovalBase, '_remove_one', return_value=94) as old:
                t = self.task()
                t._remove_question = t._in_profile = Mock(return_value=True)
                t._returned_to_list = Mock(return_value=reason != 'count')
                t._wait_for = Mock(side_effect=lambda fn: fn())
                if reason == 'name':
                    old.side_effect = RemovalTargetMismatch('unconfirmed')
                    self.assertIsNone(t._retry_from_profile(row, 95))
                    self.assertIn(row['key'], t._protect_keys)
                    self.assertIn(row['uid'], t._protected)
                    self.assertTrue(t._report['unverified_blank'])
                elif reason == 'success':
                    self.assertEqual(t._retry_from_profile(row, 95), 94)
                else:
                    old.side_effect = RuntimeError('pending')
                    with self.assertRaises(RuntimeError):
                        t._retry_from_profile(row, 95)
                    self.assertFalse(t._protected)
                self.assertEqual(old.call_count, int(reason != 'count'))
                t.click.assert_not_called()
                self.assertEqual(t.send_key.call_count, 3 if reason == 'name' else 1)

    def test_retry_keeps_previous_exclusions_only_for_same_account_and_game_day(self):
        t = self.task()
        t._excluded_uids.add('1000000002')
        t._protect_keys.add('保护#1234')
        t._protected.add('1000000004')
        t._prepare()
        self.assertFalse(t._excluded_uids)
        self.assertIn('1000000002', t._screened_uids)
        self.assertIn('保护#1234', t._protect_keys)
        self.assertIn('1000000004', t._protected)
        t._owner = {'account_tail': '0001', 'account_key': 'another-owner'}
        t._prepare()
        self.assertFalse(t._screened_uids)
        self.assertFalse(t._protect_keys)
        self.assertFalse(t._protected)
        t._excluded_uids.add('1000000003')
        t._day = None
        t._prepare()
        self.assertFalse(t._screened_uids)

    def test_dialog_checks_full_name_and_yellow_template_including_hover(self):
        t = self.task()
        title = Box(550, 300, 180, 24, .99, '是否確定移除該好友？')
        t.frame[330:394, 550:730] = 170
        t.frame[444:484, 650:850] = (0, 240, 255)
        t._match_ui = Mock(side_effect=[None, 'hover'])
        for name in ('其他甲#0001', '甲#00010', '甲＃0001'):
            t.ocr = Mock(side_effect=[[title], [Box(570, 342, 108, 22, .99, name)]])
            self.assertEqual(t._remove_dialog('甲#0001'), 'hover' if name == '甲＃0001' else None)
        self.assertEqual(t._match_ui.call_args_list, [
            call('friend_visit/YellowConfirmButtonType1.png', (650, 444, 200, 40), .9),
            call('friend_visit/YellowConfirmButtonType1Hover.png', (650, 444, 200, 40), .9)])
        t.frame.fill(0)
        self.assertIsNone(yellow_confirm(t.frame, t._match_ui))

    def test_invalid_plan_stops_before_adding(self):
        t = self.task()
        t._additions = Mock()
        t._count_friends.side_effect = [100, 99]
        t._stable_list_count = Mock(return_value=99)
        with self.assertRaisesRegex(RuntimeError, '人数意外减少'):
            FriendFlowTask.run.__wrapped__(t)
        t._remove_one.assert_not_called()
        t._additions.assert_not_called()

    def test_profile_limit_field_in_both_languages_and_both_tasks(self):
        for locale, skip, cap in [('zh_CN', '0 跳过添加', '最大添加数量'), ('zh_TW', '0 跳過添加', '最大添加數量')]:
            with self.subTest(locale=locale), patch.object(Common, '__init__', return_value=None), \
                    patch('src.tasks.onetime.FriendFlowTask._initial_settings', return_value={}):
                fields = []
                for cls in (BatchAddFriendsTask, FriendFlowTask):
                    t = object.__new__(cls)
                    t._app = SimpleNamespace(locale=SimpleNamespace(name=lambda: locale))
                    t.default_config, t.config_type, t.config_description = {}, {}, {}
                    t.__init__()
                    values = {**t.default_config, t.CFG_MAX_ATTEMPTS: -1}
                    schema = build_config_fields(values, t.config_description, t.config_type, t.default_config)
                    field, = [f for f in schema if f['key'] == '最多判定人数']
                    self.assertEqual((field['minimum'], field['maximum'], field['value'], field['default']), (-1, 999, -1, 30))
                    for text in ('-1 不限', skip, cap):
                        self.assertIn(text, field['description'])
                    fields.append(field)
                self.assertEqual(*fields)

    def test_standalone_profile_attempt_limit_and_fast_mode(self):
        for limit, expected, sent in [(0, 0, 0), (1, 1, 0), (2, 2, 1), (-1, 3, 2)]:
            with self.subTest(limit=limit):
                t = object.__new__(BatchAddFriendsTask)
                t.config = {t.CFG_MAX_ATTEMPTS: limit, t.CFG_MAX_COUNT: 2, t.CFG_FAST_MODE: False}
                t.exit_is_set = t.friend_list_full = Mock(return_value=False)
                t.find_next_profile_row = Mock(return_value=(90, 148, 158))
                t.open_profile_menu, t.close_profile, t.log_info = Mock(), Mock(), Mock()
                t.has_profile_menu = t.click_view_profile = t.profile_cards_opened = Mock(return_value=True)
                t.profile_matches_filters = Mock(side_effect=[(False, '等级'), (True, ''), (True, '')])
                t.click_add_friend_on_profile = Mock(return_value=True)
                t.friend_request_sent = Mock(return_value=True)
                self.assertEqual(t.add_strangers_by_profile(), sent)
                self.assertEqual(t.find_next_profile_row.call_count, expected)
                self.assertEqual(t.click_add_friend_on_profile.call_count, sent)
                if limit == 0:
                    t.enter_friend_add_page = Mock()
                    getattr(BatchAddFriendsTask.run, '__wrapped__', BatchAddFriendsTask.run)(t)
                    t.enter_friend_add_page.assert_not_called()
                    t.config[t.CFG_FAST_MODE] = True
                    t.tr = lambda text: text
                    t.add_strangers = Mock()
                    t._dispatch_add()
                    t.add_strangers.assert_called_once_with()

    def test_screening_and_confirmed_request_limits_stop_independently(self):
        cases = [(0, -1, 0, 0), (3, 0, 0, 0), (3, 1, 1, 0), (3, 2, 2, 1),
                 (2, 10, 4, 2), (2, -1, 4, 2), (1, 999, 999, 0), (1, -1, 1000, 1)]
        for maximum, attempts, screened, sent in cases:
            with self.subTest(maximum=maximum, attempts=attempts):
                t = self.task(最大添加数量=maximum, 最多判定人数=attempts)
                t._report['remaining'] = 85
                t.enter_friend_add_page = Mock(return_value=True)
                t._stable = Mock(return_value=(198,))
                t._recommended_rows = Mock(return_value=(198,))
                t._change_recommendations = Mock(return_value=(198,))

                def screen(y, seen):
                    n = t._report['screened']
                    self.assertLessEqual(n, 1000)
                    seen.add(n)
                    if n % (1000 if maximum == 1 else 2) == 0:
                        t._report['sent'] += 1

                t._screen_profile = screen
                t._additions()
                self.assertEqual(t._report['screened'], screened)
                self.assertEqual(t._report['sent'], sent)
                if not maximum or attempts == 0:
                    t.enter_friend_add_page.assert_not_called()
                    t._recommended_rows.assert_not_called()

    def test_arrival_filling_the_last_vacancy_skips_applications(self):
        t = self.task(最大添加数量=1)
        t._report.update(remaining=100, removed=1, candidates=['甲#0001'])
        t.enter_friend_add_page = Mock()
        t._additions()
        self.assertEqual(t._report['final_count'], 100)
        self.assertEqual(t._report['sent'], 0)
        t.enter_friend_add_page.assert_not_called()
        t.click.assert_not_called()

    def test_execution_connects_verified_remark_removal_and_application(self):
        # Simulate every operation. Nothing in this test opens a device or sends game input.
        t = self.task(最大添加数量=1)
        kept, removed, recommended = '1000000003', '1000000001', '1000000004'
        key = '丙#0003'
        t._in_editor = t._in_profile = Mock(return_value=True)
        t._read_editor = Mock(side_effect=['', 'z18', 'z18'])
        t._open_remark_editor = t._wait_for = Mock(return_value=True)
        t.send_key_up, t.send_key_down = Mock(), Mock()
        t._confirm_button = Mock(return_value=SimpleNamespace(x=760, y=466, width=39, height=18))

        def read_identity(expected=None):
            uid = kept if expected else recommended
            t._last_uid_samples = [dict(scale=n, uid=uid) for n in (2, 3)]
            return (key if expected else None), uid

        def visitors(tab):
            self.assertEqual(tab, 'today')
            t._write_remark({'uid_ocr_hint': removed, 'identity': key}, False)
            return 1

        def scan(count):
            self.assertEqual(count, 100)
            self.assertIn(key, t._protect_keys)
            self.assertNotIn(removed, t._protected)
            self.assertEqual(t._report['saved'], 1)
            t._report['anchor'] = '锚点#9999'
            yield dict(key='甲#0001', uid=removed, blank=True)
            self.assertEqual(t._report['removed'], 1)

        t._wait_profile_identity = Mock(side_effect=read_identity)
        t._visit_records.side_effect = visitors
        t._removal_candidates.side_effect = scan
        t._count_friends.side_effect = [100, 100, 99, 99]
        t.enter_friend_add_page = t.enter_friend_page = Mock(return_value=True)
        t._stable = Mock(side_effect=[(198,), 'add'])
        t._recommended_rows = Mock(return_value=(198,))
        t._open_card = Mock()
        t._request_profile_name = Mock(return_value='新朋友#0004')
        t._ten_digit_uid = Mock(return_value=(None, []))
        t.profile_matches_filters = Mock(return_value=(True, ''))
        t._request_button = Mock(return_value='request')
        t.active_time = Mock(side_effect=range(10))
        t._words = Mock(return_value='好友申請已發送')
        report = FriendFlowTask.run.__wrapped__(t)
        self.assertEqual([report[k] for k in ('saved', 'removed', 'sent', 'final_count')], [1, 1, 1, 99])
        t.log_info.assert_called_with('已备注 1 人，删除 1 人，已确认发送 1 份申请。 线索交流页已跳过。', notify=True)
        for event in t._audit.call_args_list:
            self.assertNotIn('preview', event.args[0])
            self.assertTrue({'preview', 'planned_remarks', 'eligible'}.isdisjoint(event.kwargs))
        self.assertEqual(t._excluded_uids, {removed})
        t._remove_one.assert_called_once_with(dict(key='甲#0001', uid=removed, blank=True), 100)
        self.assertIn(call('request', down_time=.15), t.click.call_args_list)
        self.assertIn(call('request_sent', identity='新朋友#0004'), t._audit.call_args_list)

    def test_request_rechecks_uid_before_clicking(self):
        t = self.task()
        t._request_button = Mock(return_value='request')
        t._in_profile = Mock(return_value=True)
        t._wait_profile_identity = Mock(return_value=(None, '1000000002'))
        t._last_uid_samples = [dict(scale=n, uid='1000000002') for n in (2, 3)]
        with self.assertRaisesRegex(RuntimeError, '名片已变化'):
            t._request('1000000001')
        t.click.assert_not_called()
        self.assertEqual(t._report['sent'], 0)

    def test_request_confirmation_and_timeout(self):
        for text in ('已发送好友申请', '好友列表已滿', '其他提示'):
            t = self.task()
            t._request_button = Mock(return_value='send')
            t._in_profile = Mock(return_value=True)
            t._request_profile_name = Mock(return_value='新朋友#0123')
            t.active_time = Mock(side_effect=range(20))
            t._words = Mock(return_value=text)
            if text == '其他提示':
                with self.assertRaises(RuntimeError):
                    t._request('新朋友#0123')
                t._capture_delay.assert_called_once()
            else:
                t._request('新朋友#0123')
            self.assertEqual(t._report['sent'], int(text == '已发送好友申请'))
            t.click.assert_called_once_with('send', down_time=.15)

    def test_pending_row_requires_two_reads_and_same_reopened_name_without_resending(self):
        identity = '甲#0001'
        pending = [SimpleNamespace(name='等待接受', confidence=.99)]
        for case in ('verified', 'different_card', 'still_clickable', 'other_row', 'weak', 'wrong_tab'):
            with self.subTest(case=case):
                t = self.task()
                t._open_card = Mock()
                t._in_profile = Mock(return_value=True)
                t._stable = Mock(return_value='add')
                t._friend_tab = Mock(return_value='list' if case == 'wrong_tab' else 'add')
                t._recommended_rows = Mock(return_value=(195, 300) if case == 'still_clickable' else (300,))
                # One positive observation followed by empty frames is never a receipt.
                t.ocr = Mock(side_effect=[pending] + ([[]] * 5 if case == 'other_row' else [pending]))
                current = '乙#0002' if case == 'different_card' else None if case == 'weak' else identity
                t._request_profile_name = Mock(side_effect=[identity] + [current] * 4)
                t._ten_digit_uid = Mock(return_value=(None, []))
                t.profile_matches_filters = Mock(return_value=(True, ''))
                t._request_button = Mock(return_value=True)
                t._request = Mock(side_effect=RequestReceiptMissing('missed toast'))
                if case == 'verified':
                    t._screen_profile(195, set())
                    self.assertEqual(t._report['sent'], 1)
                    self.assertEqual(t.ocr.call_count, 2)
                    t._audit.assert_any_call('request_sent', identity=identity, verified='pending_row_and_name')
                else:
                    with self.assertRaisesRegex(RuntimeError, '避免重复申请'):
                        t._screen_profile(195, set())
                    self.assertEqual(t._report['sent'], 0)
                t._request.assert_called_once_with(identity)

    def test_misread_receipt_continues_to_next_profile_without_resending(self):
        t = self.task(最大添加数量=2)
        t._report['remaining'] = 93
        t.enter_friend_add_page = t.enter_friend_page = Mock(return_value=True)
        t._recommended_rows = Mock(return_value=(198, 302))
        t._stable = Mock(side_effect=[(198, 302), 'add', 'add'])
        t._open_card = Mock()
        t._request_button = Mock(return_value='send')
        t._in_profile = Mock(return_value=True)
        t.profile_matches_filters = Mock(return_value=(True, ''))
        t.active_time = Mock(side_effect=range(16))
        t._words = Mock(side_effect=['已发送好发申请', '已傳送好友申請'])
        t._request_profile_name = Mock(side_effect=['甲#0001', '甲#0001', '乙#0002', '乙#0002'])
        t._ten_digit_uid = Mock(return_value=(None, []))
        t._additions()
        self.assertEqual((t._report['screened'], t._report['sent']), (2, 2))
        self.assertEqual(t.click.call_args_list.count(call('send', down_time=.15)), 2)
        t._audit.assert_any_call('request_ocr', identity='甲#0001', text='已发送好发申请',
                                 target='已发送好友申请', distance=1, cer=.1429)
        t._audit.assert_any_call('request_sent', identity='乙#0002')
        t._capture_delay.assert_not_called()

    def test_progress_requires_verified_evidence_and_skips_protected(self):
        t = self.task()
        t._exchange_entry.return_value = 'progress'
        t._read_count = Mock(return_value=3)
        t._in_exchange = Mock(return_value=True)
        t.scroll_relative = Mock()
        rows = [dict(key=k, candidate_keys=[k], label=label) for k, label in
                [('甲#1001', '甲#1001'), ('乙#1002', 'Z19（乙#1002）'), ('丙#1003', '丙#1003')]]
        t._visible_rows = Mock(return_value=rows)
        t._handle_row = Mock()
        with patch('src.tasks.onetime.FriendFlowTask.confirmed_visits',
                   return_value={'甲#1001', '乙#1002'}):
            t._exchange_remarks()
        self.assertEqual(t._handle_row.call_count, 1)
        self.assertIs(t._handle_row.call_args.args[0], rows[0])
        self.assertEqual(t._protect_keys, {r['key'] for r in rows})

    def test_exchange_multipage_checks_overlap_and_never_uses_an_ambiguous_key(self):
        t = self.task()
        t._exchange_entry.return_value = 'progress'
        t._in_exchange = Mock(return_value=True)
        t._read_count = Mock(return_value=4)
        t.scroll_relative = Mock()
        t._handle_row = Mock()
        keys = [f'参与者#{n:04d}' for n in range(4)]
        rows = [dict(key=k, candidate_keys=[k], label=k) for k in keys]
        rows[1]['candidate_keys'].append('不确定#9999')
        t._visible_rows = Mock(side_effect=[rows[:3], rows[2:]])
        with patch('src.tasks.onetime.FriendFlowTask.confirmed_visits',
                   return_value=set(keys)):
            t._exchange_remarks()
        self.assertEqual([c.args[0]['key'] for c in t._handle_row.call_args_list], [keys[0], keys[2], keys[3]])
        self.assertEqual(t._protect_keys, set(keys) | {'不确定#9999'})
        self.assertEqual(t._roster, set(keys))
        self.assertEqual(t.scroll_relative.call_args_list, [call(.55, .55, 10), call(.55, .55, -1)])
        self.assertEqual(t._read_count.call_count, 2)

    def test_exchange_clipped_repeat_needs_two_anchors_and_shared_reading(self):
        def row(key, x, y, *extra):
            return dict(key=key, candidate_keys=[key, *extra], label=key, card=dict(x1=x, y1=y))

        t = self.task()
        a, b, left, right, new = '甲#1234', '乙#1234', '左#1001', '右#1002', '新#1003'
        before = [row(a, 642, 261, b), row(left, 329, 341), row(right, 642, 422)]
        after = [row(b, 642, 199), row(left, 329, 277), row(right, 642, 357), row(new, 329, 438)]
        self.assertEqual(t._exchange_repeats(before, after), {b})
        self.assertFalse(t._exchange_repeats(before, after[:2]))
        for moved in (row(b, 329, 199), row(b, 642, 277), row('丙#1234', 642, 199), row('乙#1235', 642, 199, a)):
            self.assertFalse(t._exchange_repeats(before, [moved, *after[1:]]))
        t._exchange_entry.return_value = 'progress'
        t._in_exchange = Mock(return_value=True)
        t._read_count = Mock(return_value=4)
        t.scroll_relative = Mock()
        t._handle_row = Mock()
        t._visible_rows = Mock(side_effect=[before, after])
        with patch('src.tasks.onetime.FriendFlowTask.confirmed_visits', return_value={a, b}):
            t._exchange_remarks()
        self.assertEqual(t._roster, {a, left, right, new})
        self.assertEqual(t._protect_keys, {a, b, left, right, new})
        t._handle_row.assert_not_called()

    def test_exchange_unreadable_number_recovers_only_with_matching_name_and_digits(self):
        t = self.task()
        label = 'y18(OlO#O734)'
        row = dict(key='', label='y18(OlO#07', candidate_keys=[],
                   card=dict(x1=329, x2=636, y1=199, y2=270),
                   list_ocr_samples=[dict(mode='zoom2', texts=[label])])
        t._exchange_entry.return_value = 'progress'
        t._in_exchange = Mock(return_value=True)
        t._read_count = Mock(return_value=2)
        t._visible_rows = Mock(return_value=[dict(key='甲#1234', candidate_keys=['甲#1234'], label='甲#1234'), row])
        t._handle_row = Mock()
        # The zoomed box is relative to the original card crop, even on a clipped top row.
        full = Box(442, 231, 344, 72, .98, label)
        part = ((439, 209, 38, 15), np.zeros((21, 48, 3), dtype=np.uint8))
        t._zoom_words = Mock(side_effect=[[full], [Box(0, 0, 1, 1, .99, '0734')], [Box(0, 0, 1, 1, .99, '0734')]])
        with patch.object(vision, 'suffix_strip', return_value=part) as crop, \
             patch('src.tasks.onetime.FriendFlowTask.confirmed_visits', return_value=set()):
            t._exchange_remarks()
        self.assertEqual(crop.call_args.args[1], (394, 204, 98, 24))
        self.assertEqual(t._roster, {'OlO#0734', '甲#1234'})
        self.assertEqual(t._protect_keys, t._roster)
        t._handle_row.assert_not_called()
        t.click.assert_not_called()

    def test_exchange_still_blocks_incomplete_or_conflicting_identity_at_bottom(self):
        for name, numbers in [('乙#O734', ('0734', '0734')), ('甲#O734', ('0734', '0735')),
                              ('甲#O734', ('0834', '0834'))]:
            with self.subTest(name=name, numbers=numbers):
                t = self.task()
                t._exchange_entry.return_value = 'progress'
                t._in_exchange = Mock(return_value=True)
                t._read_count = Mock(return_value=2)
                t.enter_friend_add_page = Mock()
                row = dict(key='', label='', candidate_keys=[], card=dict(x1=329, x2=636, y1=324, y2=398),
                           list_ocr_samples=[dict(mode='zoom2', texts=['甲#O734'])])
                t._visible_rows = Mock(return_value=[dict(key='丙#1001', candidate_keys=['丙#1001'], label='丙#1001'), row])
                reads = [[Box(440, 368, 200, 72, .99, name)]]
                if name == '甲#O734':
                    reads.extend([Box(0, 0, 1, 1, .99, n)] for n in numbers)
                t._zoom_words = Mock(side_effect=reads * 4)
                t._handle_row = Mock()
                with patch.object(vision, 'suffix_strip', return_value=((415, 337, 38, 15), t.frame)), \
                     patch('src.tasks.onetime.FriendFlowTask.confirmed_visits', return_value=set()), \
                     patch('src.tasks.onetime.FriendFlowTask.scrollbar_at_bottom', return_value=True), \
                     self.assertRaisesRegex(RuntimeError, '未核对完整'):
                    FriendFlowTask.run.__wrapped__(t)
                self.assertEqual(t._visible_rows.call_count, 4)
                self.assertIn('丙#1001', t._protect_keys)
                self.assertFalse(t._roster)
                t._handle_row.assert_not_called()
                t._removal_candidates.assert_not_called()
                t.enter_friend_add_page.assert_not_called()

    def test_missing_exchange_count_falls_back_to_visitors(self):
        t = self.task()
        t._exchange_entry.return_value = 'progress'
        t._read_count = Mock(return_value=None)
        t._remarks()
        self.assertEqual(t._read_count.call_count, 2)
        t._capture_delay.assert_called_once_with('exchange_count')
        self.assertEqual(t._report['exchange'], 'count_unavailable')
        t._visit_records.assert_called_once_with('today')
        t.click.assert_not_called()

    def test_exchange_expiring_during_scroll_requires_stable_matching_results(self):
        for states, title, passed in [
            (['settlement'] * 2, '参与好友(20)', True),
            (['settlement'] * 2, '參與好友（20）', True),
            (['settlement', 'world'], '参与好友(20)', False),
            (['settlement'] * 2, '参与好友(21)', False),
            (['unknown'] * 2, '参与好友(20)', False),
        ]:
            with self.subTest(states=states, title=title):
                t = self.task()
                t._exchange_entry.return_value = 'progress'
                t._in_exchange = Mock(return_value=False)
                t._read_count = Mock(return_value=20)
                t._screen = Mock(side_effect=states)
                t._words = Mock(return_value=title)
                t._protect_keys.add('甲#1001')
                with patch('src.tasks.onetime.FriendFlowTask.confirmed_visits', return_value=set()):
                    if passed:
                        t._remarks()
                        self.assertEqual(t._report['exchange'], 'settlement')
                        t._visit_records.assert_called_once_with('today')
                    else:
                        with self.assertRaisesRegex(RuntimeError, '名单已变化'):
                            t._remarks()
                        t._visit_records.assert_not_called()
                self.assertIn('甲#1001', t._protect_keys)
                t.click.assert_not_called()

    def test_exchange_count_change_blocks_removal(self):
        t = self.task()
        t._exchange_entry.return_value = 'progress'
        t._in_exchange = Mock(return_value=True)
        t._read_count = Mock(side_effect=[1, 2])
        t.scroll_relative = Mock()
        t._visible_rows = Mock(return_value=[dict(key='甲#1001', candidate_keys=['甲#1001'], label='甲#1001')])
        t._handle_row = Mock()
        with patch('src.tasks.onetime.FriendFlowTask.confirmed_visits', return_value=set()):
            with self.assertRaisesRegex(RuntimeError, '交流参与人数变化'):
                FriendFlowTask.run.__wrapped__(t)
        t._handle_row.assert_not_called()
        t._removal_candidates.assert_not_called()
        t._remove_one.assert_not_called()
        t.input_text.assert_not_called()

    def test_remark_menu_ignores_uid_but_removal_still_checks_it(self):
        t = self.task()
        item = Box(193, 315, 53, 17, 1, '修改備註')
        t.ocr = Mock(return_value=[item, Box(192, 346, 55, 18, .99, '移除好友')])
        t._ten_digit_uid = Mock(return_value=('1234567890', []))
        t._wait_for = Mock(return_value=True)
        self.assertTrue(t._open_remark_editor())
        t._ten_digit_uid.assert_not_called()
        t.click.assert_called_once_with(item, down_time=.15, after_sleep=.65)
        t.click.reset_mock()
        self.assertFalse(t._open_editor('12345678901'))
        self.assertFalse(t._open_editor('1234567891'))
        t._ten_digit_uid.assert_called_once()
        t.click.assert_not_called()

    def test_cancel_during_uid_logging_stops_before_editor(self):
        t = self.task()
        t._in_profile = Mock(return_value=True)
        t._profile_name = Mock(return_value='甲#1234')
        t.ocr = Mock(side_effect=TaskDisabledException)
        t._open_remark_editor = Mock()
        with self.assertRaises(TaskDisabledException):
            t._remark_open_profile(['甲#1234'], 'today', False)
        t._open_remark_editor.assert_not_called()
        t.input_text.assert_not_called()

    def test_current_card_can_save_without_uid_and_skip_an_unmatched_name(self):
        t = self.task()
        t._in_profile = t._in_editor = t._wait_for = Mock(return_value=True)
        t._ten_digit_uid = Mock(side_effect=AssertionError('UID consensus requested'))
        t._open_remark_editor = Mock(return_value=True)
        t.ocr = Mock(return_value=[])
        t._read_editor = Mock(side_effect=['', 'z18', 'z18'])
        t.send_key_down, t.send_key_up = Mock(), Mock()
        t._confirm_button = Mock(return_value=Box(760, 466, 39, 18))
        key = '甲#1234'
        t._zoom_words = Mock(return_value=[Box(300, 180, 95, 16, .98, key)])
        with patch.object(vision, 'bracket_name_box', return_value=(300, 180, 95, 16)):
            result = t._remark_open_profile([key], 'today', False)
            self.assertEqual(result['remark_status'], 'saved_verified')
            self.assertIsNone(result['uid_ocr_hint'])
            t._remark_open_profile(['乙#1234'], 'today', False)
        self.assertEqual(t._open_remark_editor.call_count, 2)
        t.ocr.assert_called_once()
        self.assertEqual(t._report['unconfirmed'], 1)
        self.assertEqual(t._protect_keys, {key, '乙#1234'})
        t.input_text.assert_called_once_with('z18')

    @staticmethod
    def draw_copy_icon(frame, left):
        frame[247:249, left:left+9] = 245
        frame[247:258, left:left+2] = 245
        frame[250:260, left+3:left+5] = 245
        frame[259:261, left+3:left+13] = 245

    def test_dynamic_copy_icon_and_status(self):
        t = self.task()
        for left in (377, 384):
            t.frame.fill(0)
            self.draw_copy_icon(t.frame, left)
            roi = vision.uid_box(t.frame)
            self.assertEqual(roi[0] + roi[2], left - 1)
        t.frame.fill(52)
        self.assertIsNone(vision.status_box(t.frame, 245))
        t.frame[260:279, 137:257] = 25
        self.assertEqual(vision.status_box(t.frame, 245), (152, 259, 102, 21))

    def test_visual_overlap_does_not_use_names(self):
        t = self.task()
        rng = np.random.default_rng(23)
        t.frame[:] = rng.integers(0, 256, t.frame.shape, dtype=np.uint8)
        before = vision.row_views(t.frame, (158, 262, 366, 470, 574))
        moved = np.roll(t.frame, -144, axis=0)
        moved[:, 135:448] = 0
        current = vision.row_views(moved, (221, 327, 430, 535))
        self.assertEqual(vision.visual_overlap(before, current), 3)
        self.assertEqual(vision.visual_overlap(before, before), 5)
        self.assertEqual(vision.visual_overlap(before, list(reversed(current))), 0)
        self.assertEqual(vision.visual_overlap(before, vision.row_views(moved, (160, 265, 369))), 0)

    def test_clipped_footer_uses_matched_pixel_position(self):
        t = self.task()
        rng = np.random.default_rng(87)
        t.frame[:] = rng.integers(0, 256, t.frame.shape, dtype=np.uint8)
        # Measured on consecutive screens at the 14th scroll. The fifth card
        # loses four pixels of its center estimate to the footer gradient.
        before = vision.row_views(t.frame, (168, 272, 376, 480, 582))
        current = vision.row_views(np.roll(t.frame, -144, axis=0), (232, 336, 442, 546))
        self.assertEqual(vision.visual_overlap(before, current), 3)
        current[2] = (448, current[2][1])
        self.assertEqual(vision.visual_overlap(before, current), 0)

    def test_copy_marker_visible_under_dimmed_menu(self):
        t = self.task()
        self.draw_copy_icon(t.frame, 378)
        normal = vision.uid_box(t.frame)
        self.assertIsNotNone(normal)
        t.frame[247:261, 378:391] //= 5
        t.frame[247:249, 378:387] = 96
        self.assertEqual(vision.uid_box(t.frame), normal)

    def test_number_requires_icon_then_digit_components(self):
        t = self.task()
        t.ocr = Mock()
        t._match_ui = Mock(return_value=None)
        self.assertIsNone(t.read_authority_level())
        t._match_ui.return_value = SimpleNamespace(x=189, y=307)
        self.assertIsNone(t.read_authority_level())
        t.ocr.assert_not_called()
        t.frame[309:322, 340:346] = 225
        t.frame[309:322, 351:362] = 225
        t.ocr.return_value = [SimpleNamespace(name='60', confidence=.97)]
        self.assertEqual(t.read_authority_level(), 60)
        for request in t.ocr.call_args_list:
            b = request.kwargs['box']
            self.assertEqual((b.x, b.y, b.width, b.height), (337, 306, 28, 19))

    def test_scan_only_reads_new_rows_and_excludes_anchor_and_protected_uid(self):
        t = self.task()
        t._guard_sort = Mock()
        t._stable = Mock(return_value=True)
        rng = np.random.default_rng(73)
        first = rng.integers(0, 256, t.frame.shape, dtype=np.uint8)
        second = np.roll(first, -144, axis=0)
        t._executor.frame = first
        t._swipe_friends.side_effect = lambda: setattr(t._executor, 'frame', second)
        keys = [f'好友#{i:04d}' for i in range(6)]
        t._friend_row = Mock(side_effect=[dict(key=k, y=160, blank=True) for k in keys])
        t._offline_anchor = Mock(side_effect=lambda row: row['key'] == keys[2])
        t._verified_removal_uid = Mock(side_effect=('protected', None, 'new'))
        t._protected.add('protected')
        def centers(frame):
            return (158, 262, 366, 470, 574) if frame is first else (222, 326, 430, 535)
        with patch.object(vision, 'friend_centers', side_effect=centers):
            candidate = next(FriendFlowTask._removal_candidates(t, 6))
        self.assertEqual(t._report['anchor'], keys[2])
        self.assertEqual(candidate['key'], keys[5])
        self.assertEqual(t._friend_row.call_count, 6)
        self.assertEqual(t._verified_removal_uid.call_count, 3)
        t._remove_one.assert_not_called()

    def test_friend_scroll_uses_one_wheel_step_and_waits_for_stable_rows(self):
        t = self.task()
        del t._swipe_friends
        t._freeze = Mock()
        t.mouse_down = Mock()
        t._swipe_friends()
        t.scroll_relative.assert_called_once_with(.55, .55, -1)
        t._freeze.assert_called_once_with(.2, (46, 114, 1052, 498))
        t.mouse_down.assert_not_called()

    def test_mid_list_freeze_waits_and_checks_remaining_rows(self):
        t = self.task()
        t._report['before'] = 6
        t._guard_sort = Mock()
        t._stable = Mock(return_value=True)
        rng = np.random.default_rng(120)
        first = rng.integers(0, 256, t.frame.shape, dtype=np.uint8)
        second = np.roll(first, -144, axis=0)
        t._executor.frame = first
        t.scroll_relative = Mock()
        t.sleep.side_effect = lambda seconds: setattr(t._executor, 'frame', second) if seconds == 4 else None
        t._friend_row = Mock(side_effect=[dict(key=f'好友#{i:04d}', blank=False) for i in range(6)])
        t._offline_anchor = Mock(return_value=False)
        centers = [(158, 262, 366, 470, 574)] * 3 + [(222, 326, 430, 535)] * 3
        with patch.object(vision, 'friend_centers', side_effect=centers):
            self.assertEqual(list(FriendFlowTask._removal_candidates(t, 6)), [])
        self.assertEqual(t._friend_row.call_count, 6)
        t._capture_delay.assert_called_once_with('friend_scroll')
        self.assertEqual(t._swipe_friends.call_count, 2)
        t.scroll_relative.assert_called_once_with(.55, .55, -1)
        t._remove_one.assert_not_called()

    def test_stalled_list_with_unverified_rows_stops_without_removing(self):
        t = self.task()
        t._guard_sort = Mock()
        t._stable = Mock(return_value=True)
        t._friend_tab = Mock(return_value='list')
        t.scroll_relative = Mock()
        t._executor.frame = np.random.default_rng(97).integers(0, 256, t.frame.shape, dtype=np.uint8)
        t._friend_row = Mock(side_effect=[dict(key=f'好友#{i:04d}', blank=True) for i in range(5)])
        t._offline_anchor = Mock(return_value=True)
        t._verified_removal_uid = Mock(return_value=None)
        del t._removal_candidates
        with patch.object(vision, 'friend_centers', return_value=(158, 262, 366, 470, 574)):
            with self.assertRaisesRegex(RuntimeError, '5/100'):
                t._removals()
        self.assertEqual(t._report['candidates'], [])
        t._capture_delay.assert_called_once_with('friend_scroll')
        t._remove_one.assert_not_called()

    def test_plain_or_unrelated_images_never_confirm_scroll(self):
        t = self.task()
        t._stable = Mock(return_value=True)
        t._guard_sort = Mock()
        t.scroll_relative = Mock()
        t._friend_row = Mock(return_value=None)
        t._on_friend_page = Mock(return_value=False)
        with patch.object(vision, 'friend_centers', return_value=(158, 262, 366, 470, 574)):
            with self.assertRaisesRegex(RuntimeError, '连续性'):
                list(FriendFlowTask._removal_candidates(t, 100))
        t._capture_delay.assert_called_once_with('friend_reread')
        self.assertEqual(t._friend_row.call_count, 5)
        t._remove_one.assert_not_called()

    def test_cropped_uid_requires_consensus(self):
        t = self.task()
        def text(s):
            return [SimpleNamespace(name=s, confidence=.99)]
        t.ocr = Mock(side_effect=[text('12345678901'), text('1234567890'), text('1234567890')])
        self.assertIsNone(t._ten_digit_uid()[0])
        t.ocr.assert_not_called()
        self.draw_copy_icon(t.frame, 381)
        # An icon with no digit strokes must not trigger an OCR pass.
        self.assertIsNone(t._ten_digit_uid()[0])
        t.ocr.assert_not_called()
        t.frame[249:260, 300:377:4] = 183
        self.assertEqual(t._ten_digit_uid()[0], '1234567890')
        for request in t.ocr.call_args_list:
            box = request.kwargs['box']
            self.assertLess(box.x + box.width, 381)
        t.ocr.side_effect = [text('12345678901'), text('1234567890'), text('1234567899')]
        self.assertIsNone(t._ten_digit_uid()[0])

    def test_suffix_uses_bars_then_a_four_digit_crop(self):
        t = self.task()
        roi = (135, 411, 95, 24)
        t.ocr = Mock(return_value=[SimpleNamespace(name='0924', confidence=.99)])
        self.assertEqual(t._verified_suffix('OlO#O924', roi), 'OlO#O924')
        t.ocr.assert_not_called()
        band = t.frame[411:435, 135:230]
        band[10:12, 46:58] = 235
        band[14:16, 45:55] = 235
        for left in range(56, 92, 4):
            band[7:19, left:left+2] = 225
        self.assertEqual(t._verified_suffix('OlO#O924', roi), 'OlO#0924')
        self.assertEqual(t._verified_suffix('y21（OlO＃O924）', roi), 'y21（OlO＃0924）')
        self.assertEqual(t.ocr.call_count, 4)
        for request in t.ocr.call_args_list:
            box = request.kwargs['box']
            # The synthetic first digit starts in column 56 of the name band.
            self.assertEqual((box.x, box.y, box.width, box.height), (roi[0] + 56, roi[1] + 5, 38, 15))
        band[14:16, 45:55] = 0
        self.assertEqual(t._verified_suffix('OlO#O924', roi), 'OlO#O924')
        self.assertEqual(t.ocr.call_count, 4)

    def test_suffix_rejects_overrides_inconsistent_or_partial_values(self):
        t = self.task()
        roi = (135, 411, 95, 24)
        original = 'OlO#O924'
        part = ((190, 416, 38, 15), np.zeros((21, 48, 3), dtype=np.uint8))
        with patch.object(vision, 'suffix_strip', return_value=part):
            for samples in [('0924', '0925'), ('0925', '0925'), ('924', '924'), ('O924', 'O924')]:
                t.ocr = Mock(side_effect=[[SimpleNamespace(name=s, confidence=.99)] for s in samples])
                self.assertEqual(t._verified_suffix(original, roi), original)
            t.ocr = Mock(side_effect=AssertionError('number is already complete'))
            self.assertEqual(t._verified_suffix('OlO#0924', roi), 'OlO#0924')

    def test_thin_copy_stem_requires_a_gap_between_sheets(self):
        t = self.task()
        self.draw_copy_icon(t.frame, 384)
        t.frame[250:258, 384] = 0
        self.assertEqual(vision.uid_box(t.frame), (296, 244, 87, 20))
        t.frame[249:260, 384:390] = 245
        self.assertIsNone(vision.uid_box(t.frame))

    def test_uid_strip_excludes_date_rule_and_background(self):
        image = np.full((20, 86, 3), 60, np.uint8)
        image[0, :] = 220
        image[18:, 35:45] = 220
        self.assertIsNone(vision.digit_strip(image))
        image[5:16, 4:80:4] = 185
        image[5:16, 5:80:4] = 157
        digits = vision.digit_strip(image)
        self.assertIsNotNone(digits)
        self.assertFalse(digits[:4].any() or digits[-4:].any())
        self.assertFalse(digits[:, :4].any() or digits[:, -4:].any())
        self.assertTrue(digits[5:-5].any())

    def test_request_only_reads_the_text_by_the_round_marker(self):
        t = self.task()
        t.frame.fill(240)
        t.ocr = Mock(return_value=[SimpleNamespace(name='申請好友', confidence=.99)])
        self.assertIsNone(t._request_button())
        t.ocr.assert_not_called()
        t.frame[636:657, 1084:1105] = 42
        t.frame[639:654, 1088:1101] = 240
        self.assertIsNotNone(t._request_button())
        box = t.ocr.call_args.kwargs['box']
        self.assertEqual((box.x, box.y, box.width, box.height), (1001, 632, 80, 29))
        t.ocr.return_value = [SimpleNamespace(name='已申请', confidence=.99)]
        self.assertIsNone(t._request_button())
        t.ocr.return_value = [SimpleNamespace(name='申请好友', confidence=1)] * 2
        self.assertIsNone(t._request_button())
        t.click.assert_not_called()

    def test_recommended_rows_are_not_profile_actions(self):
        t = self.task()
        t._friend_tab = Mock(return_value='add')
        t.ocr = Mock(side_effect=AssertionError('Do not OCR the button column'))
        icon = t.adv_load_template('batch_add_friends/addFriend2.png')
        h, w = icon.shape[:2]
        for y in (200, 300, 615):
            top = y - h // 2
            t.frame[top:top+h, 1130:1130+w] = icon
        self.assertEqual(t._recommended_rows(), (200, 300))
        t._friend_tab.return_value = 'list'
        self.assertEqual(t._recommended_rows(), ())

    def test_never_remove_a_protected_visitor(self):
        t = self.task()
        t._protected.add('1000000001')
        with self.assertRaises(RuntimeError):
            t._removals()
        t._remove_one.assert_not_called()

    def test_skip_empty_visitor_tab_only_after_waiting(self):
        t = self.task()
        t._select_tab = Mock(return_value=True)
        t._guard_visitor = Mock()
        t._rows = Mock(return_value=[])
        t._stable = Mock(return_value=None)
        t._words = Mock(return_value='暂无访问记录')
        self.assertEqual(FriendFlowTask._visit_records(t, 'today'), 0)
        t._words.return_value = '页面加载中'
        with self.assertRaises(RuntimeError):
            FriendFlowTask._visit_records(t, 'today')

    def test_cancel_stops_remaining_stages(self):
        t = self.task()
        t._visit_records.side_effect = TaskDisabledException()
        t._additions = Mock()
        with self.assertRaises(TaskDisabledException):
            FriendFlowTask.run.__wrapped__(t)
        t._removal_candidates.assert_not_called()
        t._additions.assert_not_called()

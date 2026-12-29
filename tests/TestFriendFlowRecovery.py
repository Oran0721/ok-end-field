"""Exercise recoverable observations, hard stops and the complete mocked task."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch, call

import cv2
from ok import Box, TaskDisabledException

from src.tasks.onetime.FriendFlowTask import FriendFlowTask
from tests import TestFriendFlowTask as flow_tests
from tests import TestFriendFlowNameRequests as name_tests
from tests.TestFriendVisitorResume import page
from tests.TestVisitorPromptRecovery import frame


FLOW = 'src.tasks.onetime.FriendFlowTask.'
PENDING = [SimpleNamespace(name='等待接受', confidence=.99)]


def events(t):
    return [c.args[0] for c in t._audit.call_args_list]


def roster(lo, hi):
    names = [f'交流#{i:04d}' for i in range(lo, hi)]
    return [dict(key=name, label=name, candidate_keys=[name]) for name in names]


class TestFriendFlowRecovery(unittest.TestCase):
    def setUp(self):
        visits = patch(FLOW + 'confirmed_visits', return_value=set())
        self.visits = visits.start()
        self.addCleanup(visits.stop)
        records = patch('src.tasks.onetime.friend_flow_removal.known_participants', return_value=(set(), set()))
        records.start()
        self.addCleanup(records.stop)

    def exchange(self, count, *pages):
        t = flow_tests.FriendFlowTests().task(最大添加数量=1)
        t._in_exchange = Mock(return_value=True)
        t._exchange_entry.return_value = 'progress'
        t._visible_rows = Mock(side_effect=pages)
        t._handle_row = Mock()
        t._read_count = Mock(return_value=count)
        return t

    def test_retry_blank_disconnected_stale_and_short_frames_before_editing(self):
        start, end = roster(0, 10), roster(8, 18)
        self.visits.return_value = {r['key'] for r in roster(0, 18)}
        for transient in ([], roster(13, 18), roster(8, 17), roster(8, 19),
                          roster(8, 17) + [dict(key='', label='', candidate_keys=[])],
                          roster(8, 17) + roster(16, 17), roster(8, 18) + roster(17, 18)):
            with self.subTest(size=len(transient)):
                t = self.exchange(18, start, transient, end)
                t._in_exchange.side_effect = [False, True, True, True]
                with patch(FLOW + 'scrollbar_at_bottom', side_effect=[False, False, True, True]):
                    t._exchange_remarks()
                self.assertEqual(len(t._roster), 18)
                self.assertEqual([c.args[0]['key'] for c in t._handle_row.call_args_list],
                                 [r['key'] for r in roster(0, 18)])
                self.assertEqual(t.scroll_relative.call_args_list, [call(.55, .55, 10), call(.55, .55, -1)])

    def test_interior_card_is_reread_before_the_next_scroll_or_write(self):
        first = roster(0, 3)
        self.visits.return_value = {r['key'] for r in roster(0, 4)}
        for bad in (dict(key='', label='', candidate_keys=[], card=dict(x1=329, y1=277, x2=636, y2=357)), first[0]):
            t = self.exchange(4, [first[0], bad, first[2]], first, roster(1, 4))
            with patch(FLOW + 'scrollbar_at_bottom', return_value=False):
                t._exchange_remarks()
            self.assertEqual(t._visible_rows.call_count, 3)
            self.assertEqual([c.args[0]['key'] for c in t._handle_row.call_args_list], [r['key'] for r in roster(0, 4)])
            self.assertEqual(t.scroll_relative.call_args_list, [call(.55, .55, 10), call(.55, .55, -1)])
            self.assertEqual(events(t).count('exchange_recheck'), 1)

    def test_only_an_intermediate_clipped_edge_may_wait_for_the_next_page(self):
        clipped = dict(key='', label='', candidate_keys=[], card=dict(x1=329, y1=464, x2=636, y2=520))
        first = [*roster(0, 3), clipped]
        t = self.exchange(4, first, first, roster(1, 4))
        with patch(FLOW + 'scrollbar_at_bottom', side_effect=[False, False, False, True]):
            t._exchange_remarks()
        self.assertEqual(len(t._roster), 4)
        self.assertEqual(events(t).count('exchange_recheck'), 1)
        self.assertEqual(t._visible_rows.call_count, 3)

    def test_same_exchange_page_twice_can_retry_one_lost_scroll(self):
        first = roster(0, 3)
        t = self.exchange(4, first, first, first, roster(1, 4))
        with patch(FLOW + 'scrollbar_at_bottom', return_value=False):
            t._exchange_remarks()
        self.assertEqual(t.scroll_relative.call_args_list, [call(.55, .55, 10)] + [call(.55, .55, -1)] * 2)
        self.assertEqual(len(t._roster), 4)

    def test_persistent_21_of_20_or_17_of_18_never_opens_removals(self):
        for expected, observed in ((20, 21), (18, 17)):
            t = self.exchange(expected, roster(0, 10), *([roster(8, observed)] * 4))
            self.visits.return_value = {r['key'] for r in roster(10, 21)}
            t._removals, t._additions = Mock(), Mock()
            with patch(FLOW + 'scrollbar_at_bottom', side_effect=[False, False] + [True] * 4), \
                    self.assertRaisesRegex(RuntimeError, '未核对完整'):
                FriendFlowTask.run.__wrapped__(t)
            t._handle_row.assert_not_called()
            t._removals.assert_not_called()
            t._additions.assert_not_called()
            self.assertEqual(events(t).count('flow_error'), 1)
            self.assertNotIn('flow_complete', events(t))

    def test_unknown_navigation_is_read_only_until_stable_target(self):
        for resolved in ('records', None):
            t = flow_tests.FriendFlowTests().task()
            t._stable = Mock(side_effect=[None, resolved])
            if resolved:
                self.assertEqual(FriendFlowTask._navigate(t, {'records'}), resolved)
            else:
                with self.assertRaisesRegex(RuntimeError, '导航页面'):
                    FriendFlowTask._navigate(t, {'records'})
            t.send_key.assert_not_called()
            t.click.assert_not_called()

    def test_reopening_on_same_day_deduplicates_removed_names_and_optional_uid(self):
        for ref in ('name:朋友#1234', '1000000001'):
            t = name_tests.FriendFlowNameRequestTests().task()
            t._excluded_uids.add(ref)
            if ref.isdigit():
                t._report['candidates'].append('朋友#1234')
            t._prepare()
            t._request_profile_name = Mock(return_value='朋友#1234')
            t._request = Mock()
            t._screen_profile(195, t._screened_uids)
            t._request.assert_not_called()
            t._day = None
            t._prepare()
            t._screen_profile(195, t._screened_uids)
            t._request.assert_called_once_with('朋友#1234')
        t = name_tests.FriendFlowNameRequestTests().task()
        t._request_profile_name = Mock(side_effect=['朋友#1234', '改名#1234'])
        uid = '1000000001'
        t._ten_digit_uid.return_value = (uid, [dict(uid=uid, scale=s) for s in (2, 3)])
        t._request = Mock()
        for y in (195, 303):
            t._screen_profile(y, t._screened_uids)
        t._request.assert_called_once_with('朋友#1234')

    def test_changed_name_or_missing_button_never_sends(self):
        for missing in (True, False):
            t = name_tests.FriendFlowNameRequestTests().task()
            t._request_profile_name = Mock(side_effect=['甲#1234', '乙#1234', '甲#1234'])
            t._request_button.side_effect = ['send', None if missing else 'send', 'send']
            t._screen_profile(195, set())
            self.assertEqual(t._report['unreadable_profiles'], 1)
            t.click.assert_not_called()

    def test_pending_requires_consecutive_observations_even_after_a_gap(self):
        t = name_tests.FriendFlowNameRequestTests().task()
        t._friend_tab = Mock(return_value='add')
        t._recommended_rows = Mock(side_effect=[(195,), (), (), (), ()])
        t.ocr = Mock(side_effect=[PENDING, [], PENDING, PENDING])
        t._request_profile_name = Mock(return_value='甲#1001')
        t._verify_pending_request(195, '甲#1001')
        self.assertEqual(t._report['sent'], 1)
        t._audit.assert_any_call('request_pending_recovered', reads=5, y=195)
        t._open_card.assert_called_once()
        t.click.assert_not_called()

    def test_three_stagnant_batches_or_refresh_failure_cannot_claim_success(self):
        for kind, reason in [('same', 'no_new_profiles'), ('unreadable', 'unreadable_batches'),
                             ('refresh', 'no_new_batch')]:
            t = flow_tests.FriendFlowTests().task(最大添加数量=5, 最多判定人数=60)
            t._remarks = Mock()
            t._removals = Mock(side_effect=lambda: t._report.update(remaining=95))
            t.enter_friend_add_page = Mock(return_value=True)
            t._stable = t._recommended_rows = Mock(return_value=(195,))
            t._change_recommendations = Mock(return_value=() if kind == 'refresh' else (195,))
            t._screen_profile = Mock()
            if kind == 'unreadable':
                t._screen_profile.side_effect = lambda y, seen: t._report.update(
                    unreadable_profiles=t._report['unreadable_profiles'] + 1)
            report = FriendFlowTask.run.__wrapped__(t)
            self.assertTrue(report['partial'])
            self.assertIn('部分完成', t.log_info.call_args.args[0])
            self.assertEqual(report['screened'], 1 if kind == 'refresh' else 3)
            t._audit.assert_any_call('add_stopped', reason=reason)
            self.assertEqual(events(t).count('flow_partial'), 1)
            self.assertNotIn('flow_complete', events(t))

    def test_cancel_is_never_a_success_or_a_recovery(self):
        for stage in ('_exchange_entry', '_removals', '_additions'):
            t = flow_tests.FriendFlowTests().task()
            t._removals, t._additions = Mock(), Mock()
            getattr(t, stage).side_effect = TaskDisabledException()
            with self.assertRaises(TaskDisabledException):
                FriendFlowTask.run.__wrapped__(t)
            self.assertEqual(events(t).count('flow_cancelled'), 1)
            self.assertFalse({'flow_complete', 'flow_partial', 'flow_error'}.intersection(events(t)))
            if stage != '_additions':
                t._additions.assert_not_called()
            t._capture_delay.assert_not_called()

    def test_complete_run_handles_independent_faults_without_replaying_writes(self):
        # Real task orchestration, real prompt crops and scrolling logic. All
        # device calls, OCR output and operations on other accounts are fixtures.
        t = self.exchange(2, [], roster(0, 2))
        del t._open_visitor, t._visit_records
        t._executor.get_all_tasks = lambda: []
        t._executor.frame = frame('friend')
        t.frame[83:157, 72:149] = cv2.imread('assets/visitor_route/platform_minimap.png')
        t._route_state = Mock(side_effect=['platform', 'prompt', 'unknown', 'prompt', 'prompt'])
        t._route_transfer, t.active_and_send_mouse_delta = Mock(), Mock(return_value=True)
        t._route_hud = Mock(return_value=True)
        t._in_visitor = Mock(side_effect=[False, False, False, True])
        t._wait_for = lambda condition, timeout: condition()
        headings = iter([268.5, 268.5, 85, 98.5, 98.5, 85, 98.5, 98.5])

        def heading(**kwargs):
            angle = next(headings)
            if t.get_arrow_angle.call_count == 8:
                t._executor.frame = frame('dec29_stop')
            return angle, .94

        t.get_arrow_angle = Mock(side_effect=heading)
        t.ocr = Mock(return_value=[])
        top, jump, last = page(102, 'ABCD'), page(270, 'WXYZ'), page(148, 'CDEF', y=229, bottom=True)
        current = [top]
        pages = iter([jump, last])
        t._rows = lambda: current[0].rows
        t._row_identity = lambda row: dict(keys=[row['name']], label=row['name'])
        t._scroll_top = Mock(side_effect=lambda: current.__setitem__(0, top) or True)
        t._select_tab, t._guard_visitor, t._disconnected_rows = Mock(return_value=True), Mock(), Mock(return_value=[])
        t.scroll_relative.side_effect = lambda *args: (current.__setitem__(0, next(pages, last))
                                                      if args[-1] == -1 else None)
        t._stable = Mock(side_effect=[True, (), 'add', 'add'])
        t._in_editor = t._in_profile = t._open_remark_editor = Mock(return_value=True)
        t._read_editor = Mock(side_effect=['', 'z18', 'z18'])
        t.send_key_down, t.send_key_up = Mock(), Mock()
        t._confirm_button = Mock(return_value=Box(760, 466, 39, 18))

        def visitor(row, item, tab):
            if row['name'] == 'A#1000':
                t._write_remark({'identity': row['name']}, False)
            return {'validity': 'valid'}

        t._process_visitor = Mock(side_effect=visitor)
        t._count_friends.side_effect = [100, 100, 99, 99]
        t.enter_friend_add_page = Mock(return_value=True)
        t._friend_tab = Mock(return_value='add')
        t._change_recommendations = Mock(return_value=(195,))
        t._recommended_rows = Mock(side_effect=[(195,), (195,), (), (), ()])
        t._open_card = Mock()
        t._request_profile_name = Mock(return_value='新朋友#9999')
        t._ten_digit_uid = Mock(return_value=(None, []))
        t.profile_matches_filters = Mock(return_value=(True, ''))
        t._request_button = Mock(return_value='send')
        t.active_time = Mock(side_effect=range(20))
        t._words = Mock(return_value='')
        labels = iter([[], PENDING, PENDING])
        t.ocr.side_effect = lambda box, **kw: next(labels) if box.x == 1100 else []
        with patch(FLOW + 'visitor_scrollbar', side_effect=lambda image: current[0].bar):
            report = FriendFlowTask.run.__wrapped__(t)
        self.assertEqual(report['visitors'], {'today': 6})
        self.assertEqual([report[k] for k in ('saved', 'removed', 'screened', 'sent', 'final_count')], [1, 1, 1, 1, 99])
        self.assertEqual([c.args[0]['name'][0] for c in t._process_visitor.call_args_list], list('ABCDEF'))
        self.assertEqual(t.send_key.call_args_list.count(call('f')), 2)
        t._scroll_top.assert_called_once()
        t._remove_one.assert_called_once()
        t.input_text.assert_called_once_with('z18')
        self.assertEqual(t.click.call_args_list.count(call('send', down_time=.15)), 1)
        for key in ('exchange_recheck', 'visitor_rewind', 'remark_confirm', 'recommendations_recover',
                    'request_pending_recovered', 'request_sent', 'flow_complete'):
            self.assertEqual(events(t).count(key), 1, key)

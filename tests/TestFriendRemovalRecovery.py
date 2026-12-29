import unittest
from unittest.mock import Mock, patch

import numpy as np
from ok import Box, TaskDisabledException

from src.tasks.onetime.friend_flow_removal import FlowRemovalMixin


class RemovalRecoveryTests(unittest.TestCase):
    def setUp(self):
        participants = patch('src.tasks.onetime.friend_flow_removal.known_participants', return_value=(set(), set()))
        participants.start()
        self.addCleanup(participants.stop)
        self.make_task()

    def make_task(self):
        # The first deletion is already confirmed when returning from the next
        # profile shifts the viewport. Recovery must never execute it again.
        t = self.task = FlowRemovalMixin()
        t.LIMIT = 'limit'
        t._options = {'limit': 97}
        t.config = t._options.copy()
        t._owner = {}
        t._protected, t._protect_keys, t._excluded_uids = set(), set(), set()
        t._numbered_pool, t._number_rule = {}, None
        t._report = dict(removed=0, candidates=[], unreadable_rows=0)
        for method in ('_stage', '_navigate', '_check_owner', '_sort_newest', '_reset_friend_list',
                       '_audit', 'info_set', '_capture_delay', 'sleep', '_swipe_friends', 'scroll_relative'):
            setattr(t, method, Mock())
        t._on_friend_page = t.enter_friend_page = t.adv_list_at_bottom = Mock(return_value=True)
        self.roster = [0, 1, 2, 3, 4]
        self.after_reset = None
        self.shifts = 1
        self.shifted = False
        self.portraits = np.random.default_rng(90).integers(0, 256, (8, 68, 40), dtype=np.uint8)
        t._count_friends = Mock(side_effect=lambda: len(self.roster))
        t._stable_list_count = Mock(side_effect=lambda: len(self.roster))
        t._friend_views = self.views
        t._friend_row = self.row
        t._offline_anchor = Mock(side_effect=lambda row: row['key'] == self.key(0))
        t._verified_removal_uid = Mock(side_effect=self.verify)
        t._remove_one = Mock(side_effect=self.remove)
        t._reset_friend_list.side_effect = self.reset

    @staticmethod
    def key(n):
        return f'候选#{n:04d}'

    def reset(self):
        if self.task._reset_friend_list.call_count == 2 and self.after_reset:
            self.after_reset()

    def views(self):
        roster = self.roster[1:] if self.shifted else self.roster
        self.shifted = False
        return [(158 + 104 * i, self.portraits[n]) for i, n in enumerate(roster)]

    def row(self, center):
        n = self.roster[(center - 158) // 104]
        return dict(key=self.key(n), blank=n in (1, 2, 5), y=center)

    def verify(self, row):
        if row['key'] == self.key(2) and self.shifts:
            self.shifts -= 1
            self.shifted = True
        return 'name:' + row['key']

    def remove(self, row, expected):
        self.assertEqual(expected, len(self.roster))
        self.assertEqual(self.row(row['y'])['key'], row['key'])
        self.roster.pop((row['y'] - 158) // 104)
        return len(self.roster)

    def test_stable_scan_does_not_add_resets_or_count_reads(self):
        self.shifts = 0
        t = self.task
        t._removals()
        t._reset_friend_list.assert_called_once()
        t._stable_list_count.assert_not_called()
        self.assertEqual(t._report['candidates'], [self.key(1), self.key(2)])

    def test_arrival_uses_existing_head_insert_path(self):
        t = self.task
        self.roster[3] = 5

        def add_friend():
            if len(self.roster) == 4 and self.roster[0] == 0:
                self.roster.insert(0, 6)
            return len(self.roster)

        t._stable_list_count.side_effect = add_friend
        t._removals()
        events = [c.args[0] for c in t._audit.call_args_list]
        self.assertIn('head_insert', events)
        self.assertNotIn('profile_reposition', events)
        self.assertEqual(t._report['candidates'], [self.key(1), self.key(2), self.key(5)])
        self.assertEqual(t._report['remaining'], 3)

    def test_repositions_once_and_uses_new_coordinates_after_rechecking_same_candidate(self):
        t = self.task

        def moved():
            self.roster[:] = [0, 3, 2, 4]

        self.after_reset = moved
        t._removals()
        self.assertEqual(t._report['candidates'], [self.key(1), self.key(2)])
        self.assertEqual([c.args[0]['y'] for c in t._verified_removal_uid.call_args_list], [262, 262, 366])
        self.assertEqual([c.args[0]['y'] for c in t._remove_one.call_args_list], [262, 366])
        self.assertEqual(t._reset_friend_list.call_count, 2)
        self.assertEqual(t._report['remaining'], 3)

    def test_repeated_shift_stops_before_second_deletion(self):
        self.shifts = 2
        with self.assertRaisesRegex(RuntimeError, '核对名片后列表位置变化'):
            self.task._removals()
        self.assertEqual(self.task._reset_friend_list.call_count, 2)
        self.task._remove_one.assert_called_once()

    def test_does_not_substitute_other_rows_or_reuse_a_confirmed_deletion(self):
        for reason in ('anchor', 'anchor_changed', 'candidate', 'deleted_again', 'receipt', 'count',
                       'config', 'mark', 'identity', 'count_changed_late'):
            with self.subTest(reason=reason):
                self.make_task()
                t = self.task

                def mutate():
                    if reason == 'anchor':
                        self.roster[0] = 5
                    elif reason == 'anchor_changed':
                        t._report['anchor'] = self.key(5)
                    elif reason == 'count_changed_late':
                        t._stable_list_count.side_effect = lambda: len(self.roster) + 1
                    elif reason == 'candidate':
                        self.roster[1] = 5
                    elif reason == 'deleted_again':
                        self.roster[:] = [0, 1, 2, 4]
                    elif reason == 'receipt':
                        t._excluded_uids.clear()
                    elif reason == 'count':
                        self.roster.append(6)
                    elif reason == 'config':
                        t.config[t.LIMIT] = 0
                    elif reason == 'mark':
                        t._friend_row = lambda y: dict(self.row(y), blank=False)
                    elif reason == 'identity':
                        t._verified_removal_uid.side_effect = lambda row: '1000000001'
                self.after_reset = mutate
                with self.assertRaises(RuntimeError):
                    t._removals()
                t._remove_one.assert_called_once()
                self.assertEqual(t._report['candidates'], [self.key(1)])

    def test_decrease_is_not_recoverable(self):
        self.task._stable_list_count.side_effect = lambda: len(self.roster) - 1
        with self.assertRaisesRegex(RuntimeError, '核对名片后列表位置变化'):
            self.task._removals()
        self.task._remove_one.assert_called_once()
        self.task._reset_friend_list.assert_called_once()

    def test_post_click_failure_and_cancellation_do_not_reenter_scan(self):
        for error in (RuntimeError('删除结果不明'), TaskDisabledException()):
            with self.subTest(error=type(error)):
                self.make_task()
                t = self.task
                t._remove_one.side_effect = error
                with self.assertRaises(type(error)):
                    t._removals()
                t._remove_one.assert_called_once()
                t._reset_friend_list.assert_called_once()


class RemovalDialogTests(unittest.TestCase):
    def test_only_exact_name_survives_even_with_low_confidence_extra_text(self):
        t = FlowRemovalMixin()
        t.frame = np.full((720, 1280, 3), 170, dtype=np.uint8)
        t._remove_question = Mock(return_value=Box(550, 300, 180, 24))
        t.adv_offset_box = Mock(return_value=Box(550, 330, 180, 64))
        name = Box(580, 344, 30, 20, .98, '甲')
        tag = Box(610, 344, 60, 20, .98, '＃1234')
        for extra, accepted in (([], True), ([Box(555, 344, 20, 20, .79, '乙')], False),
                                ([Box(670, 344, 10, 20, .5, '5')], False),
                                ([Box(670, 344, 10, 20, .5, '   ')], True)):
            with self.subTest(accepted=accepted), patch('src.tasks.onetime.friend_flow_removal.yellow_confirm',
                                                       return_value='button') as confirm:
                t._match_ui = Mock()
                t.ocr = Mock(return_value=[tag, *extra, name])
                self.assertEqual(t._remove_dialog('甲#1234'), 'button' if accepted else None)
                self.assertEqual(confirm.call_count, int(accepted))

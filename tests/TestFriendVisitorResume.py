"""Offline, no live input: visitor list recovery and coverage before removal."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from src.tasks.onetime.FriendFlowTask import FriendFlowTask
from src.tasks.onetime.VisitorExchangeAuditTask import VisitorTraversalError


def card(y, key, state='collapsed'):
    return dict(arrow_x=1190, arrow_y=y, top=y - 50, bottom=y + 46,
                fully_visible=152 <= y <= 576, state=state, name=key)


def page(bar_top, names, y=167, bottom=False):
    rows = [card(y + 103 * i, f'{name}#1000') for i, name in enumerate(names)]
    bar = dict(top=bar_top, bottom=620 if bottom else bar_top + 151, at_top=bar_top == 102, at_bottom=bottom)
    return SimpleNamespace(rows=rows, bar=bar)


class TestFriendVisitorResume(unittest.TestCase):
    def task(self, *pages):
        t = object.__new__(FriendFlowTask)
        t._executor = SimpleNamespace(frame=np.zeros((720, 1280, 3), dtype=np.uint8))
        t._protect_keys, t._active_tab = set(), 'today'
        t._guard_visitor, t._check_owner, t._audit = Mock(), Mock(), Mock()
        t.sleep, t._capture_delay, t.click = Mock(), Mock(), Mock()
        t._select_tab, t._stable = Mock(return_value=True), Mock(return_value=True)
        t._disconnected_rows = Mock(return_value=[])
        t._row_identity = lambda r: dict(keys=[r['name']], label=r['name'])
        t._process_visitor = Mock(return_value={'validity': 'valid'})
        t._scroll_top = Mock(return_value=False)
        self.current = pages[0]
        rest = iter(pages[1:])
        t._rows = lambda: self.current.rows
        t.scroll_relative = Mock(side_effect=lambda *args: setattr(self, 'current', next(rest, self.current)))
        bars = patch('src.tasks.onetime.FriendFlowTask.visitor_scrollbar', side_effect=lambda frame: self.current.bar)
        bars.start()
        self.addCleanup(bars.stop)
        return t

    def test_interrupted_expanded_card_above_arrowless_rows_is_closed_and_list_reread(self):
        # 12/28 20:55:11 -> 21:07:42, only fully visible arrow at y=373.
        top = page(102, '', bottom=True)
        top.rows = [card(373, 'A#1000', 'expanded')]
        t = self.task(top)
        # One readable card requires visual overlap, unlike a two-name page.
        t.frame[332:410, 55:127] = np.random.default_rng(7).integers(0, 255, (78, 72, 3), dtype=np.uint8)
        t.click.side_effect = lambda *a, **kw: top.rows[0].update(state='collapsed')
        t._disconnected_rows.side_effect = lambda rows: ([card(167, '', 'disconnected'), card(270, '', 'disconnected')]
                                                         if rows[0]['state'] == 'collapsed' else [])
        self.assertEqual(t._visit_records('today'), 1)
        t.click.assert_called_once_with(1190, 373, after_sleep=.8, down_time=.08)
        t._process_visitor.assert_called_once()
        self.assertEqual(t._process_visitor.call_args.args[0]['state'], 'collapsed')

    def test_initial_top_label_cannot_hide_an_unexplained_gap(self):
        top = page(102, 'AB', y=373, bottom=True)
        t = self.task(top)
        t._disconnected_rows.return_value = [card(167, '', 'disconnected')]
        with self.assertRaisesRegex(RuntimeError, '顶部未确认'):
            t._visit_records('today')
        t._process_visitor.assert_not_called()
        t.click.assert_not_called()
        t.scroll_relative.assert_not_called()

    def test_preexisting_expansion_still_visible_after_one_click_stops(self):
        top = page(102, 'AB', bottom=True)
        top.rows[0]['state'] = 'expanded'
        t = self.task(top)
        with self.assertRaises(RuntimeError):
            t._visit_records('today')
        t.click.assert_called_once()
        t._process_visitor.assert_not_called()

    def test_already_collapsed_requires_matching_identity_and_no_other_open_card(self):
        top = page(102, 'AB')
        t = self.task(top)
        self.assertTrue(t._collapse(['A#1000']))
        top.rows[1]['state'] = 'expanded'
        self.assertFalse(t._collapse(['A#1000']))
        top.rows[1]['state'] = 'collapsed'
        top.rows[1]['name'] = 'A#1000'
        self.assertFalse(t._collapse(['A#1000']))
        t.click.assert_not_called()

    def test_one_missed_scroll_rechecks_the_page_and_no_record_is_reprocessed(self):
        first, last = page(102, 'ABCD'), page(148, 'CDEF', y=229, bottom=True)
        t = self.task(first, first, last)
        self.assertEqual(t._visit_records('today'), 6)
        self.assertEqual([c.args[0]['name'][0] for c in t._process_visitor.call_args_list], list('ABCDEF'))
        t.click.assert_not_called()

    def test_unmoving_nonbottom_page_is_bounded(self):
        t = self.task(page(102, 'ABCD'))
        with self.assertRaises(RuntimeError):
            t._visit_records('today')
        self.assertEqual(t.scroll_relative.call_count, 2)
        self.assertEqual(t._process_visitor.call_count, 3)

    def test_skipped_page_can_be_replayed_from_verified_top_without_repeating_writes(self):
        first, jumped, last = page(102, 'ABCD'), page(270, 'WXYZ'), page(148, 'CDEF', y=229, bottom=True)
        t = self.task(first, jumped, last)
        t._scroll_top.side_effect = lambda: setattr(self, 'current', first) or True
        self.assertEqual(t._visit_records('today'), 6)
        t._scroll_top.assert_called_once()
        self.assertEqual([c.args[0]['name'][0] for c in t._process_visitor.call_args_list], list('ABCDEF'))

    def test_rewind_with_changed_top_never_continues_to_new_people(self):
        t = self.task(page(102, 'ABCD'), page(270, 'WXYZ', bottom=True))
        t._scroll_top.side_effect = lambda: setattr(self, 'current', page(102, 'BACD')) or True
        with self.assertRaises(RuntimeError):
            t._visit_records('today')
        t._scroll_top.assert_called_once()
        self.assertEqual(t._process_visitor.call_count, 3)

    def test_visual_match_alone_cannot_drop_a_deferred_row_or_bridge_a_jump(self):
        for first, after, overlap in [('ABCD', 'CXYZ', 2), ('ABC', 'WXYZ', 1)]:
            t = self.task(page(102, first), page(270, after, bottom=True))
            with patch('src.tasks.onetime.FriendFlowTask.vision.visual_overlap', return_value=overlap):
                with self.assertRaises(RuntimeError):
                    t._visit_records('today')
            self.assertEqual(t._process_visitor.call_count, 3)

    def test_stationary_names_with_moving_bar_or_clipped_short_page_are_not_completion(self):
        first = page(102, 'ABCD')
        t = self.task(first, page(148, 'ABCD', bottom=True))
        with self.assertRaisesRegex(RuntimeError, '连续性'):
            t._visit_records('today')
        self.assertEqual(t._process_visitor.call_count, 3)
        clipped = page(102, 'ABCDE')
        clipped.bar = None
        t = self.task(clipped)
        with self.assertRaisesRegex(RuntimeError, '连续性'):
            t._visit_records('today')
        t._process_visitor.assert_not_called()

    def test_two_verified_pages_must_both_match_and_only_one_rewind_is_allowed(self):
        first, second, jumped = page(102, 'ABCD'), page(148, 'CDEF', y=229), page(270, 'WXYZ')
        t = self.task(first, second, jumped, second, jumped)
        t._scroll_top.side_effect = lambda: setattr(self, 'current', first) or True
        with self.assertRaisesRegex(RuntimeError, '连续性'):
            t._visit_records('today')
        t._scroll_top.assert_called_once()
        self.assertEqual([c.args[0]['name'][0] for c in t._process_visitor.call_args_list], list('ABCD'))

    def test_top_is_rechecked_after_last_allowed_scroll_and_never_assumed(self):
        middle = page(148, 'ABCD')
        for arrived in (True, False):
            top = page(102, 'AB', bottom=True) if arrived else middle
            t = self.task(*([middle] * 12), top)
            if arrived:
                self.assertEqual(t._visit_records('today'), 2)
            else:
                with self.assertRaisesRegex(RuntimeError, '未回到顶部'):
                    t._visit_records('today')
                t._process_visitor.assert_not_called()
            self.assertEqual(sum(c.args[-1] == 8 for c in t.scroll_relative.call_args_list), 12)

    def test_replay_of_saved_label_retains_original_position_and_visited_identity(self):
        top = page(102, 'ABCD')
        saved = page(102, 'ABCD')
        saved.rows[0]['name'] = 'skip:z18(A#1000)'
        t = self.task(top, page(300, 'WXYZ'), page(148, 'CDEF', y=229, bottom=True))
        t._scroll_top.side_effect = lambda: setattr(self, 'current', saved) or True
        self.assertEqual(t._visit_records('today'), 6)
        self.assertEqual([c.args[0]['name'][0] for c in t._process_visitor.call_args_list], list('ABCDEF'))

    def test_transient_duplicate_at_historical_page_indices_rereads_without_reprocessing(self):
        # Recreate a single bad OCR result on each of the three reported page indices.
        for delayed in (0, 5, 9):
            names = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ'
            pages = [page(102 + i * 26, names[2*i:2*i+4], bottom=i == 9) for i in range(10)]
            t = self.task(*pages)
            affected = pages[delayed].rows[1]
            reads = []

            def read(row):
                if row is affected:
                    reads.append(1)
                    if len(reads) == 1:
                        return dict(keys=[pages[delayed].rows[0]['name']])
                return dict(keys=[row['name']])

            t._row_identity = read
            self.assertEqual(t._visit_records('today'), 22)
            self.assertEqual([c.args[0]['name'][0] for c in t._process_visitor.call_args_list], list(names[:22]))
            failures = [c.kwargs for c in t._audit.call_args_list if c.args[0] == 'visitor_reread']
            self.assertEqual([(f['page'], f['reason']) for f in failures], [(delayed, 'duplicate_identity')])
            t._scroll_top.assert_not_called()

    def test_profile_error_after_expansion_is_never_replayed(self):
        t = self.task(page(102, 'ABCD'))
        t._process_visitor.side_effect = VisitorTraversalError('remark uncertain')
        with self.assertRaisesRegex(VisitorTraversalError, 'remark uncertain'):
            t._visit_records('today')
        t._process_visitor.assert_called_once()
        t._scroll_top.assert_not_called()

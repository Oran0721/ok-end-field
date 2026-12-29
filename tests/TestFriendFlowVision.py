"""Native-size label fixtures. All device operations are mocks."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np
from ok import Box

from src.tasks.onetime import friend_flow_vision as vision
from src.tasks.onetime.FriendFlowTask import FriendFlowTask, _complete_list_identity
from src.tasks.onetime.VisitorExchangeAuditTask import VisitorTraversalError


def word(value, score=.99):
    return Box(140, 170, 88, 16, score, value)


class TestFriendFlowVision(unittest.TestCase):
    def setUp(self):
        t = self.t = object.__new__(FriendFlowTask)
        self.im = np.zeros((720, 1280, 3), np.uint8)
        t._executor = SimpleNamespace(frame=self.im, method=SimpleNamespace(width=1280, height=720))
        t._protect_keys = set()
        t._remark_targets = {'add': '', 'update': ''}
        t._last_identity_samples = []
        for method in ('click', 'send_key', 'input_text', 'scroll_relative', '_audit', '_check_owner',
                       'next_frame', 'sleep', 'ocr', '_name_words', '_zoom_words'):
            setattr(t, method, Mock(return_value=[]))

    def tearDown(self):
        for method in ('click', 'send_key', 'input_text', 'scroll_relative'):
            getattr(self.t, method).assert_not_called()

    def put(self, name, x, y, count=1, index=0):
        tile = vision._templates(name, count)[index]
        h, w = tile.shape[:2]
        self.im[y:y+h, x:x+w] = tile if tile.ndim == 3 else tile[:, :, None]

    def name(self, left, baseline, *, badge=True, tag=True, index=0):
        # Deliberately put a wide gap inside the nickname, before the #.
        for offset in (5, 11, 16, 25, 41, 65, 71):
            self.im[baseline-6:baseline+6, left+offset:left+offset+2] = 215
        self.put('name_hash', left+83, baseline-7, 3, index)
        if tag:
            for dx in range(95, 127, 4):
                self.im[baseline-6:baseline+6, left+dx:left+dx+3] = 205
        if badge:
            self.put('rank_centers', left+142, baseline-9, 7, 1)

    def test_hash_and_badge_follow_both_profile_baselines(self):
        for y in (164, 172):
            self.im.fill(0)
            self.name(293, y)
            self.assertEqual(vision.profile_title_box(self.im), (293, y-12, 133, 24))
            self.assertIsNone(vision.profile_title_box(self.im[::2]))

    def test_internal_gap_does_not_cut_off_name_with_or_without_rank(self):
        for badge in (True, False):
            self.im.fill(0)
            self.name(135, 507, badge=badge, index=1)
            x, y, w, h = vision.name_box(self.im, 534)
            self.assertEqual((x, y, h), (135, 495, 24))
            self.assertIn(w, range(128, 135))

    def test_missing_digit_tail_wrong_baseline_and_duplicate_hash_do_not_anchor(self):
        self.name(293, 164, tag=False)
        self.assertIsNone(vision.profile_title_box(self.im))
        self.im.fill(0)
        self.name(293, 159)
        self.assertIsNone(vision.profile_title_box(self.im))
        self.im.fill(0)
        self.name(293, 164)
        self.put('name_hash', 320, 157, 3, 1)
        self.assertIsNone(vision.profile_title_box(self.im))
        self.assertIsNone(vision.ui_anchor(self.im, 'absent_fixture', (0, 0, 70, 50)))

    def test_profile_confirmation_uses_anchored_line_and_rejects_conflicts(self):
        self.name(293, 172)
        self.t._name_words.return_value = [word('甲#1234')]
        self.assertEqual(self.t._profile_name(['甲#1234']), '甲#1234')
        self.assertTrue(all(c.args[0] == (293, 160, 133, 24) for c in self.t._name_words.call_args_list))
        self.t._name_words.side_effect = [[word('甲#1234')], [word('甲#1234')], [word('甲#12345')]]
        self.assertIsNone(self.t._profile_name(['甲#1234']))
        self.t._name_words.side_effect = None
        self.t._name_words.return_value = [word('甲#1234'), word('5', .45)]
        self.assertIsNone(self.t._profile_name(['甲#1234']))

    def test_two_simultaneous_identity_lines_must_agree_before_any_action(self):
        self.name(293, 164)
        self.t._profile_region_stable = Mock(return_value=True)
        with patch.object(vision, 'bracket_name_box', return_value=(304, 182, 120, 19)):
            for title in ('甲#1234', '乙#1234', '甲#12345', ''):
                expected = title if title == '甲#1234' else None
                self.t._name_words.side_effect = lambda roi, s: [word(title if roi[0] == 293 else '甲#1234')]
                self.assertEqual(self.t._profile_name(['甲#1234']), expected)
                self.assertEqual(self.t._request_profile_name(), expected)
            self.t._name_words.side_effect = lambda roi, s: [word('甲#1234')] if roi[0] == 293 else []
            self.assertIsNone(self.t._profile_name(['甲#1234']))

    def test_wallpaper_merged_bracket_requires_raw_and_contrast_agreement(self):
        self.t._profile_region_stable = Mock(return_value=True)
        strips = ((304, 185, 70, 14), self.im[:22, :80], self.im[:22, :80])
        with patch.object(vision, 'profile_name_strips', return_value=strips):
            for val in ('甲#1234', '乙#1234', '甲#123'):
                self.t._name_words.side_effect = [[], [], [], [word('甲#1234')], [word(val)]]
                self.assertEqual(self.t._request_profile_name(), val if val == '甲#1234' else None)

    def test_separator_requires_independent_full_readings(self):
        roi = (135, 495, 133, 24)
        self.im[499:514, 178:180] = 210
        self.assertEqual(vision.isolated_separator(self.im, roi), '|')
        self.t._name_words.return_value = [word('甲|乙#1234')]
        for alt, expected in [('甲|乙#1234', '甲|乙#1234'), ('甲1乙#1234', None), ('甲|乙#1235', None)]:
            self.t._zoom_words.return_value = [word(alt)]
            self.assertEqual(self.t._check_separator('甲乙#1234', roi), expected)
        self.t._zoom_words.return_value = [word('甲|乙#1234', .79)]
        self.assertIsNone(self.t._check_separator('甲乙#1234', roi))

    def test_comma_rechecks_context_without_guessing_a_character(self):
        for i in range(6):
            self.im[168+i:170+i, 351+i:353+i] = 195
        roi = (293, 160, 151, 24)
        self.assertEqual(vision.isolated_separator(self.im, roi), '、')
        self.t._name_words.return_value = [word('甲、乙#1234')]
        self.assertEqual(self.t._check_separator('甲乙#1234', roi), '甲、乙#1234')
        self.assertEqual([c.args[0] for c in self.t._name_words.call_args_list], [(290,151,270,27)]*2)
        self.t._name_words.return_value = [word('乙、甲#1234')]
        self.assertIsNone(self.t._check_separator('甲乙#1234', roi))

    def test_incomplete_and_trailing_numbers_do_not_become_candidates(self):
        for label in ('甲#123', '甲#1234567', '#1234', '甲#1234#5678', '甲#1234O', '甲#1234)1'):
            self.assertIsNone(_complete_list_identity(label))
        for tag in ('1234', '01234', '123456'):
            self.assertEqual(_complete_list_identity(f'y19（甲＃{tag}）'), '甲#' + tag)
            self.t._name_words.return_value = [word('甲#' + tag)]
            with patch.object(vision, 'name_box', return_value=(135, 120, 120, 24)):
                self.assertEqual(self.t._friend_row(160)['blank'], len(tag) == 4)
        self.t._name_words.return_value = [word('甲#1234'), word('5', .35)]
        with patch.object(vision, 'name_box', return_value=(135,120,120,24)):
            self.assertIsNone(self.t._friend_row(160))

    def test_exchange_clipped_top_row_preserves_visible_name_and_digits(self):
        card = dict(x1=329, y1=199, x2=636, y2=270)
        self.name(403, 217, badge=False)
        row = dict(card=card, key='', label='', candidate_keys=[],
                   list_ocr_samples=[dict(mode='zoom2', texts=['y18(甲#O734)'])])
        for text, expected in [('y18(甲#0734)', '甲#0734'), ('y18(乙#0734)', ''), ('y18(甲#0735)', '')]:
            self.t._name_words.return_value = [word(text)]
            self.assertEqual(self.t._recover_exchange_suffix(row)['key'], expected)
        self.t._name_words.side_effect = [[word('y18(甲#0734)')], [word('y18(甲#1734)')]]
        self.assertFalse(self.t._recover_exchange_suffix(row)['key'])
        self.t._zoom_words.assert_not_called()

    def test_exchange_vertical_stem_variants_need_neighbours_and_never_allow_writes(self):
        self.name(716, 217, badge=False)
        card = dict(x1=642, y1=199, x2=949, y2=270)
        key = 'A1B#1234'
        row = dict(card=card, key=key, label='y18(' + key + ')', candidate_keys=[key])
        self.t._name_words.side_effect = [[word('y18(AlB#1234)')], [word('y18(AIB#1234)')]]
        actual = self.t._exchange_row(row)
        self.assertEqual(actual['candidate_keys'], [key, 'AlB#1234', 'AIB#1234'])
        self.assertEqual(row['candidate_keys'], [key])
        self.assertEqual(actual['ocr_status'], 'ambiguous_name')
        def located(label, y):
            return dict(card=dict(x1=642, y1=y), key=label, candidate_keys=[label])
        before = [located('AIB#1234', 261), located('甲#4321', 341), located('乙#3456', 421)]
        after = [actual, located('甲#4321', 277), located('乙#3456', 357)]
        self.assertEqual(self.t._exchange_repeats(before, after), {key})
        self.assertFalse(self.t._exchange_repeats(before, after[:2]))
        self.assertFalse(self.t._exchange_repeats([located('其他#1234', 261), *before[1:]], after))
        self.assertFalse(self.t._exchange_row(dict(row, key='A#123', label='A#123'))['key'])
        self.assertFalse(self.t._exchange_row(dict(row, key='A#123456', label='A#1234567'))['key'])

    def test_exchange_repeat_checks_the_entire_tag_and_both_neighbour_columns(self):
        def positioned(key, x, y, *alts):
            return dict(key=key, candidate_keys=[key, *alts], card=dict(x1=x, y1=y))
        current = 'A1B#112345'
        left = positioned('左#4321', 329, 341)
        right = positioned('右#3456', 642, 421)
        after = [positioned(current, 642, 199), positioned('左#4321', 329, 277), positioned('右#3456', 642, 357)]
        first = positioned('AIB#112345', 642, 261, current)
        self.assertEqual(self.t._exchange_repeats([first, left, right], after), {current})
        different = positioned('AIB#212345', 642, 261, current)
        self.assertFalse(self.t._exchange_repeats([different, left, right], after))
        self.assertFalse(self.t._exchange_repeats([first, left, left, right], after))
        self.assertFalse(self.t._exchange_repeats([first, left, positioned('右#3456', 329, 421)], after))
        self.assertIsNone(vision.exchange_name_box(self.im, first['card']))

    def test_status_pill_can_touch_portrait_but_not_background(self):
        self.im.fill(230)
        self.im[478:497, 137:240] = 23
        self.im[478:497, 133:137] = 35
        self.assertEqual(vision.status_box(self.im, 462), (152, 477, 85, 21))
        self.im[478:497, 133:137] = 21
        self.assertIsNone(vision.status_box(self.im, 462))

    def test_remark_box_takes_all_strokes_and_requires_equal_reads(self):
        self.im.fill(255)
        self.im[352:385, 408:873] = 232
        self.im[362:374, 627:652] = 95
        self.assertEqual(vision.editor_text_box(self.im), (619, 355, 41, 27))
        self.t._zoom_words.return_value = [word('z17')]
        self.assertEqual(self.t._read_editor({'has_remark':True}), 'z17')
        self.t._zoom_words.side_effect = [[word('Z17')], [word('z17')]]
        self.assertIsNone(self.t._read_editor({'has_remark':True}))
        self.im[370, 570] = 120
        self.assertIsNone(vision.editor_text_box(self.im))

    def test_single_region_digit_has_margin_without_sampling_a_neighbour(self):
        self.t._match_ui = Mock(return_value=Box(190, 548, 30, 20))
        self.im[534:556, 292:309] = 243
        self.im[537:553, 295:306] = 45
        roi = (292, 534, 17, 22)
        with patch.object(vision, 'number_box', return_value=roi):
            self.t._zoom_words.return_value = [word('9')]
            self.assertEqual(self.t.read_valley_level(), 9)
            for call in self.t._zoom_words.call_args_list:
                source, scale, padded = call.args
                self.assertEqual(source, roi)
                self.assertEqual(padded.shape, (22, 33, 3))
                self.assertTrue(np.all(padded[:, :8] == 243) and np.all(padded[:, -8:] == 243))
                np.testing.assert_array_equal(padded[:, 8:-8], self.im[534:556, 292:309])
            self.t._zoom_words.side_effect = [[word('9')], [word('8')], []]
            self.assertIsNone(self.t.read_valley_level())
        self.t._match_ui.return_value = None
        self.assertIsNone(self.t.read_valley_level())

    def test_removal_name_width_is_independent_of_question_width(self):
        self.im.fill(255)
        # Separate gray strokes occupying the full width of a long name.
        self.im[368:382, 535:745:3] = 145
        self.im[368:382, 744] = 145
        title = word('是否确认移除该好友')
        title.x, title.y, title.width, title.height = 556, 335, 174, 19
        self.t._remove_question = Mock(return_value=title)
        self.assertEqual(vision.removal_name_box(self.im, title), (525, 361, 230, 28))
        with patch('src.tasks.onetime.friend_flow_removal.yellow_confirm', return_value='button'):
            self.t._name_words.return_value = [word('甲乙#1234')]
            self.assertEqual(self.t._remove_dialog('甲乙#1234'), 'button')
            self.assertIsNone(self.t._remove_dialog('乙#1234'))
            self.t._name_words.side_effect = [[word('甲乙#1234')], [word('甲乙#1234'), word('5', .5)]]
            self.assertIsNone(self.t._remove_dialog('甲乙#1234'))
            self.im[373, 480] = 140
            self.assertIsNone(self.t._remove_dialog('甲乙#1234'))

    def test_menu_requires_visitor_title_selected_tab_and_two_aligned_frames(self):
        self.put('visitor_title', 32, 17)
        self.im[55:85, 390:410] = 230
        self.put('visitor_menu', 138, 342)
        t = self.t
        action = t._visitor_profile_action(351, 'today')
        self.assertEqual((action.x, action.y), (143, 359))
        self.assertEqual(t.next_frame.call_count, 2)
        self.assertIsNone(t._visitor_profile_action(160, 'today'))
        with self.assertRaises(VisitorTraversalError):
            t._visitor_profile_action(351, 'yesterday')
        with self.assertRaises(VisitorTraversalError):
            t._guard_visitor('today')
        self.im[:50] = 0
        with self.assertRaises(VisitorTraversalError):
            t._visitor_profile_action(351, 'today')

    def test_menu_disappearing_or_duplicated_never_selects_a_row(self):
        self.put('visitor_menu', 138, 156)
        self.put('visitor_menu', 138, 342)
        self.assertIsNone(vision.profile_menu_box(self.im))
        self.t._in_visitor = Mock(return_value=True)
        self.t._selected_tab = Mock(return_value='today')
        with patch.object(vision, 'profile_menu_box', side_effect=[(143,359,94,23), None]):
            self.assertIsNone(self.t._visitor_profile_action(351, 'today'))
        self.t.ocr.assert_not_called()

    def test_late_menu_uses_same_original_row_before_profile_check(self):
        t = self.t
        t._find_row = Mock(return_value=({'top':303}, {}))
        t._in_visitor = t._wait_for = t._return_visitor = Mock(return_value=True)
        t._selected_tab = Mock(return_value='today')
        t._remark_open_profile = Mock(return_value={'verified':True})
        roi = (143,359,94,23)
        with patch.object(vision, 'profile_menu_box', side_effect=[None, roi, roi]):
            self.assertTrue(t._profile_and_remark(['甲#1234'], 'today', False)['verified'])
        self.assertEqual(t.click.call_count, 2)
        self.assertEqual(t.click.call_args_list[0].args, (90,351))
        self.assertEqual(t.click.call_args_list[1].args[0].y, 359)
        t._remark_open_profile.assert_called_once_with(['甲#1234'], 'today', False)
        t.click.reset_mock()

    def test_header_and_tab_both_required_without_ocr_and_menu_blocks_list(self):
        self.put('friends_list_title', 34, 9)
        self.assertIsNone(self.t._friend_tab())
        self.put('friends_list_tab', 624, 6)
        self.assertEqual(self.t._friend_tab(), 'list')
        self.put('visitor_menu', 139, 438)
        self.assertIsNone(self.t._friend_tab())

    def test_top_requires_every_arrowless_slot_and_a_real_collapsed_anchor(self):
        rows = [dict(arrow_y=373, top=323, state='collapsed', fully_visible=True)]
        self.put('visitor_disconnected', 137, 155)
        self.assertIsNone(self.t._visitor_top_y(rows))
        self.put('visitor_disconnected', 137, 258)
        self.assertEqual(self.t._visitor_top_y(rows), 167)
        self.assertEqual([r['arrow_y'] for r in self.t._disconnected_rows(rows)], [167,270])
        self.assertIsNone(self.t._visitor_top_y([dict(rows[0], state='expanded')]))
        self.assertIsNone(self.t._visitor_top_y([]))

    def test_hud_and_settlement_templates_have_different_scopes(self):
        self.put('hud_esc', 1218, 4)
        self.assertTrue(self.t._route_hud())
        self.assertFalse(self.t._in_visitor())
        self.im.fill(0)
        self.put('settlement_title', 559, 109)
        self.assertFalse(self.t._route_hud())
        self.assertEqual(self.t._screen(), 'settlement')
        self.t._words = Mock(return_value='参与好友(21)')
        self.assertFalse(self.t._exchange_settled(20))

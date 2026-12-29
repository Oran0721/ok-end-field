import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from ok import Box, TaskDisabledException
from src.tasks.onetime.FriendFlowTask import FriendFlowTask, ProfileChangedBeforeRequest, RequestReceiptMissing
from src.tasks.onetime import friend_flow_vision as vision
from tests import TestFriendFlowTask as existing_tests


class FriendFlowNameRequestTests(unittest.TestCase):
    def task(self):
        t = existing_tests.FriendFlowTests().task()
        t._open_card = Mock()
        t._return_to_recommendations = Mock()
        t._in_profile = Mock(return_value=True)
        t._profile_region_stable = Mock(return_value=True)
        t._profile_top_identity = Mock(return_value=None)
        t._ten_digit_uid = Mock(return_value=(None, []))
        t.profile_matches_filters = Mock(return_value=(True, ''))
        t._request_button = Mock(return_value='send')
        return t

    def test_unstable_profile_does_not_read_or_act(self):
        t = self.task()
        t._profile_region_stable.return_value = False
        t._zoom_words = Mock()
        self.assertIsNone(t._request_profile_name())
        self.assertIsNone(t._wait_profile_name('甲#1234'))
        t._zoom_words.assert_not_called()
        t.click.assert_not_called()

    def test_profile_name_ignores_lower_description_line(self):
        t = self.task()
        t._zoom_words = Mock(side_effect=[
            [Box(0, 0, 120, 26, .99, '甲#1234'), Box(0, 30, 80, 16, .7, '[noise]')],
            [Box(0, 0, 240, 52, .99, '甲#1234'), Box(0, 60, 160, 32, .85, '[noise]')]])
        with patch.object(vision, 'bracket_name_box', return_value=(1, 2, 120, 24)):
            self.assertEqual(t._request_profile_name(), '甲#1234')
        t._profile_top_identity.return_value = '乙#1234'
        t._zoom_words = Mock(side_effect=[[Box(0, 0, 120, 20, .99, '甲#1234')]] * 2)
        with patch.object(vision, 'bracket_name_box', return_value=(1, 2, 120, 24)):
            self.assertIsNone(t._request_profile_name())

    def test_name_requires_two_complete_equal_readings(self):
        for second, confidence, expected in [('甲#1234', .99, '甲#1234'),
                                             ('乙#1234', .99, None),
                                             ('甲#123', .99, None),
                                             ('甲#1234', .7, None)]:
            with self.subTest(second=second, confidence=confidence):
                t = self.task()
                t._zoom_words = Mock(side_effect=[[Box(0, 0, 80, 20, .99, '甲#1234')],
                                                 [Box(0, 0, 80, 20, confidence, second)]])
                with patch.object(vision, 'bracket_name_box', return_value=(1, 2, 80, 20)):
                    self.assertEqual(t._request_profile_name(), expected)

    def test_top_line_keeps_complete_variable_length_tag(self):
        for tag in ('0864', '12345', '012345'):
            t = self.task()
            t._zoom_words = Mock(side_effect=[[Box(294, 151, 175, 25, .98, '測試＃' + tag)],
                                              [Box(296, 152, 215, 27, .94, '測試#' + tag)],
                                              [Box(293, 150, 110, 21, .96, '測試#' + tag + '米')]])
            with patch.object(vision, 'bracket_name_box', return_value=None):
                self.assertEqual(t._request_profile_name(), '測試#' + tag)
            self.assertEqual([call.args for call in t._zoom_words.call_args_list],
                             [((290, 151, 270, 27), scale) for scale in (2, 3, 1)])
            t.click.assert_not_called()

    def test_top_line_rejects_disagreement_fragments_and_unverified_reads(self):
        def box(name, left=295, confidence=.98):
            return Box(left, 151, 130, 26, confidence, name)
        good = [box('甲#1234')]
        for rows in ([good, good, [box('甲#12345')]],
                     [good, [box('乙#1234')], []],
                     [good, [], [box('甲#1234', confidence=.82)]],
                     [[box('甲#1234'), box('5', 435)]] * 3,
                     [[box('甲#1234'), box('乙#1234', 435)]] * 3,
                     [[box('甲#123')]] * 3, [[box('甲#1234567')]] * 3):
            t = self.task()
            t._zoom_words = Mock(side_effect=rows)
            with patch.object(vision, 'bracket_name_box', return_value=None):
                self.assertIsNone(t._request_profile_name())
            t.click.assert_not_called()

    def test_profile_name_retries_before_deciding_it_changed(self):
        t = self.task()
        t._request_profile_name = Mock(side_effect=[None, '甲#1234'])
        self.assertTrue(t._request_identity_matches('甲#1234'))
        self.assertEqual(t._request_profile_name.call_count, 2)
        t.click.assert_not_called()

    def test_screen_deduplicates_names_and_honours_real_uid_and_removed_names(self):
        t = self.task()
        t._request_profile_name = Mock(return_value='甲#1234')
        t._request = Mock()
        seen = set()
        t._screen_profile(195, seen)
        t._screen_profile(195, seen)
        self.assertEqual(seen, {'甲#1234'})
        t._request.assert_called_once_with('甲#1234')
        t.profile_matches_filters.assert_called_once()
        t = self.task()
        t._request_profile_name = Mock(return_value='甲#1234')
        uid = '1000000001'
        t._ten_digit_uid.return_value = (uid, [dict(uid=uid, scale=n) for n in (2, 3)])
        t._request = Mock()
        t._screen_profile(195, {uid})
        t._request.assert_not_called()
        t._ten_digit_uid.return_value = (None, [])
        t._report['candidates'] = ['甲#1234']
        t._screen_profile(195, set())
        t._request.assert_not_called()

    def test_filter_rejection_and_changed_name_do_not_send(self):
        t = self.task()
        t._request_profile_name = Mock(return_value='甲#1234')
        t.profile_matches_filters.return_value = (False, '等级')
        t._request = Mock()
        t._screen_profile(195, set())
        t._request.assert_not_called()
        t = self.task()
        t._request_profile_name = Mock(return_value='乙#1234')
        with self.assertRaisesRegex(RuntimeError, '名片已变化'):
            t._request('甲#1234')
        t.click.assert_not_called()

    def test_receipt_and_pending_row_confirmation(self):
        t = self.task()
        t._request_profile_name = Mock(return_value='甲#1234')
        t.active_time = Mock(side_effect=range(20))
        t._words = Mock(return_value='已发送好友申请')
        t._request('甲#1234')
        self.assertEqual(t._report['sent'], 1)
        t.click.assert_called_once_with('send', down_time=.15)
        for name, succeeds in [('甲#1234', True), ('乙#1234', False)]:
            t = self.task()
            t._request_profile_name = Mock(return_value=name)
            t._friend_tab = Mock(return_value='add')
            t._recommended_rows = Mock(return_value=(300,))
            t.ocr = Mock(return_value=[SimpleNamespace(name='等待接受', confidence=.99)])
            if succeeds:
                t._verify_pending_request(195, '甲#1234')
                self.assertEqual(t._report['sent'], 1)
            else:
                with self.assertRaisesRegex(RuntimeError, '不一致'):
                    t._verify_pending_request(195, '甲#1234')
                self.assertEqual(t._report['sent'], 0)
            self.assertEqual(t.ocr.call_count, 2)
            t.click.assert_not_called()

    def test_changed_profile_is_skipped_before_any_request(self):
        t = self.task()
        t._request_profile_name = Mock(return_value='甲#1234')
        t._request = Mock(side_effect=ProfileChangedBeforeRequest('changed'))
        t._screen_profile(195, set())
        self.assertEqual(t._report['sent'], 0)
        self.assertEqual(t._report['unreadable_profiles'], 1)
        t._return_to_recommendations.assert_called_once()
        t._audit.assert_any_call('profile_skipped', identity='甲#1234', reason='profile_changed_before_request')

    def test_missing_receipt_uses_pending_verification_once(self):
        t = self.task()
        t._request_profile_name = Mock(return_value='甲#1234')
        t._request = Mock(side_effect=RequestReceiptMissing('missing'))
        t._verify_pending_request = Mock()
        t._screen_profile(195, set())
        t._request.assert_called_once_with('甲#1234')
        t._verify_pending_request.assert_called_once_with(195, '甲#1234')
        self.assertEqual(t._return_to_recommendations.call_count, 2)

    def test_legacy_real_uid_request_still_checks_consensus(self):
        t = self.task()
        uid = '1000000001'
        t._wait_profile_identity = Mock(return_value=(None, uid))
        t._last_uid_samples = [dict(uid=uid, scale=n) for n in (2, 3)]
        t.active_time = Mock(side_effect=range(20))
        t._words = Mock(return_value='已发送好友申请')
        t._request(uid)
        self.assertEqual(t._report['sent'], 1)
        t._audit.assert_any_call('request_sent', uid=uid)

    def test_missing_receipt_stops_and_cancellation_propagates(self):
        for failure in (RuntimeError('changed'), TaskDisabledException()):
            t = self.task()
            t._request_profile_name = Mock(return_value='甲#1234')
            t._request = Mock(side_effect=RequestReceiptMissing('missing'))
            t._verify_pending_request = Mock(side_effect=failure)
            with self.assertRaises(type(failure)):
                t._screen_profile(195, set())
            self.assertEqual(t._report['sent'], 0)
            t._request.assert_called_once_with('甲#1234')


if __name__ == '__main__':
    unittest.main()

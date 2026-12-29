import unittest
from unittest.mock import MagicMock, Mock, call

from ok import Box

from src.data.FeatureList import FeatureList
from src.tasks.onetime.ExchangeRemarkFriendsTask import OwnerReadError
from src.tasks.onetime.VisitorExchangeRemarkTask import VisitorExchangeRemarkTask, exchange_confirmed


class TestVisitorRoute(unittest.TestCase):
    def test_strict_activity(self):
        for text in ['在会客室参与情报交流','在會客室參與情報交流']:
            record = dict(validity='valid', icon_score=.98, aligned_exchange_text=True, activity_text=[text])
            self.assertTrue(exchange_confirmed(record))
            for change in [dict(activity_text=[]),dict(activity_text=['拜访','制造舱助力']),
                           dict(activity_text=['情报交流']),dict(icon_score=.79),
                           dict(aligned_exchange_text=False),dict(validity='unknown')]:
                self.assertFalse(exchange_confirmed({**record,**change}))

    def test_live_state_priority(self):
        t=object.__new__(VisitorExchangeRemarkTask)
        checks=['_in_visitor','_entry_prompt','_ship_map','_platform_panel','_route_hud','_in_exchange','_marker']
        for state,active in [('records',[0,1,2,4]),('prompt',[1,4]),('map',[2]),('platform',[2,3]),
                             ('world',[4]),('progress',[5]),('reception',[6]),('unknown',[])]:
            t.next_frame=MagicMock()
            t._route_words=MagicMock(return_value=[])
            for i,check in enumerate(checks):setattr(t,check,MagicMock(return_value=i in active))
            self.assertEqual(t._route_state(),state)
            t.next_frame.assert_called_once()

    def test_prompt_with_translucent_border_still_requires_label_and_aligned_f(self):
        import cv2
        import numpy as np
        from types import SimpleNamespace
        from src.tasks.onetime.visitor_route import VisitorRoute

        template = cv2.imread('assets/visitor_route/visitor_interact_f.png')
        frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        t = SimpleNamespace(frame=frame, _route_words=MagicMock())
        t._route_match = VisitorRoute._route_match.__get__(t)
        glyph = template[3:-3, 3:-3]
        frame[478:490, 818:830] = glyph
        score = cv2.matchTemplate(frame[460:508, 805:843], template, cv2.TM_CCOEFF_NORMED).max()
        self.assertLess(score, .72)
        names = ('访客记录', '訪客記錄', '訪客紀錄')
        for label in names:
            t._route_words.return_value = [label]
            self.assertTrue(VisitorRoute._route_prompt(t, names))
        t._route_words.return_value = ['拜访好友']
        self.assertFalse(VisitorRoute._route_prompt(t, names))
        t._route_words.return_value = [names[0]]
        frame.fill(0)
        self.assertFalse(VisitorRoute._route_prompt(t, names))
        frame[466:478, 818:830] = glyph
        self.assertFalse(VisitorRoute._route_prompt(t, names))

    def test_no_walking_on_visitor_page(self):
        t=object.__new__(VisitorExchangeRemarkTask)
        t.next_frame=MagicMock()
        t._in_visitor=MagicMock(return_value=True)
        t._audit=MagicMock()
        t.send_key=MagicMock()
        t._walk_west=MagicMock()
        self.assertTrue(t._open_visitor())
        t.send_key.assert_not_called()
        t._walk_west.assert_not_called()

    def test_only_interact_if_prompt(self):
        t=object.__new__(VisitorExchangeRemarkTask)
        t.next_frame=MagicMock()
        t._in_visitor=MagicMock(return_value=False)
        t._entry_prompt=MagicMock(return_value=True)
        t._wait_for=MagicMock(return_value=True)
        t._audit=MagicMock()
        t.send_key=MagicMock()
        self.assertTrue(t._open_visitor())
        t.send_key.assert_called_once_with('f')

    def test_icon_alone_never_opens_profile(self):
        t=object.__new__(VisitorExchangeRemarkTask)
        t._detail=MagicMock(return_value=({'validity':'valid','icon_score':.99,'activity_text':[]},{}))
        t._collapse=MagicMock(return_value=True)
        t._profile_and_remark=MagicMock()
        t._audit=MagicMock()
        t.screenshot=MagicMock()
        result=t._process_visitor({}, {'keys':['名字#1234']}, 'today')
        self.assertEqual(result['validity'],'unknown')
        t._profile_and_remark.assert_not_called()


class TestVisitorLanding(unittest.TestCase):
    def setUp(self):
        import cv2
        import numpy as np
        from types import SimpleNamespace
        from src.tasks.onetime.FriendFlowTask import FriendFlowTask

        t = self.task = object.__new__(FriendFlowTask)
        frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        frame[83:157, 72:149] = cv2.imread('assets/visitor_route/platform_minimap.png')
        t._executor = SimpleNamespace(frame=frame, get_all_tasks=lambda: [])
        for name in ('next_frame', 'sleep', '_check_owner', '_audit', 'active_and_send_mouse_delta', 'send_key'):
            setattr(t, name, MagicMock())
        t._route_words = MagicMock(return_value=[])
        t._route_hud = MagicMock(return_value=True)

    def test_no_label_during_landing_then_walk_until_visitor_prompt(self):
        t = self.task
        t._entry_prompt = MagicMock(side_effect=[False, True])
        t.get_arrow_angle = MagicMock(side_effect=[(268.5, .97), (268.5, .97), (90, .94)])
        t._walk_west()
        t._check_owner.assert_called_once()
        t.active_and_send_mouse_delta.assert_called_once()
        self.assertEqual(t.send_key.call_args_list, [call('w', down_time=.14), call('w', down_time=.3)])
        self.assertEqual([c.kwargs['consecutive'] for c in t._audit.call_args_list[:2]], [1, 2])
        self.assertTrue(all(c.kwargs['smoothing_threshold'] is None for c in t.get_arrow_angle.call_args_list))

    def test_flow_reaches_today_tab_after_missing_platform_prompt(self):
        # Follow the actual FriendFlowTask -> VisitorRoute -> visitor audit path.
        # No keyboard, mouse, game process or account writes are involved.
        t = self.task
        t._options = {t.CLUE: False, t.TODAY: True, t.YESTERDAY: False}
        t._report = {'visitors': {}}
        t._stage = Mock()
        t._navigate = Mock()
        t._visit_records = Mock(return_value=7)
        t.click = Mock()
        t._ship_map = Mock(side_effect=[True, True])
        t._platform_panel = Mock(side_effect=[False, True, True])  # closed map pin, selection, transfer panel
        t._visitor_map_pin = Mock(return_value=((539, 141), False))
        t._route_transfer_button = Mock(return_value=True)
        t._wait_for = lambda condition, timeout: condition()
        t._in_visitor = Mock(side_effect=[False, False, False, False, True])
        t._entry_prompt = Mock(side_effect=[False, False, False, True, True, True])
        t.get_arrow_angle = Mock(side_effect=[(268.5, .97), (268.5, .97), (90, .93)])
        t._remarks()
        self.assertEqual([c.args for c in t.click.call_args_list], [(539, 141), (1180, 661)])
        self.assertEqual([c.args for c in t.send_key.call_args_list], [('w',), ('w',), ('f',)])
        self.assertEqual(t._report['visitors'], {'today': 7})
        t._visit_records.assert_called_once_with('today')

    def test_real_marker_and_angle_survive_transient_loading(self):
        t = self.task
        t._route_hud.side_effect = [True, False, True, True]
        t._wait_for_platform()
        self.assertEqual([c.kwargs['evidence'] for c in t._audit.call_args_list],
                         ['minimap', 'no_hud', 'minimap', 'minimap'])
        self.assertEqual(t.next_frame.call_count, 4)
        t.send_key.assert_not_called()

    def test_loading_frame_does_not_inherit_previous_heading(self):
        t = self.task
        t._last_arrow_angle, t._last_arrow_score = 270, .99
        t.frame.fill(0)
        t._route_words.return_value = ['拜访好友']
        with self.assertRaisesRegex(RuntimeError, '初始朝向'):
            t._walk_west()
        t.active_and_send_mouse_delta.assert_not_called()
        t.send_key.assert_not_called()

    def test_wrong_heading_unrelated_map_or_nonconsecutive_frames_never_move(self):
        t = self.task
        for angle, score, marker in ((90, .99, True), (270, .5, True), (270, .99, False), (270, .99, True)):
            t.get_arrow_angle = MagicMock(return_value=(angle, score))
            t._route_match = MagicMock(return_value=marker)
            t._route_hud = MagicMock(side_effect=[False, True] * 5 if marker and angle == 270 and score > .8 else None,
                                     return_value=True)
            with self.assertRaisesRegex(RuntimeError, '初始朝向'):
                t._walk_west()
        t.active_and_send_mouse_delta.assert_not_called()
        t.send_key.assert_not_called()

    def test_localized_platform_label_still_works_and_owner_change_stops_before_turn(self):
        t = self.task
        t._route_match = MagicMock(return_value=None)
        t._route_words.side_effect = [['拜访好友'], ['拜訪好友']]
        t._check_owner.side_effect = RuntimeError('账号改变')
        with self.assertRaisesRegex(RuntimeError, '账号改变'):
            t._walk_west()
        self.assertEqual(t.next_frame.call_count, 2)
        t.active_and_send_mouse_delta.assert_not_called()
        t.send_key.assert_not_called()


class TestVisitorPlatformRoute(unittest.TestCase):
    def setUp(self):
        t = self.task = object.__new__(VisitorExchangeRemarkTask)
        for name in ('sleep', 'next_frame', '_audit', 'click', 'press_key', '_check_owner', '_walk_west'):
            setattr(t, name, MagicMock())
        t._wait_for = lambda condition, timeout: condition()
        t._ship_map = MagicMock(return_value=True)
        t._route_hud = MagicMock(return_value=True)
        t._in_visitor = MagicMock(return_value=True)
        t._route_match = MagicMock(return_value=None)
        t.find_one = MagicMock(return_value=Box(464, 405, 25, 29))
        t._platform_panel = MagicMock(return_value=False)
        t._route_words = MagicMock(return_value=[])

    def test_visible_platform_wins_even_if_it_appears_on_second_frame(self):
        t = self.task
        t._route_state = MagicMock(side_effect=['map', 'platform', 'records'])
        t._route_match.side_effect = [None, (539, 141)]
        t._platform_panel.return_value = True
        t._route_words.return_value = ['传送']
        self.assertTrue(t._open_visitor())
        self.assertEqual([c.args for c in t.click.call_args_list], [(539, 141), (1180, 661)])
        t.press_key.assert_not_called()
        t._check_owner.assert_called_once()
        t._walk_west.assert_called_once()

    def test_detour_reopens_map_and_uses_new_target_before_walking(self):
        t = self.task
        t._route_state = MagicMock(side_effect=['map', 'map', 'platform', 'records'])
        t._route_match.side_effect = [None, None, (539, 141)]
        t._platform_panel.side_effect = [False, False, True]
        t._route_words.side_effect = [[], ['傳送'], ['传送']]
        actions = MagicMock()
        for name in ('click', 'press_key', '_check_owner', '_walk_west'):
            actions.attach_mock(getattr(t, name), name)
        self.assertTrue(t._open_visitor())
        self.assertEqual(actions.mock_calls, [
            call.click(476, 419, down_time=.1, after_sleep=1),
            call.click(1180, 661, down_time=.1, after_sleep=3), call._check_owner(),
            call.press_key('m'), call.click(539, 141, down_time=.1, after_sleep=1),
            call.click(1180, 661, down_time=.1, after_sleep=3), call._check_owner(), call._walk_west(),
        ])
        self.assertEqual(t.find_one.call_args.args[0], FeatureList.transfer_point)

    def test_return_miss_does_not_repeat_detour(self):
        t = self.task
        t._route_state = MagicMock(side_effect=['map', 'map'])
        t._route_words.side_effect = [[], ['传送']]
        with self.assertRaisesRegex(RuntimeError, '繞行後'):
            t._open_visitor()
        self.assertEqual(t.find_one.call_count, 2)
        self.assertEqual(t.click.call_count, 2)
        t.press_key.assert_called_once_with('m')
        t._walk_west.assert_not_called()

    def test_unclear_map_or_unstable_waypoint_does_not_click(self):
        t = self.task
        t._route_state = MagicMock(return_value='map')
        t._ship_map.side_effect = [True, False]
        with self.assertRaisesRegex(RuntimeError, '帝江號地圖'):
            t._open_visitor()
        t._ship_map.side_effect = None
        t.find_one.side_effect = [Box(464, 405, 25, 29), None, Box(812, 405, 25, 29)]
        with self.assertRaisesRegex(RuntimeError, '穩定'):
            t._open_visitor()
        t.click.assert_not_called()

    def test_wrong_panel_does_not_teleport(self):
        t = self.task
        t._route_state = MagicMock(return_value='map')
        t._route_words.side_effect = [[], ['前往传送']]
        with self.assertRaisesRegex(RuntimeError, '未確認帝江號備用傳送點'):
            t._open_visitor()
        t.click.assert_called_once_with(476, 419, down_time=.1, after_sleep=1)
        t._walk_west.assert_not_called()

    def test_transfer_rechecks_two_new_frames_after_bad_landing_read(self):
        t = self.task
        t._route_words.return_value = ['传送']
        t._check_owner.side_effect = [OwnerReadError('mismatch'), None, None]
        t._route_transfer()
        self.assertEqual(t._check_owner.call_count, 3)
        self.assertEqual(t._route_hud.call_count, 3)
        t.click.assert_called_once_with(1180, 661, down_time=.1, after_sleep=3)
        t._audit.assert_called_with('transfer_owner_verified', detour=False)

    def test_transfer_never_walks_after_repeated_or_inconsistent_mismatch(self):
        for checks in ([OwnerReadError('mismatch'), OwnerReadError('changed')],
                       [OwnerReadError('unreadable'), None, OwnerReadError('changed')]):
            t = self.task
            t._route_state = MagicMock(return_value='platform')
            t._route_words.return_value = ['傳送']
            t._check_owner.side_effect = checks
            with self.assertRaisesRegex(OwnerReadError, 'changed'):
                t._open_visitor()
            t._walk_west.assert_not_called()
            t.press_key.assert_not_called()

    def test_transfer_recheck_rejects_missing_hud(self):
        t = self.task
        t._route_words.return_value = ['傳送']
        t._route_hud.side_effect = [True, False]
        t._check_owner.side_effect = [OwnerReadError('unreadable'), None]
        with self.assertRaisesRegex(RuntimeError, '畫面已變更'):
            t._route_transfer()

    def test_owner_change_stops_before_reopening_map(self):
        t = self.task
        t._route_state = MagicMock(return_value='map')
        t._route_words.side_effect = [[], ['传送']]
        t._check_owner.side_effect = RuntimeError('帳號已變更')
        with self.assertRaisesRegex(RuntimeError, '帳號已變更'):
            t._open_visitor()
        t.press_key.assert_not_called()
        t._walk_west.assert_not_called()

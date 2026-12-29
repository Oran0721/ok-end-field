import unittest
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np

from src.tasks.onetime.friend_navigation import FriendNavigationMixin
from src.tasks.onetime.BatchAddFriendsTask import BatchAddFriendsTask
from src.tasks.onetime.BatchRemoveFriendsTask import BatchRemoveFriendsTask


class Navigation(FriendNavigationMixin):
    screen_width = 1280
    screen_height = 720

    def __init__(self):
        self.click = Mock()
        self.sleep = Mock()
        self.send_key = Mock()
        self.next_frame = Mock()
        self.in_world = Mock(return_value=False)
        self.ocr = Mock(return_value=[])
        self.frame = np.zeros((720,1280,3), dtype=np.uint8)


class TestFriendNavigation(unittest.TestCase):
    def test_shared_entry(self):
        self.assertIs(BatchAddFriendsTask.enter_friend_page, BatchRemoveFriendsTask.enter_friend_page)

    def test_add_tab_is_icon_only(self):
        t = Navigation()
        t._friend_tab = Mock(side_effect=['list', 'add'])
        self.assertTrue(t.enter_friend_page('add'))
        self.assertEqual(t.click.call_args.args, (694,26))
        t.send_key.assert_not_called()

    def test_add_to_list(self):
        t = Navigation()
        t._friend_tab = Mock(side_effect=['add','list'])
        self.assertTrue(t._enter_friends())
        self.assertEqual(t.click.call_args.args, (640,26))
        t.send_key.assert_not_called()

    def test_already_on_target(self):
        for target in ('list','add'):
            t = Navigation()
            t._friend_tab = Mock(return_value=target)
            self.assertTrue(t.enter_friend_page(target))
            t.click.assert_not_called()
            t.send_key.assert_not_called()

    def test_back_once_per_layer(self):
        t = Navigation()
        t._friend_tab = Mock(side_effect=[None,None,None,None,'card','list'])
        t._friend_menu_item = Mock(side_effect=[None,None,None,'friends'])
        t.in_world.side_effect = [False,False,True]
        self.assertTrue(t.enter_friend_page('list'))
        self.assertEqual([c.args for c in t.send_key.call_args_list], [('esc',),('esc',)])
        self.assertEqual([c.args for c in t.click.call_args_list], [('friends',),(640,26)])

    def test_unknown_times_out_without_click(self):
        t = Navigation()
        self.assertFalse(t.enter_friend_page('add',allow_back=False))
        t.send_key.assert_not_called()
        self.assertFalse(t.enter_friend_page('list'))
        self.assertEqual(t.send_key.call_count,8)
        t.click.assert_not_called()

    def test_overlay_and_locales(self):
        for title,tab,x in [('好友 / 好友列表','list',640), ('好友/新增好友','add',694),
                            ('好友/添加好友','add',694), ('好友/個人名片','card',586)]:
            t = Navigation()
            t.ocr.return_value = [SimpleNamespace(name=title,confidence=.96)]
            self.assertIsNone(t._friend_tab())
            t.frame[0:54,x-22:x+22] = [0,220,255]
            self.assertEqual(t._friend_tab(),tab)

    def test_ambiguous_menu(self):
        t = Navigation()
        item = SimpleNamespace(name='好友', confidence=.97)
        t.ocr.return_value = [item,item]
        self.assertIsNone(t._friend_menu_item())
        t.ocr.return_value = [SimpleNamespace(name='添加好友',confidence=.99),item]
        self.assertIs(t._friend_menu_item(),item)

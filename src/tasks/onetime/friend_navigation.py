"""Navigation only. Never click an action in a friend row."""
import re

from ok import Box

from src.core.ocr_match import match_label
from src.tasks.onetime.friend_flow_vision import profile_menu_box, ui_anchor


class FriendNavigationMixin:
    def _friend_box(self, x, y, w, h):
        sx, sy = self.screen_width / 1280, self.screen_height / 720
        return Box(round(x*sx), round(y*sy), round(w*sx), round(h*sy))

    def _friend_menu_item(self):
        words = self.ocr(box=self._friend_box(1030, 125, 250, 330), log=False)
        items = [b for b in words if b.confidence >= .9 and ''.join(b.name.split()) == '好友']
        return items[0] if len(items) == 1 else None

    def _friend_tab(self):
        words = self.ocr(box=self._friend_box(20, 5, 260, 45), log=False)
        title = re.sub(r'[\s/／]', '', ''.join(b.name for b in words if b.confidence >= .75))
        if (not title and ui_anchor(self.frame, 'friends_list_title', (26, 7, 137, 43)) and
                ui_anchor(self.frame, 'friends_list_tab', (620, 2, 91, 44))):
            title = '好友列表'
        label = title.removeprefix('好友') if len(title) > 5 else title
        for tab, x, titles in [('list', 640, ('好友列表', '好友清單')),
                               ('add', 694, ('添加好友', '新增好友', '加入好友')),
                               ('card', 586, ('个人名片', '個人名片'))]:
            if not title.endswith(titles) and not match_label(label, titles):
                continue
            # A modal dims the underlying title and selected tab. Do not dispatch
            # a task while a dialog covers the destination.
            box = self._friend_box(x-21, 3, 42, 44)
            area = self.frame[box.y:box.y+box.height, box.x:box.x+box.width, :3]
            if area.size and ((area[:,:,0] < 105) & (area[:,:,1] > 150) & (area[:,:,2] > 180)).mean() > .25:
                if tab == 'list' and profile_menu_box(self.frame):
                    return None
                return tab
        return None

    def _on_friend_page(self):
        return self._friend_tab() == 'list'

    def enter_friend_page(self, target='list', *, allow_back=True):
        """Reach the requested tab from the current screen, refreshing after every transition."""
        if target not in ('list', 'add'):
            raise ValueError(target)
        unknown = 0
        for _ in range(16):
            self.next_frame()
            current = self._friend_tab()
            if current == target:
                return True
            if current:
                # On 720p these are icon-only tabs, not text buttons.
                x = 694 if target == 'add' else 640
                self.click(round(x*self.screen_width/1280), round(26*self.screen_height/720),
                           down_time=.1, after_sleep=1.2)
            elif (item := self._friend_menu_item()) is not None:
                self.click(item, down_time=.1, after_sleep=1.5)
            elif self.in_world():
                if not allow_back:
                    return False
                self.send_key('esc')
                self.sleep(1.5)
            else:
                # Let transitions settle. Back out one layer at a time so that
                # returning from a dialog to the list never exits the list again.
                unknown += 1
                if unknown % 2:
                    self.sleep(.7)
                    continue
                if not allow_back:
                    return False
                self.send_key('esc')
                self.sleep(1.2)
                continue
            unknown = 0
        self.next_frame()
        return self._friend_tab() == target

    def _enter_friends(self):
        return self.enter_friend_page('list')

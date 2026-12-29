"""本地筛选，列表操作来源见第三方组件声明。"""
import re
from pathlib import Path

import cv2
from ok import Box

from src.core.ocr_match import match_label
from src.tasks.onetime import friend_flow_vision as vision, numbered_remarks as numbered
from src.tasks.onetime.BatchRemoveFriendsTask import (
    FriendRemovalBase, RemovalTargetMismatch, editor_matches, initial_removal_count, joined_neighbours, known_participants, removal_limit,
)
from src.tasks.onetime.ExchangeRemarkFriendsTask import normalize_ui_text
from src.tasks.onetime.VisitorExchangeAuditTask import REMOVE_ACTIONS, safe_remark_menu_item


QUESTION = (400, 250, 500, 195)
LIST_TITLE = (0, 0, 200, 150)
LIST_REGION = (46, 114, 1052, 498)


def valid_identity_ref(ref, key):
    return bool(isinstance(ref, str) and (re.fullmatch(r'[0-9]{10}', ref) or
                (ref == 'name:' + key and re.fullmatch(r'[^#]+#[0-9]{4}', key))))


def yellow_confirm(frame, match):
    # Common/Button/{ButtonColor,YellowConfirmButtonType1}.json
    hsv = cv2.cvtColor(frame[:, :, :3], cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, (28, 100, 100), (29, 255, 255))
    hits = []
    for x, y, w, h, area in cv2.connectedComponentsWithStats(mask)[2][1:].tolist():
        if area < 3000:
            continue
        for suffix in ('', 'Hover'):
            icon = match(f'friend_visit/YellowConfirmButtonType1{suffix}.png', (x, y, w, h), .9)
            if icon:
                hits.append(icon)
                break
    return hits[0] if len(hits) == 1 else None


def surviving_rows(before, after, deleted):
    """Locate the unchanged neighbours, including a list clamped to the bottom."""
    remaining = before[:deleted] + before[deleted+1:]
    if not remaining or len(after) < len(remaining):
        return None
    offsets = []
    for start in range(len(after) - len(remaining) + 1):
        for (_, old), (_, new) in zip(remaining, after[start:]):
            if min(old.std(), new.std()) < 8:
                break
            result = cv2.matchTemplate(new, old[6:-6], cv2.TM_CCOEFF_NORMED)
            score = cv2.minMaxLoc(result)[1]
            if score < (.96 if len(remaining) == 1 else .91):
                # Moving up by one 104.5 px card changes the vertical sampling
                # of portraits. Recheck only near misses with multiple neighbours.
                if len(remaining) < 2 or score < .85:
                    break
                a = cv2.GaussianBlur(old, (1, 5), 1.)
                b = cv2.GaussianBlur(new, (1, 5), 1.)
                if cv2.minMaxLoc(cv2.matchTemplate(b, a[6:-6], cv2.TM_CCOEFF_NORMED))[1] < .96:
                    break
        else:
            offsets.append(start)
    return offsets[0] if len(offsets) == 1 else None


class FlowRemovalMixin:
    """One checked candidate at a time. Resume only after the list returns."""

    def _list_remove_action(self, status):
        box = self.adv_offset_box(status, (-60, -30, 130, 180))
        hits = [b for b in self.ocr(box=box, log=False)
                if b.confidence >= .85 and normalize_ui_text(b.name) == '移除好友']
        return hits[0] if len(hits) == 1 else None

    def _remove_question(self):
        prompts = ('是否确认移除该好友', '是否確定移除該好友', '是否確認移除該好友')
        # 允许问句中的非关键字误识别。动作、对象以及下方的完整昵称编号仍须逐字核对。
        hits = [b for b in self.ocr(box=Box(*QUESTION), log=False)
                if b.confidence >= .80 and (text := normalize_ui_text(b.name)).endswith(('移除该好友', '移除該好友'))
                and match_label(text, prompts, max_edits=1)]
        return hits[0] if len(hits) == 1 else None

    def _remove_dialog(self, key):
        title = self._remove_question()
        if not title:
            return None
        roi = vision.removal_name_box(self.frame, title)
        if roi:
            # Tiny radicals can disappear in the stock single-scale read. The
            # full name and tag must agree at both scales, including every box.
            for scale in (2, 3):
                words = [b for b in self._name_words(roi, scale) if b.name.strip()]
                if not words or any(b.confidence < .9 for b in words):
                    return None
                name = ''.join(''.join(b.name.split()) for b in sorted(words, key=lambda b: b.x))
                if name.replace('＃', '#') != key:
                    return None
            return yellow_confirm(self.frame, self._match_ui)
        if self.frame.shape[:2] == (720, 1280) and self.frame[360:390, 425:855, :3].mean() >= 235:
            # A white dialog with an off-centre, clipped or ambiguous line must
            # never fall back to a smaller crop that could hide a prefix.
            return None
        band = self.adv_offset_box(title, (0, 30, 0, 40))
        image = self.frame[band.y:band.y+band.height, band.x:band.x+band.width, :3]
        mask = cv2.inRange(image, (100, 100, 100), (230, 230, 230))
        if cv2.countNonZero(mask) < 200:
            return None
        # Dropping a weak prefix or trailing digit could turn another name into ours.
        words = [b for b in self.ocr(box=band, log=False) if b.name.strip()]
        if not all(b.confidence >= .8 for b in words):
            return None
        name = ''.join(''.join(b.name.split()) for b in sorted(words, key=lambda b: b.x))
        if name.replace('＃', '#') != key:
            return None
        return yellow_confirm(self.frame, self._match_ui)

    def _freeze(self, seconds, roi=None):
        if not self.wait_ui_stable(method='pixel', stable_time=seconds, refresh_interval=.1,
                                   max_wait=8, box=roi):
            raise RuntimeError('好友界面未稳定')

    def _returned_to_list(self, expected):
        if not self._match_ui('friend_visit/OnFriendList.png', LIST_TITLE, .8):
            return False
        try:
            return self._count_friends() == expected
        except RuntimeError:
            return False

    def _cancel_remove_dialog(self):
        self.next_frame()
        if not self._remove_question():
            raise RuntimeError('未确认移除弹窗，停止操作')
        self.send_key('esc', down_time=.15)
        self.sleep(.8)
        self.next_frame()

    def _remove_by_profile_name(self, row, expected_count):
        key, ref, mark = row['key'], row['uid'], row.get('expected_mark')
        if ref != 'name:' + key:
            raise RuntimeError('好友身份引用不匹配')
        maximum = self._options[self.LIMIT]
        self._check_owner()
        if self._stable_list_count() != expected_count:
            raise RuntimeError('好友总数已变化')
        if mark is not None:
            self._guard_supplement(mark)
        page = self._page()
        found = [r for r in page if r['key'] == key]
        if len(found) != 1 or not (found[0]['blank'] if mark is None else numbered.row_mark(found[0]) == mark):
            raise RuntimeError('好友行或备注已变化')
        self._open_card(found[0], False)
        if self._wait_profile_name(key) != key:
            raise RuntimeError('好友名片身份未确认')
        item = self._remark_menu_item()
        if not item or self._wait_profile_name(key) != key or not self._click_remark_item(item):
            raise RuntimeError('备注编辑框或好友身份未确认')
        if not editor_matches(self, row):
            raise RuntimeError('未确认预期备注')
        self.send_key('esc')
        if not self._wait_for(self._in_profile, timeout=4) or self._wait_profile_name(key) != key:
            raise RuntimeError('返回名片后好友身份未确认')
        self._check_owner()
        self.click(197, 278, down_time=.1, after_sleep=.8)
        self.next_frame()
        words = self.ocr(box=Box(170, 260, 266, 218), log=False)
        remark = safe_remark_menu_item(words)
        remove = [b for b in words if b.confidence >= .93 and normalize_ui_text(b.name) in REMOVE_ACTIONS]
        if not remark or len(remove) != 1 or not 24 <= remove[0].y - remark.y <= 45:
            raise RuntimeError('移除好友菜单不明')
        self.click(remove[0], after_sleep=.8)
        return FriendRemovalBase._finish_removal(self, page, key, ref, mark, maximum, expected_count, False)

    def _retry_from_profile(self, row, expected_count, *, dialog_open=True):
        if dialog_open:
            self._cancel_remove_dialog()
        if not self._returned_to_list(expected_count):
            raise RuntimeError('进入名片前未确认原好友列表和人数')
        self._check_owner()
        self._guard_removal(self._options[self.LIMIT], expected_count)
        if getattr(self, '_menu_approved', None):
            raise RuntimeError('重试需要进入名片复核')
        self._audit('removal_profile_fallback', key=row['key'], count=expected_count)
        try:
            if row['uid'].startswith('name:'):
                return self._remove_by_profile_name(row, expected_count)
            return FriendRemovalBase._remove_one(self, row, expected_count)
        except RemovalTargetMismatch:
            # Only the pre-click mismatch is recoverable. Never retry a pending click.
            self._cancel_remove_dialog()
            if self._in_profile():
                self.send_key('esc', down_time=.15)
                self.sleep(1)
            if not self._wait_for(lambda: self._returned_to_list(expected_count)):
                raise RuntimeError('取消名片移除后好友人数不符')
            self._check_owner()
            self._protect_keys.add(row['key'])
            self._protected.add(row['uid'])
            self._report['unverified_blank'] = True
            self._report['unconfirmed'] += 1
            self._audit('removal_skipped', key=row['key'], reason='profile_dialog_mismatch')
            return None

    def _remove_one(self, row, expected_count):
        """The listing was just checked against the UID and the expected editor value."""
        key, uid = row['key'], row['uid']
        maximum = self._options[self.LIMIT]
        if (self.config.get(self.LIMIT) != maximum or uid in self._protected
                or key in self._protect_keys or key == self._report['anchor']
                or uid in self._excluded_uids):
            raise RuntimeError('当前候选不允许移除')
        # A marked friend may be shown under the remark in the list dialog.
        # Use the profile path to re-read the exact editor value and UID before removal.
        if row.get('expected_mark'):
            if uid.startswith('name:'):
                return self._remove_by_profile_name(row, expected_count)
            return FriendRemovalBase._remove_one(self, row, expected_count)
        page = self._page()
        if not self._returned_to_list(expected_count):
            current = self._stable_list_count()
            if current <= expected_count:
                raise RuntimeError('未确认好友列表或人数意外减少')
            self._audit('head_insert', previous=expected_count, current=current)
            expected_count = current
            page = self._page()
            if not self._returned_to_list(expected_count):
                raise RuntimeError('未确认好友列表或人数')
        matches = [r for r in page if r['key'] == key]
        if len(matches) != 1 or not matches[0]['blank']:
            raise RuntimeError('好友行或备注已变化')
        # Use the login-time label as the positional anchor only. Local selection
        # has already decided eligibility, including friends offline for < 30 days.
        label = vision.status_box(self.frame, matches[0]['y'])
        if not label:
            # A portrait frame can overlap the status pill. No menu is open yet.
            return self._retry_from_profile(row, expected_count, dialog_open=False)
        status = Box(*label)
        self.click(self.adv_offset_box(status, (-60, -40, -70, 0)), down_time=.12)
        if not self._wait_for(lambda: self._list_remove_action(status)):
            raise RuntimeError('未找到移除好友')
        self._freeze(.1)
        action = self._list_remove_action(status)
        if not action:
            raise RuntimeError('移除好友选项已变化')
        self.click(action, down_time=.12)
        if not self._wait_for(self._remove_question):
            raise RuntimeError('未找到移除确认框')
        self._freeze(.1)
        self._check_owner()
        target = self._remove_dialog(key)
        if (self.config.get(self.LIMIT) != maximum
                or not removal_limit(expected_count, maximum, removed=self._report['removed'])):
            raise RuntimeError('移除对象、确认按钮或删除设置未核实')
        if not target:
            if not yellow_confirm(self.frame, self._match_ui):
                raise RuntimeError('移除对象、确认按钮或删除设置未核实')
            return self._retry_from_profile(row, expected_count)
        self._audit('confirm_remove', key=key, uid=uid, count=expected_count, source='list')
        self.click(target, down_time=.12)
        if not self._wait_for(lambda: self._returned_to_list(expected_count - 1)):
            # A concurrent acceptance can conceal the decrement. Require visual proof
            # that both neighbours have become adjacent, without a second confirmation.
            if not joined_neighbours(page, self._page(), key):
                raise RuntimeError('未确认好友列表人数减一，停止且不重复点击')
            after = self._stable_list_count()
            if after < expected_count - 1:
                raise RuntimeError('好友人数意外减少')
        else:
            # Maa's negative y is relative to the bottom. Clip to the 720p image.
            self._freeze(.2, (0, 620, 200, 100))
            after = expected_count - 1
            if not self._returned_to_list(after):
                after = self._stable_list_count()
                if after < expected_count - 1:
                    raise RuntimeError('列表稳定后好友人数不符')
        self._audit('removed', key=key, uid=uid, count=after)
        return after

    def _reset_friend_list(self):
        self._guard_sort()
        for direction in ('升序', '降序'):
            self.click(236, 660, down_time=.15)
            if not self._stable(self._sort_label, lambda s: self._by_added(s) and direction in s, 'sort'):
                raise RuntimeError('好友排序方向未确认')

    def _friend_views(self):
        self.next_frame()
        self._guard_sort()
        return vision.row_views(self.frame, vision.friend_centers(self.frame))

    def _swipe_friends(self):
        # A single wheel step keeps several complete rows in view at 720p.
        # Dragging through EfInteraction loses the cursor position on mouse-up.
        self.scroll_relative(.55, .55, -1)
        self.sleep(.85)
        self._freeze(.2, LIST_REGION)

    def _removal_candidates(self, count):
        # Process the first eligible row, then rebuild the viewport after it moves.
        # Never keep a queue of click positions across a mutation.
        self._reset_friend_list()
        seen = set(self._report['candidates'])
        anchor = None
        required_anchor = self._report.get('anchor')
        previous = ()
        deleted = None
        base = still = resets = rewinds = 0
        relocated = False
        pending = None  # Original key and reference, never the old row coordinates.
        self._list_snapshot = None
        for page in range(160):
            for attempt in range(3):
                views = self._friend_views()
                if deleted is not None:
                    offset = surviving_rows(previous, views, deleted)
                    if offset is not None and offset <= base:
                        base -= offset
                        cursor = offset + deleted
                        break
                else:
                    cursor = vision.friend_overlap(previous, views)
                    if views and (not previous or cursor):
                        base += len(previous) - cursor
                        break
                if not attempt:
                    self._capture_delay('friend_reread')
                self.sleep(1.5)
            else:
                # A short final step can leave cards between raster positions. Back up
                # once and prove the reverse overlap before another forward scroll.
                if (not rewinds and deleted is None and previous and base > 0
                        and base + len(previous) >= count - self._report['removed'] - 4
                        and self._on_friend_page()):
                    self._check_owner()
                    self.scroll_relative(.55, .55, 1)
                    self.sleep(1.3)
                    self._freeze(.2, LIST_REGION)
                    earlier = self._friend_views()
                    overlap = vision.friend_overlap(earlier, previous)
                    back = len(earlier) - overlap
                    if overlap >= 2 and 0 < back <= base:
                        self._audit('scan_rewind', page=page, overlap=overlap, back=back)
                        base -= back
                        previous = earlier
                        still = 0
                        rewinds += 1
                        self._list_snapshot = None
                        self._swipe_friends()
                        continue
                # A genuine reset, an overscroll or a missing neighbour. Re-establish
                # the original boundary once, without repeating any confirmed action.
                if pending or resets or not self._on_friend_page():
                    raise RuntimeError('好友列表连续性未确认')
                self._check_owner()
                current = self._count_friends()
                if current != count - self._report['removed']:
                    current = self._stable_list_count()
                    if current < count - self._report['removed']:
                        raise RuntimeError('重新定位时好友人数意外减少')
                    count = current + self._report['removed']
                self._audit('reposition', page=page, anchor=anchor)
                self._reset_friend_list()
                required_anchor, anchor = anchor or required_anchor, None
                base = still = 0
                resets = 1
                self._list_snapshot = None
                previous, deleted = (), None
                continue
            stationary = (deleted is None and cursor == len(previous) == len(views) and
                          abs(views[0][0] - previous[0][0]) <= 2)
            still = still + 1 if stationary else 0
            deleted = None
            covered = base + len(views)
            expected = count - self._report['removed']
            self._audit('scan_page', page=page, centers=[y for y, _ in views], overlap=cursor,
                        covered=covered, remaining=expected, removed=self._report['removed'])
            if covered > expected:
                if pending:
                    raise RuntimeError('重新定位时好友人数已变化')
                current = self._stable_list_count()
                if current < covered:
                    raise RuntimeError('好友卡片数超出列表总数，停止筛选')
                count = current + self._report['removed']
                expected = current
            # Compare the list ROI with a similarity threshold of 0.98.
            # A slow frame partway through the list cannot be mistaken for its end.
            if self.adv_list_at_bottom() and stationary and covered == expected:
                if required_anchor and not anchor:
                    raise RuntimeError('未重新找到原锚点')
                if pending:
                    raise RuntimeError('未重新找到原移除对象')
                return
            if still >= 2:
                if still == 2:
                    self._capture_delay('friend_scroll')
                    self.sleep(4)
                    continue
                if still >= 4 or not self._on_friend_page():
                    raise RuntimeError(f'好友列表只核对了 {covered}/{expected} 行，停止筛选')
                self._check_owner()
            previous = views
            reposition = False
            for index in range(cursor, len(views)):
                center = views[index][0]
                row = self._friend_row(center)
                if not row:
                    self._report['unreadable_rows'] += 1
                    self.screenshot(f'friend_flow_row_{page}_{center}')
                    self._audit('unreadable_row', page=page, y=center,
                                name_roi=vision.name_box(self.frame, center))
                    continue
                key = row['key']
                if pending and self._report['anchor'] != required_anchor:
                    raise RuntimeError('未重新找到原锚点')
                if pending and key in self._report['candidates']:
                    raise RuntimeError('重新定位时已移除对象仍在列表')
                if not anchor:
                    if (key == required_anchor if required_anchor else self._offline_anchor(row)):
                        self._report['anchor'] = anchor = key
                        self._audit('anchor', row=row)
                    seen.add(key)
                    continue
                if pending and key == pending[0] and (not row['blank'] or key in self._protect_keys):
                    raise RuntimeError('好友行或备注已变化')
                if key in seen:
                    continue
                seen.add(key)
                if key in self._protect_keys:
                    continue
                if not row['blank']:
                    if self._number_rule and (mark := numbered.row_mark(row)):
                        self._numbered_pool[key] = mark
                    continue
                if pending and key != pending[0]:
                    raise RuntimeError('重新定位时移除对象顺序已变化')
                uid = self._verified_removal_uid(row)
                fresh = self._friend_views()
                if (len(fresh) != len(views) or vision.visual_overlap(views, fresh) != len(views) or
                        any(abs(a[0] - b[0]) > 4 for a, b in zip(views, fresh))):
                    current = self._stable_list_count()
                    if pending or current < expected:
                        raise RuntimeError('核对名片后列表位置变化，停止筛选')
                    if current == expected:
                        # Only the profile was inspected. No candidate has been yielded or clicked.
                        if (relocated or anchor != self._report['anchor'] or current != self._report['remaining']
                                or not valid_identity_ref(uid, key) or uid in self._protected
                                or uid in self._excluded_uids or not self._on_friend_page()):
                            raise RuntimeError('核对名片后列表位置变化，停止筛选')
                        relocated = True
                        pending = (key, uid)
                        self._audit('profile_reposition', page=page, anchor=anchor, count=current)
                    else:
                        self._audit('head_insert', previous=expected, current=current, anchor=anchor)
                    self._check_owner()
                    self._reset_friend_list()
                    seen.discard(key)
                    count = current + self._report['removed']
                    required_anchor, anchor = anchor, None
                    previous, base, still = (), 0, 0
                    reposition = True
                    break
                if pending:
                    if (pending != (key, uid) or anchor != required_anchor or anchor != self._report['anchor']
                            or uid in self._protected or uid in self._excluded_uids
                            or self._stable_list_count() != expected):
                        raise RuntimeError('重新定位时原移除对象或人数未确认')
                    pending = None
                if not uid:
                    self._report['unverified_blank'] = True
                    continue
                if uid in self._protected or uid in self._excluded_uids:
                    continue
                yield dict(row, uid=uid)
                if uid not in self._excluded_uids:
                    # A cancelled dialog may have moved the list. Rebuild the viewport.
                    if uid not in self._protected or key not in self._protect_keys:
                        raise RuntimeError('未核对移除回执或跳过记录')
                    previous = views[:index+1]
                    reposition = True
                    break
                deleted = index
                break
            if deleted is not None or reposition:
                self._list_snapshot = None
                continue
            if (still and covered < expected) or resets:
                # A missed drag on older clients must not end the scan early.
                self.scroll_relative(.55, .55, -1)
                self.sleep(.9)
            else:
                self._swipe_friends()
        raise RuntimeError('未确认好友列表底部')

    def _supplement_candidates(self, anchor, exclude_keys, exclude_uids):
        if not anchor or not self._number_rule:
            return
        for key, mark, age in self._number_rule.rank(self._numbered_pool):
            if key == anchor or key in exclude_keys:
                continue
            self._guard_supplement(mark)
            self._check_owner()
            boundary, found = self._scan(1, anchor, {key}, pinned=True, expected_mark=mark)
            if not found or boundary != anchor:
                self._audit('supplement_skipped', key=key, reason='row_changed')
                continue
            row = found[0]
            if row['key'] != key or numbered.row_mark(row) != mark:
                continue
            row = dict(row, expected_mark=mark)
            ref = self._verified_removal_uid(row)
            if not valid_identity_ref(ref, key) or ref in self._protected or ref in exclude_uids:
                self._audit('supplement_skipped', key=key, reason='protected_or_unconfirmed')
                continue
            self._audit('supplement_candidate', key=key, uid=ref, mark=mark, age=age)
            yield dict(row, uid=ref)

    def _ordered_candidates(self, count, removed):
        yield from self._removal_candidates(count)
        anchor = self._report['anchor']
        if self._number_rule and self._numbered_pool and anchor:
            if self._report.get('unreadable_rows') or self._report.get('unverified_blank'):
                self._audit('supplement_skipped', reason='ordinary_scan_incomplete')
                return
            yield from self._supplement_candidates(anchor, self._protect_keys.union(removed), self._excluded_uids)

    def _current_removal_count(self):
        expected = self._report['remaining']
        if self._count_friends() == expected:
            return expected
        current = self._stable_list_count()
        if current < expected:
            raise RuntimeError('好友人数意外减少，停止移除')
        self._report['remaining'] = current
        self._audit('count_rebased', previous=expected, current=current, removed=self._report['removed'])
        return current

    def _removals(self):
        self._stage('2/3 批量删除')
        maximum = self._options[self.LIMIT]
        self._navigate({'list', 'add', 'card', 'menu', 'world', 'prompt'})
        if not self.enter_friend_page('list'):
            raise RuntimeError('未打开好友列表')
        self._check_owner()
        count = initial_removal_count(self, maximum)
        self._report.update(before=count, remaining=count, anchor=None, supplement_candidates=[])
        self._remove_to_limit({})

    def _check_removal_receipts(self, removed):
        if (len(removed) != self._report['removed'] or len(removed) != len(self._report['candidates'])
                or set(removed) != set(self._report['candidates']) or len(removed) != len(self._excluded_uids)
                or set(removed.values()) != self._excluded_uids
                or any(not valid_identity_ref(ref, key) for key, ref in removed.items())):
            raise RuntimeError('本轮删除回执与已排除名单不一致')

    def _remove_to_limit(self, removed):
        """Continue the current scan with its verified removals and original limit."""
        maximum = self._options[self.LIMIT]
        remaining = self._report['remaining']
        count = remaining + len(removed)  # The scan subtracts all confirmed removals.
        self._check_removal_receipts(removed)

        def available(total):
            return removal_limit(total, maximum, removed=len(removed))

        if available(remaining):
            remaining = None
            self._sort_newest(on_list=True)
            names, uids = known_participants(Path('logs'), self._owner)
            self._protect_keys.update(names)
            self._protected.update(uids)
            for row in self._ordered_candidates(count, removed):
                self._check_owner()
                self._check_removal_receipts(removed)
                key, uid, mark = row['key'], row['uid'], row.get('expected_mark')
                anchor = self._report['anchor']
                if mark:
                    self._guard_supplement(mark)
                if (not anchor or key == anchor or not re.fullmatch(r'[^#]+#[0-9]{4}', key)
                        or not valid_identity_ref(uid, key) or key in removed or uid in self._excluded_uids
                        or key in self._protect_keys or uid in self._protected
                        or (not row['blank'] if not mark else numbered.row_mark(row) != mark or self._numbered_pool.get(key) != mark)
                        or self.config.get(self.LIMIT) != maximum):
                    raise RuntimeError('本轮删除名单校验失败')
                expected = self._current_removal_count()
                if not available(expected):
                    break
                self._audit('removal_candidate', key=key, uid=uid, anchor=anchor, expected_mark=mark)
                after = self._remove_one(row, expected)
                if after is None:
                    if uid not in self._protected or key not in self._protect_keys:
                        raise RuntimeError('未核对跳过对象')
                    continue
                self._report['remaining'] = after
                removed[key] = uid
                self._excluded_uids.add(uid)
                self._report['removed'] = len(removed)
                self._report['candidates'].append(key)
                if mark:
                    self._report['supplement_candidates'].append(key)
                self.info_set('已移除', len(removed))
                if not available(self._report['remaining']):
                    # Recheck for a new arrival before closing the scan at its target.
                    current = self._current_removal_count()
                    if not available(current):
                        remaining = current
                        break
        self._check_owner()
        if remaining is None:
            remaining = self._current_removal_count()
        self._audit('removal_summary', count=self._report['before'], limit=len(removed) + available(remaining),
                    anchor=self._report['anchor'],
                    uids=removed, remaining=remaining, supplement_candidates=self._report['supplement_candidates'])

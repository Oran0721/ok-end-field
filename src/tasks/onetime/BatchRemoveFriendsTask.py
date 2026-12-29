import json
import re
from datetime import datetime
from pathlib import Path

import cv2
from ok import Box

from src.core.ocr_match import match_label
from src.tasks.onetime import friend_flow_vision as vision, numbered_remarks as numbered
from src.tasks.onetime.BatchRemarkFriendsTask import BatchRemarkFriendsTask
from src.tasks.onetime.ExchangeRemarkFriendsTask import IDENTITY, normalize_ui_text, uid_consensus
from src.tasks.onetime.FriendExchangeRemarkTask import FriendExchangeRemarkTask, avatar_menu_box, game_day
from src.tasks.onetime.VisitorExchangeAuditTask import REMOVE_ACTIONS, safe_remark_menu_item


FRIEND_CAPACITY = 100
DEFAULT_REMOVALS = 15


def removal_target(maximum):
    if type(maximum) is not int or not 0 <= maximum <= FRIEND_CAPACITY:
        raise ValueError('單次移除數量設定異常')
    return FRIEND_CAPACITY - maximum


def removal_limit(total, maximum, *, removed=0):
    """The live count already includes removals and arrivals. Only the gap matters."""
    target = removal_target(maximum)
    if (type(total) is not int or not 0 <= total <= FRIEND_CAPACITY
            or type(removed) is not int or removed < 0):
        raise ValueError('好友數量設定異常')
    return max(0, total - target)


def initial_removal_count(task, maximum):
    """Recheck a zero quota before skipping the scan in case a request was just accepted."""
    count = task._count_friends()
    if maximum and not removal_limit(count, maximum):
        task.next_frame()
        if task._count_friends() != count:
            count = task._stable_list_count()
    return count


def known_participants(root, owner):
    """Protect matched names, retaining pre-existing UID exclusions from older runs."""
    names, uids = set(), set()
    for folder in ('visitor_exchange_remark', 'visitor_exchange_audit'):
        directory = root / folder / owner['account_tail'] / owner['account_key']
        for path in directory.glob('*.jsonl'):
            with path.open(encoding='utf8') as stream:
                for line in stream:
                    if not line.strip():
                        continue
                    event = json.loads(line)
                    profile = event.get('profile') or {}
                    if (event.get('account_key') == owner['account_key'] and event.get('event') == 'visitor_record'
                            and event.get('validity') == 'valid' and profile.get('identity_matches_list') is True):
                        if profile.get('identity'):
                            names.add(profile['identity'])
                        if profile.get('uid'):
                            uids.add(profile['uid'])
    return names, uids


def offline_day(text):
    return bool(re.fullmatch(r'[1-9]\d*天(?:\d{1,2}(?:小时|小時))?前(?:在线|在線|上線)', text))


def joined_neighbours(before, after, key):
    """If an acceptance offsets the counter, prove the target's two neighbours closed the gap."""
    old = [r['key'] for r in before]
    new = [r['key'] for r in after]
    if key in new or key not in old[1:-1] or len(set(old)) != len(old) or len(set(new)) != len(new):
        return False
    i = old.index(key)
    left, right = old[i-1], old[i+1]
    if left not in new or right not in new or new.index(right) != new.index(left) + 1:
        return False
    j = new.index(left)
    return (all(98 <= before[k+1]['y'] - before[k]['y'] <= 110 for k in (i-1, i))
            and 98 <= after[j+1]['y'] - after[j]['y'] <= 110)


def supplement_rule(options):
    """Use the first tag actually written by the current task, or by standalone batch remarks."""
    setting = BatchRemarkFriendsTask.CFG_REMARK_ADD
    value = options.get(setting)
    if options.get(numbered.ENABLED) is True and options.get(numbered.TODAY, -1) == -1 and value is None:
        path = Path('configs') / 'BatchRemarkFriendsTask.json'
        if path.is_file():
            value = json.loads(path.read_text(encoding='utf-8-sig')).get(setting)
    return numbered.RemovalRule.read(options, value or '')


def editor_matches(task, row):
    mark = row.get('expected_mark')
    if mark is None:
        return row.get('blank') is True and task._read_editor({'has_remark': False}) == ''
    if numbered.row_mark(row) != mark:
        return False
    # A single wrong digit changes the removal order. Compare the list with two editor frames.
    for _ in range(2):
        task.sleep(.3)
        task.next_frame()
        if not task._in_editor() or numbered.parse_mark(task._read_editor({'has_remark': True})) != mark:
            return False
    return True


def recorded_anchor(plan, directory, now):
    """Only pin a boundary proved by this game day's completed, account-specific preview."""
    source = plan.get('source')
    if not isinstance(source, str) or not re.fullmatch(r'[0-9]{4}_[0-9]{8}_[0-9]{6}_[a-f0-9]{8}\.jsonl', source):
        return False
    try:
        with (directory / source).open(encoding='utf8') as stream:
            events = [json.loads(line) for line in stream if line.strip()]
        if not events or any(e.get('account_key') != plan['account_key'] for e in events):
            return False
        start, last = events[0], events[-1]
        marks = plan.get('numbered_marks', {})
        if (start.get('event') != 'start' or start.get('preview') is not True
                or last.get('count', start.get('count')) != plan['count'] or last.get('event') != 'preview'
                or last.get('anchor') != plan['anchor'] or last.get('keys') != plan['keys']
                or last.get('numbered_marks', {}) != marks or last.get('number_rule') != plan.get('number_rule')
                or game_day(datetime.fromisoformat(start['time'])) != game_day(now)):
            return False
        anchors = [e['row'] for e in events if e.get('event') == 'anchor']
        checked = {e['key']: (e['uid'], e.get('expected_mark')) for e in events
                   if e.get('event') == 'candidate_checked' and e.get('verified') is True}
        return (bool(anchors) and all(row['key'] == plan['anchor'] for row in anchors)
                and offline_day(anchors[0]['status'])
                and all(checked.get(k) == (plan['uids'][k], marks.get(k)) for k in plan['keys']))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


class RemovalTargetMismatch(RuntimeError):
    """No confirmation has been clicked. The profile dialog still needs cancelling."""


class FriendRemovalBase(FriendExchangeRemarkTask):
    """重捕和独立批量删除共用的列表、名片与删除确认操作。"""
    LIMIT = '单次最多删除'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        tw = self._app.locale.name() == 'zh_TW'
        self.default_config = {self.LIMIT: DEFAULT_REMOVALS}
        self.config_type = {self.LIMIT: {'min': 0, 'max': FRIEND_CAPACITY}}
        self.config_description = {
            self.LIMIT: ('設定目標空位數。填 25 時保留 75 人，期間有人加入就按即時人數補足空位。優先處理無備註好友，填 0 跳過。' if tw else
                         '设置目标空位数。填 25 时保留 75 人，期间有人加入就按实时人数补足空位。优先处理无备注好友，填 0 跳过。'),
        }
        numbered.configure(self, tw)

    def _words(self, roi):
        return ''.join(normalize_ui_text(b.name) for b in self.ocr(box=Box(*roi), log=False) if b.confidence >= .75)

    def _count_friends(self):
        text = ''.join(b.name for b in self.ocr(box=Box(34,59,124,39),log=False) if b.confidence >= .85).replace(' ','').replace('／','/')
        match = re.search(r'好友([0-9]{1,3})/' + str(FRIEND_CAPACITY) + r'(?![0-9])', text)
        if not match or int(match[1]) > FRIEND_CAPACITY:
            raise RuntimeError('好友總數不明')
        return int(match[1])

    def _sort_label(self):
        return self._words((33,640,235,43))

    def _by_added(self, text):
        labels = ('添加好友时间', '添加好友時間', '新增好友時間', '加入好友時間')
        field = text.removesuffix('降序').removesuffix('升序')
        return any(x in text for x in labels) or bool(match_label(field, labels))

    def _sort_newest(self, *, on_list=False):
        if not on_list and not self.enter_friend_page('list'):
            raise RuntimeError('請先進入好友列表')
        self.next_frame()
        if not self._by_added(self._sort_label()):
            self.click(158,662,after_sleep=.5)
            self.next_frame()
            if not self._by_added(self._words((32,583,238,57))):
                raise RuntimeError('未找到添加好友時間')
            self.click(100,612,after_sleep=1)
            self.next_frame()
        label = self._sort_label()
        if self._by_added(label) and '升序' in label:
            self.click(238,660,after_sleep=1)
            self.next_frame()
        self._guard_sort()

    def _guard_sort(self):
        label = self._sort_label()
        if not self._by_added(label) or '降序' not in label:
            raise RuntimeError('未確認添加時間降序')

    def _page(self):
        self.next_frame()
        self._guard_sort()
        frame = self.frame
        rows = []
        for y in vision.friend_centers(frame):
            name = frame[y-39:y-14, 138:173, :3]
            yellow_pixels = cv2.countNonZero(cv2.inRange(name, (0, 140, 175), (95, 255, 255)))
            yellow = yellow_pixels >= 6
            if yellow and self._number_rule:
                # UI text cleanup strips punctuation, so keep raw names and remarks here.
                words = self.ocr(box=Box(134, y-43, 405, 32), log=False)
                label = ''.join(b.name.strip() for b in sorted(words, key=lambda b: b.x) if b.confidence >= .8)
            else:
                label = self._words((134, y-43, 405, 32))
            match = IDENTITY.search(label)
            if not match:
                continue
            key = match[1].replace('＃', '#')
            # The offline badge is only needed while looking for an unpinned boundary.
            badge = '' if getattr(self, '_skip_badges', False) is True else self._words((153, y+12, 191, 27))
            # The rank badge can leak into the OCR text. A narrower crop must agree
            # with both the original full key and any observed numbered prefix.
            mark = numbered.parse_mark(label[:3]) if yellow and self._number_rule else None
            retry = (not yellow and label != key) or (mark and not numbered.label_mark(label, key))
            if retry and (roi := vision.name_box(frame, y)):
                words = self.ocr(box=Box(*roi), log=False, frame_processor=lambda image: cv2.resize(
                    image, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC))
                narrow = ''.join(b.name.strip() for b in sorted(words, key=lambda b: b.x)
                                 if b.confidence >= .85).replace('＃', '#')
                if (not yellow and narrow == key) or (mark and numbered.label_mark(narrow, key) == mark):
                    label = narrow
            blank = (yellow_pixels == 0 and label.replace('＃', '#') == key and re.fullmatch(r'[^#]+#[0-9]{4}', key) is not None)
            rows.append(dict(key=key, label=label, y=y, x=90, blank=blank, status=badge, yellow=yellow))
        return rows

    def _guard_supplement(self, mark):
        if (not self._number_rule or self._number_rule.age(mark) is None or supplement_rule(self.config) != self._number_rule
                or game_day(datetime.now()) != self._day):
            raise RuntimeError('當日序號、補刪設定或遊戲日已變動')

    def _supplement_candidates(self, anchor, exclude_keys, exclude_uids):
        """Rank the entire scanned tail, then relocate candidates by name before reading the profile."""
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
            uid = self._verified_removal_uid(row)
            if not uid or not re.fullmatch('[0-9]{10}', uid) or uid in self._protected or uid in exclude_uids:
                self._audit('supplement_skipped', key=key, reason='protected_or_unconfirmed')
                continue
            self._audit('supplement_candidate', key=key, uid=uid, mark=mark, age=age)
            yield dict(row, uid=uid)

    def _verified_removal_uid(self, row):
        key = row['key']
        self._check_owner()
        self._open_card(row, False)
        identity, uid = self._wait_profile_identity([key])
        verified = (identity == key and uid and uid_consensus(self._last_uid_samples) == uid)
        if verified:
            if self._open_editor(uid):
                verified = editor_matches(self, row)
            else:
                # Only dismiss a positively identified profile menu. Never retry
                # its action or approve this candidate after a failed UID check.
                self.next_frame()
                if not safe_remark_menu_item(self.ocr(box=Box(182, 270, 246, 175), log=False)):
                    raise RuntimeError('無法唯讀核對備註')
                verified = False
            self.send_key('esc')
            if not self._wait_for(self._in_profile, timeout=5):
                raise RuntimeError('未返回好友名片')
        self.sleep(.7)
        self.next_frame()
        if not self._in_profile():
            raise RuntimeError('名片未就緒')
        self.click(1232,26,down_time=.1,after_sleep=.9)
        if not self._wait_for(self._on_friend_page,timeout=5):
            raise RuntimeError('未返回好友列表')
        self._guard_sort()
        self._audit('candidate_checked', key=key, uid=uid, verified=bool(verified), expected_mark=row.get('expected_mark'))
        return uid if verified else None

    def _scan(self, limit, anchor_key=None, wanted=None, verify=False, *, pinned=False, expected_mark=None,
              preview_maximum=None):
        if limit <= 0 or wanted == set():
            return None, []
        self._skip_badges = bool(pinned and anchor_key)
        self._sort_newest()
        # Reuse a surviving neighbour below the checked boundary, never its old coordinates.
        # Numbered targets can be out of order. Resume only if the next target itself is visible.
        resume = getattr(self, '_batch_neighbors', set()) if pinned and wanted else set()
        if expected_mark is not None:
            resume = resume.intersection(wanted or ())
        self._batch_neighbors = set()
        first = self._page() if resume else []
        positions = [i for i, row in enumerate(first) if row['key'] in resume]
        anchor = None
        if positions:
            anchor = anchor_key
            first = first[positions[0]:]
            self._audit('resume_page', first=first[0]['key'], anchor=anchor)
        else:
            first = []
            # Switching direction twice resets the virtualized list without overscroll.
            self.click(236,660,after_sleep=.8)
            self.next_frame()
            label = self._sort_label()
            if not self._by_added(label) or '升序' not in label:
                raise RuntimeError('無法確認排序方向')
            self.click(236,660,after_sleep=1)
            self.next_frame()
            self._guard_sort()
        seen, picks = set(), []
        previous = None
        still = 0
        for page in range(160):
            rows = first if page == 0 and first else self._page()
            keys = [r['key'] for r in rows]
            if not keys or (previous and not set(previous).intersection(keys)):
                # Re-read a settled frame without another scroll. Never use a
                # discontinuous page to extend the preview or locate a target.
                self.sleep(.65)
                rows = self._page()
                keys = [r['key'] for r in rows]
                if not keys:
                    raise RuntimeError('好友行識別失敗')
                if previous and not set(previous).intersection(keys):
                    raise RuntimeError('列表跳頁，停止篩選')
            still = still+1 if previous==keys else 0
            self._audit('scan_page', page=page, rows=rows)
            if still >= 2:
                if verify:
                    self._preview_coverage = len(seen)
                break
            for row in rows:
                key = row['key']
                if key in seen:
                    continue
                seen.add(key)
                if anchor is None:
                    if ((anchor_key and key == anchor_key and pinned)
                            or (offline_day(row['status']) and (not anchor_key or key == anchor_key))):
                        anchor = key
                        self._skip_badges = True
                        self._audit('anchor', row=row, pinned=pinned)
                    continue
                if key in self._protect_keys or (wanted is not None and key not in wanted):
                    continue
                if expected_mark is not None:
                    if numbered.row_mark(row) != expected_mark:
                        if wanted == {key}:
                            return anchor, []
                        continue
                    row = dict(row, expected_mark=expected_mark)
                elif not row['blank']:
                    if verify and self._number_rule and (mark := numbered.row_mark(row)):
                        self._numbered_pool[key] = mark
                    continue
                if verify:
                    uid = self._verified_removal_uid(row)
                    if uid in self._protected:
                        self._audit('skip_prior_exchange', key=key, uid=uid)
                        continue
                    if not uid:
                        self._unverified_blank = True
                        continue
                    if any(p['uid'] == uid for p in picks):
                        continue
                    row = dict(row, uid=uid)
                picks.append(row)
                if verify and preview_maximum is not None and len(picks) >= limit and limit < preview_maximum:
                    # A new head entry can open another slot during a long profile check.
                    # Continue with ordinary rows from this position before considering marks.
                    limit = removal_limit(self._stable_list_count(), preview_maximum)
                if len(picks) >= limit:
                    if pinned:
                        index = keys.index(key)
                        self._batch_neighbors = set(keys[index + 1:])
                        # At the bottom of a viewport the preceding row can also
                        # locate us, provided it is at or below the verified anchor.
                        if not self._batch_neighbors and index and (anchor not in keys or keys.index(anchor) < index):
                            self._batch_neighbors.add(keys[index - 1])
                    return anchor, picks
            previous = keys
            # Two wheel notches can move all readable rows off a 720p page.
            self.scroll_relative(.55, .55, -1)
            self.sleep(.85)
        return anchor,picks

    def _stable_list_count(self):
        previous = None
        for _ in range(8):
            self.next_frame()
            if not self._on_friend_page():
                previous = None
            else:
                try:
                    current = self._count_friends()
                except RuntimeError:
                    previous = None
                else:
                    if previous == current:
                        return current
                    previous = current
            self.sleep(.4)
        raise RuntimeError('未能連續確認好友總數')

    def _guard_removal(self, maximum, count):
        if self.config.get(self.LIMIT) != maximum or not removal_limit(count, maximum):
            raise RuntimeError('單次移除數量已變動')

    def _remove_one(self, row, expected_count):
        maximum = self.config.get(self.LIMIT, DEFAULT_REMOVALS)
        self._check_owner()
        current = self._count_friends()
        if current > expected_count:
            current = self._stable_list_count()
            self._audit('head_insert', previous=expected_count, current=current)
        if current < expected_count:
            raise RuntimeError('好友總數意外減少')
        expected_count = current
        key, mark = row['key'], row.get('expected_mark')
        if mark is not None:
            self._guard_supplement(mark)
        page = self._page()
        found = [r for r in page if r['key'] == key]
        if len(found) != 1 or not (found[0]['blank'] if mark is None else numbered.row_mark(found[0]) == mark):
            raise RuntimeError('好友行或備註已變動')
        # An audited, same-day preview already verified the UID and empty editor.
        # The list path checks the full name, live colour and confirmation target.
        menu = getattr(self, '_menu_approved', None)
        if mark is None and isinstance(menu, dict) and menu.get(key) == row.get('uid') and row.get('uid'):
            if key in self._protect_keys or row['uid'] in self._protected or found[0].get('yellow') is not False:
                raise RuntimeError('名單保護或備註狀態已變動')
            self._guard_removal(maximum, expected_count)
            self._open_list_removal(found[0])
            return FriendRemovalBase._finish_removal(self, page, key, row['uid'], None, maximum, expected_count, True)
        self._open_card(found[0],False)
        identity,uid = self._wait_profile_identity([key])
        if identity!=key or not uid or row.get('uid') != uid or uid_consensus(self._last_uid_samples)!=uid:
            raise RuntimeError('好友身份不明')
        if not self._open_editor(uid) or not editor_matches(self, row):
            raise RuntimeError('未確認預期備註')
        self.send_key('esc')
        if not self._wait_for(self._in_profile,timeout=4):
            raise RuntimeError('未返回名片')
        if self._wait_profile_identity([key])!=(key,uid):
            raise RuntimeError('好友 UID 不一致')
        self._check_owner()
        self.click(197,278,down_time=.1,after_sleep=.8)
        self.next_frame()
        words = self.ocr(box=Box(170,260,266,218),log=False)
        remark = safe_remark_menu_item(words)
        remove = [b for b in words if b.confidence>=.93 and normalize_ui_text(b.name) in REMOVE_ACTIONS]
        if not remark or len(remove)!=1 or not 24<=remove[0].y-remark.y<=45:
            raise RuntimeError('移除好友選單不明')
        self.click(remove[0],after_sleep=.8)
        return FriendRemovalBase._finish_removal(self, page, key, uid, mark, maximum, expected_count, False)

    def _open_list_removal(self, row):
        self.click(row['x'], row['y'], down_time=.12, after_sleep=.5)
        self.next_frame()
        words = self.ocr(box=avatar_menu_box(self.frame, row['y']), log=False)
        actions = [b for b in words if b.confidence >= .90 and normalize_ui_text(b.name) in REMOVE_ACTIONS
                   and 130 <= b.x <= 250 and abs(b.y + b.height / 2 - row['y']) <= 200]
        if len(actions) != 1:
            raise RuntimeError('好友列表移除選單不明')
        self.click(actions[0], down_time=.12, after_sleep=.65)

    def _list_dialog_matches(self, key):
        # Full-frame OCR sometimes joins the question and Latin digits. Read
        # the two lines separately, still requiring the complete name and tag.
        for scale in (1, 2):
            self.next_frame()
            title = self._words((400, 324, 480, 37))
            if title not in ('是否确认移除该好友', '是否確認移除該好友', '是否確定移除該好友'):
                return False
            words = self.ocr(box=Box(430, 360, 420, 30), log=False,
                             frame_processor=lambda image, n=scale: cv2.resize(
                                 image, None, fx=n, fy=n, interpolation=cv2.INTER_CUBIC))
            if not words or any(b.confidence < .9 for b in words):
                return False
            label = ''.join(''.join(b.name.split()) for b in sorted(words, key=lambda b: b.x))
            if label.replace('＃', '#') != key:
                return False
        return True

    def _finish_removal(self, page, key, uid, mark, maximum, expected_count, from_list):
        self.next_frame()
        text = self._words((320, 185, 640, 245)).replace('＃', '#')
        button = self._confirm_button()
        # Match the entire target after the question, never a nickname suffix or a bare remark.
        question = re.search(r'(?:移除|删除|刪除)(?:该|該)?好友([^#]+#[0-9]{4}[）)]?)$', text)
        target = question[1] if question and text.count('#') == 1 else None
        if button and from_list and mark is None and target != key and self._list_dialog_matches(key) is True:
            target = key
            button = self._confirm_button()
            self._audit('dialog_rechecked', source='list')
        if not button or (target != key and (mark is None or numbered.label_mark(target, key) != mark)):
            raise RemovalTargetMismatch('移除確認框與目標不符，未確認')
        self._check_owner()
        self._guard_removal(maximum, expected_count)
        if mark is not None:
            self._guard_supplement(mark)
        self._audit('confirm_remove', key=key, uid=uid, count=expected_count, expected_mark=mark,
                    source='list' if from_list else 'profile')
        self.click(button, after_sleep=.65 if from_list else 1.8)
        self.next_frame()
        if not from_list and self._in_profile():
            self.send_key('esc')
            self.sleep(1)
        if not self._wait_for(self._on_friend_page,timeout=10):
            raise RuntimeError('未返回好友列表，停止且不重複確認')
        for _ in range(5):
            if self._count_friends() == expected_count - 1:
                self._audit('removed', key=key, uid=uid, count=expected_count-1)
                return expected_count - 1
            self.sleep(.7)
            self.next_frame()
        latest = self._stable_list_count()
        if latest >= expected_count:
            # Acceptances can offset the decrement while the profile closes.
            # Returning from a profile may also reset the viewport to the top.
            if not self._recheck_neighbours(page, key):
                raise RuntimeError('未能核對移除結果，停止且不重複確認')
            self._check_owner()
            latest = self._stable_list_count()
        if latest < expected_count - 1:
            raise RuntimeError('好友總數意外減少')
        self._audit('removed', key=key, uid=uid, count=latest, arrivals=latest - expected_count + 1)
        return latest

    def _recheck_neighbours(self, before, key):
        """Only observe. Require the same gap closure on two fresh frames."""
        if key not in [row['key'] for row in before[1:-1]]:
            return False
        previous = None
        for page in range(FRIEND_CAPACITY):
            self._check_owner()
            if not self._on_friend_page():
                return False
            rows = self._page()
            keys = [row['key'] for row in rows]
            if not keys or key in keys or keys == previous:
                return False
            if joined_neighbours(before, rows, key):
                self.sleep(.35)
                if joined_neighbours(before, self._page(), key):
                    self._audit('neighbours_rechecked', page=page)
                    return True
                return False
            previous = keys
            self.scroll_relative(.55, .55, -1)
            self.sleep(.85)
        return False


class BatchRemoveFriendsTask(FriendRemovalBase):
    PREVIEW = '仅预览'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        tw = self._app.locale.name() == 'zh_TW'
        self.name = '批量移除好友' if tw else '批量删除好友'
        self.description = ('依添加時間降序，先篩選離線一天錨點之後的無備註好友。執行前請先預覽。' if tw else
                            '按添加时间降序，先筛选离线一天锚点之后的无备注好友。执行前请先预览。')
        self.default_config = {self.LIMIT: self.default_config[self.LIMIT], self.PREVIEW: True, **self.default_config}
        self.config_description[self.PREVIEW] = (
            '只處理預覽名單。當日沿用預覽分界，逐人核對 UID 和備註。啟用補刪後請重新預覽。' if tw else
            '只处理预览名单。当日沿用预览分界，逐人核对 UID 和备注。启用补删后请重新预览。')

    def _remark_menu_item(self):
        item = super()._remark_menu_item()
        if item:
            return item
        # A click can be lost during card loading. Retry the menu opener once
        # only when the uncovered profile stats are visible. Never retry removal.
        self.sleep(.45)
        self.next_frame()
        if not self._in_profile():
            return False
        labels = self._words((182, 298, 196, 55))
        if not any(x in labels for x in ('权限等阶', '權限等階', '探索等级', '探索等級')):
            return False
        self._check_owner()
        self._audit('profile_menu_retry')
        return super()._remark_menu_item()

    def _profile_name(self, expected=None):
        identity = super()._profile_name(expected)
        keys = [expected] if isinstance(expected, str) else list(expected or ())
        if len(keys) != 1 or identity in keys or not re.fullmatch(r'[^#]+#[0-9]{4}', keys[0]):
            return identity
        # At 720p the adjacent badge can make OCR drop a tag digit. Never
        # override a conflicting complete identity. Require two exact crops.
        if any(re.fullmatch(r'[^#]+#[0-9]{4}', item.get('identity') or '') for item in self._last_identity_samples):
            return identity
        wide = self.ocr(box=Box(294, 153, 218, 34), log=False)
        if len(wide) != 1 or wide[0].confidence < .85:
            return identity
        line = ''.join(wide[0].name.split()).replace('＃', '#')
        if not re.fullmatch(re.escape(keys[0]) + r'[^#0-9]{0,3}', line):
            return identity
        narrow = self.ocr(box=Box(294, 157, 133, 29), log=False, frame_processor=lambda image:
                          cv2.resize(image, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC))
        if (len(narrow) != 1 or narrow[0].confidence < .9
                or ''.join(narrow[0].name.split()).replace('＃', '#') != keys[0]):
            return identity
        self._last_identity_samples.append(dict(mode='profile_row', identity=keys[0],
                                                text=narrow[0].name, confidence=round(narrow[0].confidence, 3)))
        return keys[0]

    def _wait_profile_identity(self, expected=None):
        # The profile marker may appear during the transition. A single frame
        # can give the same wrong digit at every scale. Require two fresh reads.
        previous = None
        for _ in range(4):
            self.next_frame()
            identity, uid = self._profile_identity(expected) if self._in_profile() else (None, None)
            if (identity and (not expected or identity in expected) and uid
                    and re.fullmatch('[0-9]{10}', uid) and uid_consensus(self._last_uid_samples) == uid):
                if previous == (identity, uid):
                    return identity, uid
                previous = (identity, uid)
            else:
                previous = None
            self.sleep(.35)
        return None, None

    def _guard_removal(self, maximum, count):
        if self.config.get(self.PREVIEW, True) is not False:
            raise RuntimeError('移除模式已變動')
        if game_day(datetime.now()) != self._day:
            raise RuntimeError('遊戲日已變更，請重新預覽')
        super()._guard_removal(maximum, count)

    def run(self):
        if self.config.get(self.PREVIEW, True) is not False:
            return self._run_batch()
        # A new arrival can consume a space after the original preview was made.
        # Only extend a completed verified batch, always via a fresh read-only preview.
        excluded = {}
        context = None
        while True:
            receipts = self._run_batch(context=context, excluded=excluded)
            if not receipts:
                return
            if set(receipts) & excluded.keys() or set(receipts.values()) & set(excluded.values()):
                raise RuntimeError('重複的移除回執')
            excluded.update(receipts)
            context = (self._owner, self._day, self.config[self.LIMIT], self._number_rule)
            plan = self._run_batch(context=context, excluded=excluded, refresh=True)
            if not plan['keys']:
                return
            if not recorded_anchor(plan, self._audit_path.parent, datetime.now()):
                raise RuntimeError('未核實補充預覽')

    def _run_batch(self, *, context=None, excluded=None, refresh=False):
        if (self.screen_width,self.screen_height)!=(1280,720):
            raise RuntimeError('請使用 1280×720')
        maximum = self.config.get(self.LIMIT, DEFAULT_REMOVALS)
        keep = removal_target(maximum)
        preview = self.config.get(self.PREVIEW, True) is not False
        if context and (preview or maximum != context[2] or game_day(datetime.now()) != context[1]):
            raise RuntimeError('遊戲日或移除設定已變動')
        preview = preview or refresh
        if not maximum and not preview:
            self.log_info('已關閉批量移除。')
            return
        self._visit_templates = {}
        self._day = game_day(datetime.now())
        self._numbered_pool = {}
        if not self.enter_friend_page('list'):
            raise RuntimeError('請先進入好友列表')
        self._begin_account_log(Path('logs/friend_remove'))
        count = initial_removal_count(self, maximum)
        limit = removal_limit(count, maximum)
        self._number_rule = supplement_rule(self.config) if limit else None
        if context and (self._owner != context[0] or (limit and self._number_rule != context[3])):
            raise RuntimeError('帳號或補刪規則已變動')
        if limit:
            self._protect_keys, self._protected = known_participants(self._audit_path.parents[3], self._owner)
            if excluded:
                self._protect_keys.update(excluded)
                self._protected.update(excluded.values())
        path = self._audit_path.parent/'preview.json'
        self._audit('start',count=count,keep=keep,limit=limit,preview=preview)
        if preview:
            path.write_text(json.dumps({'pending':self._audit_path.name}), encoding='utf8')
            self._preview_coverage = 0
            self._unverified_blank = False
            anchor, rows = self._scan(limit, verify=True, preview_maximum=maximum) if limit else (None, [])
            self._check_owner()
            current = self._count_friends() if limit else count
            if current != count:
                current = self._stable_list_count()
                self._audit('count_rebased', previous=count, current=current, removed=0,
                            limit=removal_limit(current, maximum))
            # Only the original roster needs to be covered. Later arrivals are above the anchor.
            if self._number_rule and anchor and self._numbered_pool and len(rows) < removal_limit(current, maximum):
                if self._preview_coverage < count or self._unverified_blank:
                    self._audit('supplement_skipped', reason='incomplete_scan', covered=self._preview_coverage, count=count)
                    self.log_warning('原名單尚未核對完整，僅保留已核對的無備註候選。')
                else:
                    used = {r['uid'] for r in rows}
                    for row in self._supplement_candidates(anchor, {r['key'] for r in rows}, used):
                        rows.append(row)
                        used.add(row['uid'])
                        if len(rows) >= maximum:
                            break
                        if len(rows) >= removal_limit(current, maximum):
                            current = self._stable_list_count()
                            if len(rows) >= removal_limit(current, maximum):
                                break
                    self._check_owner()
                    current = self._stable_list_count()
            limit = removal_limit(current, maximum)
            rows = rows[:limit]
            marks = {r['key']: r['expected_mark'] for r in rows if r.get('expected_mark')}
            if game_day(datetime.now()) != self._day:
                raise RuntimeError('遊戲日已變更，請重新預覽')
            plan = dict(**self._owner, game_day=self._day.isoformat(), count=current, keep=keep, limit=limit,
                        anchor=anchor, keys=[r['key'] for r in rows],
                        uids={r['key']: r['uid'] for r in rows}, source=self._audit_path.name, numbered_marks=marks,
                        number_rule=self._number_rule.settings() if self._number_rule else None)
            self._audit('preview', anchor=anchor, keys=plan['keys'], count=current, numbered_marks=marks, number_rule=plan['number_rule'])
            path.write_text(json.dumps(plan,ensure_ascii=False,indent=2),encoding='utf8')
            self.log_info(f"預覽 {len(rows)} 人，未刪除。{plan['keys']}")
            return plan
        if not limit:
            self._audit('finished', remaining=count)
            return
        plan = json.loads(path.read_text(encoding='utf8')) if path.is_file() else {}
        # An expired preview must not fall back to a new scan of yesterday's unmarked UIDs.
        if plan.get('game_day') != self._day.isoformat() or game_day(datetime.now()) != self._day:
            raise RuntimeError('預覽不是當前遊戲日的名單，請重新預覽')
        if (plan.get('account_key') != self._owner['account_key'] or type(plan.get('count')) is not int
                or not 0 <= plan['count'] <= FRIEND_CAPACITY or not plan.get('anchor') or not plan.get('uids')
                or not plan.get('keys') or set(plan['keys']) != set(plan['uids'])
                or len(set(plan['uids'].values())) != len(plan['keys']) or plan['anchor'] in plan['keys']):
            raise RuntimeError('請重新預覽')
        if any(not re.fullmatch(r'[^#]+#[0-9]{4}', k) or not re.fullmatch(r'[0-9]{10}', plan['uids'][k])
               for k in plan['keys']):
            raise RuntimeError('預覽身份資料不完整')
        approved = {key for key in plan['keys'] if key not in self._protect_keys and plan['uids'][key] not in self._protected}
        anchor_key = plan['anchor']
        pinned = recorded_anchor(plan, path.parent, datetime.now())
        if context and (not pinned or plan.get('keep') != keep):
            raise RuntimeError('補充預覽已變動')
        marks = plan.get('numbered_marks', {})
        if not isinstance(marks, dict) or not set(marks) <= set(plan['keys']):
            raise RuntimeError('預覽備註資料不完整')
        wanted = approved.difference(marks)
        ranked = []
        if self._number_rule and pinned and plan.get('number_rule') == self._number_rule.settings():
            ranked = self._number_rule.rank({k: marks[k] for k in plan['keys'] if k in approved and k in marks})
        elif self._number_rule or marks:
            self._audit('supplement_skipped', reason='preview_settings_or_day_changed')
            self.log_warning('序號補刪未啟用或與預覽不符，只處理無備註名單。')
        self._menu_approved = {key: plan['uids'][key] for key in wanted} if pinned else {}
        self._batch_neighbors = set()
        self._audit('preview_rechecked', previous=plan['count'], current=count, anchor=anchor_key,
                    pinned=pinned, eligible=len(wanted), supplement_eligible=len(ranked), source=plan.get('source'))
        # Check each profile and its expected remark immediately before removal. A new
        # acceptance changes the remaining quota, never the set of approved UIDs.
        removed = supplement_removed = 0
        while (wanted or ranked) and removal_limit(count, maximum, removed=removed):
            mark = None
            if wanted:
                allowed = wanted.copy()
                anchor, rows = self._scan(1, anchor_key, allowed, pinned=pinned)
                if not rows:
                    self._audit('scan_exhausted', anchor=anchor, outstanding=len(wanted))
                    # A missing ordinary candidate is not proof that the blank pool is exhausted.
                    break
            else:
                key, mark, age = ranked.pop(0)
                self._guard_supplement(mark)
                allowed = {key}
                anchor, rows = self._scan(1, anchor_key, allowed, pinned=True, expected_mark=mark)
                if not rows:
                    self._audit('supplement_skipped', key=key, reason='row_changed')
                    continue
                self._audit('supplement_recheck', key=key, mark=mark, age=age)
            row = rows[0]
            key = row['key']
            if (anchor != anchor_key or key not in allowed or key == anchor_key
                    or row.get('expected_mark') != mark or not (row.get('blank') if not mark else numbered.row_mark(row) == mark)
                    or row.get('uid', plan['uids'][key]) != plan['uids'][key]):
                raise RuntimeError('好友名單或設定已變動')
            self._check_owner()
            current = self._stable_list_count()
            if self.config.get(self.PREVIEW, True) is not False or self.config.get(self.LIMIT) != maximum:
                raise RuntimeError('移除設定已變動')
            if current != count:
                self._audit('count_rebased', previous=count, current=current, removed=removed,
                            limit=removal_limit(current, maximum, removed=removed))
                count = current
            if not removal_limit(count, maximum, removed=removed):
                break
            after = self._remove_one(dict(row, uid=plan['uids'][key]), count)
            wanted.discard(key)
            removed += 1
            supplement_removed += int(mark is not None)
            count = after
            self.info_set('已移除', removed)
            self.info_set('好友', f'{count}/{FRIEND_CAPACITY}')
            if count == keep and (wanted or ranked):
                count = self._stable_list_count()
        self._check_owner()
        remaining = self._stable_list_count()
        self._audit('finished', remaining=remaining, removed=removed, supplement_removed=supplement_removed, keep=keep, reached=remaining <= keep)
        self.info_set('好友', f'{remaining}/{FRIEND_CAPACITY}')
        if remaining > keep:
            # Continue only when every identity in a full, unchanged plan was removed.
            # Partial scans, protected or changed rows and exhausted lists stop here.
            if (pinned and plan.get('keep') == keep and removed == len(plan['keys']) == plan['count'] - keep
                    and self.config.get(self.PREVIEW) is False and self.config.get(self.LIMIT) == maximum
                    and plan.get('number_rule') == (self._number_rule.settings() if self._number_rule else None)):
                return plan['uids']
            self.log_warning(f'剩餘 {remaining} 人，距目標尚差 {remaining-keep} 人，已無可核對的預覽候選。')

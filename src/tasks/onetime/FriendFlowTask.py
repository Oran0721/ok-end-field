"""好友全流程。独立配置和当轮名单，使用同一任务上下文完成三个阶段。"""
import json
import re
import uuid
from collections import Counter
from datetime import datetime
from pathlib import Path

import cv2
from ok import Box, TaskDisabledException

from src.core.ocr_match import match_label
from src.tasks.onetime.BatchAddFriendsProfile import ADD_FRIEND_TEXTS, FULL_TOAST_TEXTS, SENT_TOAST_TEXTS
from src.tasks.onetime.BatchAddFriendsTask import BatchAddFriendsTask
from src.tasks.onetime.BatchRemarkFriendsTask import BatchRemarkFriendsTask
from src.tasks.onetime.BatchRemoveFriendsTask import FRIEND_CAPACITY, FriendRemovalBase, editor_matches, offline_day, supplement_rule
from src.tasks.onetime.friend_flow_removal import FlowRemovalMixin
from src.tasks.onetime import friend_flow_vision as vision, friend_name_ocr as name_ocr
from src.tasks.onetime.ExchangeRemarkFriendsTask import OwnerReadError, ExchangeRemarkFriendsTask as Audit, normalize_ui_text, uid_consensus
from src.tasks.onetime.FriendExchangeRemarkTask import confirmed_visits, game_day
from src.tasks.onetime.VisitorExchangeAuditTask import VisitorExchangeAuditTask, VisitorTraversalError, safe_remark_menu_item
from src.tasks.onetime.exchange_grid import scrollbar_at_bottom
from src.tasks.onetime.visitor_grid import (detect_disconnected_visitor_rows, unexplained_visitor_row_gaps,
                                            visitor_scrollbar)


def _complete_list_identity(label):
    """Never interpret a prefix of a longer tag or a fragment as a full identity."""
    value = ''.join((label or '').split()).replace('＃', '#')
    if value.count('#') != 1:
        return None
    match = re.search(r'([^#()（）\[\]【】]+#[0-9]{4,6})[)）\]】]?$', value)
    return match[1] if match else None


def _initial_settings(task):
    path = Path('configs') / (task.__name__ + '.json')
    if path.is_file():
        values = json.loads(path.read_text(encoding='utf-8-sig'))
        if isinstance(values, dict):
            return values
    return {}


class RequestReceiptMissing(RuntimeError):
    """The request was clicked once but the brief result toast was not read."""


class ProfileChangedBeforeRequest(RuntimeError):
    """The request button was not clicked because the profile could not be rechecked."""


class FriendFlowTask(FlowRemovalMixin, FriendRemovalBase, BatchAddFriendsTask):
    CLUE = '线索交流页'
    TODAY = '今日访客'
    YESTERDAY = '昨日访客'
    CFG_MAX_COUNT = BatchAddFriendsTask.CFG_MAX_COUNT
    CFG_REMARK_ADD = BatchRemarkFriendsTask.CFG_REMARK_ADD
    CFG_REMARK_UPDATE = BatchRemarkFriendsTask.CFG_REMARK_UPDATE

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        tw = self._app.locale.name() == 'zh_TW'
        self.name = '重捕'
        self.description = ('啟動後會依設定直接寫入備註、移除好友並發送好友申請。' if tw else
                            '启动后会按设置直接写入备注、删除好友并发送好友申请。')
        remarks = _initial_settings(BatchRemarkFriendsTask)
        add = _initial_settings(BatchAddFriendsTask)
        self.default_config = {
            self.CLUE: True, self.TODAY: True, self.YESTERDAY: False,
            self.CFG_REMARK_ADD: remarks.get(self.CFG_REMARK_ADD, ''),
            self.CFG_REMARK_UPDATE: remarks.get(self.CFG_REMARK_UPDATE, ''),
            **self.default_config,
            self.CFG_MAX_COUNT: add.get(self.CFG_MAX_COUNT, 20),
            self.CFG_MAX_ATTEMPTS: add.get(self.CFG_MAX_ATTEMPTS, self.DEFAULT_PROFILE_ATTEMPTS),
            self.CFG_AUTHORITY_MIN: add.get(self.CFG_AUTHORITY_MIN, 0),
            self.CFG_AUTHORITY_MAX: add.get(self.CFG_AUTHORITY_MAX, 60),
            self.CFG_VALLEY_MIN: add.get(self.CFG_VALLEY_MIN, 0),
            self.CFG_VALLEY_MAX: add.get(self.CFG_VALLEY_MAX, 99),
            self.CFG_WULING_MIN: add.get(self.CFG_WULING_MIN, 0),
            self.CFG_WULING_MAX: add.get(self.CFG_WULING_MAX, 99),
            self.CFG_REQUIRE_WAR_ECHO: add.get(self.CFG_REQUIRE_WAR_ECHO, False),
        }
        self._configure_profile_attempts()
        self.config_type.update({k: {'min': 0, 'max': n} for n, keys in (
            (200, (self.CFG_MAX_COUNT,)),
            (60, (self.CFG_AUTHORITY_MIN, self.CFG_AUTHORITY_MAX)),
            (99, (self.CFG_VALLEY_MIN, self.CFG_VALLEY_MAX, self.CFG_WULING_MIN, self.CFG_WULING_MAX)),
        ) for k in keys})
        self.config_description[self.CFG_MAX_COUNT] = ('本輪最多發送幾份好友申請。填 0 跳過添加。' if tw else
                                                       '本轮最多发送几份好友申请。填 0 跳过添加。')

    def _owner_uid(self):
        if (self.screen_width, self.screen_height) != (1280, 720):
            raise RuntimeError('帳號辨識需要 1280×720')
        for _ in range(3):
            self.next_frame()
            votes = Counter()
            for scale in (3, 4, 5, 6):
                words = self.ocr(box=Box(0, 683, 270, 37), log=False,
                                 frame_processor=lambda image, n=scale: cv2.resize(
                                     image, None, fx=n, fy=n, interpolation=cv2.INTER_CUBIC))
                values = {re.sub(r'\D', '', str(b.name)) for b in words if b.confidence >= .85}
                values = {value for value in values if re.fullmatch(r'[0-9]{10}', value)}
                if len(values) == 1:
                    votes.update(values)
            if len(votes) == 1 and next(iter(votes.values())) >= 3:
                return next(iter(votes))
            self.sleep(.25)
        raise OwnerReadError('未確認目前玩家帳號，已停止')

    def _window_identity(self):
        import win32gui
        import win32process
        hwnd = self.hwnd.hwnd
        if not hwnd or not win32gui.IsWindow(hwnd):
            raise RuntimeError('游戏窗口已断开')
        return hwnd, win32process.GetWindowThreadProcessId(hwnd)[1]

    def _begin_account_log(self, folder):
        # The owner's UID is useful for cross-run logs, not for determining
        # which friend to process. An unreadable UID gets an isolated run scope.
        try:
            owner = self._owner_fields(self._owner_uid())
        except OwnerReadError:
            owner = dict(account_tail='session', account_key=uuid.uuid4().hex)
        self._owner = owner
        directory = folder / owner['account_tail'] / owner['account_key']
        directory.mkdir(parents=True, exist_ok=True)
        self._audit_path = directory / f"{owner['account_tail']}_{datetime.now():%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:8]}.jsonl"

    def _audit(self, event, **fields):
        ref = fields.get('uid')
        if isinstance(ref, str) and ref.startswith('name:'):
            fields['identity_ref'] = fields.pop('uid')
        return Audit._audit(self, event, **fields)

    def _stage(self, text):
        self._stage_name = text
        self.info_set(self.name, text)
        self._audit('stage', stage=text)

    def _capture_delay(self, tag):
        self.next_frame()
        name = f'friend_flow_{tag}_{datetime.now():%H%M%S_%f}'
        self.screenshot(name)
        title = self._route_words((10, 4, 350, 63))
        self._audit('slow_screen', name=name, title=title, stage=self._stage_name)

    def _stable(self, read, accept, tag, timeout=8):
        """Only act on two consecutive observations. Take a fresh look before retrying."""
        last = None
        for attempt, budget in enumerate((timeout, 5)):
            start = self.active_time()
            while self.active_time() - start < budget:
                self.sleep(.4)
                self.next_frame()
                value = read()
                if accept(value) and value == last:
                    return value
                last = value
            if attempt == 0:
                self._capture_delay(tag)
        return None

    def _wait_for(self, condition, timeout=5):
        if super()._wait_for(condition, timeout=max(8, timeout)):
            return True
        self._capture_delay('wait_' + condition.__name__.strip('_'))
        return super()._wait_for(condition, timeout=6)

    def _check_owner(self):
        if self._owner != self._flow_owner or game_day(datetime.now()) != self._day:
            raise RuntimeError('账号或游戏日改变，已停止好友全流程')
        if self._window_identity() != self._flow_window:
            raise RuntimeError('游戏窗口或进程已改变，停止好友全流程')

    def _screen(self):
        if (vision.ui_anchor(self.frame, 'settlement_title', (551, 101, 178, 50)) or
                match_label(self._words((475, 75, 325, 100)), ('情报交流结束', '情報交流結束'))):
            return 'settlement'
        if self._in_exchange():
            return 'progress'
        if self._marker('details_button', (770, 510, 254, 110)):
            return 'reception'
        exchange_action = self._words((674, 520, 344, 91))
        inactive = ('开展交流', '開展交流', '進行交流')
        if any(text in exchange_action for text in inactive) or match_label(exchange_action, inactive):
            return 'inactive'
        if self._words((18, 6, 168, 42)).endswith(('会客室', '會客室')):
            return 'room_loading'
        state = self._route_state()
        if state != 'unknown':
            return state
        tab = self._friend_tab()
        if tab:
            return tab
        return 'menu' if self._friend_menu_item() else 'unknown'

    def _back(self, state):
        for attempt in range(2):
            if state == 'settlement':
                # Try Back first. Only this exact results dialog may use its own OK.
                if attempt:
                    self._check_owner()
                    participants = ('参与好友', '參與好友')
                    title = self._words((518, 268, 244, 42))
                    if self._screen() != state or not (any(x in title for x in participants)
                                                       or match_label(title, participants)):
                        raise RuntimeError('交流结算页已变化')
                    buttons = [b for b in self.ocr(box=Box(520, 615, 245, 71), log=False)
                               if b.confidence >= .90 and normalize_ui_text(b.name) in ('确认', '確認')]
                    if len(buttons) != 1:
                        raise RuntimeError('未识别到交流结束页的确认按钮')
                    self.click(buttons[0], down_time=.15)
                else:
                    self.send_key('esc', down_time=.15)
            else:
                self.send_key('esc', down_time=.15)
            after = self._stable(self._screen, lambda s: s not in (state, 'unknown', 'room_loading'), 'back_' + state)
            self._audit('back', before=state, after=after, attempt=attempt + 1)
            if after:
                return after
            if self._screen() != state or state == 'unknown':
                break
        raise RuntimeError(f'返回后页面未确认，停止连续按键 ({state})')

    def _navigate(self, targets):
        state = self._stable(self._screen, lambda s: s not in ('unknown', 'room_loading'), 'navigation')
        for _ in range(10):
            if state in (None, 'unknown', 'room_loading'):
                self._check_owner()
                state = self._stable(self._screen, lambda s: s not in (None, 'unknown', 'room_loading'),
                                     'navigation_recheck', timeout=3)
                if not state:
                    raise RuntimeError('导航页面持续未确认，停止输入')
            if state in targets or state in ('world', 'prompt'):
                return state
            state = self._back(state)
        raise RuntimeError('未能回到帝江号或好友界面')

    def _exchange_entry(self):
        state = self._navigate({'rooms', 'inactive', 'progress', 'reception', 'settlement'})
        if state in ('world', 'prompt'):
            self.press_key('i', down_time=.15)
            state = self._stable(self._screen, lambda s: s == 'rooms', 'rooms')
            if state is None:
                # A dropped shortcut can leave the ship HUD unchanged. A late
                # transition must never receive another toggle.
                self._check_owner()
                current = self._screen()
                if current in ('world', 'prompt'):
                    self._audit('rooms_retry', state=current)
                    self.press_key('i', down_time=.2)
                    state = self._stable(self._screen, lambda s: s == 'rooms', 'rooms_retry')
                elif current == 'rooms':
                    state = current
        if state == 'rooms':
            roi = self._stable(lambda: vision.reception_label_box(self.frame), bool, 'reception_icon')
            if not roi:
                return 'room_not_found'
            rooms = [b for b in self.ocr(box=Box(*roi), log=False)
                     if b.confidence >= .8 and match_label(normalize_ui_text(b.name), ('会客室', '會客室'), anchored=True)]
            if len(rooms) != 1:
                self._capture_delay('reception_missing')
                return 'room_not_found'
            self.click(rooms[0], down_time=.15)
            state = self._stable(self._screen, lambda s: s in ('inactive', 'reception', 'progress', 'settlement'),
                                 'details', timeout=12)
        if state == 'reception':
            button = self._marker('details_button', (770, 510, 254, 110))
            if button:
                self.click(button, down_time=.15)
                state = self._stable(self._screen, lambda s: s in ('inactive', 'settlement', 'progress'), 'progress')
        return state or 'details_unavailable'

    def _selected_tabs(self):
        return tuple(tab for key, tab in ((self.TODAY, 'today'), (self.YESTERDAY, 'yesterday'))
                     if self._options[key] is True)

    def _zoom_words(self, roi, scale, strip=None):
        return self.ocr(box=Box(*roi), log=False, frame_processor=lambda im:
                        cv2.resize(im if strip is None else strip, None, fx=scale, fy=scale,
                                   interpolation=cv2.INTER_CUBIC))

    def _name_words(self, roi, scale, strip=None):
        return name_ocr.read(self, roi, scale, strip)

    def _check_separator(self, label, roi):
        # Do not synthesize a separator from pixels. The shape only selects a
        # second crop. Require two full readings that preserve every other glyph.
        if not label or '#' not in label.replace('＃', '#'):
            return label
        symbol = vision.isolated_separator(self.frame, roi)
        if not symbol or symbol in label:
            return label
        if symbol == '|':
            samples = (self._name_words(roi, 1), self._zoom_words(roi, 3))
        else:
            # The wider context preserves an isolated enumeration comma that
            # the tight profile crop sometimes drops even at confidence 1.0.
            wide = (290, 151, 270, 27) if roi[0] == 293 else (roi[0], roi[1], 405, 24)
            samples = (self._name_words(wide, 2), self._name_words(wide, 3))
        values = []
        for words in samples:
            if len(words) != 1 or words[0].confidence < .9:
                return None
            values.append(''.join(words[0].name.split()).replace('＃', '#'))
        full = values[0]
        original = ''.join(label.split()).replace('＃', '#')
        if values[1] != full:
            return None
        if full.partition('#')[0].count(symbol) != 1 or full.replace(symbol, '', 1) != original:
            return None
        return full

    def _verified_suffix(self, label, roi):
        # Font ambiguity is common in all-capital names. Never edit the nickname
        # or guess a digit from a look-alike letter, even after a high-score read.
        match = re.fullmatch(r'(.+[#＃])([a-zA-Z0-9]{4})([)）]?)', label)
        if not match or match[2].isdigit():
            return label
        part = vision.suffix_strip(self.frame, roi)
        if not part:
            return label
        box, strip = part
        digits = None
        for scale in (3, 4):
            words = self._zoom_words(box, scale, strip)
            if len(words) != 1 or words[0].confidence < .9 or not re.fullmatch('[0-9]{4}', words[0].name):
                return label
            if digits is not None and digits != words[0].name:
                return label
            digits = words[0].name
        if any(a.isdigit() and a != b for a, b in zip(match[2], digits)):
            return label
        return match[1] + digits + match[3]

    def _ten_digit_uid(self):
        samples = []
        roi = vision.uid_box(self.frame)
        if not roi:
            return None, samples
        x, y, w, h = roi
        digits = vision.digit_strip(self.frame[y:y+h, x:x+w])
        if digits is None:
            return None, samples
        for n in (2, 3, 4):
            words = self._zoom_words(roi, n, digits)
            samples.extend(dict(uid=b.name, scale=n) for b in words
                           if b.confidence >= .85 and re.fullmatch('[0-9]{10}', b.name))
            if uid_consensus(samples):
                break
        return uid_consensus(samples), samples

    def _remark_menu_item(self):
        def menu():
            return safe_remark_menu_item(self.ocr(box=Box(182, 270, 246, 175), log=False))
        self.next_frame()
        if not menu():
            if not self._in_profile():
                return False
            self.click(197, 278, down_time=.15, after_sleep=.8)
            if not self._wait_for(menu):
                return False
        self.next_frame()
        return menu()

    def _click_remark_item(self, item):
        self.click(item, down_time=.15, after_sleep=.65)
        return self._wait_for(self._in_editor)

    def _open_editor(self, expected_uid):
        # Only removal candidates need the UID on the current card.
        if not expected_uid or not re.fullmatch('[0-9]{10}', expected_uid):
            return False
        item = self._remark_menu_item()
        if not item or self._ten_digit_uid()[0] != expected_uid:
            return False
        return self._click_remark_item(item)

    def _profile_identity(self, expected=None):
        self._last_identity_samples = []
        uid, self._last_uid_samples = self._ten_digit_uid()
        return (self._profile_name(expected) if uid and expected else None), uid

    @staticmethod
    def _profile_name_line(words):
        if not words:
            return []
        anchor = min(words, key=lambda b: (b.y, b.x))
        line = []
        for box in words:
            overlap = max(0, min(anchor.y + anchor.height, box.y + box.height) - max(anchor.y, box.y))
            if overlap >= .5 * min(anchor.height, box.height):
                line.append(box)
        return line

    def _profile_top_identity(self):
        # Unremarked profiles show the complete name on the top line, while
        # remarked profiles show it on a separate line below the remark.
        roi = vision.profile_title_box(self.frame) or (285, 148, 270, 38)
        key = self._read_profile_title(roi, (1, 2, 3), 'top')
        return key if key and re.fullmatch(r'[^#]+#[0-9]{4}', key) else None

    def _profile_name(self, expected):
        self._last_identity_samples = []
        keys = [expected] if isinstance(expected, str) else expected
        roi = vision.bracket_name_box(self.frame)
        title = vision.profile_title_box(self.frame)
        if title:
            top = self._profile_top_identity()
            if not top or top not in keys:
                return None
            if not roi:
                return top
            # A transition may leave two different identity lines on screen.
            # When both are visible neither may override a conflict.
            keys = [top]
        if not roi and vision.profile_name_strips(self.frame):
            return self._profile_second_line(keys)
        if not roi:
            roi = vision.name_box(self.frame, 199, left=297)
        if roi:
            hits = []
            for scale in (2, 4, 3):
                words = self._profile_name_line(self._name_words(roi, scale))
                if not words or any(b.confidence < .8 for b in words):
                    continue
                text = ''.join(b.name for b in sorted(words, key=lambda b: b.x))
                key = self._verified_suffix(''.join(text.split()).replace('＃', '#'), roi)
                self._last_identity_samples.append(dict(mode='cropped', scale=scale, roi=roi, text=text, identity=key))
                if re.fullmatch(r'[^#()（）\[\]【】]+#[0-9]{4,6}', key):
                    if key not in keys:
                        return None
                    hits.append(key)
            if len(hits) >= 2 and len(set(hits)) == 1:
                return hits[0]
            if title:
                return None
        top = self._profile_top_identity()
        if top:
            return top if top in keys else None
        return self._profile_second_line(keys)

    def _profile_region_stable(self):
        if not self._in_profile():
            return False
        return bool(self.wait_ui_stable(method='pixel', threshold=5, stable_time=.4,
                                        max_wait=3, refresh_interval=.15,
                                        box=(285, 148, 270, 56)))

    def _wait_profile_name(self, key):
        if not self._profile_region_stable():
            return None
        for attempt in range(4):
            self.next_frame()
            if self._profile_name([key]) == key:
                return key
            if attempt < 3:
                self.sleep(.5)
        return None

    def _profile_second_line(self, keys):
        if not keys or len(keys) != 1 or not re.fullmatch(r'[^#]+#[0-9]{4}', keys[0]):
            return None
        return self._read_profile_strips(vision.profile_name_strips(self.frame), keys[0])

    def _read_profile_strips(self, strips, expected=None):
        if not strips:
            return None
        roi, raw, clean = strips
        for mode, scale, image in [('inner', 3, raw), ('contrast', 4, clean)]:
            boxes = self._name_words(roi, scale, image)
            if len(boxes) != 1 or boxes[0].confidence < .9:
                return None
            key = ''.join(boxes[0].name.split()).replace('＃', '#')
            self._last_identity_samples.append(dict(mode=mode, scale=scale, roi=roi, text=key, identity=key))
            if not re.fullmatch(r'[^#()（）\[\]【】]+#[0-9]{4}', key) or (expected and key != expected):
                return None
            expected = key
        return expected

    def _wait_profile_identity(self, expected=None):
        last = (None, None)
        for _ in range(4):
            self.next_frame()
            if self._in_profile():
                last = self._profile_identity(expected)
                if last[1] and (not expected or last[0]):
                    return last
            self.sleep(.65)
        return last

    def _remark_open_profile(self, keys, tab, has_remark):
        try:
            return super()._remark_open_profile(keys, tab, has_remark)
        except VisitorTraversalError as exc:
            profile = exc.partial_profile or {}
            if profile.get('error') != 'profile_identity_unconfirmed' or not self._in_profile():
                raise
            self._capture_delay('unconfirmed_name')
            self._protect_keys.update(keys)
            self._report['unconfirmed'] += 1
            self._audit('skip_identity', keys=keys, tab=tab)
            return profile

    def _read_editor(self, row):
        # On a white field the actual input is only 12 pixels high. A 440px
        # crop can change a lowercase z into Z. Keep placeholder handling for
        # empty fields and the general reader for arbitrary remarks.
        roi = vision.editor_text_box(self.frame)
        if roi:
            readings = []
            for scale in (3, 5):
                words = self._zoom_words(roi, scale)
                if len(words) == 1 and words[0].confidence >= .9:
                    readings.append(words[0].name.strip())
            if any(re.fullmatch('[yYzZ]?[0-9]+', s) for s in readings):
                return readings[0] if len(readings) == 2 and readings[0] == readings[1] else None
        return super()._read_editor(row)

    def _write_remark(self, result, has_remark):
        key = result['identity']
        self._protect_keys.add(key)
        if key in self._remark_seen:
            result['remark_status'] = 'already_checked'
            return
        super()._write_remark(result, has_remark)
        if result.get('remark_status') == 'saved_verified':
            self._report['saved'] += 1
        self._remark_seen.add(key)

    def _recover_exchange_suffix(self, row):
        """仅为交流名单中未读出的编号补读，不能用 O/0 之类的替换猜身份。"""
        card = row.get('card')
        if (row.get('key') or row.get('candidate_keys') or not card or
                not all(k in card for k in ('x1', 'y1', 'x2', 'y2')) or self.frame.shape[:2] != (720, 1280)):
            return row
        samples = row.get('list_ocr_samples', ())
        text = next((''.join(s['texts']) for s in samples if s['mode'] == 'zoom2'), '')
        text = ''.join(text.split()).replace('＃', '#')
        match = re.fullmatch(r'.+#[A-Za-z0-9]{4}[)）]?', text)
        if not match or not re.search(r'[A-Za-z]', text.rsplit('#', 1)[-1]):
            return row

        # A clipped top card often includes part of the portrait. Read the
        # actual name baseline twice and retain all legible characters.
        anchored = vision.exchange_name_box(self.frame, card)
        if anchored:
            full = None
            for scale in (2, 3):
                boxes = self._name_words(anchored, scale)
                if len(boxes) != 1 or boxes[0].confidence < .9:
                    return row
                reading = ''.join(boxes[0].name.split()).replace('＃', '#')
                if full and reading != full:
                    return row
                full = reading
            identity = re.search(r'([^()（）\[\]【】#]+#[0-9]{4})[)）]?$', full)
            if (not identity or len(text) != len(full) or text.count('#') != 1 or
                    text.partition('#')[0] != full.partition('#')[0] or
                    any(a != b and not (a.isascii() and a.isalpha() and b.isdigit())
                        for a, b in zip(text, full))):
                return row
            return dict(row, key=identity[1], label=full, candidate_keys=[identity[1]],
                        has_remark='(' in full or '（' in full, ocr_status='anchored_suffix')

        # 复用卡片边界。放大后文字框相对于裁剪区原点，先映射回 720P。
        x, y = card['x1'] + 65, card['y1']
        roi = (x, y, card['x2'] - x, min(38, card['y2'] - y))
        words = sorted(self._zoom_words(roi, 4), key=lambda b: b.x)
        if not words or any(b.confidence < .9 for b in words):
            return row
        label = ''.join(''.join(b.name.split()) for b in words).replace('＃', '#')
        if label != text:
            return row
        last = words[-1]
        width = round((last.x + last.width - x) / 4)
        top = y + round((last.y + last.height / 2 - y) / 4) - 12
        if not (43 <= width <= roi[2] and y <= top <= y + roi[3] - 24):
            return row
        verified = self._verified_suffix(label, (x, top, width, 24))
        identity = re.search(r'([^()（）\[\]【】#]+#[0-9]{4})[)）]?$', verified)
        if not identity:
            return row
        key = identity[1]
        return dict(row, key=key, label=verified, candidate_keys=[key],
                    has_remark='(' in verified or '（' in verified, ocr_status='verified_suffix')

    def _exchange_row(self, row):
        """Keep alternative readings for tracking, never for selecting a write target."""
        if not row['key']:
            return self._recover_exchange_suffix(row)
        key = row['key']
        # The shared exchange reader accepts partial matches. Only count a
        # complete label here, even when its first three digits look plausible.
        if _complete_list_identity(row['label']) != key:
            return dict(row, key='', ocr_status='incomplete_label')
        card = row.get('card')
        if not card or not re.search(r'[1Il|]', key.partition('#')[0]):
            return row
        roi = vision.exchange_name_box(self.frame, card)
        if not roi:
            return row
        # In a clipped card a vertical stem may be read as 1, I or l with
        # high confidence. Record only variants actually seen on this card.
        alternatives = list(row.get('candidate_keys') or [key])
        for scale in (2, 3):
            boxes = self._name_words(roi, scale)
            if len(boxes) == 1 and boxes[0].confidence >= .9:
                other = _complete_list_identity(boxes[0].name)
                if other and other not in alternatives:
                    alternatives.append(other)
        if len(alternatives) > 1:
            return dict(row, candidate_keys=alternatives, ocr_status='ambiguous_name')
        return row

    @staticmethod
    def _exchange_repeats(before, rows):
        """Use matched neighbours to disambiguate a repeated card on a clipped scroll."""
        def positions(items):
            counts = Counter(r['key'] for r in items if r['key'])
            return {r['key']: r['card'] for r in items if counts[r['key']] == 1
                    and r.get('card') and r.get('candidate_keys') == [r['key']]}

        old, new = positions(before), positions(rows)
        common = old.keys() & new.keys()
        if len(common) < 2 or any(abs(old[k]['x1'] - new[k]['x1']) > 3 for k in common):
            return set()
        shifts = [old[k]['y1'] - new[k]['y1'] for k in common]
        if min(shifts) <= 0 or max(shifts) - min(shifts) > 5:
            return set()
        repeats = set()
        for row in rows:
            card, key = row.get('card'), row['key']
            if not card or not key:
                continue
            for prev in before:
                origin, prior = prev.get('card'), prev['key']
                if (not origin or not prior or prior == key or '#' not in key or
                        prior.partition('#')[2] != key.partition('#')[2]):
                    continue
                # Require a shared OCR reading, the same column and the measured scroll.
                # Both spellings remain protected, neither gains permission to edit.
                dy = origin['y1'] - card['y1']
                if (abs(origin['x1'] - card['x1']) <= 3 and all(abs(dy - d) <= 5 for d in shifts)
                        and (key in prev.get('candidate_keys', ()) or prior in row.get('candidate_keys', ()))):
                    repeats.add(key)
        return repeats

    def _exchange_settled(self, count):
        # A live session can expire between two wheel steps. Only accept its own
        # results page, with the same participant count, on two fresh frames.
        self._check_owner()
        for _ in range(2):
            self.sleep(.4)
            self.next_frame()
            if self._screen() != 'settlement':
                return False
            title = self._words((518, 268, 244, 42))
            if not re.fullmatch(r'(?:参与好友|參與好友)[(（]' + str(count) + r'[)）]', title):
                return False
        self._report['exchange'] = 'settlement'
        self._audit('exchange_settled', expected=count, checked=len(self._roster))
        return True

    def _exchange_page(self, page, count, previous_rows, repeats):
        """Recover only observations and a dropped scroll, before editing any row."""
        previous = {r['key'] for r in previous_rows if r['key']}
        same_page = False
        for attempt in range(4):
            if attempt:
                self.sleep(.7)
                self._check_owner()
            self.next_frame()
            if not self._in_exchange():
                # The title can disappear for a frame while the page is repainted.
                self.sleep(.45)
                self.next_frame()
                if not self._in_exchange():
                    if self._selected_tabs() and self._exchange_settled(count):
                        return None
                    raise RuntimeError('线索交流名单已变化')
            rows = [self._exchange_row(row) for row in self._visible_rows()]
            for index, row in enumerate(rows):
                if row.get('card') and (not row['key'] or row.get('ocr_status') != 'ok' or
                                        len(row.get('candidate_keys', ())) > 1):
                    self._audit('exchange_card', page=page, attempt=attempt + 1, index=index,
                                card=row['card'], name_roi=vision.exchange_name_box(self.frame, row['card']),
                                readings=len(row.get('candidate_keys', ())), status=row.get('ocr_status'))
            keys = {r['key'] for r in rows if r['key']}
            repeated = self._exchange_repeats(previous_rows, rows)
            total = len(self._roster | (keys - repeats - repeated))
            stale = bool(previous and keys == previous)
            connected = keys and (not previous or keys.intersection(previous))
            bottom = scrollbar_at_bottom(self.frame)
            # Re-read a missing interior slot before it scrolls out of view.
            # Only a clipped edge card on an intermediate page may be deferred.
            missing = [r.get('card') or {} for r in rows if not r['key']]
            duplicate = len(keys) + len(missing) != len(rows)
            interior = any(c.get('y1', 200) > 199 and c.get('y2', 519) < 520 for c in missing)
            incomplete = (duplicate or interior or (bottom is True and total < count) or
                          (bool(missing) and (attempt == 0 or bottom is not False or total == count)))
            if connected and not stale and total <= count and not incomplete:
                repeats.update(repeated)
                return rows
            self._audit('exchange_recheck', page=page, attempt=attempt + 1, visible=len(keys),
                        cards=len(rows), unreadable=sum(not r['key'] for r in rows),
                        same_page=stale, expected=count, observed=total, at_bottom=bottom)
            if attempt == 3:
                for row in rows:
                    self._protect_keys.update(k for k in row.get('candidate_keys', ()) if k)
                if not connected:
                    raise RuntimeError('未确认线索交流名单连续性')
                raise RuntimeError('未核对完整的线索交流名单')
            # Repeat a single missing wheel step only on the original page.
            if attempt == 1 and stale and same_page and bottom is False:
                self._check_owner()
                current = self._read_count()
                if current is not None and current != count:
                    raise RuntimeError('交流参与人数变化，停止后续操作')
                if current == count:
                    self.scroll_relative(.55, .55, -1)
            same_page = stale

    def _exchange_remarks(self):
        state = self._exchange_entry()
        self._report['exchange'] = state
        if state != 'progress':
            self._audit('exchange_skipped', reason=state)
            self.log_info('未检测到正在进行的线索交流，跳过本页')
            return
        self._check_owner()
        count = self._read_count()
        if count is None:
            self._capture_delay('exchange_count')
            count = self._read_count()
        if count is None:
            self._report['exchange'] = 'count_unavailable'
            return
        if not count:
            return
        # An open exchange may span two game days. Never assign a day solely from the roster.
        evidence = confirmed_visits(Path('logs'), datetime.now(), self._selected_tabs() or ('today',), self._owner)
        self.scroll_relative(.55, .55, 10)
        self.sleep(1.6)
        previous_rows = []
        repeats = set()
        seen = set()
        for page in range(40):
            rows = self._exchange_page(page, count, previous_rows, repeats)
            if rows is None:
                return  # Verified settlement of the current exchange.
            previous_rows = rows
            for row in rows:
                key = row['key']
                self._protect_keys.update(row.get('candidate_keys') or [key])
                if not key or key in self._roster or key in repeats:
                    continue
                self._roster.add(key)
                if (key in evidence and row.get('candidate_keys') == [key] and
                        not self._skip_label({'label': row['label']})):
                    self._handle_row(row, True, evidence, seen)
            self._audit('exchange_page', page=page, expected=count, checked=len(self._roster),
                        protected_keys=sorted(k for k in self._protect_keys if k))
            self.next_frame()
            if len(self._roster) == count:
                break
            if scrollbar_at_bottom(self.frame):
                raise RuntimeError('未核对完整的线索交流名单')
            self._check_owner()
            self.scroll_relative(.55, .55, -1)
            self.sleep(1.3)
        final_count = self._read_count()
        if final_count is None:
            self._capture_delay('exchange_final_count')
            if self._in_exchange():
                final_count = self._read_count()
        if len(self._roster) != count or final_count != count:
            raise RuntimeError('交流参与人数变化，停止后续操作')

    def _row_identity(self, row):
        # Only the strip belonging to this arrow is eligible. The rank badge is excluded.
        roi = vision.name_box(self.frame, row['top'] + 48)
        samples, labels, keys = [], [], set()
        if roi:
            for scale in (2, 3):
                words = self._name_words(roi, scale)
                if any(b.name.strip() and b.confidence < .75 for b in words):
                    continue
                text = ''.join(b.name.strip() for b in sorted(words, key=lambda b: b.x))
                key = _complete_list_identity(self._verified_suffix(text, roi))
                if key:
                    keys.add(key)
                labels.append(text)
                samples.append(dict(mode='cropped', scale=scale, roi=roi, text=text, identity=key))
        if not keys:
            recovered = self._wide_visitor_name(row, samples)
            if recovered:
                text, key = recovered
                keys.add(key)
                labels.insert(0, text)
        if len(keys) == 2 and roi:
            resolved = self._resolve_visitor_name(keys, roi, samples)
            if resolved:
                keys = {resolved}
        item = dict(keys=list(keys) if len(keys) == 1 else [], label=next((s for s in labels if s), ''),
                    has_remark=any('(' in s or '（' in s for s in labels), list_ocr_samples=samples)
        if roi and item['keys'] and not item['has_remark']:
            key = item['keys'][0]
            checked = self._check_separator(key, roi)
            if not checked:
                item['keys'] = []
            elif checked != key:
                samples.append(dict(mode='separator', roi=roi, text=checked, identity=checked))
                item.update(keys=[checked], label=checked)
        if item['keys'] and item['has_remark'] and not self._skip_label(item):
            self._check_visitor_label(item, roi)
        if not item['keys'] and self._skip_label(item):
            item['keys'] = ['skip:' + normalize_ui_text(item['label'])]
        return item

    def _wide_visitor_name(self, row, samples):
        # Names with internal spaces can fool the rank-badge gap detector.
        # Read the entire name strip only when the normal crop had no identity.
        roi = (135, row['top'] + 8, 405, 24)
        votes, labels = Counter(), {}
        for scale in (2, 3, 4, 5):
            words = self._name_words(roi, scale)
            if len(words) != 1 or words[0].confidence < .9:
                continue
            text = ''.join(words[0].name.split()).replace('＃', '#')
            if not re.fullmatch(r'[^()（）\[\]【】#]+#[0-9]{4}', text):
                continue
            votes[text] += 1
            labels[text] = text
            samples.append(dict(mode='wide', scale=scale, roi=roi, text=text, identity=text))
        if not votes:
            return None
        self._protect_keys.update(votes)
        key, count = votes.most_common(1)[0]
        # Different OCR readings may be protected, but only a strong consensus
        # with the same suffix and visually similar 1 / I / l / | is actionable.
        def comparable(other):
            return (len(other) == len(key) and other[-5:] == key[-5:] and
                    all(a == b or a in '1Il|' and b in '1Il|' for a, b in zip(other, key)))
        if count < 3 or not all(comparable(other) for other in votes):
            return None
        return labels[key], key

    def _resolve_visitor_name(self, keys, roi, samples):
        if len(keys) != 2 or any(not re.fullmatch(r'[^#]+#[0-9]{4}', k) for k in keys):
            return None
        if len({k[-5:] for k in keys}) != 1:
            return None
        resolved = None
        for scale in (4, 5):
            words = self._name_words(roi, scale)
            if not words or any(b.confidence < .85 for b in words):
                return None
            text = ''.join(b.name.strip() for b in sorted(words, key=lambda b: b.x))
            key = _complete_list_identity(self._verified_suffix(text, roi))
            samples.append(dict(mode='reread', scale=scale, roi=roi, text=text, identity=key))
            if not key or (resolved and key != resolved):
                return None
            resolved = key
        def is_subsequence(short, full):
            chars = iter(full)
            return all(any(c == wanted for c in chars) for wanted in short)
        if (not re.fullmatch(r'[^#]+#[0-9]{4}', resolved) or
                any(k[-5:] != resolved[-5:] or not 0 <= len(resolved) - len(k) <= 2
                    or not is_subsequence(k[:-5], resolved[:-5]) for k in keys)):
            return None
        # Every observed candidate remains protected, even when a full name wins.
        self._protect_keys.update(keys | {resolved})
        return resolved

    def _check_visitor_label(self, item, roi):
        # A coloured remark immediately before a name can cause the OCR to omit
        # one character at several scales. Re-read the entire line after de-shading.
        old = item['keys'][0]
        x, y, w, h = roi
        strip = vision.name_contrast(self.frame[y:y+h, x:x+w])
        other = None
        for scale in (2, 4):
            boxes = self._name_words(roi, scale, strip)
            if len(boxes) != 1 or boxes[0].confidence < .9:
                return
            text = ''.join(boxes[0].name.split()).replace('＃', '#')
            match = re.fullmatch(r'([^()（）]+)[(（]([^#()（）]+#[0-9]{4})[)）]', text)
            if not match or match[1] != re.split(r'[(（]', item['label'])[0]:
                return
            key = match[2]
            if (len(key) != len(old) + 1 or key[-5:] != old[-5:]
                    or not any(key[:i] + key[i+1:] == old for i in range(len(key) - 5))
                    or (other and other != key)):
                return
            other = key
            item['list_ocr_samples'].append(dict(mode='contrast', scale=scale, roi=roi, text=text, identity=key))
        # The profile still needs two exact, independent full-name matches before writing.
        self._protect_keys.update((old, other))
        item.update(keys=[other], label=text)

    def _in_visitor(self):
        return bool(vision.ui_anchor(self.frame, 'visitor_title', (28, 13, 86, 28))) or super()._in_visitor()

    def _visitor_profile_action(self, row_y, tab):
        # The menu can open upward. A full match on the first item and its
        # ring is stable even when OCR splits the text into overlapping words.
        previous = None
        for attempt in range(4):
            if attempt:
                self.sleep(.35)
            self.next_frame()
            if not self._in_visitor() or self._selected_tab() != tab:
                raise VisitorTraversalError('访客菜单页面已变化')
            roi = vision.profile_menu_box(self.frame)
            if roi:
                if abs(roi[1] + roi[3] / 2 - row_y) > 180:
                    return None
                if roi == previous:
                    self._check_owner()
                    return Box(*roi)
                previous = roi
            elif previous is not None:
                return None
            elif attempt >= 1:
                action = self._ocr_visitor_profile_action(row_y)
                if action:
                    self._check_owner()
                    return action
        return None

    def _find_row(self, keys, expected_state=None):
        # Transient OCR ambiguity must not turn a valid row into a stale click.
        # The base method still requires one uniquely matching visible row.
        for attempt in range(3):
            located = VisitorExchangeAuditTask._find_row(self, keys, expected_state)
            if located:
                return located
            if attempt < 2:
                self.sleep(.7)
        return None

    def _collapse(self, keys):
        # Expanded cards can temporarily lose their name or arrow while the
        # visitor list reloads. Re-read before clicking, never click twice.
        located = None
        for attempt in range(3):
            located = self._find_row(keys, 'expanded')
            if located:
                break
            if attempt < 2:
                self.sleep(1)
        if not located:
            # A missed expansion or an automatic fold leaves nothing to click.
            # Require the same uniquely named closed card on two fresh tab reads.
            if not getattr(self, '_active_tab', None):
                return False
            first_y = None
            for _ in range(2):
                closed = VisitorExchangeAuditTask._find_row(self, keys, 'collapsed')
                if not closed or any(r['state'] == 'expanded' for r in self._rows()):
                    return False
                y = closed[0]['arrow_y']
                if first_y is not None and abs(y - first_y) > 2:
                    return False
                first_y = y
            self._audit('visitor_already_collapsed', y=first_y)
            return True
        row, _ = located
        self._audit('collapse', keys=keys, x=row['arrow_x'], y=row['arrow_y'])
        self.click(row['arrow_x'], row['arrow_y'], after_sleep=.8, down_time=.08)
        for attempt in range(3):
            if self._find_row(keys, 'collapsed'):
                return True
            if attempt < 2:
                self.sleep(1)
        return False

    def _disconnected_rows(self, rows):
        if not rows:
            return []
        centers = [row['arrow_y'] for row in rows]
        boxes, matches = [], []
        for step in range(-4, 5):
            y = centers[0] + step * 103
            if 151 <= y <= 576 and all(abs(c - y) > 90 for c in centers):
                roi = (132, y - 17, 106, 31)
                point = vision.ui_anchor(self.frame, 'visitor_disconnected', roi, .93)
                if point:
                    matches.append(point)
                else:
                    boxes.extend(self.ocr(box=Box(*roi), log=False))
        return detect_disconnected_visitor_rows(boxes, rows, matched_labels=matches)

    def _visitor_top_y(self, rows, disconnected=None):
        if not rows or any(row['state'] != 'collapsed' for row in rows):
            return None
        if 112 <= rows[0]['top'] <= 122:
            return rows[0]['arrow_y']
        # A row without an arrow is never clickable. Accept it as the top
        # only if every position up to the first real arrow is accounted for.
        if disconnected is None:
            disconnected = self._disconnected_rows(rows)
        missing = [r for r in disconnected if r['top'] < rows[0]['top']]
        chain = missing + [rows[0]]
        if (112 <= chain[0]['top'] <= 122 and
                all(abs(b['top'] - a['top'] - 103) <= 3 for a, b in zip(chain, chain[1:]))):
            return chain[0]['arrow_y']
        return None

    def _visit_records(self, tab):
        self._active_tab = None
        if not self._select_tab(tab) and not self._wait_for(lambda: self._selected_tab() == tab):
            raise RuntimeError('访客页签未就绪')
        self._active_tab = tab
        # The empty message is also shown briefly while the list is loading.
        def read_layout():
            if not self._in_visitor() or self._selected_tab() != tab:
                return ()
            return tuple(r['arrow_y'] for r in self._rows() if r['fully_visible'])

        if not self._stable(read_layout, bool, 'visitor_empty', timeout=12):
            self.sleep(2)
            self._guard_visitor(tab)
            if not self._rows():
                text = self._words((505, 284, 270, 96))
                empty = ('暂无访问记录', '暫無訪問記錄', '暫無造訪紀錄', '暫無訪問紀錄')
                if any(s in text for s in empty) or match_label(text, empty):
                    self._audit('tab_empty', tab=tab)
                    return 0
                raise RuntimeError('访客记录尚未加载')
        self._guard_visitor(tab)
        bar = visitor_scrollbar(self.frame)
        for _ in range(12):
            if not bar or bar['at_top']:
                break
            self._check_owner()
            self.scroll_relative(.55, .55, 8)
            self.sleep(1.6)
            self._guard_visitor(tab)
            bar = visitor_scrollbar(self.frame)
        if bar and not bar['at_top']:
            raise RuntimeError('访客列表未回到顶部')
        # A saved remark can turn a known name into a skip-only list label.
        # Normalize for traversal only. Keep the raw identity for profile checks.
        def tracking_key(item):
            if len(item['keys']) != 1:
                return ''
            key = item['keys'][0]
            match = re.fullmatch(r'skip:[^()（）]+[(（]([^()（）#]+#[0-9]{4})[)）]', key)
            return match[1] if match else key

        done, previous, previous_names = set(), [], []
        history, replay, previous_bar = [], None, None
        self._bottom_verified = False
        stable = 0
        for page in range(100):
            for attempt in range(3):
                self._guard_visitor(tab)
                rows = self._rows()
                opened = [r for r in rows if r['state'] == 'expanded']
                if opened:
                    # A prior interrupted detail shifts every card below it and
                    # can leave no collapsed anchor for disconnected rows.
                    keys = self._row_identity(opened[0])['keys'] if len(opened) == 1 and opened[0]['fully_visible'] else []
                    self._check_owner()
                    if attempt or len(keys) != 1 or keys[0].startswith('skip:') or not self._collapse(keys):
                        raise RuntimeError('访客列表残留展开行未确认收起')
                    self._audit('visitor_layout_reset', tab=tab, page=page)
                    continue
                bar = visitor_scrollbar(self.frame)
                cards = [r for r in rows if r['fully_visible']]
                views = vision.row_views(self.frame, [r['top'] + 48 for r in cards])
                overlap = vision.visual_overlap(previous, views)
                visible = [(r, self._row_identity(r)) for r in cards]
                current_names = [(view[0], tracking_key(item)) for view, (_, item) in zip(views, visible)]
                names = tuple(key for _, key in current_names)
                keys = set(names)
                same = bool(previous) and bar == previous_bar
                if previous:
                    overlap = vision.visitor_identity_overlap(previous_names, current_names) or overlap
                    # Verify deferred cards in their exact overlap slots. Repeated
                    # pages must agree in both order and position before scrolling again.
                    offset = len(previous_names) - overlap
                    lost = any(key not in done and (i < offset or names[i - offset] != key)
                               for i, (_, key) in enumerate(previous_names))
                    stationary = len(names) == len(previous_names) and all(
                        old == new and abs(y - z) <= 3
                        for (y, old), (z, new) in zip(previous_names, current_names))
                    anchored = any(old == new and -3 <= y - z <= 250 for (y, old), (z, new)
                                   in zip(previous_names[offset:], current_names))
                    if (lost or not anchored or same != stationary
                            or (previous_bar and (not bar or bar['top'] < previous_bar['top']))):
                        overlap = 0
                if (keys and '' not in keys and len(keys) == len(cards) and (not previous or overlap)
                        and (bar or len(cards) == len(rows))):
                    break
                reason = ('no_rows' if not cards else 'missing_identity' if '' in keys else
                          'duplicate_identity' if len(keys) != len(cards) else
                          'no_overlap' if previous and not overlap else 'missing_scrollbar')
                self._audit('visitor_reread', page=page, rows=rows, keys=sorted(keys), reason=reason,
                            attempt=attempt + 1, overlap=overlap, scrollbar=bar)
                if attempt == 0:
                    self._capture_delay('visitor_reread')
                self.sleep(2)
            else:
                # At most one rewind per tab. Retain done and replay the verified
                # prefix read-only, never retry a failed profile or remark action.
                if history and replay is None:
                    self._check_owner()
                    if self._scroll_top():
                        self._audit('visitor_rewind', tab=tab, pages=len(history), processed=len(done))
                        previous, previous_names, previous_bar = [], [], None
                        replay = stable = 0
                        self._bottom_verified = False
                        continue
                raise RuntimeError('访客列表或翻页连续性未确认')
            disconnected = self._disconnected_rows(rows)
            if not previous and self._visitor_top_y(rows, disconnected) is None:
                raise RuntimeError('访客列表顶部未确认')
            if unexplained_visitor_row_gaps(rows, disconnected):
                raise RuntimeError('访客列表中间有未识别行')
            if disconnected:
                self._audit('disconnected_skipped', tab=tab, page=page, rows=disconnected)
            at_end = not bar or bar['at_bottom']
            if not same:
                stable = 0
            if replay is not None and replay < len(history):
                if not same:
                    if (bar, names) != history[replay]:
                        raise RuntimeError('访客列表回读与原页不一致')
                    replay += 1
                visible = []
            elif replay is None and not same:
                history.append((bar, names))
            # Never expand a partially visible bottom row until the list is stationary.
            self._bottom_verified = at_end and stable >= 2
            self._audit('visitor_page', tab=tab, page=page, processed=len(done), scrollbar=bar, overlap=overlap)
            for row, identity in visible:
                if row['arrow_y'] > 420 and not self._bottom_verified:
                    continue
                key = tracking_key(identity)
                if not key:
                    raise RuntimeError('访客身份未确认')
                if key in done:
                    continue
                result = self._process_visitor(row, identity, tab)
                if result['validity'] in ('valid', 'unknown') or result.get('already_target'):
                    self._protect_keys.add(key)
                if result['validity'] == 'unknown':
                    self._audit('protect_uncertain_activity', tab=tab, key=key)
                done.add(key)
            if self._bottom_verified and keys <= done:
                self._guard_visitor(tab)
                self._audit('tab_complete', tab=tab, checked=len(done))
                return len(done)
            previous, previous_names, previous_bar = views, current_names, bar
            self._guard_visitor(tab)
            self.scroll_relative(.55, .55, -1)
            self.sleep(1.5)
            self._guard_visitor(tab)
            after = visitor_scrollbar(self.frame)
            if after == bar and not at_end:
                self._capture_delay('visitor_scroll')
                if same and visitor_scrollbar(self.frame) == bar:
                    raise RuntimeError('访客列表未滚动')
            stable = stable + 1 if after == bar and at_end else 0
        raise RuntimeError('访客页数超出预期')

    def _remarks(self):
        if self._options[self.CLUE]:
            self._stage('1/3 线索交流')
            self._exchange_remarks()
        tabs = self._selected_tabs()
        if not tabs:
            return
        self._stage('1/3 访客记录')
        self._navigate({'records', 'prompt', 'world', 'map', 'platform'})
        if not self._open_visitor():
            raise RuntimeError('未到达访客终端')
        for tab in tabs:
            self._check_owner()
            self._report['visitors'][tab] = self._visit_records(tab)
        self._active_tab = None

    def _verified_removal_uid(self, row):
        key = row['key']
        if key in self._protect_keys:
            self._audit('protected_row', key=key)
            return None
        if not re.fullmatch(r'[^#]+#[0-9]{4}', key):
            return None
        self._check_owner()
        self._open_card(row, False)
        verified = self._wait_profile_name(key) == key
        if verified:
            item = self._remark_menu_item()
            if item and self._wait_profile_name(key) == key:
                if not self._click_remark_item(item):
                    raise RuntimeError('未打开备注编辑框')
                verified = editor_matches(self, row)
                self.send_key('esc')
                if not self._wait_for(self._in_profile, timeout=5):
                    raise RuntimeError('未返回好友名片')
            else:
                self.next_frame()
                if not safe_remark_menu_item(self.ocr(box=Box(182, 270, 246, 175), log=False)):
                    raise RuntimeError('无法只读核对备注')
                verified = False
                self.send_key('esc')
                if not self._wait_for(self._in_profile, timeout=5):
                    raise RuntimeError('未返回好友名片')
        self.sleep(.7)
        self.next_frame()
        if not self._in_profile():
            raise RuntimeError('名片未就绪')
        self.click(1232, 26, down_time=.1, after_sleep=.9)
        if not self._wait_for(self._on_friend_page, timeout=5):
            raise RuntimeError('未返回好友列表')
        self._guard_sort()
        ref = 'name:' + key
        self._audit('candidate_checked', key=key, identity_ref=ref, verified=bool(verified),
                    expected_mark=row.get('expected_mark'))
        return ref if verified else None

    def _friend_row(self, center):
        roi = vision.name_box(self.frame, center)
        if not roi:
            return None
        words = self._name_words(roi, 2)
        if any(b.name.strip() and b.confidence < .8 for b in words):
            return None
        label = ''.join(b.name.strip() for b in sorted(words, key=lambda b: b.x))
        label = self._check_separator(self._verified_suffix(label, roi), roi)
        key = _complete_list_identity(label)
        if not key:
            return None
        x, y, w, h = roi
        colors = self.frame[y:y+h, x:x+min(w, 42), :3]
        yellow = cv2.countNonZero(cv2.inRange(colors, (0, 140, 175), (95, 255, 255)))
        blank = (yellow == 0 and label.replace('＃', '#') == key and
                 re.fullmatch(r'[^#]+#[0-9]{4}', key) is not None)
        return dict(key=key, label=label, y=center, x=90, blank=blank, status='', yellow=yellow >= 6)

    def _page(self):
        self.next_frame()
        self._guard_sort()
        return [row for y in vision.friend_centers(self.frame) if (row := self._friend_row(y))]

    def _offline_anchor(self, row):
        roi = vision.status_box(self.frame, row['y'])
        if not roi or roi[2] < 53:
            return False
        votes = 0
        for scale in (2, 3):
            def contrast(im, n=scale):
                gray = cv2.cvtColor(im, cv2.COLOR_BGR2GRAY)
                gray = cv2.resize(gray, None, fx=n, fy=n, interpolation=cv2.INTER_CUBIC)
                return cv2.cvtColor(cv2.convertScaleAbs(gray, alpha=3, beta=-55), cv2.COLOR_GRAY2BGR)
            words = self.ocr(box=Box(*roi), log=False, frame_processor=contrast)
            status = ''.join(normalize_ui_text(b.name) for b in words if b.confidence >= .85)
            if offline_day(status):
                votes += 1
                if votes >= 2:
                    row['status'] = status
                    return True
            elif votes == 0:
                return False
        return False

    def read_authority_level(self):
        return self._level('authority', 'authorityLevel', (150, 280, 120, 60))

    def read_valley_level(self):
        return self._level('valley', 'valleyIV', (160, 515, 160, 85))

    def read_wuling_level(self):
        return self._level('wuling', 'wuling', (299, 515, 160, 85))

    def _level(self, kind, template, region):
        icon = self._match_ui('batch_add_friends/' + template + '.png', region, .82)
        if not icon:
            return None
        roi = vision.number_box(self.frame, (icon.x, icon.y), kind)
        if not roi:
            return None
        strip = None
        x, y, width, height = roi
        if kind in ('valley', 'wuling') and width <= 20:
            # The detector loses narrow single digits in a 17x22 crop. Extend
            # only the background, keeping adjacent labels out of the number.
            raw = self.frame[y:y+height, x:x+width, :3]
            strip = cv2.copyMakeBorder(raw, 0, 0, 8, 8, cv2.BORDER_REPLICATE)
        votes = []
        for factor in (3, 4, 2):
            words = self._zoom_words(roi, factor, strip) if strip is not None else self._zoom_words(roi, factor)
            if len(words) == 1 and words[0].confidence >= .8 and re.fullmatch('[0-9]{1,2}', words[0].name):
                value = int(words[0].name)
                if value > 0 and (kind != 'authority' or value <= 60):
                    votes.append(value)
                    if votes.count(value) >= 2:
                        return value
        return None

    def profile_matches_filters(self):
        # Freeze all filters for this run. Unrestricted regions need no number recognition.
        for title, read, low, high, cap in (
            ('权限', self.read_authority_level, self.CFG_AUTHORITY_MIN, self.CFG_AUTHORITY_MAX, 60),
            ('四号谷地', self.read_valley_level, self.CFG_VALLEY_MIN, self.CFG_VALLEY_MAX, 99),
            ('武陵', self.read_wuling_level, self.CFG_WULING_MIN, self.CFG_WULING_MAX, 99),
        ):
            lo, hi = self._options[low], self._options[high]
            if title != '权限' and (lo, hi) == (0, cap):
                continue
            value = read()
            if value is None:
                return False, f'{title}等级待核实'
            if not lo <= value <= hi:
                return False, f'{title}等级 {value}，要求 {lo}–{hi}'
        if self._options[self.CFG_REQUIRE_WAR_ECHO] and not self.has_war_echo_lustrous():
            return False, '未检测到战争回响增辉'
        return True, ''

    def _recommended_rows(self):
        if self._friend_tab() != 'add':
            return ()
        icon = self.adv_load_template('batch_add_friends/addFriend2.png')
        return vision.recommendation_centers(self.frame, icon) if icon is not None else ()

    def _request_button(self):
        roi = vision.profile_action_box(self.frame)
        if not roi:
            return None
        buttons = [b for b in self.ocr(box=Box(*roi), log=False)
                   if b.confidence >= .9 and (label := normalize_ui_text(b.name)).startswith('申')
                   and match_label(label, ADD_FRIEND_TEXTS)]
        return buttons[0] if len(buttons) == 1 else None

    def _request_top_name(self):
        # Follow the tag baseline across the two 720p profile layouts. Never
        # infer a tag length from badge spacing or the application's UID.
        roi = vision.profile_title_box(self.frame) or (290, 151, 270, 27)
        return self._read_profile_title(roi, (2, 3, 1), 'request_top')

    def _read_profile_title(self, roi, scales, mode):
        hits = []
        for scale in scales:
            words = sorted(self._name_words(roi, scale), key=lambda b: b.x)
            if not words or words[0].confidence < .9:
                continue
            # A badge can produce a separate box. Never accept a trailing
            # digit fragment or another identity as decoration.
            if any(re.search(r'[0-9#＃]', b.name) for b in words[1:]):
                continue
            key = ''.join(words[0].name.split()).replace('＃', '#')
            if not re.fullmatch(r'[^#()（）\[\]【】]+#[0-9]{4,6}', key):
                continue
            hits.append(key)
            self._last_identity_samples.append(dict(mode=mode, scale=scale, roi=roi, identity=key))
        return self._check_separator(hits[0], roi) if len(hits) >= 2 and len(set(hits)) == 1 else None

    def _request_profile_name(self):
        """Read a complete profile identity twice; never infer a missing digit."""
        self.next_frame()
        if not self._profile_region_stable():
            return None
        self._last_identity_samples = []
        roi = vision.bracket_name_box(self.frame)
        if not roi:
            top = self._request_top_name()
            if top or self._last_identity_samples or vision.profile_title_box(self.frame):
                return top
            return self._read_profile_strips(vision.profile_name_strips(self.frame))
        readings = []
        for scale in (2, 4):
            words = self._profile_name_line(self._name_words(roi, scale))
            if not words or any(b.confidence < .8 for b in words):
                return None
            text = ''.join(b.name for b in sorted(words, key=lambda b: b.x))
            key = self._verified_suffix(''.join(text.split()).replace('＃', '#'), roi)
            if not re.fullmatch(r'[^#()（）\[\]【】]+#[0-9]{4}', key):
                return None
            readings.append(key)
        if readings[0] != readings[1]:
            return None
        self._last_identity_samples = []
        top = self._profile_top_identity()
        if not top and (self._last_identity_samples or vision.profile_title_box(self.frame)):
            return None
        return readings[0] if not top or top == readings[0] else None

    def _request_identity_matches(self, identity):
        if re.fullmatch(r'[0-9]{10}', identity):
            _, current = self._wait_profile_identity()
            return current == identity and uid_consensus(self._last_uid_samples) == identity
        for attempt in range(4):
            current = self._request_profile_name()
            if current:
                # A different complete name is a conflict, not a loading frame.
                return current == identity
            if attempt < 3:
                self.sleep(.5)
        return False

    def _request(self, identity):
        self._check_owner()
        if not self._in_profile():
            raise RuntimeError('好友申请页面变化')
        if not self._request_button():
            raise ProfileChangedBeforeRequest('点击前申请按钮消失')
        matches = self._request_identity_matches(identity)
        button = self._request_button()
        if not matches or not self._in_profile() or not button:
            raise ProfileChangedBeforeRequest('申请前名片已变化')
        self.click(button, down_time=.15)
        uid = identity if re.fullmatch(r'[0-9]{10}', identity) else None
        audit_identity = {'uid': uid} if uid else {'identity': identity}
        start = self.active_time()
        observed = []
        while self.active_time() - start < 6:
            self.next_frame()
            # 720p 实测提示文字在 (585,109,102,22)，保留两侧空间给较长的异常提示。
            text = self._words((481, 98, 304, 46))
            if text and text not in observed:
                observed.append(text)
            sent = match_label(text, SENT_TOAST_TEXTS)
            full = match_label(text, FULL_TOAST_TEXTS)
            hit = sent or full
            if hit and hit.distance:
                self._audit('request_ocr', **audit_identity, text=text, target=hit.target,
                            distance=hit.distance, cer=round(hit.cer, 4))
            if sent:
                self._report['sent'] += 1
                self._audit('request_sent', **audit_identity)
                return
            if full or any(s in text for s in FULL_TOAST_TEXTS):
                self._full = True
                self._audit('request_full', **audit_identity, text=text)
                return
            self.sleep(.15)
        self._audit('request_toast_missing', **audit_identity, observations=observed)
        self._capture_delay('request_unconfirmed')
        raise RequestReceiptMissing('未读到好友申请结果提示')

    def _return_to_recommendations(self):
        if not self._in_profile():
            raise RuntimeError('退出前未确认陌生人名片')
        self.click(1232, 26, down_time=.15)
        if not self._stable(self._friend_tab, lambda s: s == 'add', 'profile_return'):
            raise RuntimeError('未返回推荐列表')

    def _verify_pending_request(self, y, identity):
        # The profile button remains unchanged after success: verify the original
        # row twice and reopen it to confirm the same complete identity.
        consecutive = 0
        for attempt in range(6):
            if attempt:
                self.sleep(.45)
            self._check_owner()
            self.next_frame()
            if self._friend_tab() != 'add':
                raise RuntimeError('好友申请后推荐行状态不明')
            # During the animation the old plus button may still be present.
            # Poll only. A second click could send the request twice.
            if any(abs(y - row) <= 4 for row in self._recommended_rows()):
                consecutive = 0
                continue
            labels = self.ocr(box=Box(1100, y - 31, 149, 62), log=False)
            if not labels or (len(labels) == 1 and labels[0].confidence < .85):
                consecutive = 0
                continue
            if len(labels) != 1 or normalize_ui_text(labels[0].name) != '等待接受':
                raise RuntimeError('未确认等待接受状态')
            consecutive += 1
            if consecutive == 2:
                if attempt > 1:
                    self._audit('request_pending_recovered', reads=attempt + 1, y=y)
                break
        else:
            raise RuntimeError('未确认等待接受状态')
        is_uid = bool(re.fullmatch(r'[0-9]{10}', identity))
        audit_identity = {'uid': identity} if is_uid else {'identity': identity}
        self._audit('request_pending_row', **audit_identity, y=y)
        self._open_card({'x': 90, 'y': y}, False)
        self._check_owner()
        if not self._in_profile() or not self._request_identity_matches(identity):
            raise RuntimeError('等待接受的名片与申请对象不一致')
        self._report['sent'] += 1
        self._audit('request_sent', **audit_identity,
                    verified='pending_row_and_uid' if is_uid else 'pending_row_and_name')

    def _screen_profile(self, y, seen):
        self._open_card({'x': 90, 'y': y}, False)
        self.sleep(.65)
        self.next_frame()
        identity = self._request_profile_name()
        if not identity:
            self._capture_delay('profile_name')
            self._report['unreadable_profiles'] += 1
            self._audit('profile_skipped', reason='name_unknown')
        else:
            # UID is optional, but a real consensus still honours legacy exclusions.
            uid, samples = self._ten_digit_uid()
            uid = uid if uid and uid_consensus(samples) == uid else None
            removed_names = self._report.get('candidates', ())
            if (identity not in seen and 'name:' + identity not in seen and identity not in removed_names
                    and (not uid or uid not in seen)):
                seen.add(identity)
                if uid:
                    seen.add(uid)
                passed, reason = self.profile_matches_filters()
                self._audit('profile_filter', identity=identity, uid=uid, passed=passed, reason=reason)
                if passed:
                    if self._request_button():
                        try:
                            self._request(identity)
                        except ProfileChangedBeforeRequest:
                            if not self._in_profile():
                                raise
                            self._report['unreadable_profiles'] += 1
                            self._audit('profile_skipped', identity=identity, reason='profile_changed_before_request')
                        except RequestReceiptMissing:
                            try:
                                self._return_to_recommendations()
                                self._verify_pending_request(y, identity)
                            except TaskDisabledException:
                                raise
                            except RuntimeError as exc:
                                self._audit('request_unconfirmed', identity=identity, reason=str(exc))
                                raise RuntimeError('申请结果不明确，停止发送，避免重复申请') from exc
                    else:
                        self._capture_delay('request_button')
                        self._report['unreadable_profiles'] += 1
                        self._audit('profile_skipped', reason='request_button_unknown')
        self._return_to_recommendations()

    def _change_recommendations(self):
        self.next_frame()
        if self._friend_tab() != 'add':
            raise RuntimeError('换一批前页面已变化')
        previous = self.frame[155:551, 48:128, :3].copy()
        start = self.active_time()
        while self.active_time() - start < 13:
            self.next_frame()
            button = [b for b in self.ocr(box=Box(1040, 635, 211, 59), log=False)
                      if b.confidence >= .8 and match_label(normalize_ui_text(b.name).strip('·•丶'),
                                                           ('换一批', '換一批'), anchored=True)]
            if len(button) == 1 and self._friend_tab() == 'add':
                self.click(button[0], down_time=.15)
                return self._stable(lambda: self._recommended_rows() if
                                    cv2.absdiff(previous, self.frame[155:551, 48:128, :3]).mean() > 10 else (),
                                    bool, 'change_batch')
            self.sleep(.7)
        self._capture_delay('change_button')
        return ()

    def _additions(self):
        self._stage('3/3 名片筛选')
        maximum = self._options[self.CFG_MAX_COUNT]
        attempts = self._profile_attempt_limit(self._options) if maximum else 0

        def finished():
            return (self._full or self._report['sent'] >= maximum
                    or (attempts is not None and self._report['screened'] >= attempts))

        if attempts == 0 or self._report['remaining'] >= FRIEND_CAPACITY:
            self._report['add_stopped'] = '已关闭批量添加' if attempts == 0 else '好友已满'
            self._report['final_count'] = self._report['remaining']
            self._audit('add_skipped', reason='disabled' if attempts == 0 else 'full')
            return
        if not self.enter_friend_add_page():
            raise RuntimeError('未打开添加好友页')
        self._full = False
        seen = self._screened_uids
        seen.update(self._excluded_uids)
        empty_batches = 0
        empty_unreadable = 0
        rows = self._stable(self._recommended_rows, bool, 'recommendations')
        if not rows:
            # A resumed task may be looking at a batch that is entirely pending.
            # Only the verified refresh control may replace it, once.
            self._check_owner()
            if self._friend_tab() == 'add':
                self._audit('recommendations_recover', reason='no_available_rows')
                rows = self._change_recommendations()
            if not rows:
                raise RuntimeError('未找到可筛选的推荐好友')
        while rows:
            previous_count = len(seen)
            previous_unreadable = self._report['unreadable_profiles']
            for y in rows:
                self.next_frame()
                if not any(abs(y - current) <= 4 for current in self._recommended_rows()):
                    continue
                self._report['screened'] += 1
                self._screen_profile(y, seen)
                if finished():
                    break
            if finished():
                break
            if len(seen) == previous_count:
                empty_batches += 1
                empty_unreadable += self._report['unreadable_profiles'] - previous_unreadable
            else:
                empty_batches = 0
                empty_unreadable = 0
            if empty_batches >= 3:
                self._report['add_stopped'] = ('连续三批名片存在未识别内容' if empty_unreadable
                                               else '连续三批没有新名片')
                self._report['partial'] = True
                self._audit('add_stopped', reason='unreadable_batches' if empty_unreadable else 'no_new_profiles')
                break
            rows = self._change_recommendations()
            if not rows:
                self._report['add_stopped'] = '未确认换一批'
                self._report['partial'] = True
                self._audit('add_stopped', reason='no_new_batch')
        if not self.enter_friend_page('list'):
            raise RuntimeError('未回到好友列表')
        self._report['final_count'] = self._count_friends()

    def _prepare(self):
        self._options = {k: self.config.get(k, v) for k, v in self.default_config.items()}
        self._remark_targets = dict(add=self._options[self.CFG_REMARK_ADD], update=self._options[self.CFG_REMARK_UPDATE])
        if self._options[self.CLUE] or self._selected_tabs():
            for value in self._remark_targets.values():
                if not isinstance(value, str) or value != value.strip() or (value and not value.isprintable()):
                    raise ValueError('请核对备注文字')

        def checked_int(key):
            value, bounds = self._options[key], self.config_type[key]
            if type(value) is not int or not bounds['min'] <= value <= bounds['max']:
                raise ValueError(key)
            return value

        # Disabled stages may have stale settings. Validate the active ones before any writes.
        self._number_rule = supplement_rule(self._options) if checked_int(self.LIMIT) else None
        if checked_int(self.CFG_MAX_COUNT) and self._profile_attempt_limit(self._options) != 0:
            for low, high in ((self.CFG_AUTHORITY_MIN, self.CFG_AUTHORITY_MAX),
                              (self.CFG_VALLEY_MIN, self.CFG_VALLEY_MAX), (self.CFG_WULING_MIN, self.CFG_WULING_MAX)):
                if checked_int(low) > checked_int(high):
                    raise ValueError(low + '大于上限')
        self._visit_templates = {}
        self._template_cache = {}
        self._active_tab = None
        # Reopening the task after a failure must not send requests back to
        # friends just removed. Only retain exclusions for this owner and game day.
        previous_owner = getattr(self, '_flow_owner', None)
        previous_day = getattr(self, '_day', None)
        previous_uids = getattr(self, '_screened_uids', set()) | getattr(self, '_excluded_uids', set())
        # A removed profile can return without a readable UID on the next run.
        previous_uids.update(getattr(self, '_report', {}).get('candidates', ()))
        previous_keys = getattr(self, '_protect_keys', set()) | getattr(self, '_roster', set())
        previous_protected = getattr(self, '_protected', set()).copy()
        self._roster, self._remark_seen, self._protected, self._protect_keys = set(), set(), set(), set()
        self._excluded_uids = set()
        self._screened_uids = set()
        self._report = dict(exchange='disabled', visitors={}, saved=0, unconfirmed=0,
                            unreadable_rows=0, unreadable_profiles=0,
                            candidates=[], removed=0, screened=0, sent=0)
        self._day = game_day(datetime.now())
        self._numbered_pool = {}
        self._batch_neighbors = set()
        self._begin_account_log(Path('logs/friend_flow'))
        self._flow_owner = self._owner.copy()
        self._flow_window = self._window_identity()
        self._stage_name = '开始'
        self._audit('flow_start', options=self._options)
        if previous_owner == self._flow_owner and previous_day == self._day:
            self._protect_keys.update(previous_keys)
            self._protected.update(previous_protected)
            if previous_keys or previous_protected:
                self._audit('prior_protections', keys=len(previous_keys), uids=len(previous_protected))
            if previous_uids:
                self._screened_uids.update(previous_uids)
                self._audit('prior_exclusions', count=len(previous_uids))

    def run(self):
        self._prepare()
        try:
            self._remarks()
            self._check_owner()
            self._removals()
            self._check_owner()
            self._additions()
            self._check_owner()
            report = self._report
            self._audit('flow_partial' if report.get('partial') else 'flow_complete', **report)
            message = f"已备注 {report['saved']} 人，删除 {report['removed']} 人，已确认发送 {report['sent']} 份申请。"
            if report.get('partial'):
                message = '重捕部分完成，推荐筛选提前结束。' + message
            if report.get('supplement_candidates'):
                message += f" 其中按序号补删 {len(report['supplement_candidates'])} 人。"
            if report['exchange'] not in ('disabled', 'progress'):
                message += ' 线索交流页已跳过。'
            if report['unconfirmed']:
                message += f" 已跳过 {report['unconfirmed']} 位身份待核实的好友。"
            if report['unreadable_rows'] or report['unreadable_profiles']:
                message += (f" 识别未确认，跳过好友列表 {report['unreadable_rows']} 行、"
                            f"推荐名片 {report['unreadable_profiles']} 张。")
            if report.get('add_stopped'):
                message += f" {report['add_stopped']}。"
            self.info_set(self.name, message)
            self.log_info(message, notify=True)
            return report
        except TaskDisabledException:
            self._audit('flow_cancelled', stage=self._stage_name)
            raise
        except Exception as exc:
            self._audit('flow_error', stage=self._stage_name, error=str(exc), report=self._report)
            self._capture_delay('stopped')
            raise

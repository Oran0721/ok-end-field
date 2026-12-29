"""720p navigation from the Dijiang map to the visitor terminal."""
from pathlib import Path
import cv2
from ok import Box

from src.core.ocr_match import match_label
from src.data.FeatureList import FeatureList
from src.tasks.onetime.ExchangeRemarkFriendsTask import OwnerReadError
from src.tasks.onetime.friend_flow_vision import ui_anchor


SHIP_MAP_ROI = (35, 55, 1150, 590)


class VisitorPositionLost(RuntimeError):
    """Only a verified return to the world or terminal can resume this route."""


def _key_contrast(image):
    # At 720p the translucent F spans two different wall colours. Remove each
    # scanline's background without blurring the narrow strokes of the letter.
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY).astype('float32')
    return gray - gray.mean(axis=1, keepdims=True)


class VisitorRoute:
    def _route_words(self, roi):
        return [''.join(str(b.name).split()) for b in self.ocr(box=Box(*roi), log=False) if b.confidence >= .7]

    def _route_match(self, name, roi, minimum):
        x, y, w, h = roi
        template = cv2.imread(str(Path('assets/visitor_route') / (name + '.png')))
        if template is None:
            raise RuntimeError('訪客導航模板缺失')
        area = self.frame[y:y+h, x:x+w, :3]
        _, score, _, pos = cv2.minMaxLoc(cv2.matchTemplate(area, template, cv2.TM_CCOEFF_NORMED))
        center = x + pos[0] + template.shape[1]//2, y + pos[1] + template.shape[0]//2
        if name != 'visitor_interact_f':
            return center if score >= minimum else None
        if score >= minimum and abs(center[0] - 824) <= 3 and abs(center[1] - 484) <= 3:
            return center
        # Search only the aligned key slot. A brighter edge elsewhere in the
        # prompt must not displace the genuine glyph or pass for a key.
        slot = self.frame[475:493, 815:833, :3]
        glyph = template[3:-3, 3:-3]
        if slot.shape[:2] != (18, 18) or glyph.shape[:2] != (12, 12):
            return None
        _, score, _, pos = cv2.minMaxLoc(cv2.matchTemplate(slot, glyph, cv2.TM_CCOEFF_NORMED))
        if score >= .93:
            return 821 + pos[0], 481 + pos[1]
        # Locate first, then centre exactly the same 12 columns on both sides.
        # Including the key border in the mean distorts low-contrast frames.
        target = _key_contrast(glyph)
        _, _, _, (dx, dy) = cv2.minMaxLoc(cv2.matchTemplate(_key_contrast(slot), target, cv2.TM_CCOEFF_NORMED))
        patch = _key_contrast(slot[dy:dy+12, dx:dx+12])
        if patch.max() >= 45 and cv2.matchTemplate(patch, target, cv2.TM_CCOEFF_NORMED)[0, 0] >= .95:
            return 821 + dx, 481 + dy

    def _route_prompt(self, names):
        if not self._route_match('visitor_interact_f', (805, 460, 38, 48), .72):
            return False
        # Other consoles share the icon. Match the whole localized caption, or
        # read the wording when the current rendering differs from the reference.
        for label, template in (('访客记录', 'visitor_terminal'), ('訪客紀錄', 'visitor_terminal_tw')):
            if label in names and self._route_match(template, (841, 470, 105, 28), .94):
                return True
        words = self._route_words((862, 455, 163, 60))
        return any(match_label(word, names) for word in words)

    def _entry_prompt(self):
        return self._route_prompt(('访客记录','訪客記錄','訪客紀錄')) or super()._entry_prompt()

    def _route_hud(self):
        if ui_anchor(self.frame, 'hud_esc', (1214, 0, 54, 64), .92):
            return True
        return 'ESC' in [w.upper() for w in self._route_words((850,0,430,90))]

    def _ship_map(self):
        return any('帝江' in w for w in self._route_words((5,5,230,46)))

    def _platform_panel(self):
        text = ''.join(self._route_words((930,35,340,120)))
        return ('传送台' in text or '傳送台' in text) and '帝江' in text

    def _route_state(self):
        self.next_frame()
        if self._in_visitor():
            return 'records'
        if self._entry_prompt():
            return 'prompt'
        if self._ship_map():
            return 'platform' if self._platform_panel() else 'map'
        if self._route_hud():
            return 'world'
        if self._in_exchange():
            return 'progress'
        if self._marker('details_button', (770,510,254,110)):
            return 'reception'
        title = ''.join(self._route_words((10,10,200,100)))
        reports = ('运转报告', '運轉報告')
        if any(s in title for s in reports) or match_label(title, reports):
            return 'rooms'
        return 'unknown'

    def _platform_evidence(self):
        # The interaction ring and its label can appear well after the HUD.
        # The neighbouring map icons, unlike the billboard, are fixed at spawn.
        if not self._route_hud():
            return 'no_hud'
        if self._route_match('platform_minimap', (70, 81, 81, 78), .90):
            return 'minimap'
        if any(match_label(w, ('拜访好友', '拜訪好友')) for w in self._route_words((862, 455, 163, 60))):
            return 'label'
        return 'no_landmark'

    def _wait_for_platform(self):
        consecutive = 0
        for attempt in range(10):
            if attempt:
                self.sleep(.4)
            self.next_frame()
            # Never carry the previous good heading through a loading frame.
            angle, score = self.get_arrow_angle(target_image=self.frame, smoothing_threshold=None)
            evidence = self._platform_evidence() if score >= .82 and abs(angle - 270) <= 12 else 'heading'
            consecutive = consecutive + 1 if evidence in ('minimap', 'label') else 0
            self._audit('visitor_landing', attempt=attempt + 1, angle=float(angle), confidence=float(score),
                        evidence=evidence, consecutive=consecutive)
            if consecutive == 2:
                self._check_owner()
                return
        raise VisitorPositionLost('未確認傳送台落點與初始朝向')

    def _walk_west(self):
        # Turning the camera alone does not rotate the stationary character.
        # Synchronize with a short tap and check the minimap before each step.
        self._wait_for_platform()
        gain = next((t.yaw_per_pixel() for t in self.executor.get_all_tasks() if hasattr(t,'yaw_per_pixel')), .12656)
        if not .025 < gain < .6:
            raise RuntimeError('視角靈敏度無效')
        if not self.active_and_send_mouse_delta(round(180/gain),0,activate=True):
            raise RuntimeError('視角轉動失敗')
        self.sleep(.55)
        self.send_key('w', down_time=.14)
        self.sleep(.55)
        for i in range(11):
            self.next_frame()
            if self._entry_prompt():
                return
            angle, score = self.get_arrow_angle(target_image=self.frame, smoothing_threshold=None)
            self._audit('west_step', step=i, angle=float(angle), confidence=float(score))
            if score < .8 or abs(angle-90)>12 or not self._route_hud():
                break
            self.send_key('w', down_time=.3)
            self.sleep(.35)
        if not self._wait_for(self._entry_prompt, timeout=2):
            raise VisitorPositionLost('未確認訪客記錄提示，已停止前進')

    def _open_ship_map(self):
        self.press_key('m')
        self.sleep(1.5)
        if not self._wait_for(self._ship_map, timeout=4):
            raise RuntimeError('請先進入帝江號')

    def _visitor_map_pin(self, *, allow_detour):
        # The player marker can cover the visitor platform. Only use an ordinary
        # waypoint if the same icon is visible on two consecutive ship-map frames.
        previous = None
        for attempt in range(3):
            if attempt:
                self.sleep(.4)
                self.next_frame()
            if not self._ship_map():
                raise RuntimeError('未確認帝江號地圖，停止導航')
            pin = self._route_match('dijiang_platform', SHIP_MAP_ROI, .86)
            if pin:
                return pin, False
            if not allow_detour:
                continue
            point = self.find_one(FeatureList.transfer_point, box=Box(*SHIP_MAP_ROI), threshold=.72)
            if not point:
                previous = None
                continue
            center = point.x + point.width // 2, point.y + point.height // 2
            if previous and all(abs(a - b) <= 3 for a, b in zip(previous, center)):
                if self._route_transfer_button() or self._platform_panel():
                    raise RuntimeError('地圖已有傳送面板，停止選擇備用傳送點')
                return center, True
            previous = center
        if allow_detour:
            raise RuntimeError('未定位會客室下方傳送台，也未確認穩定的備用傳送點')
        raise RuntimeError('繞行後仍未定位會客室下方傳送台')

    def _route_transfer_button(self):
        return any('传送' in w or '傳送' in w for w in self._route_words((1030, 625, 235, 75)))

    def _detour_panel(self):
        # A waypoint must offer a direct transfer on this ship, not a tracking action.
        if not self._ship_map() or self._platform_panel():
            return False
        return any(w in ('传送', '傳送') for w in self._route_words((1030, 625, 235, 75)))

    def _route_transfer(self, *, detour=False):
        if detour:
            if not self._wait_for(self._detour_panel, timeout=4):
                raise RuntimeError('未確認帝江號備用傳送點')
        elif not self._route_transfer_button():
            raise RuntimeError('未確認傳送按鈕')
        self.click(1180, 661, down_time=.1, after_sleep=3)
        if not self._wait_for(self._route_hud, timeout=60):
            raise RuntimeError('傳送未結束')
        self.sleep(1.5)
        try:
            self._check_owner()
        except OwnerReadError as exc:
            # The bright landing effect can corrupt several zooms of one frame.
            # Keep the original account lock. No interaction until two fresh
            # frames both independently pass the normal owner and day checks.
            self._audit('transfer_owner_retry', detour=detour, reason=str(exc))
            for delay in (1.5, .5):
                self.sleep(delay)
                self._check_owner()
                if not self._route_hud():
                    raise RuntimeError('傳送後畫面已變更，停止導航')
            self._audit('transfer_owner_verified', detour=detour)

    def _recover_visitor_position(self, reason, allowed):
        # Re-establish where the game actually is before considering any input.
        # In particular, never send a second F during the transition to records.
        previous = None
        for attempt in range(5):
            self.sleep(.45)
            state = self._route_state()
            self._audit('visitor_recheck', reason=reason, attempt=attempt + 1, state=state)
            if state in allowed and previous == state:
                self._check_owner()
                return state
            previous = state
        raise RuntimeError(f'访客导航恢复时页面未确认 ({reason})')

    def _open_visitor(self):
        detoured = rerouted = False
        for _ in range(14):
            state = self._route_state()
            self._audit('visitor_route', state=state)
            if state == 'unknown':
                state = self._recover_visitor_position('transition', {'world', 'records', 'prompt', 'map', 'platform'})
            if state in ('records', 'prompt'):
                if super()._open_visitor():
                    return True
                state = self._recover_visitor_position('entry', {'records', 'prompt'})
                if state == 'records':
                    return True
                # The base method re-reads the prompt before trying F again.
                return super()._open_visitor()
            if state in ('progress','reception','rooms'):
                self.send_key('esc')
                self.sleep(1.5)
            elif state == 'world':
                self._open_ship_map()
            elif state == 'map':
                pin, detour = self._visitor_map_pin(allow_detour=not detoured)
                self._audit('visitor_pin', pin=pin, detour=detour)
                self.click(*pin, down_time=.1, after_sleep=1)
                if detour:
                    self._route_transfer(detour=True)
                    detoured = True
                    self._audit('visitor_detour_arrived')
                    self._open_ship_map()
                    continue
                if not self._wait_for(self._platform_panel, timeout=4):
                    raise RuntimeError('未確認帝江號傳送台')
            elif state == 'platform':
                self._route_transfer()
                try:
                    self._walk_west()
                except VisitorPositionLost as exc:
                    # No visitor data has been edited on this route. A missed
                    # landing can restart navigation once, never the whole job.
                    state = self._recover_visitor_position(str(exc), {'world', 'prompt', 'records'})
                    if state == 'world':
                        if rerouted:
                            raise
                        rerouted = True
                        self._audit('visitor_reroute', reason=str(exc))
                        self._open_ship_map()
                    elif state == 'records':
                        return True
            else:
                raise RuntimeError('畫面未辨識，停止導航')
        return False

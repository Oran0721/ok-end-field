"""批量给好友写备注。

两条逻辑
--------
1. **未备注的好友**：写入「未备注时写入的备注」（下称 A）。
2. **已有备注的好友**：满足筛选条件、且当前备注既不是 A 也不是 B 时，更新为
   「已有备注时更新为」（下称 B）。

备注已经等于 A 或 B 的好友一律跳过，因此任务可以反复运行，不会重复点开同一批人。

实现上按「备注只可能是小写英文字母与数字」来处理，不做额外的字符校验或清理。
两项都留空时任务直接停止；只填一项则只执行对应那条逻辑。

开启「自检模式」时只走一遍界面并截图 + 打印 OCR 结果（不写任何备注），用于校准
「备注按钮 / 输入框 / 确认按钮」的 ROI。

流程
----
1. 大世界 → Alt+点左上角菜单 → 「好友」→ 好友列表（与批量加好友同一套导航）；
2. 用好友行里的「进船」按钮定位行，OCR 读出「名字#编号（备注）」；
3. 按上面两条逻辑算出目标备注 → 点开好友资料 → 点「备注」→ 清空并粘贴 → 确认 → 返回；
4. 处理完一屏就滚动，列表到底即结束。

坐标按 **1280x720** 标定，运行时按 ``screen_width / 1280`` 等比
换算 ROI 与模板，1080P 同样可用。OCR 文案只写简体中文。
"""

from typing import ClassVar

from qfluentwidgets import FluentIcon

from src.tasks.mixin.common import Common
from src.tasks.onetime.FriendVisitAdvanced import CLUE_AVAILABLE_OFFSET, FriendVisitAdvancedMixin
from src.tasks.onetime.remark_values import remark_values, skip_remark

VISIT_TEMPLATE_DIR = "friend_visit"

# ---- 1280x720 标定 ----
#: 好友资料页里「备注」按钮的候选区域
PROFILE_REMARK_ROI = (360, 260, 560, 280)
#: 备注输入弹窗：输入框区域
REMARK_INPUT_ROI = (380, 240, 520, 200)
#: 备注输入弹窗：确认按钮区域
REMARK_CONFIRM_ROI = (380, 460, 520, 180)
#: 单次运行最多尝试的好友行数（防止异常空转）
MAX_ROUNDS = 300
#: 自检模式的截图输出目录（不放在 screenshots/ 下，那个目录每次启动会被清空）
DIAGNOSTIC_DIR = "diagnostics/remark_capture"


class BatchRemarkFriendsTask(FriendVisitAdvancedMixin, Common):
    """按「未备注写 A / 已有备注改 B」两条逻辑批量写好友备注。"""

    CFG_REMARK_ADD = "未备注时写入的备注"
    CFG_REMARK_UPDATE = "已有备注时更新为"
    CFG_MAX_COUNT = "最大处理数量"
    CFG_CLUE_ONLY = "只处理可交流情报的好友"
    CFG_DIAGNOSE = "自检模式（只采图，不写备注）"

    #: 旧版本只有一个「备注内容」，语义是「写给没有备注的好友」，对应新的 A。
    config_key_migrations: ClassVar[dict[str, str]] = {"备注内容": CFG_REMARK_ADD}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = "好友批量备注"
        self.icon = FluentIcon.PEOPLE
        self.group_name = "日常任务"
        self.group_icon = FluentIcon.CALENDAR
        self.description = "批量写好友备注：未备注的写成 A，已有备注的更新为 B，已等于 A 或 B 的跳过。"
        self.default_config.update(
            {
                self.CFG_REMARK_ADD: "",
                self.CFG_REMARK_UPDATE: "",
                self.CFG_MAX_COUNT: 0,
                self.CFG_CLUE_ONLY: False,
                self.CFG_DIAGNOSE: False,
            }
        )
        self.config_type[self.CFG_MAX_COUNT] = {"min": 0, "max": 200}
        self.config_description.update(
            {
                self.CFG_REMARK_ADD: "还没有备注的好友写成这个备注（A）。留空表示不处理这一类。",
                self.CFG_REMARK_UPDATE: (
                    "已有备注的好友更新为这个备注（B）；当前备注等于 A 或 B 的会跳过。留空表示不处理这一类。"
                ),
                self.CFG_MAX_COUNT: "本次最多处理多少个好友，0 表示不限制。",
                self.CFG_CLUE_ONLY: (
                    "开启后只处理列表里带「可情报交流」标记的好友，其它好友跳过。\n上面两条逻辑都受这个开关约束。"
                ),
                self.CFG_DIAGNOSE: (
                    "开启后只走一遍界面并截图 + 打印 OCR 结果，不写入任何备注。\n"
                    "用于校准「备注按钮 / 输入框 / 确认按钮」的位置，平时保持关闭。"
                ),
            }
        )

    # ---------- 入口 ----------

    def run(self):
        self._visit_templates = {}
        self._list_snapshot = None
        self.log_info(f"当前分辨率 {self.screen_width}x{self.screen_height}，备注坐标按 1280x720 等比换算")

        if bool(self.config.get(self.CFG_DIAGNOSE, False)):
            self.run_diagnosis()
            return

        add_text = self.remark_setting(self.CFG_REMARK_ADD)
        update_text = self.remark_setting(self.CFG_REMARK_UPDATE)
        if not add_text and not update_text:
            self.log_error("「未备注时写入的备注」与「已有备注时更新为」至少要填一项，任务已停止")
            return
        if add_text and add_text == update_text:
            self.log_warning("两项备注内容相同：已有备注的好友会被全部跳过，只处理未备注的好友")

        if not self.adv_enter_friend_list():
            self.log_error("未能进入好友列表，好友批量备注结束")
            return

        max_count = int(self.config.get(self.CFG_MAX_COUNT, 0) or 0)
        clue_only = bool(self.config.get(self.CFG_CLUE_ONLY, False))

        handled = 0
        visited = set()
        rounds = 0
        while not self.exit_is_set():
            rounds += 1
            if rounds > MAX_ROUNDS:
                self.log_warning("处理轮次过多，提前结束")
                break
            action = self.pick_row_to_remark(visited, clue_only, add_text, update_text)
            if action is None:
                if self.adv_list_at_bottom():
                    self.log_info("好友列表已扫到底")
                    break
                self.adv_scroll_list()
                continue
            row, target = action
            visited.add(row["key"])
            if self.remark_one(row, target):
                handled += 1
                verb = "添加备注" if not row.get("remark") else "更新备注"
                self.log_info(f"已为好友 {row['text']} {verb}：{target}")
            else:
                self.log_warning(f"好友 {row['text']} 备注失败，跳过", images=[self.frame])
            if max_count and handled >= max_count:
                self.log_info(f"已达到最大处理数量 {max_count}，结束")
                break
        self.log_info(f"好友批量备注结束，本次处理 {handled} 位好友")

    # ---------- 配置 ----------

    def remark_setting(self, key):
        """读取一项备注配置；留空表示关闭对应那条逻辑。"""
        return str(self.config.get(key, "") or "").strip()

    # ---------- 自检（校准 ROI 用） ----------

    def run_diagnosis(self):
        """把「好友列表 → 好友资料 → 备注弹窗」三屏采下来并打印 OCR 结果。

        不输入任何文本、不点确认，最后退回好友列表。
        """
        shots = []
        if not self.adv_enter_friend_list():
            self.log_error("未能进入好友列表，自检结束")
            return

        shots.append(self._save_frame("1_friend_list"))
        rows = self.adv_scan_rows()
        self.log_info(f"好友列表可见 {len(rows)} 行")
        for row in rows[:5]:
            self.log_info(
                f"  行 text={row['text']!r} key={row['key']!r} "
                f"remark={row['remark']} remark_text={row.get('remark_text')!r}"
            )
        if not rows:
            self.log_warning("没有扫到好友行，无法继续自检（先确认 EnterButton 模板与名字 OCR）")
            return

        row = rows[0]
        self.log_info(f"点击第一位好友的名字框：{row['text']!r}")
        self.click(row["name_box"], after_sleep=1.5)
        shots.append(self._save_frame("2_after_click_name"))
        self.log_info("=== 点击名字框之后的整屏 OCR（用来判断进的是资料页还是私聊）===")
        self._dump_ocr("整屏", None, limit=30)
        self.log_info("=== 资料页按钮区 PROFILE_REMARK_ROI ===")
        self._dump_ocr("PROFILE_REMARK_ROI", self.adv_box(PROFILE_REMARK_ROI), limit=15)

        button = self.adv_find_text(self.adv_box(PROFILE_REMARK_ROI), self.lang.friend_mixin.remark_entry, 0.6)
        if button is None:
            self.log_warning("PROFILE_REMARK_ROI 里没有找到「备注」按钮，请按截图调整该 ROI")
            return
        self.log_info(f"找到「备注」按钮：{button.name!r} @ ({button.x},{button.y},{button.width},{button.height})")
        self.click(button, after_sleep=1.5)
        shots.append(self._save_frame("3_remark_popup"))
        self.log_info("=== 备注弹窗输入框区 REMARK_INPUT_ROI ===")
        self._dump_ocr("REMARK_INPUT_ROI", self.adv_box(REMARK_INPUT_ROI), limit=15)
        self.log_info("=== 备注弹窗确认按钮区 REMARK_CONFIRM_ROI ===")
        self._dump_ocr("REMARK_CONFIRM_ROI", self.adv_box(REMARK_CONFIRM_ROI), limit=15)

        for _ in range(2):
            self.back()
            self.sleep(0.8)
            if self.adv_in_friend_list():
                break
        self.log_info("自检完成（未写入任何备注）。截图：" + ", ".join(shots))

    def _save_frame(self, tag):
        """把当前帧存到 diagnostics/remark_capture 下，返回路径。"""
        import os
        import time

        import cv2

        os.makedirs(DIAGNOSTIC_DIR, exist_ok=True)
        path = os.path.join(DIAGNOSTIC_DIR, f"{time.strftime('%m%d_%H%M%S')}_{tag}.png")
        cv2.imwrite(path, self.frame)
        self.log_info(f"已保存截图：{path}")
        return path

    def _dump_ocr(self, tag, box, limit=20):
        """打印一个区域内所有 OCR 文本及屏幕坐标，用于校准 ROI。"""
        try:
            boxes = self.ocr(box=box, log=True) if box is not None else self.ocr(log=True)
        except Exception as exc:  # 自检失败不应中断任务
            self.log_warning(f"{tag} OCR 失败：{exc}")
            return
        if not boxes:
            self.log_warning(f"{tag}：没有识别到文字")
            return
        self.log_info(f"{tag}：识别到 {len(boxes)} 条")
        for found in boxes[:limit]:
            confidence = getattr(found, "confidence", 0) or 0
            self.log_info(
                f"    {found.name!r} conf={confidence:.2f} @ ({found.x},{found.y},{found.width},{found.height})"
            )

    # ---------- 筛选 ----------

    def pick_row_to_remark(self, visited, clue_only, add_text="", update_text=""):
        """挑下一位需要改备注的好友，返回 ``(行, 目标备注)``；没有则返回 ``None``。"""
        for row in self.adv_scan_rows():
            if row["key"] in visited:
                continue
            if clue_only and not self.row_clue_available(row):
                continue
            target = self.remark_target(row, add_text, update_text)
            if target:
                return row, target
        return None

    @staticmethod
    def remark_target(row, add_text="", update_text=""):
        """按两条逻辑给出该好友的目标备注；返回空串表示这位好友跳过。"""
        current = (row.get("remark_text") or "").strip()
        if skip_remark(current, add_text, update_text):
            return ""
        return remark_values(update_text if row.get('remark') else add_text)[0]

    def row_clue_available(self, row):
        """行内是否带「可情报交流」标记。"""
        region = self.adv_offset_box(row["enter"], CLUE_AVAILABLE_OFFSET)
        return self.adv_find_one(f"{VISIT_TEMPLATE_DIR}/ClueExchangeAvailable.png", region) is not None

    # ---------- 单个好友 ----------

    def remark_one(self, row, remark):
        self.click(row["name_box"], after_sleep=1.0)
        if not self.open_remark_editor():
            return False
        try:
            self.input_remark_text(remark)
            if not self.confirm_remark():
                return False
        finally:
            self.back_to_friend_list()
        if not self.remark_visible_in_list(row["key"]):
            self.log_warning("返回列表后没有看到新备注，界面可能已经变化，请检查截图", images=[self.frame])
        return True

    def remark_visible_in_list(self, key):
        """回列表后确认该好友已经带上备注。"""
        for row in self.adv_scan_rows():
            if row["key"] == key:
                return bool(row["remark"])
        return False

    def open_remark_editor(self):
        """在好友资料页点「备注」。"""
        for _ in range(2):
            button = self.adv_find_text(self.adv_box(PROFILE_REMARK_ROI), self.lang.friend_mixin.remark_entry, 0.6)
            if button is not None:
                self.click(button, after_sleep=1.0)
                return True
            # 有些界面要先从好友菜单进「好友资料」页
            profile = self.adv_find_one(
                f"{VISIT_TEMPLATE_DIR}/FriendsProfile1.png", self.adv_box((450, 0, 400, 70))
            ) or self.adv_find_one(f"{VISIT_TEMPLATE_DIR}/FriendsProfile2.png", self.adv_box((450, 0, 400, 70)))
            if profile is None:
                break
            self.click(profile, after_sleep=1.2)
        self.log_warning("没有找到好友资料里的「备注」入口")
        return False

    def input_remark_text(self, remark):
        """清空备注输入框并粘贴新文本（剪贴板粘贴，ASCII 与中文都可用）。"""
        import pyautogui
        import pyperclip

        self.click(self.adv_box(REMARK_INPUT_ROI), after_sleep=0.6)
        pyautogui.hotkey("ctrl", "a")
        self.sleep(0.2)
        pyautogui.press("delete")
        self.sleep(0.2)
        pyperclip.copy(remark)
        pyautogui.hotkey("ctrl", "v")
        self.sleep(0.6)

    def confirm_remark(self):
        button = self.adv_find_text(self.adv_box(REMARK_CONFIRM_ROI), self.lang.friend_mixin.remark_confirm, 0.6)
        if button is not None:
            self.click(button, after_sleep=0.8)
            return True
        if self.click_confirm(time_out=3, recheck_time=0):
            return True
        self.log_warning("没有找到备注确认按钮")
        return False

    def back_to_friend_list(self):
        for _ in range(3):
            self.back()
            self.sleep(0.8)
            if self.adv_in_friend_list() and self.adv_wait_list_loaded(time_out=5):
                return True
        return False

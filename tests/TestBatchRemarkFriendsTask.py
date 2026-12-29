import unittest
from types import SimpleNamespace

import numpy as np
from ok.feature.Box import Box

from src.tasks.onetime.BatchRemarkFriendsTask import VISIT_TEMPLATE_DIR, BatchRemarkFriendsTask


class _RemarkHarness(BatchRemarkFriendsTask):
    """只验证选人与配置校验，设备与 OCR 全部用最小替身。"""

    screen_width = 1920
    screen_height = 1080

    def __init__(self, rows, clue_keys=None, config=None):
        self.config = dict(config or {})
        self._rows = rows
        self._clue_keys = set(clue_keys or ())
        self._visit_templates = {}
        self._list_snapshot = None

    def adv_scan_rows(self):
        return self._rows

    def row_clue_available(self, row):
        return row["key"] in self._clue_keys

    def adv_offset_box(self, box, offset):
        return box


def _row(text, remark=""):
    """``remark`` 为空串表示没有备注，否则是当前备注文本。"""
    return {
        "text": text,
        "key": BatchRemarkFriendsTask.adv_row_key(text),
        "remark": bool(remark),
        "remark_text": remark,
        "enter": Box(0, 0, 10, 10),
        "name_box": Box(0, 0, 100, 10),
    }


def _silent(task, errors=None, infos=None):
    container_e = errors if errors is not None else []
    container_i = infos if infos is not None else []
    task.log_error = lambda message, *a, **k: container_e.append(message)
    task.log_info = lambda message, *a, **k: container_i.append(message)
    task.log_warning = lambda message, *a, **k: container_i.append(message)
    return container_e, container_i


ADD = "abc123"
UPDATE = "xyz789"


class TestRemarkTarget(unittest.TestCase):
    """两条逻辑的判定：未备注→A，已有备注→B，已是 A/B 跳过。"""

    def test_unremarked_friend_gets_remark_a(self):
        self.assertEqual(BatchRemarkFriendsTask.remark_target(_row("甲#1"), ADD, UPDATE), ADD)

    def test_remarked_friend_gets_remark_b(self):
        self.assertEqual(BatchRemarkFriendsTask.remark_target(_row("甲#1", "oldnote"), ADD, UPDATE), UPDATE)

    def test_remarked_friend_already_a_is_skipped(self):
        self.assertEqual(BatchRemarkFriendsTask.remark_target(_row("甲#1", ADD), ADD, UPDATE), "")

    def test_remarked_friend_already_b_is_skipped(self):
        self.assertEqual(BatchRemarkFriendsTask.remark_target(_row("甲#1", UPDATE), ADD, UPDATE), "")

    def test_unremarked_friend_skipped_when_a_empty(self):
        self.assertEqual(BatchRemarkFriendsTask.remark_target(_row("甲#1"), "", UPDATE), "")

    def test_remarked_friend_skipped_when_b_empty(self):
        self.assertEqual(BatchRemarkFriendsTask.remark_target(_row("甲#1", "oldnote"), ADD, ""), "")

    def test_remarked_friend_without_readable_text_still_updates(self):
        # 列表里只看到括号、读不出内容时，无法证明等于 A/B，按需要更新处理
        row = _row("甲#1", "old")
        row["remark"] = True
        row["remark_text"] = ""
        self.assertEqual(BatchRemarkFriendsTask.remark_target(row, ADD, UPDATE), UPDATE)


class TestPickRowToRemark(unittest.TestCase):
    def test_returns_row_and_target(self):
        task = _RemarkHarness([_row("甲#1"), _row("乙#2", "old")])
        row, target = task.pick_row_to_remark(set(), False, ADD, UPDATE)
        self.assertEqual(row["key"], "甲#1")
        self.assertEqual(target, ADD)

    def test_skips_already_visited_friends(self):
        task = _RemarkHarness([_row("甲#1"), _row("乙#2", "old")])
        row, target = task.pick_row_to_remark({"甲#1"}, False, ADD, UPDATE)
        self.assertEqual(row["key"], "乙#2")
        self.assertEqual(target, UPDATE)

    def test_returns_none_when_every_friend_is_done(self):
        task = _RemarkHarness([_row("甲#1", ADD), _row("乙#2", UPDATE)])
        self.assertIsNone(task.pick_row_to_remark(set(), False, ADD, UPDATE))

    def test_clue_only_filter_applies_to_both_logics(self):
        task = _RemarkHarness([_row("甲#1"), _row("乙#2", "old")], clue_keys={"乙#2"})
        row, target = task.pick_row_to_remark(set(), True, ADD, UPDATE)
        self.assertEqual(row["key"], "乙#2")
        self.assertEqual(target, UPDATE)

    def test_row_with_remark_before_id_is_treated_as_remarked(self):
        row = _row("甲#1", UPDATE)
        row["text"] = f"（昵称）甲#1（{UPDATE}）"
        task = _RemarkHarness([row])
        self.assertIsNone(task.pick_row_to_remark(set(), False, ADD, UPDATE))


class TestClueAvailability(unittest.TestCase):
    def setUp(self):
        self.task = object.__new__(BatchRemarkFriendsTask)
        self.task._executor = SimpleNamespace(
            frame=np.zeros((720, 1280, 3), dtype=np.uint8), method=SimpleNamespace(width=1280, height=720)
        )

    def _place(self, name, x, y):
        template = self.task.adv_load_template(f"{VISIT_TEMPLATE_DIR}/{name}.png")
        self.assertIsNotNone(template)
        height, width = template.shape[:2]
        self.task.frame[y : y + height, x : x + width] = template

    def test_filter_matches_only_the_marked_row_in_the_scan_area(self):
        for y in (162, 266, 579):
            self._place("EnterButton", 1176, y)
        self._place("ClueExchangeAvailable", 1205, 257)
        self._place("ClueExchangeAvailable", 1205, 570)
        self.task.ocr = lambda box, **kwargs: [Box(box.x, box.y, 80, 18, 0.99, f"Example#{box.y}")]

        # The last icon is visible but its entry button extends past the scan area.
        rows = self.task.adv_scan_rows()
        self.assertCountEqual([row["enter"].y for row in rows], [162, 266])
        row, target = self.task.pick_row_to_remark(set(), True, ADD, UPDATE)
        self.assertEqual((row["enter"].y, target), (266, ADD))
        visited = {row["key"]}
        self.assertIsNone(self.task.pick_row_to_remark(visited, True, ADD, UPDATE))
        other, _ = self.task.pick_row_to_remark(visited, False, ADD, UPDATE)
        self.assertEqual(other["enter"].y, 162)

    def test_clipped_region_smaller_than_icon_is_not_eligible(self):
        self.assertFalse(self.task.row_clue_available({"enter": Box(1275, 718, 30, 30)}))


class TestRemarkSetting(unittest.TestCase):
    """备注配置只做去空白读取，不做字符校验。"""

    def test_value_is_passed_through(self):
        task = _RemarkHarness([], config={BatchRemarkFriendsTask.CFG_REMARK_ADD: "abc123"})
        self.assertEqual(task.remark_setting(BatchRemarkFriendsTask.CFG_REMARK_ADD), "abc123")

    def test_surrounding_whitespace_is_stripped(self):
        task = _RemarkHarness([], config={BatchRemarkFriendsTask.CFG_REMARK_ADD: "  abc  "})
        self.assertEqual(task.remark_setting(BatchRemarkFriendsTask.CFG_REMARK_ADD), "abc")

    def test_blank_means_disabled(self):
        task = _RemarkHarness([])
        self.assertEqual(task.remark_setting(BatchRemarkFriendsTask.CFG_REMARK_ADD), "")


class TestRunGuards(unittest.TestCase):
    def _run(self, task):
        # TopmostMixin 会给 run() 套一层，这里直接调用原始实现。
        BatchRemarkFriendsTask.run.__wrapped__(task)

    def _navigated(self, task):
        calls = []

        def enter():
            calls.append("enter")
            return True

        task.adv_enter_friend_list = enter
        task.exit_is_set = lambda: False
        return calls

    def test_both_blank_stops_before_navigation(self):
        task = _RemarkHarness([_row("甲#1")])
        calls = self._navigated(task)
        errors, _ = _silent(task)
        self._run(task)
        self.assertTrue(any("至少要填一项" in message for message in errors))
        self.assertEqual(calls, [])


class TestDiagnosisMode(unittest.TestCase):
    """自检模式只采图，不走正常写备注流程。"""

    def test_diagnose_switch_skips_normal_flow(self):
        task = _RemarkHarness([_row("甲#1")], config={BatchRemarkFriendsTask.CFG_DIAGNOSE: True})
        _silent(task)
        calls = []
        task.run_diagnosis = lambda: calls.append("diagnosis")
        task.adv_enter_friend_list = lambda: calls.append("normal") or True
        BatchRemarkFriendsTask.run.__wrapped__(task)
        self.assertEqual(calls, ["diagnosis"])

    def test_dump_ocr_logs_name_and_position(self):
        task = _RemarkHarness([])
        infos, warnings = [], []
        task.log_info = lambda message, *a, **k: infos.append(message)
        task.log_warning = lambda message, *a, **k: warnings.append(message)
        task.ocr = lambda **kwargs: [Box(10, 20, 30, 15, 0.92, "备注")]
        task._dump_ocr("区域", Box(0, 0, 100, 100))
        self.assertTrue(any("备注" in message and "(10,20,30,15)" in message for message in infos))
        self.assertEqual(warnings, [])

    def test_dump_ocr_reports_empty_region(self):
        task = _RemarkHarness([])
        warnings = []
        task.log_info = lambda message, *a, **k: None
        task.log_warning = lambda message, *a, **k: warnings.append(message)
        task.ocr = lambda **kwargs: []
        task._dump_ocr("区域", Box(0, 0, 100, 100))
        self.assertTrue(any("没有识别到文字" in message for message in warnings))


class TestConfigMigration(unittest.TestCase):
    """旧的单一「备注内容」要迁移到新的 A，且不能覆盖已有的新值。"""

    def _migrations(self):
        from src.core.config_migration import collect_config_migrations

        keys, _ = collect_config_migrations(BatchRemarkFriendsTask)
        return keys

    def test_legacy_remark_key_is_collected_from_mro(self):
        self.assertEqual(self._migrations().get("备注内容"), BatchRemarkFriendsTask.CFG_REMARK_ADD)

    def test_old_only_value_is_copied_to_new_key(self):
        from src.core.config_migration import copy_migrated_config_keys

        config = {"备注内容": "abc123"}
        self.assertTrue(copy_migrated_config_keys(config, self._migrations()))
        self.assertEqual(config[BatchRemarkFriendsTask.CFG_REMARK_ADD], "abc123")

    def test_existing_new_value_wins(self):
        from src.core.config_migration import copy_migrated_config_keys

        config = {"备注内容": "old1", BatchRemarkFriendsTask.CFG_REMARK_ADD: "new1"}
        copy_migrated_config_keys(config, self._migrations())
        self.assertEqual(config[BatchRemarkFriendsTask.CFG_REMARK_ADD], "new1")

    def test_missing_data_is_noop(self):
        from src.core.config_migration import copy_migrated_config_keys

        config = {}
        copy_migrated_config_keys(config, self._migrations())
        self.assertNotIn(BatchRemarkFriendsTask.CFG_REMARK_ADD, config)

    def test_new_keys_are_distinct(self):
        self.assertNotEqual(BatchRemarkFriendsTask.CFG_REMARK_ADD, BatchRemarkFriendsTask.CFG_REMARK_UPDATE)


class TestRemarkTextParsing(unittest.TestCase):
    """列表行文本里括号内容是备注文本，取最后一组。"""

    def test_extracts_trailing_remark(self):
        from src.tasks.onetime.FriendVisitAdvanced import REMARK_TEXT_PATTERN

        self.assertEqual(REMARK_TEXT_PATTERN.findall("甲#12345（自动备注）")[-1], "自动备注")
        self.assertEqual(REMARK_TEXT_PATTERN.findall("（昵称）甲#12345（旧备注）")[-1], "旧备注")
        self.assertEqual(REMARK_TEXT_PATTERN.findall("甲#12345"), [])


if __name__ == "__main__":
    unittest.main()

"""好友功能的 OCR 文案必须同时覆盖简体与繁体。

好友相关的匹配串现在统一放在 ``assets/lang/friend_mixin.json``，每个 key 都有
``zh_CN`` 与 ``zh_TW`` 两个节点。这个测试把两份文案对着预期样例比一遍，防止以后
改文案时只改单边、或者繁体节点被误写成简体。
"""

import json
import unittest
from pathlib import Path

from src.data.lang import LangAccessor

#: key -> (简体样例, 繁体样例)
SAMPLES = {
    "menu_friend": ("好友", "好友"),
    "friends_add_title": ("添加好友", "新增好友"),
    "change_batch": ("换一批", "換一批"),
    "friend_list_full": ("好友列表已满", "好友列表已滿"),
    "remark_entry": ("备注", "備註"),
    "remark_confirm": ("确定", "確定"),
    "terminal_open_hint": ("打开访客终端", "開啟訪客終端"),
    "terminal_title": ("访客终端", "訪客終端"),
    "clue_exchange": ("情报交流", "情報交流"),
    "clue_exchange_in_progress": ("情报交流进行中", "情報交流進行中"),
    "clue_exchange_success": ("额外奖励", "額外獎勵"),
    "assist_nexus_success": ("心情恢复", "心情恢復"),
    "assist_mfg_success": ("制造加速", "製造加速"),
    "assist_full": ("明日再来", "明日再來"),
    "quick_visit": ("快速拜访下位", "快速拜訪下一位"),
}


def _pattern(locale, key):
    return getattr(LangAccessor(locale).friend_mixin, key)


#: 简体匹配串故意同时包含台服用词（例如「新增好友」），这些 key 不做互斥断言
ALTERNATION_KEYS = {"friends_add_title"}

LANG_JSON = Path(__file__).resolve().parents[1] / "assets" / "lang" / "friend_mixin.json"


class TestFriendLangZhTw(unittest.TestCase):
    def test_every_key_is_listed_in_samples(self):
        module_keys = set(json.loads(LANG_JSON.read_text(encoding="utf-8")))
        self.assertEqual(module_keys, set(SAMPLES))

    def test_simplified_matchers_match_simplified_text(self):
        for key, (cn_text, _tw_text) in SAMPLES.items():
            with self.subTest(key=key):
                self.assertIsNotNone(_pattern("zh_CN", key).search(cn_text))

    def test_traditional_matchers_match_traditional_text(self):
        for key, (_cn_text, tw_text) in SAMPLES.items():
            with self.subTest(key=key):
                self.assertIsNotNone(_pattern("zh_TW", key).search(tw_text))

    def test_locale_nodes_are_actually_different(self):
        """繁简不同的 key，简体匹配串不应该命中繁体样例。"""
        differing = [key for key, (cn, tw) in SAMPLES.items() if cn != tw and key not in ALTERNATION_KEYS]
        self.assertGreaterEqual(len(differing), 10)
        for key in differing:
            _cn_text, tw_text = SAMPLES[key]
            with self.subTest(key=key):
                self.assertIsNone(_pattern("zh_CN", key).search(tw_text))

    def test_traditional_confirm_matches_all_variants(self):
        pattern = _pattern("zh_TW", "remark_confirm")
        for text in ("確定", "確認", "儲存", "完成"):
            with self.subTest(text=text):
                self.assertIsNotNone(pattern.search(text))


if __name__ == "__main__":
    unittest.main()

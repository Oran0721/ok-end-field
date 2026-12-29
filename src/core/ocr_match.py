"""中文界面固定文案匹配。保留原始识别文字和坐标，数值和身份数据由调用方单独校验。"""
from __future__ import annotations

import re
from functools import lru_cache
from typing import NamedTuple


def edit_distance(left: str, right: str, max_distance: int | None = None) -> int | None:
    """Levenshtein 距离。插入、删除、替换各计 1，超过上限返回 None。"""
    if len(left) > len(right):
        return edit_distance(right, left, max_distance=max_distance)
    if max_distance is not None and len(right) - len(left) > max_distance:
        return None
    previous = list(range(len(left) + 1))
    for i, right_char in enumerate(right, 1):
        current = [i]
        for j, left_char in enumerate(left, 1):
            current.append(min(current[-1] + 1, previous[j] + 1, previous[j - 1] + (left_char != right_char)))
        if max_distance is not None and min(current) > max_distance:
            return None
        previous = current
    distance = previous[-1]
    return distance if max_distance is None or distance <= max_distance else None


class LabelMatch(NamedTuple):
    target: str
    distance: int

    @property
    def cer(self) -> float:
        return self.distance / len(self.target)


_HAN = re.compile(r'[\u3400-\u9fff]+')
# 距离小也可能表示相反的状态或不同的操作，保留这些词的顺序及数量。
_STATE = re.compile(
    r'已|未|不|无|無|否|禁|满|滿|成功|失败|失敗|取消|撤回|拒绝|拒絕|收到|接收|同意|'
    r'删除|刪除|移除|解散|购买|購買|支付|消耗|开启|開啟|关闭|關閉|升序|降序|今日|昨日|'
    r'发送中|發送中|傳送中|申请中|申請中|处理中|處理中|进行中|進行中|结束|結束'
)


def _score(text: str, target: str, max_edits: int, anchored: bool = False) -> LabelMatch | None:
    if text == target and text:
        return LabelMatch(target, 0)
    # 3 字标签只有在界面位置已核实、字数相同的情况下才允许 1 次替换。
    if len(target) < 4 and not (anchored and len(text) == len(target) == 3):
        return None
    limit = min(max_edits, 2 if len(target) >= 10 else 1)
    if (not limit or abs(len(text) - len(target)) > limit or not _HAN.fullmatch(text)
            or not _HAN.fullmatch(target) or _STATE.findall(text) != _STATE.findall(target)):
        return None
    distance = edit_distance(text, target, limit)
    return LabelMatch(target, distance) if distance is not None else None


def match_label(text: str, aliases: tuple[str, ...], *, max_edits: int = 2, anchored: bool = False) -> LabelMatch | None:
    """同一含义的简繁体等别名。优先精确匹配，近似匹配比较整条文案。"""
    if not text:
        return None
    if text in aliases:
        return LabelMatch(text, 0)
    return min((hit for target in aliases if (hit := _score(text, target, max_edits, anchored))),
               key=lambda hit: (hit.distance, hit.cer), default=None)


@lru_cache(maxsize=512)
def _literal_targets(pattern: str | re.Pattern) -> tuple[str, ...]:
    """仅展开纯文本及字面量分支。保留正则约束、数字、捕获内容的原始语义。"""
    if isinstance(pattern, str):
        return (pattern,) if _HAN.fullmatch(pattern) else ()
    if not isinstance(pattern.pattern, str):
        return ()
    raw = pattern.pattern.removeprefix('^').removesuffix('$')
    if raw.startswith('(') and raw.endswith(')'):
        raw = raw[1:-1].removeprefix('?:')
    parts = raw.split('|')
    if not all(_HAN.fullmatch(part) for part in parts):
        return ()
    return tuple(parts)


def fallback_ocr_boxes(boxes, match):
    """仅在原匹配无结果时调用。利用同一帧的框，最近的目标或位置有歧义时留空。"""
    if not boxes or not match:
        return []
    patterns = match if isinstance(match, (list, tuple)) else (match,)
    targets = {target for pattern in patterns if isinstance(pattern, (str, re.Pattern))
               for target in _literal_targets(pattern) if 4 <= len(target) <= 64}
    if not targets:
        return []
    best = None
    winner = None
    for box in boxes:
        if box.confidence < .80 or not isinstance(box.name, str):
            continue
        text = ''.join(box.name.split()).strip('，。！？,!?')
        for target in targets:
            hit = _score(text, target, 2)
            if not hit:
                continue
            score = (hit.distance, hit.cer)
            if best is None or score < best:
                best, winner = score, box
            elif score == best:
                winner = None
    return [winner] if winner is not None else []

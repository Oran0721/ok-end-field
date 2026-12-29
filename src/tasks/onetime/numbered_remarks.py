"""X、Y、Z 备注共用一条逐日递减的 00～99 序列。"""
from __future__ import annotations

import re
from dataclasses import dataclass

from src.tasks.onetime.remark_values import remark_values

ENABLED = '启用序号补删'
TODAY = '当日备注序号'
GAP = '补删最小间隔'
_MARK = re.compile(r'[XxYyZz][0-9]{2}')


def configure(task, tw):
    task.default_config.update({ENABLED: False, TODAY: -1, GAP: 3})
    task.config_type.update({TODAY: {'min': -1, 'max': 99}, GAP: {'min': 1, 'max': 49}})
    task.config_description.update({
        ENABLED: ('先移除符合條件的無備註好友。確認已找完且空位仍不足時，才從符合間隔的 X、Y、Z 序號中按最久未互動優先補刪。' if tw else
                  '先删除符合条件的无备注好友。确认已找完且空位仍不足时，才从符合间隔的 X、Y、Z 序号中按最久未互动优先补删。'),
        TODAY: ('-1 取新增備註第一項的數字。也可填 0～99。X19、Y19、Z19 都代表 19。' if tw else
                '-1 取新增备注第一项的数字。也可填 0～99。X19、Y19、Z19 都代表 19。'),
        GAP: ('含邊界，最多回溯 49 輪。間隔 3 時，當日 19 從 22 起，當日 98 從 01 起。' if tw else
              '含边界，最多回溯 49 轮。间隔 3 时，当日 19 从 22 起，当日 98 从 01 起。'),
    })


def parse_mark(value):
    """Keep the prefix for identity checks. Only ranking ignores it."""
    if isinstance(value, str) and _MARK.fullmatch(value):
        return value.upper()
    return None


def label_mark(label, key):
    """OCR may mix bracket widths. Never normalize the prefix, digits or nickname by similarity."""
    if not isinstance(label, str) or not isinstance(key, str) or not re.fullmatch(r'[^#()（）]+#[0-9]{4}', key):
        return None
    if (len(label) == len(key) + 5 and label[3] in '(（' and label[-1] in ')）'
            and label[4:-1].replace('＃', '#') == key):
        return parse_mark(label[:3])
    return None


def row_mark(row):
    if row.get('blank') is False and row.get('yellow') is True:
        return label_mark(row.get('label'), row.get('key'))
    return None


@dataclass(frozen=True)
class RemovalRule:
    today: int
    minimum: int

    def __post_init__(self):
        if type(self.today) is not int or not 0 <= self.today <= 99:
            raise ValueError(TODAY)
        if type(self.minimum) is not int or not 1 <= self.minimum <= 49:
            raise ValueError(GAP)

    @classmethod
    def read(cls, options, remark_add=''):
        if options.get(ENABLED, False) is not True:
            return None
        number = options.get(TODAY, -1)
        if type(number) is int and number == -1:
            first = parse_mark(remark_values(remark_add)[0])
            if first is None:
                raise ValueError('请设置当日备注序号，或将新增备注第一项设为 X、Y、Z 加两位数字')
            number = int(first[1:])
        return cls(number, options.get(GAP, 3))

    def age(self, mark):
        if parse_mark(mark) is None:
            return None
        # 序号逐日递减，按当日对径点分界。相距正好 50 轮的方向不明，保留。
        delta = (int(mark[1:]) - self.today) % 100
        return delta if self.minimum <= delta < 50 else None

    def rank(self, marks):
        # Python's stable sort preserves scan order even across different prefixes.
        eligible = [(key, mark.upper(), age) for key, mark in marks.items() if (age := self.age(mark)) is not None]
        return sorted(eligible, key=lambda item: -item[2])

    def settings(self):
        return {'today': self.today, 'minimum': self.minimum}

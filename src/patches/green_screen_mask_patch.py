"""让绿幕抠图的模板在 720P 下也能匹配上（仅在低分辨率启用）。

问题
----
从 MaaEnd 迁移过来的模板是用**纯绿幕抠图**的：图标之外那圈背景是
``#00FF00``（实测 ``WorldMenu.png`` 里 65.9% 的像素都是绿幕）。

MaaEnd 框架对这类模板走 ``green_mask``，只比对图标本体；本项目直接沿用
ok-script 的朴素 ``TM_CCOEFF_NORMED``，绿幕像素全程参与计算。游戏分辨率低于
模板标定分辨率时（模板按 1600x900 以上截取，而游戏本身只能跑 1280x720），
图标被等比缩小，绿幕与真实背景的色差被放大，得分明显下滑。

实测（1280x720，大世界，同一帧同一位置）::

    WorldMenu.png  朴素 TM_CCOEFF_NORMED    得分 0.7766   阈值 0.9 → 不命中
    WorldMenu.png  绿幕掩码 TM_CCORR_NORMED  得分 0.9980           → 稳定命中

本补丁
------
包裹 ``FeatureSet.find_feature`` / ``find_one_feature``，在**画面高度低于
``ENABLE_BELOW_HEIGHT``（默认 900，即 720P 档）**且用户开关打开时：

- 传入 ``mask_function``，把绿幕像素排除出匹配；
- 把 ``match_method`` 从 ``TM_CCOEFF_NORMED`` 换成 ``TM_CCORR_NORMED``
  （前者在 OpenCV 里不接受 mask，后者支持）。

1080P 及以上完全不改变原行为。只有**确实含大片绿幕**的模板才会生成掩码
（绿幕占比 ≥ ``GREEN_RATIO_THRESHOLD``），项目自己 coco 标注生成的普通截图
模板占比接近 0，自动走原路径，不会误伤。

开关
----
``Basic Options.json`` 里的 ``低分辨率绿幕模板匹配``（默认开）。每次匹配都重新
读取，运行中改也立即生效。任何异常都退回框架原实现。

幂等，可安全重复安装。
"""

from __future__ import annotations

import contextlib

import cv2
import numpy as np
from ok.util.logger import Logger

logger = Logger.get_logger(__name__)

#: 只有画面恰好是 720P 时才启用绿幕掩码。其它任何分辨率（1080P/1440P 等）
#: 一律走框架原实现，保证既有任务的行为完全不变。
ENABLE_WIDTH = 1280
ENABLE_HEIGHT = 720
#: 模板绿幕像素占比达到该比例才按「绿幕抠图模板」处理
GREEN_RATIO_THRESHOLD = 0.10
#: 「纯绿幕」判定：G 通道高、R/B 通道低（OpenCV 读入为 BGR）
GREEN_G = 200
GREEN_RB = 100

#: 配置项名（与 global_config_store.GREEN_MASK_720P_KEY 一致）
CONFIG_KEY = "720P 绿幕模板匹配"

_PATCH_INSTALLED = False
#: 表示「该模板不是绿幕抠图，不要生成掩码」
_NO_MASK = object()

#: 掩码缓存：key 用 (id, shape)，value 是 (模板强引用, 掩码或 _NO_MASK)。
#: 必须持有模板强引用——只按 id() 缓存时，模板被回收后 id 会被新数组复用，
#: 就会返回上一张模板的掩码，尺寸对不上直接让 cv2.matchTemplate 抛断言。
_mask_cache: dict[tuple[int, tuple], tuple[object, object]] = {}


def _is_green_screen_template(template) -> bool:
    """模板是否以大片纯绿为背景（MaaEnd 风格的抠图模板）。"""
    if template is None or template.ndim != 3 or template.shape[2] < 3:
        return False
    b, g, r = cv2.split(template[:, :, :3])
    green = (g > GREEN_G) & (r < GREEN_RB) & (b < GREEN_RB)
    return float(green.mean()) >= GREEN_RATIO_THRESHOLD


def build_green_mask(template):
    """绿幕模板 → 保留图标本体的掩码；非绿幕模板返回 ``_NO_MASK``。"""
    if template is None:
        return _NO_MASK
    key = (id(template), tuple(template.shape))
    cached = _mask_cache.get(key)
    if cached is not None and cached[0] is template:
        return cached[1]
    if not _is_green_screen_template(template):
        _mask_cache[key] = (template, _NO_MASK)
        return _NO_MASK
    b, g, r = cv2.split(template[:, :, :3])
    green = (g > GREEN_G) & (r < GREEN_RB) & (b < GREEN_RB)
    mask = (~green).astype(np.uint8) * 255
    _mask_cache[key] = (template, mask)
    return mask


def _mask_function_factory():
    """包一层：框架要求返回掩码数组，非绿幕模板返回 None（= 不掩码）。

    再兜一层尺寸校验：``cv2.matchTemplate`` 要求掩码与模板同尺寸，任何不一致
    都退回 None，让它走原匹配路径，绝不因为补丁本身抛异常。
    """

    def _mask_function(template):
        result = build_green_mask(template)
        if result is _NO_MASK:
            return None
        if (
            template is None
            or result is None
            or result.shape[0] != template.shape[0]
            or result.shape[1] != template.shape[1]
        ):
            return None
        return result

    return _mask_function


def is_720p(mat) -> bool:
    """画面是否恰好是 720P（1280x720）。只有这一档才启用绿幕掩码。"""
    if mat is None or getattr(mat, "ndim", 0) < 2:
        return False
    return mat.shape[0] == ENABLE_HEIGHT and mat.shape[1] == ENABLE_WIDTH


def low_resolution_mask_enabled() -> bool:
    """读用户开关；读不到时按默认开启处理。"""
    try:
        from src.core.global_config_store import (
            ENSURE_MAIN_ONCE_ACTION_SLEEP_NAME,
            get_global_config,
        )

        return bool(get_global_config(ENSURE_MAIN_ONCE_ACTION_SLEEP_NAME).get(CONFIG_KEY, True))
    except Exception:
        return True


def install_green_screen_mask_patch():
    """给 FeatureSet 的模板匹配注入 720P 专用绿幕掩码。幂等。"""
    global _PATCH_INSTALLED
    if _PATCH_INSTALLED:
        return

    from ok.feature.FeatureSet import FeatureSet as feature_set_cls

    if getattr(feature_set_cls, "_green_mask_patched", False):
        _PATCH_INSTALLED = True
        return

    def _wrap(original, is_one: bool):
        def wrapped(self, mat, category_name, *args, **kwargs):
            if (
                is_720p(mat)
                and kwargs.get("mask_function") is None
                and low_resolution_mask_enabled()
            ):
                try:
                    kwargs["mask_function"] = _mask_function_factory()
                    # TM_CCOEFF_NORMED 不接受 mask，换成支持掩码的相关性匹配
                    kwargs["match_method"] = cv2.TM_CCORR_NORMED
                except Exception:
                    kwargs.pop("mask_function", None)
                    kwargs.pop("match_method", None)
                    with contextlib.suppress(Exception):
                        logger.debug("green mask patch: 注入失败，走原实现", exc_info=True)
            try:
                return original(self, mat, category_name, *args, **kwargs)
            except cv2.error:
                # 掩码与模板不匹配等 OpenCV 断言：退回不掩码的原路径再试一次
                if "mask_function" not in kwargs:
                    raise
                with contextlib.suppress(Exception):
                    logger.warning("green mask patch: 掩码匹配失败，退回原始匹配", exc_info=True)
                fallback = dict(kwargs)
                fallback.pop("mask_function", None)
                fallback.pop("match_method", None)
                return original(self, mat, category_name, *args, **fallback)

        return wrapped

    feature_set_cls.find_feature = _wrap(feature_set_cls.find_feature, is_one=False)
    feature_set_cls.find_one_feature = _wrap(feature_set_cls.find_one_feature, is_one=True)
    feature_set_cls._green_mask_patched = True
    _PATCH_INSTALLED = True

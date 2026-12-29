"""让绿幕抠图的模板在 720P 下也能匹配上（仅在低分辨率启用）。

问题
----
部分模板使用**纯绿幕抠图**：图标之外那圈背景是
``#00FF00``（实测 ``WorldMenu.png`` 里 65.9% 的像素都是绿幕）。

上游对这类模板使用 ``green_mask``，只比对图标本体；本项目直接沿用
ok-script 的朴素 ``TM_CCOEFF_NORMED``，绿幕像素全程参与计算。游戏分辨率低于
模板标定分辨率时（模板按 1600x900 以上截取，而游戏本身只能跑 1280x720），
图标被等比缩小，绿幕与真实背景的色差被放大，得分明显下滑。

实测（1280x720，大世界，同一帧同一位置）::

    WorldMenu.png  朴素 TM_CCOEFF_NORMED    得分 0.7766   阈值 0.9 → 不命中
    WorldMenu.png  绿幕掩码 TM_CCORR_NORMED  得分 0.9980           → 稳定命中

本补丁
------
包裹 ``FeatureSet.find_one_feature``：仅当帧为 1280x720、用户开关打开、
调用方使用默认匹配方法且没有自定义掩码，并且实际模板含有足够多绿幕像素时，
才生成绿幕掩码并切换到 ``TM_CCORR_NORMED``。普通模板、其它分辨率和自定义
匹配策略保留框架原有行为；列表中的模板逐个判断。危险状态和登录弹窗识别
始终使用原有匹配方式，不启用本补丁的自动绿幕掩码。

开关
----
``Basic Options.json`` 里的 ``720P 绿幕模板匹配``（默认开）。每次匹配重新
读取，运行中改也立即生效。自动生成的掩码只在当前调用生效，不污染框架缓存。

幂等，可安全重复安装。
"""

from __future__ import annotations

import functools
import inspect

import cv2
import numpy as np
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

# These features gate login recovery and danger handling. Keep their original
# matching method even if a future template happens to contain green pixels.
_NO_AUTO_MASK_FEATURES = frozenset({
    "monthly_card", "monthly_card2", "logout", "login_reward_icon", "login_in",
    "one_click_claim", "check_in_close",
})

_PATCH_INSTALLED = False
#: 表示「该模板不是绿幕抠图，不要生成掩码」
_NO_MASK = object()



def _is_green_screen_template(template) -> bool:
    """模板是否以大片纯绿为背景。"""
    if template is None or template.ndim != 3 or template.shape[2] < 3:
        return False
    b, g, r = cv2.split(template[:, :, :3])
    green = (g > GREEN_G) & (r < GREEN_RB) & (b < GREEN_RB)
    return float(green.mean()) >= GREEN_RATIO_THRESHOLD


def build_green_mask(template):
    """绿幕模板 → 保留图标本体的掩码；非绿幕模板返回 ``_NO_MASK``。"""
    if not _is_green_screen_template(template):
        return _NO_MASK
    b, g, r = cv2.split(template[:, :, :3])
    green = (g > GREEN_G) & (r < GREEN_RB) & (b < GREEN_RB)
    return (~green).astype(np.uint8) * 255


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


def _skip_auto_mask(category_name):
    if not isinstance(category_name, str):
        return False
    base = category_name.removesuffix("_2k").removesuffix("_4k")
    return base.startswith("danger_") or base in _NO_AUTO_MASK_FEATURES


def install_green_screen_mask_patch():
    """给 FeatureSet 的模板匹配注入 720P 专用绿幕掩码。幂等。"""
    global _PATCH_INSTALLED
    if _PATCH_INSTALLED:
        return

    from ok.feature.FeatureSet import FeatureSet as feature_set_cls

    if getattr(feature_set_cls, "_green_mask_patched", False):
        _PATCH_INSTALLED = True
        return

    # find_feature delegates each name to find_one_feature. Wrapping only the
    # latter keeps mixed lists correct and lets us inspect each actual template.
    from ok import Box

    original = feature_set_cls.find_one_feature
    signature = inspect.signature(original)

    @functools.wraps(original)
    def wrapped(self, mat, category_name, *args, **kwargs):
        if _skip_auto_mask(category_name) or not is_720p(mat) or not low_resolution_mask_enabled():
            return original(self, mat, category_name, *args, **kwargs)

        prepared = None
        try:
            bound = signature.bind(self, mat, category_name, *args, **kwargs)
            bound.apply_defaults()
            params = bound.arguments
            # Preserve custom matching strategies and caller-supplied masks.
            eligible = params["mask_function"] is None and params["match_method"] == cv2.TM_CCOEFF_NORMED
            template = params["template"]
            feature = None
            if eligible and template is None:
                self.check_size(mat)
                self.ensure_feature(category_name)
                feature = self.feature_dict.get(category_name)
                eligible = feature is not None and feature.mask is None
                if eligible:
                    template = feature.mat

            mask = build_green_mask(template) if eligible else _NO_MASK
            eligible = mask is not _NO_MASK and mask is not None and mask.shape[:2] == template.shape[:2]
            if eligible and feature is not None:
                # Passing the template explicitly prevents FeatureSet from
                # caching our mask (including in its resized-template cache).
                # Preserve its normal annotation-based search region.
                if params["box"] is None and not (params["x"] != -1 and params["y"] != -1):
                    hv = params["horizontal_variance"] or self.default_horizontal_variance
                    vv = params["vertical_variance"] or self.default_vertical_variance
                    x_offset = self.width * hv
                    y_offset = self.height * vv
                    if feature.scaling != 1:
                        if hv == 0:
                            x_offset = 1
                        if vv == 0:
                            y_offset = 1
                    x1 = max(0, round(feature.x - x_offset))
                    y1 = max(0, round(feature.y - y_offset))
                    x2 = min(self.width, round(feature.x + feature.width + x_offset))
                    y2 = min(self.height, round(feature.y + feature.height + y_offset))
                    if x2 <= x1 or y2 <= y1:
                        eligible = False
                    else:
                        params["box"] = Box(x1, y1, x2 - x1, y2 - y1, name=category_name)
                params["template"] = template

            if eligible:
                # The framework may preprocess an explicit template to gray or
                # edges before asking for the mask; retain the original mask.
                def mask_for_template(processed_template):
                    if processed_template.shape[:2] != mask.shape[:2]:
                        raise ValueError("green mask dimensions differ from template")
                    return mask

                params["mask_function"] = mask_for_template
                params["match_method"] = cv2.TM_CCORR_NORMED
                prepared = bound
        except (AttributeError, TypeError, ValueError, cv2.error):
            # Invalid setup is handled exactly once by the original method.
            pass

        if prepared is None:
            return original(self, mat, category_name, *args, **kwargs)
        # Do not retry errors here: a caller's frame processor may have effects.
        return original(*prepared.args, **prepared.kwargs)

    feature_set_cls.find_one_feature = wrapped
    feature_set_cls._green_mask_patched = True
    _PATCH_INSTALLED = True

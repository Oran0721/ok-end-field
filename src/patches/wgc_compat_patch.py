"""在受支持的低版本 Windows（19041 <= build < 20348）上启用带边框的 WGC 探测。

ok-script 的 ``windows_graphics_available()`` 用硬编码 build 号判断：build 小于
``WGC_NO_BORDER_MIN_BUILD``（20348）时函数**没有 return 语句**，隐式返回 ``None``，
连 WGC 激活工厂是否存在都不探测。后果是 WGC 被静默丢弃、实际回退到 BitBlt，
而配置与界面仍显示 WGC。

实测（本机 build 19045 / ok-script 3.0.18）：``GraphicsCaptureItem`` 激活工厂
可以正常激活，说明机器实际支持 WGC，只是被 build 号误杀。

本补丁只在该区间接管判定：真实探测激活工厂，成功返回 ``True``，失败告警并
照常降级。区间之外（含 build >= 20348）完全交回原实现，不改任何默认配置。
"""

from __future__ import annotations

import functools

from ok.util.logger import Logger

logger = Logger.get_logger(__name__)

#: 防重复安装标记。用项目专属名字，避免与其他项目的同款补丁互相误判。
_INSTALLED_FLAG = "_ok_end_field_bordered_wgc"


def _has_graphics_capture_factory() -> bool:
    """本机是否存在可激活的 ``GraphicsCaptureItem`` 工厂。"""
    from ok.rotypes.roapi import GetActivationFactory
    from ok.rotypes.Windows.Graphics.Capture import IGraphicsCaptureItemInterop

    factory = GetActivationFactory("Windows.Graphics.Capture.GraphicsCaptureItem")
    return bool(factory.astype(IGraphicsCaptureItemInterop))


def install_wgc_compat_patch() -> None:
    """在 19041 <= build < 20348 区间用真实探测替代 build 号判定。

    幂等；任何异常都退回框架原行为，不阻断启动。
    """
    try:
        import ok
        from ok.device.capture_methods import update as capture_update
        from ok.util import window as window_util
    except Exception as exc:  # ok 库不可用：跳过，不影响启动
        logger.debug(f"wgc compat: 导入失败，跳过: {exc}")
        return

    original = window_util.windows_graphics_available
    if getattr(original, _INSTALLED_FLAG, False):
        return

    min_build = getattr(window_util, "WGC_MIN_BUILD", 19041)
    no_border_build = getattr(window_util, "WGC_NO_BORDER_MIN_BUILD", 20348)
    build_number = getattr(window_util, "WINDOWS_BUILD_NUMBER", -1)

    @functools.wraps(original)
    def windows_graphics_available():
        # 区间外交回原实现：高版本走框架自己的工厂探测，过低版本仍判不可用。
        if not min_build <= build_number < no_border_build:
            return original()
        try:
            return _has_graphics_capture_factory()
        except Exception as error:
            logger.warning(f"带边框 WGC 不可用，按原逻辑降级: {error}")
            return False

    setattr(windows_graphics_available, _INSTALLED_FLAG, True)

    # 三处都要替换：框架是惰性解析，但 ``ok/__init__.py`` 已用
    # ``from ok.util.window import windows_graphics_available`` 把它绑进了
    # ``ok`` 模块的全局命名空间，其余导入方也可能缓存了旧引用。
    window_util.windows_graphics_available = windows_graphics_available
    capture_update.windows_graphics_available = windows_graphics_available
    ok.windows_graphics_available = windows_graphics_available

    logger.info(
        f"wgc compat: 已在 build {build_number} 上启用带边框 WGC 探测"
        f"（区间 {min_build} <= build < {no_border_build}）"
    )

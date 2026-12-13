"""修正 BitBlt 后台截图：``PrintWindow`` 失败时会被静默当成成功。

问题
----
``ok.device.capture_methods.bitblt_utils.capture_by_bitblt`` 在
``render_full_content`` 为真时调用
``PrintWindow(hwnd, dc_object.GetSafeHdc(), PW_RENDERFULLCONTENT)``，但**忽略返回值**，
随后照常从该 DC 做 ``BitBlt``。

部分游戏（终末地实测）不响应 ``WM_PRINT``：``PrintWindow`` 返回 0，DC 里没有有效内容，
``BitBlt`` 实际取到的是**屏幕该位置上的内容**。于是：
游戏在前台时看起来正常；一旦游戏被别的窗口盖住，截到的就是那个窗口——任务会拿到
本程序自己的界面，OCR 全是本程序的按钮文字，最后报出「请从大世界或…界面启动」
这种与真实原因毫无关系的错误。

日志证据（hwnd、尺寸、前台状态都正常，PrintWindow 仍返回 0）::

    bitblt: PrintWindow 返回 0（该窗口不响应 WM_PRINT）…
    hwnd=2558048 size=1600x900 foreground=True

本补丁
------
在取帧前探测 ``PrintWindow`` 的返回值：

- **成功**：完全走框架原实现，行为不变；
- **失败**：改用「屏幕 DC + 窗口客户区屏幕坐标」取帧。该路径要求窗口在前台且未被遮挡，
  是这类窗口唯一可靠的取帧方式；同时记一条 warning 说明已降级；
- 探测按 hwnd 节流（默认 1 秒），不给取帧热路径增加明显开销；
- 任何异常都退回框架原实现。

同时替换 ``bitblt_utils`` 与 ``bitblt`` 两个模块里的引用：后者在导入时用
``from ... import capture_by_bitblt`` 绑定了函数对象，只改前者不会影响实际调用。

幂等。
"""

from __future__ import annotations

import ctypes
import time

import numpy as np
import win32con
import win32gui
import win32ui
from ok.util.logger import Logger

logger = Logger.get_logger(__name__)

_PATCH_INSTALLED = False

#: ``PrintWindow`` 的第二参数；框架里同名常量在 bitblt_utils，这里内联避免私有导入。
PW_RENDERFULLCONTENT = 2

#: 同一个 hwnd 的探测间隔（秒）。取帧每秒可能几十次，不能每次都探。
_PROBE_INTERVAL = 1.0


def install_bitblt_printwindow_fallback_patch():
    """让 ``PrintWindow`` 失败时改用屏幕取帧，而不是静默返回错误画面。"""
    global _PATCH_INSTALLED
    if _PATCH_INSTALLED:
        return

    from ok.device.capture_methods import bitblt, bitblt_utils

    original = bitblt_utils.capture_by_bitblt
    if getattr(original, "_printwindow_fallback", False):
        _PATCH_INSTALLED = True
        return

    state: dict[int, dict] = {}

    def capture_by_bitblt(context, hwnd, width, height, x, y, render_full_content):
        if not render_full_content or hwnd <= 0:
            return original(context, hwnd, width, height, x, y, render_full_content)

        info = state.get(hwnd)
        if info is None or time.monotonic() - info["probed_at"] >= _PROBE_INTERVAL:
            info = {"probed_at": time.monotonic(), "ok": _probe_print_window(hwnd)}
            state[hwnd] = info
            _log_transition(hwnd, width, height, info["ok"])

        if info["ok"]:
            return original(context, hwnd, width, height, x, y, render_full_content)
        return _capture_from_screen(hwnd, width, height, x, y)

    capture_by_bitblt._printwindow_fallback = True
    bitblt_utils.capture_by_bitblt = capture_by_bitblt
    if getattr(bitblt, "capture_by_bitblt", None) is original:
        bitblt.capture_by_bitblt = capture_by_bitblt

    _PATCH_INSTALLED = True


def _probe_print_window(hwnd) -> bool:
    """单独探测一次 ``PrintWindow`` 是否可用；异常按不可用处理。"""
    try:
        window_dc = win32gui.GetWindowDC(hwnd)
        try:
            return bool(ctypes.windll.user32.PrintWindow(hwnd, window_dc, PW_RENDERFULLCONTENT))
        finally:
            win32gui.ReleaseDC(hwnd, window_dc)
    except Exception as exc:
        logger.debug(f"bitblt: PrintWindow 探测异常，按不可用处理: {exc}")
        return False


def _capture_from_screen(hwnd, width, height, x, y):
    """用桌面 DC 抓窗口客户区对应的屏幕区域。

    ``x`` / ``y`` 是相对客户区的偏移，换算成屏幕坐标后再取，保证与框架的裁剪语义一致。
    """
    try:
        origin = win32gui.ClientToScreen(hwnd, (0, 0))
        desktop_dc = win32gui.GetDC(0)
        try:
            dc_object = win32ui.CreateDCFromHandle(desktop_dc)
            compatible_dc = dc_object.CreateCompatibleDC()
            bitmap = win32ui.CreateBitmap()
            bitmap.CreateCompatibleBitmap(dc_object, width, height)
            compatible_dc.SelectObject(bitmap)
            compatible_dc.BitBlt(
                (0, 0),
                (width, height),
                dc_object,
                (origin[0] + x, origin[1] + y),
                win32con.SRCCOPY,
            )
            image = np.frombuffer(bitmap.GetBitmapBits(True), dtype=np.uint8)
        finally:
            win32gui.ReleaseDC(0, desktop_dc)
    except Exception as exc:
        logger.error(f"bitblt: 屏幕取帧失败: {exc}")
        return None

    return image.reshape(height, width, 4)


def _log_transition(hwnd, width, height, ok):
    """只在状态切换时记录，避免每帧刷屏。"""
    if ok:
        return
    try:
        foreground = win32gui.GetForegroundWindow() == hwnd
    except Exception:
        foreground = None
    logger.warning(
        "bitblt: 该窗口不响应 WM_PRINT（PrintWindow 返回 0），已改用屏幕取帧。"
        f"hwnd={hwnd} size={width}x{height} foreground={foreground}。"
        "屏幕取帧要求游戏窗口在前台且未被其它窗口遮挡。"
    )

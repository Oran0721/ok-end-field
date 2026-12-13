# WGC 可用性判定补丁：核实结论与可移植方案

> 来源：`ok-nte` PR #433 与 `wgc-report.md`
> 移植目标：`ok-end-field`（ok-script 3.0.18 / Windows build 19045）
> 核实时点：2026-12-13

---

## 一、结论先行

A 类问题（WGC 被 build 号误杀）**在 ok-end-field 上完全复现，补丁有效且已验证**：

| 项 | 补丁前 | 补丁后 |
|---|---|---|
| `window.windows_graphics_available()` | `None` | `True` |
| `ok.windows_graphics_available()` | `None` | `True` |
| `update.windows_graphics_available()` | `None` | `True` |
| 启动日志实际后端 | `use BitBlt_RenderFull capture render_full: True` | **`use WGC capture`** |

补丁后程序稳定运行，无 ERROR、无 WARNING、无抓帧异常。

---

## 二、本机实测事实（全部现场验证）

```
Windows build          : 19045
ok-script              : 3.0.18
GraphicsCaptureItem    : 工厂可正常激活（GetActivationFactory 成功）
```

**这证明 WGC 本身可用，只是被 build 号判定挡在门外。**

`ok/util/window.py:28` 的实际实现（3.0.18）：

```python
def windows_graphics_available():
    logger.info(f"check available WINDOWS_BUILD_NUMBER:{WINDOWS_BUILD_NUMBER} >= {WGC_NO_BORDER_MIN_BUILD} ...")
    if WINDOWS_BUILD_NUMBER >= WGC_NO_BORDER_MIN_BUILD:   # 20348
        try:
            ...
            return True
        except Exception as e:
            logger.error(...)
            return False
    # ← 没有 else，build < 20348 时隐式返回 None
```

注意 `WGC_MIN_BUILD = 19041` 虽已定义（第 21 行），但**全仓无任何引用**，是死常量。

---

## 三、需要替换的引用点（实测清单）

`ok/__init__.py:92` 执行了 `from ok.util.window import windows_graphics_available`，
把它绑定进 `ok` 模块全局命名空间；`_resolve()` 的实现是「先查 globals()」，因此
**只改 `ok.util.window` 不生效**。

实测确认的引用点：

| 模块 | 导入方式 | 是否需替换 |
|---|---|---|
| `ok.util.window` | 定义处 | ✅ 是 |
| `ok`（包级） | `from ok.util.window import ...`（__init__.py:92） | ✅ 是 |
| `ok.device.capture_methods.update` | `from ok.util.window import ...`（update.py:4） | ✅ 是 |
| `ok.device.capture_methods.browser` | `from ok.util.window import ...`（browser.py:18） | ⚠️ 浏览器场景才用，可选 |
| `ok.device.DeviceManager` | `from ok.util.window import ...`（第 24 行） | ⚠️ 仅 browser 设备判定用，可选 |

最小可用集是前三处；本次实现覆盖了这三处。

---

## 四、对原报告的修正（核实后发现的偏差）

核实本地 3.0.18 源码后，原报告有三处表述需要修正：

### 4.1 「WGC 被丢弃时零日志」——**不准确**

3.0.18 的 `update_capture_method()` 里，每个成功分支都有日志：

```python
if method_name == 'WGC':
    if win_graphic := get_win_graphics_capture(...):
        logger.info(f'use WGC capture')      # ← 有日志
        return win_graphic
elif method_name in ('BitBlt', 'BitBlt_RenderFull'):
    logger.info(f'use {method_name} capture render_full: {bitblt.render_full}')  # ← 有日志
```

**准确说法**：不是「完全没有日志」，而是**「没有一条日志说明 WGC 被降级/丢弃」**。
你只能看到最终选中了 BitBlt，看不到「WGC 尝试过但失败了」。这个区别很重要——
排查时 grep `use .* capture` 就能看到实际后端，但无法得知 WGC 是否被跳过。

### 4.2 「build < 20348 直接返回 None，连工厂都不探测」——**准确**

已核实：函数在该区间确实没有 return 语句，隐式返回 `None`，且不尝试
`GetActivationFactory`。这条成立。

### 4.3 关于 `ed4491a` / `af08d87` 在 3.0.24 的修复

本地 3.0.18 **不含**这两条修复（grep 无 filtered capture 逻辑）。因此：
- 「回退日志」问题在 3.0.18 上**仍然存在**
- 若目标项目要升级到 3.0.24，需重新验证补丁是否与新的过滤逻辑冲突

---

## 五、可移植补丁（48 行，已验证）

已落地为 `src/patches/wgc_compat_patch.py`。要点：

```python
_INSTALLED_FLAG = "_ok_end_field_bordered_wgc"   # 项目专属名，防跨项目误判

def windows_graphics_available():
    if not min_build <= build_number < no_border_build:
        return original()                        # 区间外交回原实现
    try:
        return _has_graphics_capture_factory()    # 真实探测
    except Exception as error:
        logger.warning(f"带边框 WGC 不可用，按原逻辑降级: {error}")
        return False

# 三处都要替换
window_util.windows_graphics_available = windows_graphics_available
capture_update.windows_graphics_available = windows_graphics_available
ok.windows_graphics_available = windows_graphics_available
```

与 ok-nte 版本的差异：
- 防重复标记改用本项目名
- 安装函数整体包 try/except，导入失败不阻断启动
- 用 `functools.wraps` 保留原函数元信息
- 重导入放在函数内部，避免模块导入期就拉起 `ok.rotypes`

---

## 六、给目标项目的操作步骤

1. **先确认当前真实后端**，不要看配置：
   ```
   grep "use .* capture" logs/ok-script.log
   ```
   出现 `use WGC capture` 说明 WGC 已在用；只有 `use BitBlt_RenderFull` 才是被降级。

2. **确认框架版本**：`python -c "import importlib.metadata as m; print(m.version('ok-script'))"`
   - `>= 3.0.24`：先检查是否已有 filtered capture 逻辑，可能有冲突
   - `< 3.0.24`：本补丁直接可用

3. **确认 build 区间**：`19041 <= build < 20348` 才需要补丁。
   `>= 20348` 走框架原生探测，无需干预。

4. **先验证工厂是否真的可用**（决定补丁有没有意义）：
   ```python
   from ok.rotypes.roapi import GetActivationFactory
   from ok.rotypes.Windows.Graphics.Capture import IGraphicsCaptureItemInterop
   GetActivationFactory('Windows.Graphics.Capture.GraphicsCaptureItem').astype(IGraphicsCaptureItemInterop)
   ```
   抛异常就别打补丁了，机器确实不支持。

5. **装补丁后必须看日志确认后端真的变了**，而不是只看函数返回值。

---

## 七、本项目的落地位置

- 补丁文件：`src/patches/wgc_compat_patch.py`
- 安装位置：`src/patches/startup_patches.py`（导入 + 调用各一行）
- 与报告的差异：报告建议「不要放进 startup_patches.py」，理由是裸调用链一个失败
  会中断后续。本项目的补丁已自带 try/except 兜底且模块顶层只有轻量导入，
  因此放入是安全的；若目标项目无此保障，建议按报告改为在 `main.py` 独立安装。

# MaaEnd v2 单目标导航

本模块移植 [MaaEnd/MaaEnd b7c5f435daafe461907c8994e165cf280ee2b1e2](https://github.com/MaaEnd/MaaEnd/tree/b7c5f435daafe461907c8994e165cf280ee2b1e2/agent/cpp-algo/source)，改动日期为 2026-12-28。运行入口是 `src.nav.maaend_current.navigate(runtime, request)`，返回布尔值。由调用方选择引擎、提供 1280×720 的 BGR 帧、维护时限和执行按键。Windows x64 的规划与控制库位于 [maaend_current.dll](../../../assets/maaend_current/maaend_current.dll)，仅依赖系统 KERNEL32。定位器另由 [locator](locator/) 构建。

## 复用范围

- [原始源码包](native/source.zip) 保留经校验的上游源码字节，涵盖 Navmesh、MapNavigator 的相关编译单元和头文件、MapLocator 算法、meojson 与 zlib。[构建脚本](native/build.py) 只在构建目录适配副本。未使用本项目已有网格规划与跟随算法。
- 使用 `ExpandNavmeshWaypoints` 展开单个 `NAVMESH` 目标，调用 `PlanRecastRoute`，保留分层吸附、区域图、网格规划、路径拉直、通道宽度、坠落遮挡、跑跳与原有的起点恢复和目标短距外延。所需数据为同地区的 `*.mesh.nav.gz`、`*.grid.nav.gz`、`*.mech.nav.gz` 和 `*.occluder.gz`。
- [桥接代码](native/bridge.cpp) 调用 `RouteTracker`、`TickNavRun`、`SteerAlongCorridor`、`RunMoveJump`、`UpdateAutoSprint` 和 `TryVirtualNoGoReplan`。构建脚本提取上游定位读数、路线进度、锚点、控制与重规划函数。角色角度用于桌面转向，可选镜头角度供灵敏度估计。`read_fix` 保留上游输入后端的判断。
- [命令缓冲后端](native/backend.h) 保存桌面前进、重按、转向分批、冲刺、跳跃和延时。实际按键与鼠标由 [Python 入口]( __init__.py ) 转交宿主。丢失定位即释放前进，按上游 120 ms 间隔尝试全局重新定位，恢复后重新规划。超时、取消、异常和正常结束均释放已按住的前进键。`plan_only` 在规划完成后退出。

## 坐标和验收

- 请求目标是世界 X、Z 米，定位层提供当前分区、基础图像素、角色角度和像素比例。目标通过 BNAV v5 的投影转换。`stop_distance` 为正值时按米换算，省略或为零时使用 `kStrictArrivalLookaheadRadius` 的 2 个基础图像素。
- `goal_tier` 接受同分区的 MaaEnd 层名。宿主 `scene_` 名称按 [楼层目录](../../../assets/nav-grid-data/navigation/localization/layers/catalog.json) 的 `region_id` 解析，例如首墩的 `scene_map02_lv004_layer_tips_2` 对应 `Wuling_L4_330`。显式主层用 `__main__`。指定层名解析失败时返回失败，验收时还要核对实际识别层。
- `goal_y` 直接进入 `target_deck_y`。到达半径内使用 `RecastDecksNear` 查询当前位置附近可走面，查询半径取 `kMeasurementDefaultPositionQuantum`。存在重叠时只使用定位层自身高度消歧。缺失或仍有多个候选时返回失败。唯一候选用 `kDeckBand` 与目标高度比较。该判断依赖地图表面和小地图分层，未直接测量角色垂直位置。

## 已知差异

此接口面向单个坐标目标。MaaFramework 的任务调度、日志通知、画面提示与交互节点由宿主取代。未接账号滑索、升降索、竹筏、升降梯、跳台、传送、采集、战斗和跨地图路线。导航网格使用按线程同步缓存。灵敏度估计限于当前路线。桌面输入按 720P、默认前进 W、冲刺 Shift、跳跃 Space 转交宿主键位映射。

恢复流程保留两次跳跃尝试与前方虚拟禁区绕行，跑跳失败后禁用跑跳重算。未接完整的落水、脱离场景、跨层回接、物理脱困与终点微调流程。同步规划期间由调用方在返回后核对取消和截止时间。不同区域之间、端点不可达或缺乏楼层证据时可能返回失败。真实地图离线试验中，从武陵 `Wuling_L4_330` 的层坐标 `(80,135)` 可规划到旧庭树，植物观察点附近 `(68.375,205.625)` 至同一目标未找到通路。离线模拟未验证真实角色物理、相机延迟和交互行为。

## 重建和许可

在仓库根目录打开 Visual Studio 2022 x64 Native Tools 命令行，使用 Python 3.12 和 MSVC C++20。默认从随附源码包构建，无需联网。生成物会更新模块自己的 DLL。

```bat
python -B src\nav\maaend_current\native\build.py
python -B -m unittest discover -s tests -p TestMaaEndCurrent.py -v
```

若要从上游归档复建，将以下三个固定归档置于同一个独立目录。构建脚本的 `ARCHIVES` 记录 SHA-256。传入 `--work <目录> --upstream` 从原档构建，传入 `--work <目录> --pack` 在该目录生成裁剪源码包，`SOURCE_SHA256` 记录随附包的校验值。压缩实现差异可能改变 ZIP 字节，可以逐文件核对原始内容。

| 归档名 | 固定来源 | 许可 |
| --- | --- | --- |
| `src.zip` | [MaaEnd b7c5f435](https://codeload.github.com/MaaEnd/MaaEnd/zip/b7c5f435daafe461907c8994e165cf280ee2b1e2) | [GNU AGPL v3](native/LICENSE.MaaEnd) |
| `meojson.zip` | [MistEO/meojson 91f6a7fd](https://codeload.github.com/MistEO/meojson/zip/91f6a7fd096c358497dd41a9875353422999e467) | [MIT](native/LICENSE.meojson) |
| `zlib.zip` | [madler/zlib v1.3.2](https://codeload.github.com/madler/zlib/zip/v1.3.2) | [zlib](native/LICENSE.zlib) |

本移植的 MaaEnd 派生代码按随附 AGPL v3 提供。保留三方原始许可、源码包与构建脚本。地图、模型和定位运行库由宿主另行管理。

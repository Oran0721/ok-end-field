# MaaEnd 历史版 Go MapTracker 导航

本目录是 [MaaEnd/MaaEnd 2026-08-06 快照](https://github.com/MaaEnd/MaaEnd/tree/f0839b2303c85b4968e970578692b7d39bf68ac6/agent/go-service/maptracker) 的 Python 移植，固定提交 `f0839b2303c85b4968e970578692b7d39bf68ac6`。该提交标题涉及拼图，导航代码来自同一提交中的 Go 包。原代码 Copyright (c) 2026 Harry Huang，按 GNU AGPL v3 发布，随附[上游许可证原文](LICENSE)。2026-12-28 在 ok-end-field 中改写为 Python 及离线测试。

## 接入方式

[入口](./__init__.py) `navigate(runtime, request) -> bool` 接受项目统一的导航请求。`goal` 和 `waypoints` 均是世界坐标 `(X, Z)`，单位为米。`map_id` 留空时在四号谷地、武陵中定位，也可传 `map01`、`map02` 或具体分区名，如 `map02_lv002`。程序从当前小地图确定分区，每次只在单个分区内行走。

- `waypoints` 为空时使用 `MapTrackerGoal` 普通步行寻路。上游只附带武陵 `map02_lv002`、`004`、`005`、`006`、`007` 五张网格。起点和目标都要距离至少一个可用网格顶点小于 20 个分区像素，且存在连通路径。
- 有途经点时使用 `MapTrackerMove` 顺序行走，在末尾自动追加目标。此模式遵循给定路线，不检查路段是否穿墙。缺网格时需要显式途经点。
- `goal_tier` 可留空，或填数字层号、`tier_255`、`map02_lv002_tier_255`、`__main__`（地表）或宿主层 ID。比如 `scene_map02_lv004_layer_tips_2` 对应 `map02_lv004_tier_330`。指定后会约束终点连接顶点和最终视觉层。上游二维网格没有世界高度，`goal_y` 仅触发提示。
- `plan_only` 只做定位及路线生成。`stop_distance` 为显式终点容差，按米换算。留空时沿用 2.5 像素普通接近、0.325 像素微调和最多三次校准的默认行为。

## 源文件与数据

| 本地 | 上游固定快照中的对应文件 |
| --- | --- |
| [maps.py](maps.py) | `agent/go-service/maptracker/internal/resource.go`，以及 `assets/data/ZmdMap` 的布局与实体坐标 |
| [infer.py](infer.py) | `maptracker/default/infer.go`、`infer_state.go`、[pkg/minicv](https://github.com/MaaEnd/MaaEnd/tree/f0839b2303c85b4968e970578692b7d39bf68ac6/agent/go-service/pkg/minicv) 的图像、NCC 与模板匹配 |
| [navmesh.py](navmesh.py) | `maptracker/default/goal.go` 的普通寻路、`internal/nav_mesh.go` 和 `internal/algo.go` |
| [move.py](move.py) | `maptracker/default/move.go`、`const.go`、`internal/algo.go` 与 [pkg/control](https://github.com/MaaEnd/MaaEnd/tree/f0839b2303c85b4968e970578692b7d39bf68ac6/agent/go-service/pkg/control) 的 `adaptor.go`、`adaptor_desktop.go` |

[独立资源目录](../../../assets/maaend_aug) 中的 69 张地图和楼层图源自 `assets/resource/image/MapTracker/map/map0*.png`，指针源自 `MiniMapIcons/Pointer.png`。裁切范围取自 `assets/data/MapTracker/map_bbox_data.json`，两个布局文件取自 `assets/data/ZmdMap/map0{1,2}_layout.json`，五个网格文件取自 `assets/data/MapTrackerNavMesh`。上述上游资源保持原字节，已核对 GitHub 树中每个文件的 blob ID。地图和游戏图形的权利归各自权利人。

另附本地生成的 [scene_tiers.json](../../../assets/maaend_aug/scene_tiers.json)，从宿主 [楼层目录](../../../assets/nav-grid-data/navigation/localization/layers/catalog.json) 的 `id`、`level_id` 和 `region_id` 提取有对应历史分区图的 54 个别名。运行时只读本地映射表。历史 Go 资源缺少 `map02_lv008_tier_382`，当时同仓库的 C++ MapLocator 有该层，两套资源格式不同。显式请求缺失的楼层时返回失败。未指定楼层时，在缺图区域可能匹配到其他分区。用上游路线 16 的离线样本复测时，实际最高相关分落在 `map02_lv003`，未据此调整阈值。

世界坐标换算根据上游 [ZmdMap 数据](https://github.com/MaaEnd/MaaEnd/tree/f0839b2303c85b4968e970578692b7d39bf68ac6/assets/data/ZmdMap) 中 `maaend_entities.json` 的 `raw_location` 和 `map_location` 核实。每个 128 米瓦片占布局 600 像素、地图 97.5 像素。左上原点坐标系中，四号谷地和武陵的世界原点分别为 `(4800,4200)` 和 `(9600,8400)`。分区地图坐标等于 `(布局中的世界原点 - 分区左上偏移) × 0.1625 + (X, -Z) × 0.76171875`。按未舍入的瓦片尺寸计算，14 个分区共 7796 对坐标的最大欧氏误差约为 0.0000071 像素。实体表仅用于开发校验，无运行时依赖。

## 保留行为和差异

- 桌面 1280×720 帧以 `(108,111)` 为中心，取含两端的 81×81 小地图和 25×25 指针区域。缩放 0.7，位置和旋转分数都需超过 0.4。原版绿色掩码、3° 旋转、RGB 共用均值、步长 3 粗搜、±2 精搜、对数峰值插值、20 像素近邻及 2 秒有效期均保留。位置跳变等待三次命中或 1 秒再接管。
- 图像计算使用 NumPy、OpenCV 替代 Go SIMD 和并行匹配。双线性缩放实现与浮点归约精度略有差异，等分结果按资源名和角度顺序确定。跟踪状态独立于每次调用，跨调用只缓存静态地图等数据。未使用宿主原导航的定位结果。
- 按临时端点的连接代价和顶点编号依次尝试，每对各接一个顶点，运行有向 Dijkstra，取首个连通方案。仅解析上游随附的 v1 网格和普通步行边。
- 保留 100 毫秒控制周期、普通接近的角度越点判据、60 秒单点时限、步行/跑步/冲刺切换、转向响应时间和灵敏度学习。微调按相机局部坐标同时按下两个轴，先结束较短轴，再测量和校正偏航。最终测量丢失、超出普通接近范围或未满足显式容差时返回失败。默认容差下三次校准耗尽时沿用原版的接受行为。
- 桌面动作只调用宿主运行接口，开始时假定常规跑步状态，省略上游重置鼠标和强制后退再前进的初始化。卡住时每两秒尝试跳跃，超过十秒退出，省略上游移动或删除设备的 Pipeline。退出释放本次持有的方向键，取消时不再发送新按键，可能保留步行切换状态。
- 此移植针对坐标导航。未接入滑索与大地图交互、单独的朝向任务、实体 ID 目标、非桌面控制器、界面预览和结束回调。

## 离线验证

在仓库根目录运行以下命令。测试使用随附地图与指针合成的内存帧、模拟时钟和输入记录器，不连接游戏。

```powershell
.\.venv\Scripts\python.exe -B -X utf8 -m unittest discover -s tests -p TestMaaEndAugust.py -v
```

[测试](../../../tests/TestMaaEndAugust.py) 覆盖实际网格、位置与指针、时序状态、手动路线、规划模式、转向学习、微调和超时释放。合成帧验证不代表游戏内定位成功率或实际行走效果。

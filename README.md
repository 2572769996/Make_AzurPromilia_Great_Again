# Make AzurPromilia Great Again (AzurOptMod)

《蓝色星原：旅谣》PC 客户端本地引擎参数优化、临时目录着色器缓存治理与硬件性能诊断工具箱（支持**任意目录解压 + Windows 注册表自动定位游戏**、一键开关、日志生效核验与 SHA-256 无损还原）。

## ⚠️ 免责声明 / Disclaimer

> [!WARNING]
> **请在使用前仔细阅读以下条款；下载、运行或分发本工具即视为您已知晓并同意自行承担全部风险：**

1. **非官方第三方项目**：本项目（`Make_AzurPromilia_Great_Again` / `AzurOptMod`）为社区开源技术研究与本地性能优化工具，与《蓝色星原：旅谣》官方开发及运营方（蛮啾网络 / 上海蛮奈网络科技有限公司等）**无任何官方关联、授权或背书**。
2. **修改与行为边界**：
   - 引擎优化模块仅修改您本地游戏目录中的 `AzurPromilia_Data/boot.config` 与 `AzurPromilia_Data/globalgamemanagers`（仅限 `QualitySettings` ClassID 47 字段，文件字节长度零变化）；
   - **不注入游戏进程、不读写游戏运行内存、不篡改游戏逻辑/数值/网络封包、不提供任何绕过官方启动器或反作弊校验的功能**；
   - 着色器缓存模块仅操作用户 `%TEMP%` 临时目录与 NTFS 目录联接；硬件监控模块（`perf_monitor.py`）仅做旁路只读采样。
3. **风险自担与责任豁免**：
   - 任何对游戏客户端本地文件的修改，均可能因客户端更新、完整性校验或安全策略变更，导致**配置被启动器还原、游戏异常/闪退，或触发安全风控检测（包括但不限于警告、限制登录、账号封禁等）**；
   - 本工具按“现状（AS IS）”提供，不作任何明示或暗示的稳定性、兼容性或安全性担保；**因使用、误用或无法使用本工具产生的任何直接或间接后果（含数据丢失、系统异常或账号处罚），均由使用者本人自行承担，项目作者及贡献者不承担任何法律或赔偿责任**。
4. **合规与版权声明**：
   - 本仓库及发行压缩包**不包含任何游戏本体文件、原版配置副本或受版权保护的美术/音频/代码资产**，仅包含原创开源脚本与文档；
   - 建议仅在充分了解修改原理的前提下使用；如遇客户端更新或异常，请立即执行「一键卸载并还原原版」或使用官方启动器执行客户端修复校验；若官方明确禁止此类本地配置优化，请立即停止使用并还原文件。

---

## 实机同路线对比效果（RTX 5070 Ti / 16 线程 / 48 GiB RAM）

下图时间轴已按**进图完成时刻（`t = 0s`）**严格对齐（左侧阴影区 `-10s → 0s` 为加载攀升段，`t ≥ 0s` 为大世界同路线实测）：

![实机同路线对齐对比：stock vs mimalloc](docs/compare_stock_vs_mimalloc.svg)

| 对比维度（纯大世界窗口 + RTSS 逐帧采样） | 原版 `stock` | **`mimalloc` 极速档（推荐）** | 变化（`mimalloc - stock`） |
| --- | :---: | :---: | :---: |
| **大世界均帧 FPS（引擎 / 逐帧）** | `119.13` / `118.67 FPS` | **`146.63` / `146.14 FPS`** | **`+27.50 FPS (+23.1%)`** |
| **全段 1% Low / 0.1% Low FPS** | `17.97` / `3.02 FPS` | **`21.25` / `3.57 FPS`** | **`+18.3%` / `+18.2%`** |
| **全段 P99 / P99.9 帧时间** | `19.15` / `78.93 ms` | **`15.86` / `41.89 ms`** | **`-17.2%` / `-46.9%`** |
| **稳态均帧 / 1% Low（去首帧·传送·`.spcb`）** | `131.68` / `52.25 FPS` | **`158.22` / `61.40 FPS`** | **`+20.2%` / `+17.5%`** |
| **稳态微卡顿帧（`>16.7ms`）** | `59 帧` | **`32 帧`** | **`-45.8%`** |
| **GPU 核心占用（均值 / P95 / 功耗）** | `57.9%` / `76%` / `190.1 W` | **`72.6%` / `92%` / `224.7 W`** | **`+14.6%` / `+16%` / `+34.6 W`** |
| **物理内存 RSS 峰值 / 总显存峰值** | `4.91 GiB` / `11.38 GiB` | `5.34 GiB` / **`11.29 GiB`** | `+0.43 GiB` / **`-86 MiB`** |
| **底层分配器失败 / 溢出** | Bucket 失败 **697 万次** / Temp 溢出 **130 次** | **全部清零（`purged=0, commits=2`）** | **彻底消除锁竞争与溢出** |

> **客观收益边界说明（多轮同路线实测规律）**：
> - **干净后台（非游戏 CPU `<15%`）**：`mimalloc` 稳态均帧由 `140.3` 提至 **`159.8 FPS`（`+13.9%`）**，在极端“零后台”环境下与原版均帧差距会收窄，但仍以更高贴图流送/LOD/各向异性过滤设定换取更低稳态 P99 与微卡顿。
> - **常规/高并发后台（非游戏 CPU `≥15%`，如杀软/浏览器/WSL 等并存）**：原版因 `697 万次` Bucket 分配失败触发严重锁竞争雪崩（掉帧 `-17.2%`），而无锁 `mimalloc` 仅波动 `-5.9%`，实际帧率领先幅度扩大至 **`+20% ~ +30%`**（`116.1 → 150.3 FPS`）。
> - **引擎硬伤边界**：进图首帧（`~955ms`）、首次渲染角色时同步落盘两份 `98.56 MiB` `.spcb` 着色器缓存（`~830ms`）以及传送恢复帧（`~490ms`）属于引擎主线程同步 I/O 阻塞，是压低全段 `1% Low`（`18–21 FPS`）的根因，本地配置层无法绕过，需等待官方异步化修复。

---

## 核心功能

1. **任意目录解压 + Windows 注册表自动定位游戏**
   - 无需手动寻找游戏路径或复制文件夹，解压到桌面或任意位置即可使用（同时 100% 兼容直接放进 `AzurPromilia_Game/` 目录）。
   - 解析顺序：`--game-dir` / `AZUR_GAME_DIR` → 脚本邻近目录 → Windows 注册表卸载项（`Uninstall\AzurPromilia_*`）→ Windows 执行记录（`MuiCache` / `AppCompatFlags` / `UserGpuPreferences`）。
   - 若工具放在 C 盘桌面等外部目录，执行 C 盘着色器缓存迁移时会自动把目标放到游戏所在盘的 `AzurPromilia_Game\AzurOptMod_ShaderCache`。

2. **Unity 引擎底层内存分配器重构（`boot.config`）**
   - **Mimalloc 极速档（推荐）**：启用引擎内置 Microsoft 无锁 `mimalloc` 主分配器（`memorysetup-main-allocator=mimalloc` + `disable-bucket-allocator=1` + `arena-eager-commit=1` + `purge-delay=-1` + `purge-decommits=0`，彻底消除高频 `MEM_DECOMMIT` 页面回收与缺页中断抖动）。
   - **全分配器块扩容**：`bucket-allocator-block-count: 80 -> 256`，`main/thread/cache/gfx-main` 统一扩至 `64 MB`，`gfx-thread` 与 `temp-main` 扩至 **`32 MB`**（覆盖重负载 `31.9–33.0 MB` 峰值，彻底清零主线程临时区溢出），`job-temp` `16 MB`、`typetree/job-temp-bg` `8 MB`、`preload` `4 MB`。
   - 收紧增量 GC 时间片 `gc-max-time-slice: 3 -> 2`，关闭运行时变体录制 `manjuu-enable-shader-variant-recording: 1 -> 0`。
   - **零闪退护栏**：刻意保持 `d3d11-runtime-async-shader=0`（及原版 9 项同步前缀），规避引擎 15 线程异步 PSO 在新建 `.spcb` 时的多线程写/读竞态及 `UnityPlayer.dll+0x6937e1` 空指针崩溃（`0xC0000005`）；保持 `manjuu-enable-shader-memory-optimization=1`。

3. **贴图流送与异步上传管线优化（`globalgamemanagers`）**
   - 仅精确修改 `QualitySettings`（ClassID 47）字段，文件总字节长度零变化：开启全相机 Mip 预加载、贴图预算 `8–10 GiB`、异步上传 `6–8 ms / 64–128 MB`、每帧流送渲染器上限降为 `512 / 384 / 768`、强制各向异性过滤及标准地形过渡柔化。

4. **临时目录着色器缓存治理（NTFS 目录联接）**
   - 一键查看占用、通过 NTFS 目录联接将 `%TEMP%\manjuu` 迁至游戏所在盘、仅清理堆积的 `.spcb` 文件，以及无损迁回非 `.spcb` 常规文件的还原功能。

5. **内置硬件监控、逐帧 `1% Low` 采集与对齐对比图（`perf_monitor.py`）**
   - 通过原生 `nvml.dll`（~2.5 ms/次）+ `NtQuerySystemInformation`（无需管理员权限即可读取杀毒/系统/启动器等全进程 CPU 占比）以 2 Hz 旁路采样，并支持 **RTSS 共享内存 / Windows ETW DXGI** 逐帧帧时间采集（输出 `Avg / 1% Low / 0.1% Low / P99` 与卡顿帧分布）。
   - 自动对齐 `MJLog` 纯大世界窗口与 `Player.log` 帧率/分配器数据，输出 A/B 对比表与**按进图完成时刻（`t=0s`）对齐的 4 联趋势曲线图**。

---

## 快速使用（Windows 10/11 + Python 3.10+）

1. 前往 [Releases](https://github.com/wakin721/Make_AzurPromilia_Great_Again/releases) 下载 **`AzurOptMod-v0.0.3.zip`**。
2. 将 `AzurOptMod` 文件夹解压到**桌面或任意目录**（无需放进游戏目录）：
   ```text
   AzurOptMod/
   ├── 一键开启优化(Mimalloc极速档).bat
   ├── 一键卸载并还原原版.bat
   ├── AzurOptMod工具箱.bat
   ├── mod_tool.py
   ├── perf_monitor.py
   └── README.txt
   ```
3. 先退出游戏，按需双击精简后的 **3 个入口**（日常游玩照常从官方启动器启动游戏）：

| 脚本 | 作用 |
| --- | --- |
| `一键开启优化(Mimalloc极速档).bat` | 自动通过注册表定位游戏并开启实测最强的 `mimalloc` 极速档（推荐） |
| `一键卸载并还原原版.bat` | 自动定位游戏并按 SHA-256 事务性无损还原原版文件 |
| `AzurOptMod工具箱.bat` | 打开统一中文交互菜单，覆盖全部预设切换、日志生效检验 (`verify`)、C 盘着色器缓存迁移/清理/还原、硬件性能监控与 A/B 对比图、游戏更新重建基线及手动切换游戏目录 |

> 可选依赖（仅工具箱内「性能监控采集 / 对比图表」功能需要）：`pip install psutil matplotlib`。核心 Mod 安装、还原、日志核验与缓存治理均为 **Python 标准库零依赖**。

---

## 预设参数对照表（Ultra / Medium）

| 参数 | 原版 | `balanced` / `mimalloc` | `fps_max` | `max_distance` |
| --- | --- | --- | --- | --- |
| 主分配器 | `dynamic` (80 桶块) | `dynamic` (256) / `mimalloc` (禁回收) | `dynamic` (256) | `dynamic` (256) |
| `memorysetup-temp-allocator-size-main` | `4 MB` | **`32 MB`** | **`32 MB`** | **`32 MB`** |
| `streamingMipmapsAddAllCameras` | `0 / 1` | `1 / 1` | `1 / 1` | `1 / 1` |
| `streamingMipmapsMemoryBudget` (MiB) | `3500 / 2048` | `8192 / 6144` | `8192 / 6144` | `10240 / 6144` |
| `streamingMipmapsRenderersPerFrame` | `3000 / 100` | `512 / 384` | `384 / 256` | `768 / 512` |
| `streamingMipmapsMaxFileIORequests` | `400 / 600` | `1024 / 1024` | `1024 / 1024` | `1536 / 1024` |
| `asyncUploadTimeSlice` (ms) | `2 / 2` | `6 / 6` | `6 / 6` | `8 / 6` |
| `asyncUploadBufferSize` (MB) | `16 / 16` | `64 / 64` | `64 / 64` | `128 / 64` |
| `anisotropicTextures` | `1 / 1` | `2 / 2` | `2 / 2` | `2 / 2` |
| `lodBias` *(部分场景会被运行时覆写)* | `1.0 / 1.0` | `1.15 / 1.0` | `1.0 / 0.9` | `1.5 / 1.25` |
| `terrainQualityOverrides` | `0 / 0` | `255 / 255` | `255 / 255` | `255 / 255` |
| `terrainDetailDistance` (m) | `80 / 80` | `160 / 120` | `100 / 90` | `220 / 160` |
| `terrainBillboardStart` (m) | `50 / 50` | `150 / 100` | `100 / 80` | `250 / 150` |
| `terrainFadeLength` (m) | `5 / 5` | `25 / 20` | `20 / 15` | `30 / 25` |

---

## 安全守卫与命令行参考

- **安全守卫**：只读 SHA-256 原版备份、游戏更新防覆盖守卫（支持 `--refresh-backup` 归档旧基线）、严格 Unity 2022.3 SerializedFile 结构校验、两文件事务回滚（含目标目录记录）与进程互斥锁、不穿越外部/嵌套重解析点。

```powershell
python AzurOptMod\mod_tool.py menu
python AzurOptMod\mod_tool.py locate
python AzurOptMod\mod_tool.py status
python AzurOptMod\mod_tool.py apply --profile mimalloc [--game-dir "D:\Games\AzurPromilia\AzurPromilia_Game"]
python AzurOptMod\mod_tool.py apply --profile mimalloc --refresh-backup
python AzurOptMod\mod_tool.py restore
python AzurOptMod\mod_tool.py verify
python AzurOptMod\mod_tool.py cache-status | cache-migrate | cache-clean | cache-restore
python AzurOptMod\perf_monitor.py record | list | compare
```

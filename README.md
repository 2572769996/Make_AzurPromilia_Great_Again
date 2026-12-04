# Make AzurPromilia Great Again (AzurOptMod)

《蓝色星原：旅谣》PC 客户端本地引擎参数优化、临时目录着色器缓存治理与硬件性能诊断工具箱（支持**任意目录解压 + Windows 注册表自动定位游戏**、一键开关、日志生效核验与 SHA-256 无损还原）。

## 日服支持与自动定位（本分支）

本分支在 v0.0.4 上增加日服支持，保留 `performance`、`balanced`、`quality` 三档和现有监控。支持国服 `AzurPromilia.exe` / `AzurPromilia_Data` 与日服 `AzurPromiliaJP.exe` / `AzurPromiliaJP_Data`；日服日志自动使用 `LocalLow/YostarJP/AzurPromiliaJP/Player.log`。下文旧版测试数据来自国服，不代表日服实测性能。

1. 将本分支的 `AzurOptMod` 解压到任意目录，运行 `AzurOptMod工具箱.bat`。无需手动复制到游戏目录；注册表自动识别国服卸载项、日本启动器卸载项和 Windows 执行记录，支持启动器旁的 `AZUPRO_JP` 游戏目录。
2. 自动显示目标区服和路径；多安装时选择编号，`0` 取消。找不到时可拖入或粘贴游戏目录。工具箱 `[9]` 随时切换游戏目录，日志、监控和缓存目标随之切换；`[10]` 免日志启动当前客户端。
3. `一键开启优化(平衡档).bat` 和 `一键卸载并还原原版.bat` 也使用同一套定位逻辑。三个 BAT 均可从命令行传入 `--game-dir` / `--client`。

```powershell
py -3 AzurOptMod\mod_tool.py locate
py -3 AzurOptMod\mod_tool.py status --client jp
py -3 AzurOptMod\mod_tool.py cache-status --client jp
py -3 AzurOptMod\mod_tool.py apply --profile balanced --client jp
py -3 AzurOptMod\mod_tool.py restore --game-dir "D:\YostarGames\AZUPRO_JP"
```

`--game-dir` / `--client` 可放在子命令之前或之后；也支持环境变量 `AZUR_GAME_DIR`。显式路径不存在时会停止，不会改用旁边的另一个安装目录。每个候选均核对可执行文件与对应 Data 目录；同一目录含两种客户端时需明确 `--client cn/jp`。

国服备份沿用工具目录的旧位置；日服备份、事务和安装记录独立存放在 `<工具目录>/clients/jp/<安装目录标识>/`，避免与国服混用。QualitySettings 根据文件对象表定位，不依赖国服绝对偏移，仍保留 v0.0.4 的布局、原值、边界和提交前哈希检查。

**日服缓存自动定位。** 默认路径为 `%TEMP%/YostarJP/AzurPromiliaJP/ShaderProgramCodeCache`，临时目录根路径复用环境变量、用户注册表和默认目录解析，无需手填用户名或缓存路径。工具箱 `[5]` 会显示当前缓存路径，可查看占用、清理、迁移和还原；迁移目标为游戏目录下的 `AzurOptMod_ShaderCache_JP`。自定义临时目录可用 `--temp-root "临时目录根"`，自定义日服缓存位置可用 `--cache-root "ShaderProgramCodeCache 的直接父目录"`。清理范围限于所选区服着色器目录中的 `.spcb` 文件。

测试：`py -3 -B -m unittest discover -v`。核心工具不新增依赖；监控沿用上游 `psutil`，未安装时仅跳过监控专用测试。已验证本机日服真实缓存自动定位，并在临时目录验证自动/自定义路径下的真实 NTFS 联接迁移、重复迁移、清理和还原。已用实际日服原版配置副本验证三档安装与无损还原；游戏内性能收益及 Mimalloc 生效需运行后另行核验。

## ⚠️ 免责声明 / Disclaimer

> [!WARNING]
> **请在使用前仔细阅读以下条款；下载、运行或分发本工具即视为您已知晓并同意自行承担全部风险：**

1. **非官方第三方项目**：本项目（`Make_AzurPromilia_Great_Again` / `AzurOptMod`）为社区开源技术研究与本地性能优化工具，与《蓝色星原：旅谣》官方开发及运营方（蛮啾网络 / 上海蛮奈网络科技有限公司等）**无任何官方关联、授权或背书**。
2. **修改与行为边界**：
   - 引擎优化模块仅修改您本地游戏目录中的 `AzurPromilia_Data/boot.config`（文本配置，原版 `854 B` → 开启优化后 `1,721–1,770 B`）与 `AzurPromilia_Data/globalgamemanagers`（仅限 `QualitySettings` ClassID 47 字段，原文件 `1,062,348 B` **字节总长度零变化**，仅改 `32–36 B`）；
   - **不注入游戏进程、不读写游戏运行内存、不篡改游戏逻辑/数值/网络封包、不提供任何绕过官方启动器或反作弊校验的功能**；
   - 缓存治理模块通过 NTFS 目录联接覆盖整个 `%TEMP%\manjuu` 目录，迁移时会同步向目标盘迁移目录（`<工具目录>\ShaderCache_Manjuu` 或 `<游戏目录>\AzurOptMod_ShaderCache`）写入数据；硬件监控模块（`perf_monitor.py`）仅做旁路只读采样。
3. **风险自担与责任豁免**：
   - 任何对游戏客户端本地文件的修改，均可能因客户端更新、完整性校验或安全策略变更，导致**配置被启动器还原、游戏异常/闪退，或触发安全风控检测（包括但不限于警告、限制登录、账号封禁等）**；
   - 本工具按“现状（AS IS）”提供，不作任何明示或暗示的稳定性、兼容性或安全性担保；**因使用、误用或无法使用本工具产生的任何直接或间接后果（含数据丢失、系统异常或账号处罚），均由使用者本人自行承担，项目作者及贡献者不承担任何法律或赔偿责任**。
4. **合规与版权声明**：
   - 本仓库及发行压缩包**不包含任何游戏本体文件、原版配置副本或受版权保护的美术/音频/代码资产**，仅包含原创开源脚本与文档；
   - 建议仅在充分了解修改原理的前提下使用；如遇客户端更新或异常，请立即执行「一键卸载并还原原版」或使用官方启动器执行客户端修复校验；若官方明确禁止此类本地配置优化，请立即停止使用并还原文件。

---

## 实机同路线对比效果（RTX 5070 Ti / 9800X3D 16 线程 / 48 GiB RAM）

下图时间轴已按**进图完成时刻（`t = 0s`）**严格对齐（左侧阴影区 `-10s → 0s` 为加载攀升段，`t ≥ 0s` 为大世界同路线实测）：

![实机同路线对齐对比：stock vs mimalloc](docs/compare_stock_vs_mimalloc.svg)

### 1. 基础同路线对比（`20261204_113315_stock` vs `20261204_113042_mimalloc`）

| 对比维度（纯大世界窗口 + RTSS 逐帧采样） | 原版 `stock` | **无锁 `mimalloc` 优化** | 变化 |
| --- | :---: | :---: | :---: |
| **大世界均帧 FPS（引擎 / 逐帧）** | `119.13` / `118.67 FPS` | **`146.63` / `146.14 FPS`** | **`+27.50 FPS (+23.1%)`** |
| **全段 1% Low / 0.1% Low FPS** | `17.97` / `3.02 FPS` | **`21.25` / `3.57 FPS`** | **`+18.3%` / `+18.2%`** |
| **全段 P99 / P99.9 帧时间** | `19.15` / `78.93 ms` | **`15.86` / `41.89 ms`** | **`-17.2%` / `-46.9%`** |
| **稳态均帧 / 1% Low（主段 `+5/-2s` 去 `.spcb`）** | `131.68` / `52.25 FPS` | **`158.22` / `61.40 FPS`** | **`+20.2%` / `+17.5%`** |
| **稳态微卡顿帧（`>16.7ms`）** | `59 帧` | **`32 帧`** | **`-45.8%`** |
| **GPU 核心占用（均值 / P95 / 功耗）** | `57.9%` / `76%` / `190.1 W` | **`72.6%` / `92%` / `224.7 W`** | **`+14.6%` / `+16%` / `+34.6 W`** |
| **物理内存 RSS 峰值 / 总显存峰值** | `4.91 GiB` / `11.38 GiB` | `5.34 GiB` / **`11.29 GiB`** | `+0.43 GiB` / **`-86 MiB`** |
| **底层分配器异常（Bucket / TempMain）** | **697 万次** / **130 次** | **全部清零（`purged=0, commits=2`）** | **彻底消除锁竞争与溢出** |

### 2. v0.0.4 性能档三向复核（`145413_stock` vs `145811_mimalloc` vs `151523_performance`）

| 指标维度（同路线复核） | 原版 `stock` | 不限线程 `mimalloc` | **v0.0.4 `performance` 性能档** |
| --- | :---: | :---: | :---: |
| **稳态均帧（主段 `+5/-2s` 去 `.spcb`）** | `128.28 FPS` | `149.87 FPS` | **`149.09 FPS`**（高后台 `149.5 FPS`） |
| **稳态 P99 帧时间** | `16.42 ms` | `13.57 ms` | **`13.17 ms`（三档最低）** |
| **全段去 `>500ms` 冻结 1% Low** | `27.11 FPS` | `29.98 FPS` | **`32.07 FPS`（三档最高）** |
| **游戏进程 CPU 稳态均值 / P95** | `20.28%` / `27.6%` | `20.79%` / `27.5%` | **`19.15%` / `25.8%`（低于原版且再省 7.9%）** |
| **进图加载耗时 / `UnloadUnusedAssets` 峰值** | `10,392 ms` / `132.9 ms` | `7,453 ms` / `144.5 ms` | **`7,503 ms` / `139.8 ms`** |
| **`Job.Worker` 子线程临时区溢出** | `~24,947 次` | 未扩 | **`0 次`（全部清零）** |

> **客观收益边界说明**：
> - **未开 DLAA（CPU 供帧受限）**：无锁 `mimalloc` + 精简 Job 线程池可大幅解放 CPU 供卡并拉高均帧（`+16% ~ +30%`）；在杀软/浏览器/WSL 等多任务高后台下优势更显著。
> - **开启 DLAA（GPU 99–100% 满载）**：均帧受显卡算力上限约束（提升约 `+5% ~ +7.5%`），但仍带来 **稳态 1% Low `+20.6%`、0.1% Low `+54.1%`、微卡顿 `-59.6%`** 与更强的抗后台抢核稳定性。
> - **引擎硬伤边界**：进图首帧（`~1.0s`）、首次主角渲染同步写两份 `98.56 MiB` `.spcb`（`~830ms`）与传送恢复帧（`~500ms`）属于引擎主线程同步 I/O 阻塞，本地配置层无法消除，需等待官方异步化修复。

---

## 核心功能（v0.0.4）

1. **三档极简预设，全线无锁 `mimalloc` 底座（`boot.config` + `globalgamemanagers`）**
   - 合并精简为 **`performance`（性能档）**、**`balanced`（平衡档·默认推荐）**、**`quality`（质量档·16G显存）** 三档；
   - 全线启用 Microsoft 无锁 `mimalloc`（`purge-delay=-1` + `purge-decommits=0`）与全分配器/子线程 TLS 临时区扩容（新增 `job-worker=2MB`、`gfx=2MB`、`background-worker=1MB`，彻底清零 `24,947` 次 `Job.Worker` 溢出）；
   - `performance` / `balanced` 采用实测最优的 **`job-worker-count=8` + `background-job-worker-count=4`**，同时刻意保留默认 15 线程 `AssetGC` 与默认自旋等待，兼顾最低 CPU 占用与 `UnloadUnusedAssets` 响应速度；
   - **零闪退护栏**：保持 `d3d11-runtime-async-shader=0` 与原版 9 项同步前缀，规避引擎 15 线程异步 PSO 多线程 `.spcb` 竞态引发的 `UnityPlayer.dll+0x6937e1` 崩溃（`0xC0000005`）。

2. **任意目录解压 + Windows 注册表自动定位游戏**
   - 解压到桌面或任意位置即可运行，按 `--game-dir` / `AZUR_GAME_DIR` → 脚本父目录 → Windows 注册表卸载项（`Uninstall\AzurPromilia_*`）→ 执行记录自动定位。

3. **企业级安全守卫与缓存治理加固（v0.0.4）**
   - 安装目录级互斥锁、提交前现场哈希二次校验（防 TOCTOU）、原子暂存备份与 `--refresh-backup` 归档、中断恢复核对目标目录与前后哈希绝不覆盖第三方更新文件、严格小端与 `metadata_size` 边界校验、保留原文件只读属性、支持从完整备份重建缺失单文件；
   - 缓存治理（NTFS 目录联接）新增源/目标互含与全路径嵌套重解析点拦截、源扫描遇错即中止、以及按已验证清单（大小 + SHA-256）精准清理，保护复制后新增或修改的普通文件。

4. **内置硬件监控、逐帧 `1% Low` 与对齐对比图（`perf_monitor.py`）**
   - 原生 `nvml.dll` + `NtQuerySystemInformation`（免管理员读取后台抢核进程）+ RTSS 共享内存（`VirtualQuery` 边界安全读取）/ Windows ETW DXGI（精确 100 ns FILETIME 换算、MPO 事件 ID `55`/`0x37`、多交换链隔离、PID 隔离会话与停后尾帧 drain）；
   - 支持跨午夜时间轴、混用口径告警、相对 CSV 路径迁移、逐帧分批流式落盘，并输出按进图完成时刻（`t=0s`）对齐的 4 联趋势对比图。

---

## 快速使用（Windows 10/11 + Python 3.10+）

1. 日服请使用本分支源码中的 `AzurOptMod` 或本分支适配包；上游 `AzurOptMod-v0.0.4.zip` 不包含本分支的日服改动。
2. 将 `AzurOptMod` 文件夹解压到**桌面或任意目录**（无需放进游戏目录）：
   ```text
   AzurOptMod/
   ├── 一键开启优化(平衡档).bat
   ├── 一键卸载并还原原版.bat
   ├── AzurOptMod工具箱.bat
   ├── mod_tool.py
   ├── perf_monitor.py
   └── README.txt
   ```
3. 先退出游戏，按需双击 **3 个入口**（日常游玩照常从官方启动器启动游戏）：

| 脚本 | 作用 |
| --- | --- |
| `一键开启优化(平衡档).bat` | 自动通过注册表定位游戏并开启默认推荐的平衡档（`balanced`，无锁 `mimalloc` + 8 GiB 高清流送） |
| `一键卸载并还原原版.bat` | 自动定位游戏并按 SHA-256 事务性无损还原原版文件（同时恢复原始只读属性） |
| `AzurOptMod工具箱.bat` | 打开中文交互菜单，覆盖三档预设切换（性能/平衡/质量）、日志核验 (`verify`)、C 盘着色器缓存治理、性能监控采集与 A/B 对比图、更新重建基线及手动切换游戏目录 |

> 可选依赖（仅「性能监控采集 / 对比图表」需要）：`pip install psutil matplotlib`。核心 Mod 安装、还原、日志核验与缓存治理均为 **Python 标准库零依赖**。

---

## 三档预设参数对照表（Ultra / Medium）

| 参数 | 原版 | `performance`（性能档） | **`balanced`（平衡档·推荐）** | `quality`（质量档·16G显存） |
| --- | :---: | :---: | :---: | :---: |
| 主分配器 | `dynamic` (80 桶块) | `mimalloc` (禁回收) | **`mimalloc` (禁回收)** | `mimalloc` (禁回收) |
| `temp-main` / `job-worker` / `gfx` | `4M / 256K / 256K` | `32M / 2M / 2M` | **`32M / 2M / 2M`** | `32M / 2M / 2M` |
| `job-worker-count` / `bg-job-worker` | 默认 (`15 / 16`) | `8 / 4` | **`8 / 4`** | 默认（不限制） |
| `boot.config` 字节数 | `854 B` | `1,770 B` | **`1,770 B`** | `1,721 B` |
| `globalgamemanagers` 改动（总长不变） | `0 B` | `32 B` | **`34 B`** | `36 B` |
| `streamingMipmapsAddAllCameras` | `0 / 1` | `1 / 1` | **`1 / 1`** | `1 / 1` |
| `streamingMipmapsMemoryBudget` (MiB) | `3500 / 2048` | `8192 / 6144` | **`8192 / 6144`** | `10240 / 6144` |
| `streamingMipmapsRenderersPerFrame` | `3000 / 100` | `384 / 256` | **`512 / 384`** | `768 / 512` |
| `streamingMipmapsMaxFileIORequests` | `400 / 600` | `1024 / 1024` | **`1024 / 1024`** | `1536 / 1024` |
| `asyncUploadTimeSlice` (ms) | `2 / 2` | `6 / 6` | **`6 / 6`** | `8 / 6` |
| `asyncUploadBufferSize` (MB) | `16 / 16` | `64 / 64` | **`64 / 64`** | `128 / 64` |
| `anisotropicTextures` | `1 / 1` | `2 / 2` | **`2 / 2`** | `2 / 2` |
| `lodBias` *(部分场景运行时覆写)* | `1.0 / 1.0` | `1.0 / 0.9` | **`1.15 / 1.0`** | `1.5 / 1.25` |
| `terrainQualityOverrides` | `0 / 0` | `255 / 255` | **`255 / 255`** | `255 / 255` |
| `terrainDetailDistance` (m) | `80 / 80` | `100 / 90` | **`160 / 120`** | `220 / 160` |
| `terrainBillboardStart` (m) | `50 / 50` | `100 / 80` | **`150 / 100`** | `250 / 150` |
| `terrainFadeLength` (m) | `5 / 5` | `20 / 15` | **`25 / 20`** | `30 / 25` |

---

## 命令行参考

```powershell
python AzurOptMod\mod_tool.py menu
python AzurOptMod\mod_tool.py locate
python AzurOptMod\mod_tool.py status
python AzurOptMod\mod_tool.py apply --profile balanced [--game-dir "D:\Games\AzurPromilia\AzurPromilia_Game"]
python AzurOptMod\mod_tool.py apply --profile performance
python AzurOptMod\mod_tool.py apply --profile quality
python AzurOptMod\mod_tool.py apply --profile balanced --refresh-backup
python AzurOptMod\mod_tool.py restore
python AzurOptMod\mod_tool.py verify
python AzurOptMod\mod_tool.py cache-status | cache-migrate | cache-clean | cache-restore
python AzurOptMod\perf_monitor.py record | list | compare
```

# Make AzurPromilia Great Again (AzurOptMod)

《蓝色星原：旅谣》PC 客户端本地引擎参数优化与临时目录着色器缓存治理工具（支持一键安装、日志生效核验与 SHA-256 无损还原）。

> **免责声明**：本工具的引擎优化模块会修改游戏本地 `AzurPromilia_Data/boot.config` 与 `AzurPromilia_Data/globalgamemanagers`（不注入进程、不修改游戏逻辑代码或内存）；着色器缓存治理模块仅操作用户 `%TEMP%` 临时目录。修改本地配置文件仍存在被官方启动器完整性校验还原或触发风控的可能，请自行评估风险后使用。

---

## 核心功能

1. **Unity 引擎底层内存分配器重构（`boot.config`）**
   - 针对原版大世界游玩 2–3 分钟内 `[ALLOC_BUCKET]` 80 块顶满、触发数百万至上千万次小对象分配失败以及 `ALLOC_CACHEOBJECTS_MAIN` / `ALLOC_DEFAULT_MAIN` 频繁拆块溢出的问题：
   - **Mimalloc 极速档（推荐）**：启用引擎内置的 Microsoft 无锁 `mimalloc` 主分配器（`memorysetup-main-allocator=mimalloc` + `disable-bucket-allocator=1` + `arena-eager-commit=1` + `purge-delay=-1` + `purge-decommits=0`，彻底消除高频 `MEM_DECOMMIT` 页面回收与缺页中断抖动），并全面扩容 `main/thread/cache/gfx-main` 块至 `64 MB`、`gfx-thread` 至 `32 MB`、`temp-main/job-temp` 至 `16 MB`、`typetree/job-temp-bg` 至 `8 MB`、`preload` 至 `4 MB`。
   - **均衡/帧率/视距档**：将 `memorysetup-bucket-allocator-block-count` 从 `80` 扩至 `256` 并同步全分配器扩容。
   - 收紧增量 GC 时间片 `gc-max-time-slice: 3 -> 2`，关闭运行时变体录制 `manjuu-enable-shader-variant-recording: 1 -> 0`。
   - **稳定性说明**：刻意将 `d3d11-runtime-async-shader` 保持为原版 `0`（及原版 9 项同步前缀与 `5.0 ms` 预算）。经实测与 CrashDump 反汇编定位，开启引擎内建的 15 线程 D3D11 异步编译会在新建 `.spcb` 时触发多线程文件写/读竞态，并在 `UnityPlayer.dll+0x6937e1` 引发 `0xC0000005` 空指针闪退。

2. **贴图流送与异步上传管线优化（`globalgamemanagers`）**
   - 仅精确修改 `QualitySettings`（ClassID 47）内已校验的二进制字段，文件总字节长度零变化。
   - 全相机 Mip 预加载（`streamingMipmapsAddAllCameras: Ultra 0 -> 1`）、扩大贴图预算（`3500 -> 8192 / 10240 MiB`）、扩大异步上传缓冲与时间片（`2 ms / 16 MB -> 6 ms / 64 MB` 或 `8 ms / 128 MB`）、降低每帧流送遍历上限（`3000 -> 512 / 384 / 768`）、强制各向异性过滤、开启 `terrainQualityOverrides=255` 并拉长标准地形树木公告板过渡。

3. **临时目录着色器缓存膨胀治理（NTFS 目录联接）**
   - 针对游戏每次启动往 `%TEMP%\manjuu\AzurPromilia\ShaderProgramCodeCache` 重复写入 `.spcb` 且不自动清理的问题，提供一键清理与 NTFS 目录联接（Junction）迁移至游戏目录，以及无损迁回常规文件的还原脚本。

4. **日志生效核验与 `-nolog` 免日志启动**
   - `检验日志生效情况.bat` 自动核对 `Player.log` 时间戳、主分配器、Async PSO 状态及退出内存统计，并输出结构化结论（退出码 `0=MATCH`、`1=MISMATCH`、`2=STALE/EMPTY/INCOMPLETE`）。
   - `免日志启动游戏.bat` 使用 Unity 原生 `-nolog` 参数跳过运行时全量堆栈写盘。

---

## 快速使用（需要 Windows 10/11 + Python 3.10+）

1. 前往 [Releases](https://github.com/wakin721/Make_AzurPromilia_Great_Again/releases) 下载 `AzurOptMod-v0.0.2.zip`（或克隆本仓库）。
2. 将 `AzurOptMod` 整个文件夹解压到游戏根目录 `AzurPromilia_Game\` 下，使其与 `AzurPromilia.exe`、`AzurPromilia_Data` 同级：
   ```text
   AzurPromilia_Game/
   ├── AzurPromilia.exe
   ├── AzurPromilia_Data/
   └── AzurOptMod/
       ├── mod_tool.py
       ├── 安装优化Mod_Mimalloc极速档.bat
       ├── 安装优化Mod.bat
       ├── 卸载并还原原版.bat
       └── ...
   ```
3. 先退出游戏，按需双击对应 `.bat` 脚本：

| 脚本 | 作用 |
| --- | --- |
| `安装优化Mod_Mimalloc极速档.bat` | 应用 `mimalloc` 极速档（推荐） |
| `安装优化Mod.bat` | 应用 `balanced` 均衡优化档 |
| `安装优化Mod_帧率优先.bat` | 应用 `fps_max` 帧率优先档 |
| `安装优化Mod_极致视距.bat` | 应用 `max_distance` 极致视距档（适合 16 GB 显存） |
| `卸载并还原原版.bat` | 按 SHA-256 事务性无损还原原版文件 |
| `检验日志生效情况.bat` | 常规启动并退出游戏一次后，核验优化是否真实生效 |
| `免日志启动游戏.bat` | 以 `-nolog` 启动游戏（跳过 `Player.log` 写盘） |
| `清理并迁移C盘着色器缓存.bat` | 通过 NTFS 联接迁移 `%TEMP%\manjuu` 至游戏目录 |
| `仅清理着色器缓存.bat` | 清理 `ShaderProgramCodeCache` 内堆积的 `.spcb`（保留联接） |
| `还原C盘缓存位置.bat` | 解除联接并将非 `.spcb` 常规文件迁回原临时目录 |

---

## 预设参数对照表（Ultra / Medium）

| 参数 | 原版 | `balanced` / `mimalloc` | `fps_max` | `max_distance` |
| --- | --- | --- | --- | --- |
| 主分配器 | `dynamic` (80 桶块) | `dynamic` (256) / `mimalloc` | `dynamic` (256) | `dynamic` (256) |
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

## 安全与防误操作设计

- **游戏更新防覆盖守卫**：写入或还原前都会核对两份现场文件的 SHA-256 与 `build-guid`；若客户端已更新，工具会中止写入防止旧备份覆写新版文件（确认新版为原版后可使用 `python mod_tool.py apply --profile mimalloc --refresh-backup` 归档旧备份并建立新基线）。
- **严格二进制结构校验**：完整解析 Unity 2022.3 SerializedFile 文件头长度、ClassID 47 对象区间与原版字段编码字节，拦截截断与异常输入。
- **两文件事务回滚与并发互斥**：采用 `.operation.lock` 互斥锁、同卷暂存 `fsync` + `os.replace` 替换，以及 `.txn.json` 崩溃自动回滚。
- **只读备份与防穿越联接治理**：原版备份自动设为 Windows 只读属性；缓存清理严格限定在 `AzurPromilia\ShaderProgramCodeCache` 内，拒绝穿越任何外部或嵌套重解析点，迁移失败自动回滚保留原目录。

## 命令行参考

```powershell
python AzurOptMod\mod_tool.py status
python AzurOptMod\mod_tool.py apply --profile mimalloc
python AzurOptMod\mod_tool.py apply --profile balanced --refresh-backup
python AzurOptMod\mod_tool.py restore
python AzurOptMod\mod_tool.py verify
python AzurOptMod\mod_tool.py cache-status
python AzurOptMod\mod_tool.py cache-migrate
python AzurOptMod\mod_tool.py cache-clean
python AzurOptMod\mod_tool.py cache-restore
```

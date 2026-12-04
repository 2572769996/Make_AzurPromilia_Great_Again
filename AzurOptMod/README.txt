日服适配版（基于 v0.0.4）
解压到任意目录，双击 AzurOptMod工具箱.bat：注册表自动定位国服或日服，显示区服及目标路径，多目录可选择，0 取消，找不到可拖入游戏目录。
工具箱 [9] 切换游戏目录，[10] 免日志启动当前客户端；开启与卸载两个 BAT 共用自动定位，也支持追加 --client jp / --game-dir "实际游戏目录"。
日服日志自动使用 YostarJP/AzurPromiliaJP/Player.log；日服备份与记录独立保存在工具目录 clients/jp/<安装目录标识>/，国服旧位置保持兼容。
日服缓存自动定位到 %TEMP%/YostarJP/AzurPromiliaJP/ShaderProgramCodeCache；工具箱 [5] 直接显示缓存路径，可查看、清理、迁移和还原。自定义临时目录用 --temp-root，自定义日服缓存父目录用 --cache-root。
保留 performance / balanced / quality 三档；以下历史性能测试数据为国服数据，日服游戏内性能尚未实测。
示例：py -3 mod_tool.py status --client jp
==============================================================

AzurOptMod v0.0.4 — 蓝色星原：旅谣 本地性能优化与硬件诊断工具箱
====================================================================

【免责声明与风险提示（使用前必读）】
--------------------------------------------------------------------
1. 非官方性质：本项目为开源技术研究与本地性能优化工具，与《蓝色星原：旅谣》官方（蛮啾网络 / 上海蛮奈网络科技有限公司等）无任何从属、合作或背书关系。
2. 修改与文件边界：
   - 引擎优化仅修改本地游戏目录中的 AzurPromilia_Data\boot.config（文本配置，原版 854 字节 -> 开启优化后 1,721–1,770 字节）与 AzurPromilia_Data\globalgamemanagers（仅改 QualitySettings ClassID 47 字段，原文件 1,062,348 字节长度零变化，差异仅 32–36 字节）。
   - 不注入进程、不读写运行内存、不篡改玩法逻辑/数值/网络封包、不绕过官方启动器或安全校验；硬件监控仅作旁路只读采样。
   - 缓存治理通过 NTFS 目录联接覆盖整个 %TEMP%\manjuu 目录，迁移时除读取/替换 %TEMP%\manjuu 外，还会向目标盘迁移目录（<工具目录>\ShaderCache_Manjuu 或 <游戏目录>\AzurOptMod_ShaderCache）写入数据。
3. 风险自担：修改任何客户端本地文件均存在被启动器校验还原、版本更新不兼容、游戏异常闪退或触发安全风控（含警告/限制登录/封禁等）的潜在风险。请自行评估并承担全部使用风险，本项目作者不对直接或间接损失承担责任。
4. 资产与版权：本发行包不含任何游戏本体、原版配置副本或受版权保护资产，仅包含原创开源脚本与文档；首次修改前自动创建原子校验的只读原版备份，随时支持一键 SHA-256 无损还原。

一、开箱即用（任意目录解压 + Windows 注册表自动定位游戏）
--------------------------------------------------------------------
1. 运行环境：Windows 10/11 + Python 3.10+。
2. 将 AzurOptMod 文件夹解压到【桌面或任意位置】（无需手动寻找或复制到游戏目录）。
3. 自动定位顺序：--game-dir / AZUR_GAME_DIR -> 脚本父目录 -> Windows 注册表卸载项（Uninstall\AzurPromilia_*）-> 执行记录（MuiCache / AppCompatFlags / UserGpuPreferences）。
4. 先退出游戏，双击以下 3 个入口即可（日常游玩照常从官方启动器启动游戏）：
   - 「一键开启优化(平衡档).bat」：自动定位游戏并开启默认推荐的平衡档（Mimalloc 无锁 + 8 GiB 高清流送）
   - 「一键卸载并还原原版.bat」  ：按 SHA-256 事务性无损还原原版文件并恢复原只读属性
   - 「AzurOptMod工具箱.bat」    ：打开中文交互菜单，一站式管理：
       * 3 套精简优化预设：性能档 (performance) / 平衡档 (balanced) / 质量档 (quality)
       * 检验 Player.log 优化生效情况 (verify)
       * C 盘着色器缓存治理（查看占用 / 迁至游戏盘 / 仅清 .spcb / 无损还原）
       * 硬件性能监控采集（CPU / 内存 / GPU / 显存 + RTSS/ETW 逐帧 1% Low + 后台抢核归因，需 psutil）
       * 生成 A/B 硬件对比报告与进图时间轴对齐（t=0s）的 4 联趋势图（需 matplotlib）
       * 客户端更新后原子归档重建基线 (--refresh-backup) / 手动切换游戏目录

二、三档预设参数对照（全线无锁 Mimalloc + 全子线程临时区扩容）
--------------------------------------------------------------------
【公共底层优化（boot.config，三档共享）】
- 零闪退护栏：保持 d3d11-runtime-async-shader=0 与原版 9 项同步前缀（规避引擎 15 线程异步 PSO 多线程 .spcb 竞态在 UnityPlayer.dll+0x6937e1 引发的 0xC0000005 崩溃）；保持 manjuu-enable-shader-memory-optimization=1。
- Microsoft 无锁主分配器：memorysetup-main-allocator=mimalloc + disable-bucket-allocator=1 + arena-eager-commit=1 + purge-delay=-1 + purge-decommits=0（彻底消除数百万次 Bucket 分配失败与高频页回收抖动）。
- 全分配器与子线程 TLS 临时区扩容：bucket-block-count=256、main/thread/cache/gfx-main=64 MB、gfx-thread=32 MB、temp-main=32 MB、job-temp=16 MB、typetree/job-temp-bg=8 MB、preload=4 MB、job-worker=2 MB（清零 2.5 万次 Job.Worker 溢出）、gfx=2 MB、background-worker=1 MB。
- 收紧增量 GC 切片 gc-max-time-slice=2，关闭运行时变体录制 manjuu-enable-shader-variant-recording=0；保留默认 15 线程 AssetGC 与默认自旋等待，避免拉长 UnloadUnusedAssets 停顿。

【三档差异对照（Ultra / Medium）】
参数                                 原版          performance(性能档)   balanced(平衡档·推荐)  quality(质量档·16G显存)
----------------------------------------------------------------------------------------------------------------------
boot.config 字节数                   854 B         1,770 B               1,770 B               1,721 B
job-worker-count / bg-job-worker     默认(15/16)   8 / 4                 8 / 4                 默认(不限制)
globalgamemanagers 改动字节(总长不变) 0 B           32 B                  34 B                  36 B
anisotropicTextures                  1 / 1         2 / 2                 2 / 2                 2 / 2
lodBias (部分场景运行时覆写)         1.0 / 1.0     1.0 / 0.9             1.15 / 1.0            1.5 / 1.25
streamingMipmapsAddAllCameras        0 / 1         1 / 1                 1 / 1                 1 / 1
streamingMipmapsMemoryBudget (MiB)   3500 / 2048   8192 / 6144           8192 / 6144           10240 / 6144
streamingMipmapsRenderersPerFrame    3000 / 100    384 / 256             512 / 384             768 / 512
streamingMipmapsMaxLevelReduction    1 / 3         1 / 1                 1 / 1                 1 / 1
streamingMipmapsMaxFileIORequests    400 / 600     1024 / 1024           1024 / 1024           1536 / 1024
asyncUploadTimeSlice (ms)            2 / 2         6 / 6                 6 / 6                 8 / 6
asyncUploadBufferSize (MB)           16 / 16       64 / 64               64 / 64               128 / 64
terrainQualityOverrides              0 / 0         255 / 255             255 / 255             255 / 255
terrainDetailDistance (m)            80 / 80       100 / 90              160 / 120             220 / 160
terrainBillboardStart (m)            50 / 50       100 / 80              150 / 100             250 / 150
terrainFadeLength (m)                5 / 5         20 / 15               25 / 20               30 / 25

三、实机同路线对比效果（RTX 5070 Ti / 9800X3D 16 线程 / 48 GiB RAM）
--------------------------------------------------------------------
1. 标准大世界路线（20261204_113315_stock vs 20261204_113042_mimalloc，非 DLAA）：
   - 大世界均帧：119.13 -> 146.63 FPS（+27.50 FPS / +23.1%）
   - 全段 1% Low / 0.1% Low（含进图首帧与引擎同步 .spcb 阻塞）：17.97 / 3.02 -> 21.25 / 3.57 FPS（+18.3%）
   - 稳态 1% Low（主段 +5s/-2s 剔除单次 .spcb 冻结）：52.25 -> 61.40 FPS（+17.5%），稳态微卡顿 (>16.7ms) 减少 45.8%
   - GPU 核心利用率：57.9% -> 72.6%（P95 76% -> 92%）；Bucket 失败 697 万次 / Temp 溢出 130 次 -> 全部清零

2. v0.0.4 性能档三向复核（20261204_145413_stock vs 20261204_145811_mimalloc vs 20261204_151523_mimalloc_lowcpu）：
   - 稳态均帧（主段 +5s/-2s 去 .spcb）：128.28 -> 149.09 FPS（高后台 OtherCPU>=15% 稳态 120.9 -> 149.5 FPS）
   - 稳态 P99 帧时间降至 13.17 ms（三档最低），全段去 >500ms 硬冻结 1% Low 提至 32.07 FPS
   - 游戏进程 CPU 稳态均值降至 19.15%（P95 25.8%），低于原版 20.28% 且较不限线程版再省 7.9%；UnloadUnusedAssets 峰值保持 139.8 ms；Job.Worker 24,947 次溢出全部归零

四、v0.0.4 安全守卫、缓存与监控加固
--------------------------------------------------------------------
- 安全守卫：安装目录级互斥锁、提交前现场哈希二次校验（防 TOCTOU）、原子暂存备份与归档、事务中断恢复绝不覆盖第三方更新文件、严格小端与 metadata_size 边界校验、保留只读属性、支持从完整备份重建缺失单文件。
- 缓存治理：拒绝源/目标互相包含与嵌套重解析点、源扫描错误即中止、清理旧目录仅删除与已验证清单大小/SHA-256 完全一致的文件（保护复制后新增/修改文件）。
- 性能监控：RTSS 映射区 VirtualQuery 边界检查、ETW 原生 100 ns FILETIME 精确帧时/时间戳、修正 MPO Present 事件 ID (55/0x37) 与多交换链隔离、PID 隔离会话与停后尾帧 drain、跨午夜时间轴、混用口径告警、相对 CSV 路径与流式落盘。

五、常用命令行参考
--------------------------------------------------------------------
    python mod_tool.py menu
    python mod_tool.py locate
    python mod_tool.py status
    python mod_tool.py apply --profile performance | balanced | quality [--game-dir "游戏目录"]
    python mod_tool.py apply --profile balanced --refresh-backup
    python mod_tool.py restore
    python mod_tool.py verify
    python mod_tool.py cache-status | cache-migrate | cache-clean | cache-restore
    python perf_monitor.py record | list | compare

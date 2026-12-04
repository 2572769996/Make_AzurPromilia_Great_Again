AzurOptMod v0.0.3 — 蓝色星原：旅谣 本地性能优化与硬件诊断工具箱
====================================================================

【免责声明与风险提示（使用前必读）】
--------------------------------------------------------------------
1. 非官方性质：本项目为开源技术研究与本地性能优化工具，与《蓝色星原：旅谣》官方（蛮啾网络 / 上海蛮奈网络科技有限公司等）无任何从属、合作或背书关系。
2. 修改边界：本工具仅修改游戏本地配置文件（boot.config 与 globalgamemanagers 中的 QualitySettings 字段），不注入进程、不修改内存、不篡改游戏逻辑或网络协议，也不提供任何绕过官方启动器或安全校验的功能；缓存工具仅操作 %TEMP% 临时目录；硬件监控仅作旁路只读采样。
3. 风险自担：修改任何客户端本地文件均存在被官方启动器校验还原、版本更新不兼容、游戏异常闪退或触发安全风控（含账号警告/封禁等）的潜在风险。请自行评估并承担全部使用风险，本项目作者不对因使用或无法使用本工具所导致的任何直接或间接损失承担责任。
4. 资产与版权：本工具发行包不含任何游戏原始程序、资源或受版权保护的数据，仅包含开源脚本；首次修改前会自动备份您的本地原版文件并支持随时一键无损还原。

一、开箱即用（支持任意目录解压 + 注册表自动定位游戏）
--------------------------------------------------------------------
1. 需要 Windows 10/11 + Python 3.10+。
2. 将 AzurOptMod 文件夹解压到【桌面或任意位置】（无需手动寻找或复制到游戏目录）。
3. 工具会按以下顺序自动定位游戏目录：
   - 命令行 --game-dir 参数 / 环境变量 AZUR_GAME_DIR
   - 脚本所在父目录（完全兼容放在 AzurPromilia_Game\ 下）
   - Windows 注册表官方安装项（Uninstall\AzurPromilia_*）与执行记录（MuiCache / AppCompatFlags）
4. 先退出游戏，双击以下任意精简入口即可（平时游玩照常从官方启动器启动游戏）：
   - 「一键开启优化(Mimalloc极速档).bat」：直接开启实测最强的 Mimalloc 无锁极速档（推荐）
   - 「一键卸载并还原原版.bat」          ：按 SHA-256 事务性无损还原原版文件
   - 「AzurOptMod工具箱.bat」            ：打开统一中文菜单，一站式管理：
       * 4 套优化预设（mimalloc / balanced / fps_max / max_distance）
       * 检验 Player.log 优化生效情况 (verify)
       * C盘着色器缓存治理（查看占用 / NTFS 目录联接迁至游戏盘 / 仅清理 .spcb / 还原）
       * 硬件性能监控采集（CPU / 内存 / GPU / 显存 + RTSS/ETW 逐帧 1% Low / 0.1% Low + 后台抢核进程归因，需 psutil）
       * 生成 A/B 硬件对比报告与进图时间轴对齐（t=0s）的 4 联趋势曲线图（需 matplotlib）
       * 客户端更新后重建基线 (--refresh-backup) / 手动切换游戏目录

二、核心优化范围（文件字节长度零变化，首次自动创建只读原版备份至 backup\）
--------------------------------------------------------------------
1. AzurPromilia_Data\boot.config
   - d3d11-runtime-async-shader: 保持原版 0（及原版 9 项同步前缀，规避引擎 15 线程异步 PSO 多线程 .spcb 竞态在 UnityPlayer.dll+0x6937e1 引发的 0xC0000005 闪退）
   - manjuu-enable-shader-memory-optimization: 保持原版 1
   - manjuu-enable-shader-variant-recording: 1 -> 0
   - gc-max-time-slice: 3 -> 2（更细粒度增量 GC 切片）
   - memorysetup-bucket-allocator-block-count: 80 -> 256（原版跑图 1–2 分钟失败数百万次 -> 0 次）
   - 全分配器块扩容：main/thread/cache/gfx-main=64 MB、gfx-thread=32 MB、temp-main=32 MB（覆盖重负载 31.9 MB 峰值）、job-temp=16 MB、typetree/job-temp-bg=8 MB、preload=4 MB
   - [mimalloc 档额外] memorysetup-main-allocator=mimalloc + disable-bucket-allocator=1 + arena-eager-commit=1 + purge-delay=-1 + purge-decommits=0（禁用高频 decommit 页面回收；同路线实测较原版大世界均帧提升 +27.5 FPS / +23.1% [119.1 -> 146.6 FPS]，稳态 1% Low 由 52.3 提至 61.4 FPS，GPU 核心利用率由 57.9% 提升至 72.6%，高后台并发场景优势最高达 +30%）

2. AzurPromilia_Data\globalgamemanagers（仅改 QualitySettings ClassID 47）
   - 全相机 Mip 预加载（streamingMipmapsAddAllCameras: 0 -> 1）
   - 贴图流送预算 3500 -> 8192 MiB（极致档 10240 MiB）、异步上传 2 ms/16 MB -> 6 ms/64 MB（极致档 8 ms/128 MB）
   - 每帧流送渲染器遍历上限 3000 -> 512（帧率档 384），强制各向异性过滤，开启地形覆写掩码与过渡柔化

三、安全守卫与命令行参考
--------------------------------------------------------------------
- 原子只读原版备份、游戏更新防覆盖守卫、两文件事务回滚与并发互斥锁、防穿越外部/嵌套重解析点。
- 高级命令行用法：
    python mod_tool.py locate
    python mod_tool.py apply --profile mimalloc [--game-dir "D:\Games\AzurPromilia\AzurPromilia_Game"]
    python mod_tool.py apply --profile mimalloc --refresh-backup
    python mod_tool.py restore
    python mod_tool.py status
    python mod_tool.py verify
    python mod_tool.py cache-status | cache-migrate | cache-clean | cache-restore
    python perf_monitor.py record | list | compare

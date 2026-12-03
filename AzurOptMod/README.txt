AzurOptMod v0.0.2 — 蓝色星原：旅谣 本地性能优化 Mod（可一键还原）
==============================================================

一、修改范围（不改变二进制文件长度与结构，首次运行原子创建只读原版备份至 backup\）
1. AzurPromilia_Data\boot.config
   - d3d11-runtime-async-shader: 保持原版 0（及原版 9 项同步前缀与 5.0 ms 预算；经实测与 Dump 反汇编确认，开启引擎内置 15 线程 D3D11 异步编译会在新建 .spcb 时触发多线程文件竞态并在 UnityPlayer.dll+0x6937e1 引发 0xC0000005 空指针闪退）
   - manjuu-enable-shader-memory-optimization: 保持原版 1（经实测该项不关闭 ShaderProgramCodeCache .spcb 落盘，保持原版更稳妥）
   - manjuu-enable-shader-variant-recording: 1 -> 0
   - gc-max-time-slice: 3 -> 2（更细粒度增量 GC 切片）
   - memorysetup-bucket-allocator-block-count: 80 -> 256（扩容小对象池；本机实测日志中 [ALLOC_BUCKET] 失败计数从 119 万+ 降至 0）
   - memorysetup-main/thread/cache/gfx-main-allocator-block-size=67108864（64 MB；本机实测 CacheObjects 峰值块数从 48 降至 6、大块溢出降至 0 B）
   - memorysetup-gfx-thread-allocator-block-size=33554432（32 MB）、typetree=8 MB、temp-main=16 MB、job-temp=16 MB、job-temp-bg=8 MB、preload=4 MB
   - [mimalloc 档额外] memorysetup-main-allocator=mimalloc + disable-bucket-allocator=1 + arena-eager-commit=1 + purge-delay=-1 + purge-decommits=0（禁用高频 decommit 页面回收；本机实测将 12.2 GiB/8,000 次页面回收与 9,900 次系统提交降至 0/0/2，纯大世界平均 FPS 较原版提升约 +10.9 FPS）

2. AzurPromilia_Data\globalgamemanagers（精确修改 QualitySettings 二进制字段，文件字节长度零变化）
   以下列出 4 个预设的 Ultra / Medium 实际参数：
   - streamingMipmapsAddAllCameras: 原版 Ultra 0 / Medium 1 -> 全档均改为 1 / 1
   - streamingMipmapsMemoryBudget: 原版 3500 / 2048 MiB -> 均衡/Mimalloc/帧率优先 8192 / 6144；极致视距 10240 / 6144
   - streamingMipmapsRenderersPerFrame: 原版 3000 / 100 -> 均衡/Mimalloc 512 / 384；帧率优先 384 / 256；极致视距 768 / 512（降低每帧流送遍历上限）
   - streamingMipmapsMaxLevelReduction: 原版 1 / 3 -> 全档均改为 1 / 1
   - streamingMipmapsMaxFileIORequests: 原版 400 / 600 -> 均衡/Mimalloc/帧率优先 1024 / 1024；极致视距 1536 / 1024
   - asyncUploadTimeSlice: 原版 2 / 2 ms -> 均衡/Mimalloc/帧率优先 6 / 6；极致视距 8 / 6
   - asyncUploadBufferSize: 原版 16 / 16 MB -> 均衡/Mimalloc/帧率优先 64 / 64；极致视距 128 / 64
   - anisotropicTextures: 原版 1 / 1 -> 全档均改为 2 (ForcedOn) / 2
   - lodBias: 原版 1.0 / 1.0 -> 均衡/Mimalloc 1.15 / 1.0；帧率优先 1.0 / 0.9；极致视距 1.5 / 1.25（注：游戏运行时逻辑可能覆盖部分场景 lodBias）
   - terrainQualityOverrides: 原版 0 / 0 -> 全档均改为 255 / 255（开启 Unity 地形覆写掩码）
   - terrainDetailDistance: 原版 80 / 80 m -> 均衡/Mimalloc 160 / 120；帧率优先 100 / 90；极致视距 220 / 160
   - terrainBillboardStart: 原版 50 / 50 m -> 均衡/Mimalloc 150 / 100；帧率优先 100 / 80；极致视距 250 / 150
   - terrainFadeLength: 原版 5 / 5 m -> 均衡/Mimalloc 25 / 20；帧率优先 20 / 15；极致视距 30 / 25

3. 免日志启动游戏.bat
   - 通过 Unity 原生命令行参数 -nolog 跳过 Player.log 同步堆栈写盘（启动前会校验 AzurPromilia.exe 存在）。
   - 注意：使用 -nolog 不会更新 Player.log；若需运行日志核验，请先常规启动并退出游戏一次。

4. 临时目录着色器缓存治理（不改动游戏本体文件、不注入进程，风险最低，但仍请自行评估）
   - 针对游戏每次启动往 %TEMP%\manjuu\AzurPromilia\ShaderProgramCodeCache 重复写入 .spcb 且不自动清理的 Bug。
   - 自动解析当前用户 %TEMP% 路径（也支持 --temp-root 显式指定），仅清理 AzurPromilia\ShaderProgramCodeCache 下的常规 .spcb 文件，绝不穿越外部或嵌套重解析点。
   - 通过 NTFS 目录联接（Junction）将 %TEMP%\manjuu 迁移至游戏目录下 AzurOptMod\ShaderCache_Manjuu\（若系统临时目录与游戏位于不同磁盘，可避免反复写入系统盘）；迁移失败自动回滚，还原时自动迁回非 .spcb 常规文件。

二、使用方法（需要 Python 3.10+）
- 安装 v3 均衡档（最稳妥）：双击「安装优化Mod.bat」（--profile balanced）
- 安装 v3 Mimalloc 极速档（推荐实测）：双击「安装优化Mod_Mimalloc极速档.bat」（--profile mimalloc）
- 安装 v3 帧率优先档：双击「安装优化Mod_帧率优先.bat」（--profile fps_max）
- 安装 v3 极致视距档：双击「安装优化Mod_极致视距.bat」（适合 16 GB 显存）
- 查看磁盘实测状态：py -3 mod_tool.py status（独立校验现场 SHA-256，不盲信历史记录）
- 跑完游戏一键检验日志生效情况：双击「检验日志生效情况.bat」（py -3 mod_tool.py verify；返回 0=匹配、1=不匹配、2=旧日志/空日志/无法读取）
- 卸载并无损还原原版：双击「卸载并还原原版.bat」（带游戏更新防覆盖守卫与事务回滚）
- 游戏版本更新后重建备份基线：py -3 mod_tool.py apply --profile balanced --refresh-backup（旧备份将自动归档至 backup\archive_*\）
- 清理并迁移着色器缓存：双击「清理并迁移C盘着色器缓存.bat」（首次迁移清理旧 .spcb 并建联接；重复运行幂等保留新缓存，需强制清理可附加 --clean）
- 仅清理堆积的 .spcb 缓存：双击「仅清理着色器缓存.bat」（py -3 mod_tool.py cache-clean）
- 恢复默认缓存位置：双击「还原C盘缓存位置.bat」（解除联接并迁回非 .spcb 常规文件）

三、验证是否生效的方法
- 首次测试建议先直接启动游戏（暂不用 -nolog），进游戏跑图 1 分钟并正常退出后，双击「检验日志生效情况.bat」，或查看：
  %USERPROFILE%\AppData\LocalLow\manjuu\AzurPromilia\Player.log
- 「检验日志生效情况.bat」会自动核对日志更新时间、Player Main Allocator（mimalloc / dynamic）、Async PSO 状态以及退出统计中 ALLOC_CACHEOBJECTS_MAIN 的 64.0 MB 扩容块是否与当前磁盘激活档位一致。
- 如果官方启动器修复了文件或推送了版本更新，运行 status 会直接通过现场 SHA-256 识别，且 apply / restore 默认拒绝用旧备份覆盖未知新版文件。

四、本 Mod 无法解决的部分（需官方客户端修补）
- 40,164 个碎小 YooAsset Bundle 与单次会话 65 次 Resources.UnloadUnusedAssets() 引起的 200-325 ms 主线程冻结；
- 193 个漏预热 Shader 对应的变体包缺失（开启 D3D11 异步编译后可明显减轻卡顿，但首次遇到同步黑名单内着色器仍可能轻微卡顿）；
- 游戏内自有逻辑写的 MJLog 与 CrashSight 异常上报风暴。

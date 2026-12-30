# 测试报告：开发过程

- 基线：3ad1c22。
- 初始 Linux 隔离 suite：6/7 通过，Windows-only Junction fixture 在 Linux 无样本导致断言失败。修正为平台适用的自建 fixture，保留原边界断言。
- 当前扩展到 9 项；2026-12-30 开发过程中 Linux Python 3.12 锁环境一轮 9/9 通过。独立正式验收、最终提交、Windows CI 与 EXE 证据待更新。
- 真实本地沙箱引擎 + Chromium：3 个虚构卷只读扫描、2 文件清理预览、1 文件手动备份预览、8 页导航成功；无授权、清理或恢复请求。截图 `docs/screenshots/v1.1.0-sandbox.png` 为浏览器实际运行，不是 Windows 原生窗口。
- 生成 10,000 个小文件（含既有样本合计 10,004）：扫描及保存快照 2.428 秒，4,120.5 文件/秒，进程峰值 RSS 50.9 MiB；100,000 个小文件（合计 100,004）24.168 秒，4,137.8 文件/秒，进程峰值 RSS 147.8 MiB。各单轮 Linux 临时虚构数据，非 Windows 磁盘性能结论，不推断百万文件表现。
- Microsoft Task Scheduler XML 使用官方 XSD 验证通过；模拟条件测试通过，实际原生系统任务注册尚未执行。
- NSIS 3.13 用临时生成的小型虚构包实际编译安装脚本通过；未执行 Windows 安装器。本轮最终安装、重装、启动和卸载等结果等待 Windows Runner。
- 所有数据均为隔离临时虚构数据。Windows 真实计划未注册、真实盘未清理。

下面记录真实候选构建；正式标签将重新构建并执行测试。

### CI 首轮依赖策略
GitHub run 52683288812 在 Windows/Linux 安装 esbuild 时由于 pnpm 11 的严格生命周期脚本策略退出。经核对锁中各平台的预构建二进制，显式拒绝仅 esbuild@0.25.12 的安装脚本（不放宽其余未核验脚本）。全新临时 checkout 的 frozen lock install 与 TypeScript/Vite build 均通过；等待云端重跑。

### CI 第二轮 Windows 元数据差异
第二轮 Linux 原始 CI 成功（含真实 Chromium 沙箱）；Windows 8/9，日周月计划用例因 Windows DirEntry.stat 缺少实际链接数返回 below_threshold。按 Python 官方 Windows 语义改为真正 no-follow stat；身份未知保守保留，不降低清理阈值。新增4项元数据回归和1项 Windows-only 普通备份校验与临时文件句柄操作集成验证。Linux 本地共14项，13通过、1 Windows-only 跳过。等待第三轮 CI。

### 第三轮最终代码验证（2026-12-30）

- 代码提交：`f7547502e1ee8f3e2677701a748299bdb474e656`，PR [#1](https://github.com/FuzzyLogic112/DiskTrace/pull/1)。
- [双平台 CI](https://github.com/FuzzyLogic112/DiskTrace/actions/runs/52683991342) success：Windows 14/14；Linux 13 passed / 1 Windows-only skipped；Linux 实际 Chromium 沙箱 3 卷/8 页/清理与备份预览通过。
- [Windows build and smoke test](https://github.com/FuzzyLogic112/DiskTrace/actions/runs/52683984137) success：锁依赖、TS/Vite、14 项回归、PyInstaller 打包、NSIS 构建、无头 HTTP 与优雅退出、实际 WebView2 渲染和正常退出、安装/同版本重装/卸载、校验文件及上传均通过；日志可复核。
- 下载上述 Actions artifact，独立重新核对便携 ZIP 与 Setup.exe 的 SHA-256，两项一致；最终标签会重新生成发行资产，须以 Release 附件对应 SHA256SUMS 为准。
- 真实硬件、热插拔、完整原生任务执行、Windows 10/11 全版本仍待 Codex 实机验收，不能宣称全部完成。

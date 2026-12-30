# Codex Windows 独立验收交接：v1.1.0 预发布候选

- 项目：DISKTRACE / DISKTRACE-D-D962CF9D-C177
- 代码仓库：[DiskTrace](https://github.com/FuzzyLogic112/DiskTrace)（公开，历史保留）
- 基线 v1.0.1：`3ad1c22173a35f6f2a0905f866d400602141d19d`
- 通过运行验证的功能代码提交：[f754750](https://github.com/FuzzyLogic112/DiskTrace/commit/f7547502e1ee8f3e2677701a748299bdb474e656)；后续仅更新交付文档及徽章时，以最终 tag commit 为准。
- [PR #1](https://github.com/FuzzyLogic112/DiskTrace/pull/1)
- [双平台 CI](https://github.com/FuzzyLogic112/DiskTrace/actions/runs/52683991342) / [Windows 打包与 smoke](https://github.com/FuzzyLogic112/DiskTrace/actions/runs/52683984137) 已通过。
- Release：[目标 v1.1.0](https://github.com/FuzzyLogic112/DiskTrace/releases/tag/v1.1.0)，本文件编写时为待发布目标；实际 tag 发布流程必须重新通过 CI/Windows build 后才存在。最终取该发行附件的 SHA256SUMS。

## 改动范围与测试
核心 disktrace/{safety,server,archiver,storage,sysinfo,rules,scanner,scheduler,launcher,native_schedule,native_tray}.py；既有 web React/Vite；requirements 锁、packaging 与三套 CI；测试与文档。安全范围、正式/沙箱分离、显式授权、归档与源校验、默认不覆盖恢复、扫描控制、显式开启后台计划、桌面 UI 与安装工具等均有实现。修复安装脚本依赖策略和 Windows 元数据差异。Windows 14/14，Linux 13/14 + 1 Windows-only skip；原生 Windows smoke、实际浏览器沙箱均通过。未接触用户真实个人文件、未注册真实系统计划。

## 安装与验收
下载 [目标发行版](https://github.com/FuzzyLogic112/DiskTrace/releases/tag/v1.1.0) 的 Portable.zip / Setup.exe 及 SHA256SUMS，校验后使用 Win10/11 x64 + WebView2；先独立专用 VHD/虚构目录，不要用真实个人数据。参阅 [构建](BUILD-WINDOWS.md)、[中文教程](USER-GUIDE.md)、[测试报告](TEST-REPORT.md)、[安全复核](SECURITY-REVIEW.md)、[验收清单](ACCEPTANCE-CHECKLIST.md) 及 [已知限制](KNOWN-ISSUES.md)。

下一步：在用户授权的 Windows 实机新建隔离测试卷/虚构文件，核对从真实卷只读分析到选择范围、预览、授权、可校验备份及文件恢复全闭环；USB 盘符漂移和拔出；对应计划关闭主窗口后按期运行、暂停撤销和卸载；不同 DPI、托盘、Win10/11。对正式加密7z、自动过期回收、完整的增量/去重、百万文件基准等另作后续迭代。安全风险未独立验收前不要升级为正式发布。

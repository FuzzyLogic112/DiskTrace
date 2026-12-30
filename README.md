# 盘迹 DiskTrace v1.1.1 · Windows 中文离线磁盘管家

**Windows x64｜原生 WebView2 桌面窗口｜免登录、无 AI、零遥测｜预发布候选**

[![CI](https://github.com/FuzzyLogic112/DiskTrace/actions/workflows/ci.yml/badge.svg)](https://github.com/FuzzyLogic112/DiskTrace/actions/workflows/ci.yml) [![Windows build](https://github.com/FuzzyLogic112/DiskTrace/actions/workflows/build-windows.yml/badge.svg)](https://github.com/FuzzyLogic112/DiskTrace/actions/workflows/build-windows.yml) [![Release](https://img.shields.io/github/v/release/FuzzyLogic112/DiskTrace?include_prereleases)](https://github.com/FuzzyLogic112/DiskTrace/releases)

> v1.1.1 仍以安全为第一优先级。真实磁盘默认只读；只在明确预览、授权、验证备份和再次核对文件身份后才允许受保护的操作。请先阅读 [已知限制](docs/KNOWN-ISSUES.md)，不要用个人重要数据试验预发布版本。详见 [Windows 实机验收记录](docs/WINDOWS-QA-1.1.1.md)。

![v1.1.0 实际沙箱服务截图，仅虚构磁盘数据，浏览器预览](docs/screenshots/v1.1.0-sandbox.png)

## 核心功能

- 正式卷与隔离演示分离，Windows GUID / 序列号及目录身份验证；支持物理卷、移动磁盘及自选目录。
- 只读扫描、进度及速度、暂停/恢复/取消、快照差异、目录与软件占用、精确查重。
- 明确清理范围、风险及排除规则，许可可撤销。未知归属与敏感目录不加入自动清理。
- ZIP（包括进程内 AES 加密）及非加密 7z、归档校验、可选择恢复、默认不覆盖。实际释放量扣除同物理盘新增备份。
- 日/周/月与自定义计划；仅在明确同意后注册当前用户的 Windows 任务计划。当前用户登录状态下关窗后可执行，注销后不运行。
- 统一中文桌面界面，浅/深/系统主题、减少动画与独立工作区。

## 下载

从 [GitHub Releases](https://github.com/FuzzyLogic112/DiskTrace/releases) 获取通过云构建的发行包。核对同版 SHA256SUMS 后运行：

- Portable.zip：解压至独立目录后启动 DiskTrace.exe。
- Setup.exe：当前用户安装，无需主动提权，不自动启用后台清理。
- 第一次打开真实磁盘分析不代表授权清理。第一次评估建议在隔离演示完成。

Windows 10/11 x64 是目标环境；WebView2 Runtime 需要在机器上已安装。v1.1.0 候选的 [Windows 原生构建与安装测试](https://github.com/FuzzyLogic112/DiskTrace/actions/runs/52683984137) 及 [Linux/Windows CI](https://github.com/FuzzyLogic112/DiskTrace/actions/runs/52683991342) 已通过。云端 Runner 测试不等于这两个系统版本的实机验收。已安装的个人状态与备份保存在本地，不随卸载删除。

## 从源码构建、隔离测试

详见 [Windows 构建与重复验证](docs/BUILD-WINDOWS.md) 和 [中文使用教程](docs/USER-GUIDE.md)。

```powershell
python -m pip install -r requirements-windows.txt
cd web
pnpm install --frozen-lockfile
pnpm run build
cd ..
python -m unittest discover -s tests -p "test*.py" -v
python -m disktrace.launcher --mode sandbox --state-dir "$env:TEMP\DiskTrace-Demo"
```

正式程序不需外部浏览器，也不发送扫描数据。运行和持久化计划状态分离。预发布的真实卷、热插拔、安全与调度功能必须由 Codex 在 Windows 临时虚构测试数据中独立复验。

## 证据和交接

- [中文教程](docs/USER-GUIDE.md) · [功能验收表](docs/ACCEPTANCE-CHECKLIST.md)
- [测试报告](docs/TEST-REPORT.md) · [安全复核](docs/SECURITY-REVIEW.md)
- [交接记录](docs/CODEX-HANDOFF.md) · [构建说明](docs/BUILD-WINDOWS.md)
- [已知限制](docs/KNOWN-ISSUES.md) · [变更日志](CHANGELOG.md)
- [组件与第三方许可](docs/UI-COMPONENTS-AND-LICENSES.md)

License: MIT（第三方组件与工具按各自许可证分发）。

# Windows 云构建及复验

唯一代码仓库 [FuzzyLogic112/DiskTrace](https://github.com/FuzzyLogic112/DiskTrace)，保留历史 v1.0.1，开发分支 feature/v1.1.0。

## 环境
- Windows x64（GitHub windows-latest）；Python 3.12、Node 24、pnpm 11.25.0。
- Python 依赖从 requirements.in 使用 uv 按 Windows/Linux 平台解析并固定版本：requirements-windows.txt、requirements-linux.txt；前端 pnpm-lock.yaml。
- 7-Zip 官方安装含 7z.exe、7z.dll、License.txt；归档标准兼容。NSIS 为开放许可安装器，优先复用 Runner 自带版本，缺失时通过版本固定的安装渠道安装。
- WebView2 Runtime 必须可用；不自动下载用户机依赖或收集个人数据。

## 操作
1. 安装对应平台锁、前端 `pnpm install --frozen-lockfile`。
2. `pnpm run build`、`python -m unittest discover -s tests -p "test*.py" -v`。测试仅生成临时数据。
3. Windows `python packaging/build_windows_release.py` 和 `python packaging/build_installer.py`。
4. CI `packaging/smoke_windows.ps1` 验证临时隔离 EXE 本地健康、窗口、关闭与安装/重装/卸载。
5. 校验 `release/SHA256SUMS-v1.1.0.txt`。不在旧发行目录覆盖。
6. `.github/workflows/release.yml` 仅 v1.1.0 标签触发，依赖实际 Windows 构建和 smoke；默认预发布。CI 失败不发布。

## 许可参考
[NSIS License](https://nsis.sourceforge.io/License)（允许包括商用的免费使用）；[7-Zip FAQ](https://7-zip.org/faq.html) 和 [原始下载/源码](https://www.7-zip.org/download.html)。不修改 7-Zip 程序，完整附随 License.txt 及源码入口；Python/前端依赖提取许可证通知。签名/SmartScreen 声誉不属于本轮。

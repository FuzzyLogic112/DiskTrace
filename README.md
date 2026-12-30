# 盘迹 DiskTrace V1.0 — Windows 中文离线全磁盘管家

> **版本**：`v1.0.1` · **平台**：Windows x64 原生桌面应用（WebView2 独立窗体） · **特性**：纯本地离线、零 AI、免注册、零遥测

![盘迹 DiskTrace V1.0 预览图（编程语言 · Python · TypeScript）](assets/disktrace-preview-cover.png)

> 预发布版。真实磁盘只读，清理与恢复仅限隔离卷。计划页手动开启自动执行后每 30 秒检查一次，退出后停止。

## 核心特性

1. **只读分析与物理盘 / 多卷唯一身份防漂移**
   - 覆盖本地固定磁盘、自选目录、USB 移动硬盘、U 盘及 SD 卡；通过 Win32 `Volume GUID`、卷序列号与分区/物理磁盘拓扑区分**物理硬盘**与**逻辑卷**。
   - 同一移动设备盘符漂移（如 `U:` → `W:`）自动继承历史快照；当另一块陌生移动设备复用旧盘符时，强制识别设备更换并重置为**默认只读**，绝不继承旧授权。
2. **macOS 质感储存空间总览、快照增量与精确查重**
   - 苹果浅色毛玻璃工作台与多段彩色储存空间容量条；展示顶层目录排行、软件与资产归属排行（未识别来源明确标注**「归属不明」**且默认排除自动清理）、两次快照差异时间线与异常增长告警。
   - **跨盘精确内容查重**：结合字节大小、首尾采样与**全文件 SHA-256**（同名同大小异内容绝不误判），自动识别同卷 **NTFS 硬链接** (`inode`)，不虚报双倍释放空间。
   - 支持异步扫描实时进度与随时取消；自动跳过无权限目录与符号链接/目录联接点 (Reparse Point / Junction) 并列出遗漏明细。
3. **本地可解释清理建议与日 / 周 / 月可控排期**
   - 纯本地确定性白名单规则（不接 AI），透明给出**原因、路径、预计释放空间、清理影响、建议频率与历史效果**，支持预览、排除单文件、调整最低存留天数与停用。
   - 支持每卷独立配置**日、周、月**自动清理或独立定时备份：支持最小阈值、闲置秒数、**电池供电暂停**、**全屏游戏运行免打扰暂停**与关机错过计划处理策略；**禁止静默新增清理授权**。
4. **三级安全红线与删除前可验证 ZIP / 7z 压缩备份**
   - 默认只读，须按「① 卷授权 → ② 首次明细预览 → ③ 规则授权」顺序开通；系统关键文件、密码私钥、浏览器 Cookie 与登录会话、游戏存档、私人办公文档、微信/QQ 聊天附件、照片与备份仓**默认永久排除**；大文件与重复项必须人工单独确认。
   - 支持清理前备份、手动备份、独立定时备份，支持 `ZIP` / `7z`、AES-256 加密、0~9 压缩级别与保留期管理；优先推荐另一物理硬盘并说明同盘局限，同盘备份体积从净释放空间如实扣除。
   - 备份落地后强制开包逐文件校验 SHA-256，**删除前二次核对源文件有无变化**；低空间、目标掉线、归档损坏、源文件变动或量异常时**立即中止清理并 100% 保留原件**；跳过被进程占用文件，不强关程序。
5. **备份中心与卸载后离线无依赖还原**
   - 支持浏览归档清单、再次开包校验、整批或单文件恢复至原位置（核验卷身份防写错盘）或指定目录，自动重建目录、**默认不覆盖同名文件**、阻止 `../` 路径穿越越界。
   - 归档采用标准 `.zip` / `.7z` 并内嵌 `DISKTRACE_MANIFEST.json`，**即使卸载盘迹 DiskTrace，也可直接用 Windows 资源管理器或 7-Zip 离线解压还原**。

---

## 快速体验与源码构建

### 1. 直接运行 Windows 便携版（推荐）
前往 [Releases](https://github.com/FuzzyLogic112/DiskTrace/releases/tag/v1.0.1) 下载 `DiskTrace-v1.0.1-Windows-x64-Portable.zip`，解压后双击 `DiskTrace.exe` 即可启动独立原生桌面窗口（无需安装 Python 或 Node.js）。

### 2. 从源码运行与打包
```powershell
# 1. 安装前端依赖并构建本地化界面
cd web
pnpm install
pnpm run build
cd ..

# 2. 安装 Python 依赖（Python 3.11+）
pip install fastapi uvicorn pydantic pywebview pillow pyinstaller

# 3. 启动原生桌面 App
python -m disktrace.launcher

# 4. 运行隔离测试全场景验收套件（仅操作临时隔离目录，不触碰真实磁盘）
python tests\test_acceptance_suite.py

# 5. 构建 Windows 独立便携发行包
python packaging\build_windows_release.py
```

---

## 现成开源 UI 组件复用与许可证署名

详见 [`docs/UI-COMPONENTS-AND-LICENSES.md`](docs/UI-COMPONENTS-AND-LICENSES.md)：
- **Motion Primitives** (`MIT License`, ibelick)：`AnimatedNumber`、`AnimatedBackground`、`TransitionPanel`、`Accordion`
- **Cult UI** (`MIT License`, Jordan-Gilliam)：`DirectionAwareTabs`、`HaloProgress`
- **Libraries.dev** (`MIT License`, Jakub Antalik)：`BorderBeam` (`border-beam@1.4.1`)
- **React Bits** (`MIT + Commons Clause v1.0`, David Haz)：`SpotlightCard`
- **7-Zip** (`GNU LGPL v2.1+` + BSD + unRAR restriction, Igor Pavlov)：外部进程调用，随便携包附带原始 `7-Zip-License.txt`。

---

## 已知限制与安全隔离说明

- **真实物理卷写保护锁**：当前 `v1.0.1` 版本出于安全隔离默认锁定本机真实物理卷为只读分析模式，所有清理、加密备份与还原操作均在隔离测试卷 (`S:` / `T:` / `U:`) 中演示与验证。
- **不修改宿主机任务计划**：调度引擎默认在应用内安全运行并提供标准 Windows Task Scheduler XML 预览，不擅自向系统 `schtasks` 注册常驻后台任务。
- **网络盘 / NAS**：当前识别并标注为网络盘类型，留作后续版本扩展。


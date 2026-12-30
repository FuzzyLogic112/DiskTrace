"""盘迹 DiskTrace V1.0 — 开源与现成 UI 组件复用清单、许可证与署名声明"""

# 盘迹 DiskTrace · 组件来源、许可证与署名

## v1.1.0 更新

1.1 保留 Motion Primitives 和 Cult UI 的既有 MIT 组件及相应署名；停止使用 React Bits SpotlightCard（移除旧 vendored 源码）及 BorderBeam 的实际特效；原 1.0 声明作为历史保留。详见 [web/UI-REUSE.md](../web/UI-REUSE.md)。

NSIS 安装器采用 [NSIS 官方许可证](https://nsis.sourceforge.io/License)。AES ZIP 使用 pyzipper（MIT/PSF）及 pycryptodomex（附随分发声明）；7-Zip 未修改，随包附原始 License.txt、[官方来源](https://www.7-zip.org/download.html)；发行包第三方目录提供锁定版 Python/JavaScript notices。

## v1.0 历史组件清单

本软件遵循用户要求「禁止从零手搓整套 UI，优先从指定来源选用适合桌面应用、许可清楚的现成组件组合改造并保留署名」，所有前端依赖、SVG 图标（Lucide）、样式与交互组件已 100% 本地化编译打包，运行时无需任何联网或 CDN。

## 一、六个指定 UI 来源核验与实际选用记录

| 组件 / 包名称 | 来源站点与上游原始链接 | 版本 / 分支 | 许可证与授权核验 | 本次桌面化改造点 | 实际使用页面与位置 |
| --- | --- | --- | --- | --- | --- |
| `AnimatedNumber` | **Motion Primitives**<br>https://motion-primitives.com/docs/animated-number<br>https://github.com/ibelick/motion-primitives/blob/main/components/core/animated-number.tsx | `main` (v0.1.0, 2026) | **MIT License**<br>`Copyright (c) 2024 ibelick` | 增加 `reduceMotionOverride` 与 `zh-CN` 数字格式化，支持桌面「减少动画」无障碍一键瞬切 | 全盘总览顶部四大指标卡片（物理盘数、卷数、活跃备份数、计划数） |
| `AnimatedBackground` | **Motion Primitives**<br>https://motion-primitives.com/docs/animated-background<br>https://github.com/ibelick/motion-primitives/blob/main/components/core/animated-background.tsx | `main` (v0.1.0, 2026) | **MIT License**<br>`Copyright (c) 2024 ibelick` | 增加受控 `value` 属性与 `aria-selected` 键盘导航无障碍语义 | 左侧六大功能模块主导航栏 (`Alt+1` ~ `Alt+6`) |
| `TransitionPanel` | **Motion Primitives**<br>https://motion-primitives.com/docs/transition-panel<br>https://github.com/ibelick/motion-primitives/blob/main/components/core/transition-panel.tsx | `main` (v0.1.0, 2026) | **MIT License**<br>`Copyright (c) 2024 ibelick` | 增加 `prefers-reduced-motion` 与手动减少动画降级开关 | 右侧主工作区六大功能视图平滑切换容器 |
| `Accordion` / `AccordionItem` / `AccordionTrigger` / `AccordionContent` | **Motion Primitives**<br>https://motion-primitives.com/docs/accordion<br>https://github.com/ibelick/motion-primitives/blob/main/components/core/accordion.tsx | `main` (v0.1.0, 2026) | **MIT License**<br>`Copyright (c) 2024 ibelick` | 保留完整 ARIA 展开语义，补充高对比度键盘焦点环 `focus-visible:ring-cyan-400` | 「可解释建议与授权」页面的白名单规则详情预览、存留天数调整与路径排除面板 |
| `DirectionAwareTabs` | **Cult UI**<br>https://www.cult-ui.com/docs/components/direction-aware-tabs<br>https://github.com/nolly-studio/cult-ui/blob/main/apps/www/registry/default/ui/direction-aware-tabs.tsx | `main` (2026) | **MIT License**<br>`Copyright (c) 2023 Jordan-Gilliam` | 适配深色桌面高对比度卡片宽度与 `role="tablist"` / `role="tab"` 无障碍属性 | 「磁盘详情与增量」页内切换：目录与软件排行 / 快照差异时间线 / 大小文件筛选 |
| `HaloProgress` | **Cult UI**<br>https://www.cult-ui.com/docs<br>https://github.com/nolly-studio/cult-ui/blob/main/apps/www/registry/default/ui/halo-progress.tsx | `main` (2026) | **MIT License**<br>`Copyright (c) 2023 Jordan-Gilliam` | 保留上游 `layoutSpring` 弹簧缩放指示条与不确定态滑块，移除额外 `@base-ui` 外层依赖改用原生 `role="progressbar"` | 顶部实时只读扫描进度条、各卷容量占用条、顶层目录占比条 |
| `BorderBeam` (`border-beam`) | **Libraries.dev**<br>https://libraries.dev/beam<br>https://github.com/Jakubantalik/Libraries.dev/tree/main/packages/border-beam | `1.4.1` (npm 正式版) | **MIT License**<br>`Copyright (c) 2026 Jakub Antalik`（注：仅选用明确 MIT 授权的 `border-beam` 组件，未引入 `LICENSE-MODEL.md` 下的商业受限 ML 模型包） | 接入全局 `active={!reduceMotion}` 控制，减少动画模式下自动静默 | 顶部应用徽标、左侧净释放空间真实扣减账本、危险操作（清理/恢复）范围与后果确认对话框高亮警示外框 |
| `SpotlightCard` | **React Bits**<br>https://reactbits.dev/components/spotlight-card<br>https://github.com/DavidHDev/react-bits/blob/main/src/ts-tailwind/Components/SpotlightCard/SpotlightCard.tsx | `main` (2026) | **MIT + Commons Clause v1.0**<br>`Copyright (c) 2026 David Haz`（官方许可证允许免费集成并随完整应用产品分发，禁止将组件单独拆出作为竞品组件库售卖） | 适配紧凑型桌面磁盘卷信息卡片内边距，接入 `prefers-reduced-motion` 自动停用光标追踪 | 全盘总览四大统计卡与所有物理盘/分区卷/移动 U 盘状态卡 |

### 未直接复制代码的其他候选来源核验记录

- **Aceternity UI** (https://ui.aceternity.com)：其免费组件虽允许用于项目，但非标准开源协议且带有 All-Access 商业模板分层，遵循「收费或许可边界不如 MIT 清晰的组件不直接复制」原则，未复制其代码。
- **Animate UI** (https://animate-ui.com / `imskyleen/animate-ui`)：采用 `MIT + Commons Clause`，同类的标签页、手风琴与数字动效已由纯 **MIT** 许可的 `Motion Primitives` 与 `Cult UI` 完整覆盖，无需重复堆砌。

---

## 二、底层工具与运行时第三方许可证声明

1. **7-Zip (`7z.exe` / `7z.dll`)** — https://www.7-zip.org/license.txt
   - 版权所有：`Copyright (C) 1999-2026 Igor Pavlov`
   - 许可证：主体为 **GNU LGPL v2.1+**（含部分 BSD 2-clause / 3-clause 解码代码及针对 RAR 解压模块的 unRAR 限制声明）。盘迹 DiskTrace 仅通过独立外部进程命令行调用 `7z.exe` 生成和校验标准 `.zip` / `.7z` 归档，不静态链接、不修改其源码，亦不开发任何 RAR 压缩功能；随便携包分发二进制时完整附带原始 `7-Zip-License.txt`。
2. **前端与桌面底座开源库**
   - `React` / `ReactDOM` (MIT License)
   - `Motion` (MIT License)
   - `Lucide React` 本地矢量图标 (ISC License)
   - `Tailwind CSS` (MIT License)
   - `FastAPI` / `Uvicorn` / `Pydantic` / `Python Standard Library` (MIT / BSD / PSF License)

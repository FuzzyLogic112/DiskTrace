# v1.1.0 安全复核

## 原版本问题
3ad1c22 预发布的本地 API、旧快照有效性、文件及目录身份、备份归档/清单一致性、恢复授权、备份保留边界与同名保护需要加强。独立审查在隔离虚构数据发现 7 类问题（未接触真实盘），后续审查运行遇平台限制并中止，不把该报告视为最终独立验收。

## 新版安全方向
- 正式与沙箱分开，Windows 默认只读；范围预览、一次性确认、卷与规则授权、撤销时失效。
- 正式本地接口有会话限制；不对外网绑定。严格路径与链接检查、文件身份重新核实、真实写仅允许经 Win32 处理。
- 归档校验含外部/内部清单、文件尺寸与 SHA-256、源再次核验，校验失败不清理。恢复默认不覆盖。
- 不因大文件或查重自动删；未确认安全的路径与规则不自动处理。
- AES ZIP 密码仅进程内部使用，正式加密 7z 暂不可用。手动/重要备份不交由过期清理规则删除。
- 原生计划须用户明确开启，低权限，使用指定状态和当前用户；撤销后拒绝继续执行。

## 边界
代码存在保护机制不代表在所有 Windows 文件系统和并发场景下已证实。最终还需 Windows 运行、身份漂移和恢复压力测试。预发布不代替独立验收，也不能承诺绝对零误删。

参考：[Windows volume GUID](https://learn.microsoft.com/en-us/windows/win32/fileio/naming-a-volume)、[Task Scheduler schema](https://learn.microsoft.com/en-us/windows/win32/taskschd/task-scheduler-schema)、[Windows reparse points](https://learn.microsoft.com/en-us/windows/desktop/FileIO/reparse-points)。

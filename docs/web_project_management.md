# V1.2.3.3 本地项目与角色设置

在项目目录运行 `python dashboard_server.py --project process_test_demo --port 8765`，打开 `http://127.0.0.1:8765/`。服务只监听本机回环地址。页面可列出 `projects/` 和 `runtime/` 下已有的安全项目名、选择项目、创建空项目，以及设置该项目的 Reviewer 和 Executor 模型与推理级别。选中项目显示在 URL 的 `?project=` 中。只接受 1–64 位 ASCII 字母、数字、下划线和连字符；创建操作只在固定 `projects/` 目录下建立空文件夹，不接受路径或任意文件内容。

新项目如需运行真实 Codex，需用户在本机自行准备非空 `projects/<项目名>/objective.md` 和 `master_plan.md`；此版本页面只有 Mock 启动、暂停、恢复按钮，且 Mock 只支持 `mock_demo` 和 `process_test_*` 项目。项目设置不包含项目目标文本。页面仅显示任务 ID、审查决定、报告状态和事件类型，隐藏事件载荷与任务目标。

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| GET | `/api/projects` | 项目名列表 |
| POST | `/api/projects` | 创建空项目，JSON `{"name":"process_test_example"}` |
| GET | `/api/settings?project=...` | 获取生效角色设置、来源和修订号 |
| POST | `/api/settings` | 保存项目专属角色设置 |

保存请求需 `project`、GET 返回的 `revision` 和完整 `roles` 对象。两个角色都需 `model` 与 `reasoning_effort`；推理级别可为 `minimal`、`low`、`medium`、`high`、`xhigh`。模型名限字母数字开头，后续只允许字母数字、点、下划线、连字符和斜线，最长 80 字符。它以参数数组传给 Codex CLI，没有 shell 拼接。若修订号过期则返回 409，需刷新后重试。

角色设置写入 `config/project_overrides/<项目名>.json`，使用临时文件和原子替换；不改全局 `config/config.json`。服务在任何受管理进程运行或工作流锁被占用时拒绝保存。设置在下一次启动或恢复时由 `main.py` 读取，并覆盖该项目对应的全局默认值；运行中的工作流不受影响。服务使用进程内锁、跨进程设置锁和修订号避免并发写入冲突。不同服务同时启动工作流与写入设置仍可能存在启动瞬间的竞争窗口，建议只运行一个面板服务。

旧的 `/api/start`、`/api/resume`、`/api/pause`、`/api/status`、`/api/dashboard`、`/api/logs` 保持可用；可选 `project` 参数用于切换项目。POST 仍要求 JSON、本地 Host 和同端口本地 Origin；拒绝跨来源写入。设置文件本地保存，不能用页面管理项目目标或其他文件。不要将该本地服务暴露到网络。

验证：`python -m unittest discover -v`。Mock 全流程测试仍只使用模拟器，不调用 Codex。

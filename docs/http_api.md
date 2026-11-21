# V1.2.2 本地 HTTP 控制 API

启动：`python dashboard_server.py --project process_test_demo --port 8765`。服务器只监听 `127.0.0.1`，一个服务器只控制启动时指定的一个项目。项目名只接受 ASCII 字母、数字、`_` 和 `-`。浏览器继续使用 `/` 和 `GET /api/dashboard`；页面提供 Mock 启动、暂停和恢复按钮。

HTTP 请求由**方法**、**路径**、可选 JSON **请求体**组成。GET 读取数据；POST 发出控制命令。响应包含 HTTP 状态码和 JSON。202 表示命令已被接收，不表示工作流已经完成。

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| GET | `/api/health` | 服务器健康状态 |
| GET | `/api/status` | 当前项目的进程和已保存状态 |
| GET | `/api/logs` | 最近 50 条结构化事件；不提供任意文件读取 |
| GET | `/api/dashboard` | 兼容原有页面的数据结构 |
| POST | `/api/start` | 启动新工作流 |
| POST | `/api/resume` | 恢复已暂停或额度受限的工作流 |
| POST | `/api/pause` | 写入协作式暂停请求 |
| POST | `/api/stop` | 返回 501；暂未实现安全的单项目停止 |

启动或恢复需要 JSON 请求体：`{"mode":"mock","max_rounds":3}`。模式必须明确为 `mock` 或 `codex`；轮数可省略，默认 10，范围为 1–100。暂停需要空对象 `{}`。Mock 启动或恢复可增加 `"mock_delay_seconds":5`，每次 Reviewer 和 Executor 调用前等待 5 秒；默认 0 秒，范围为 0–30 秒，只接受有限数字且仅限 Mock 模式。接口不接受项目路径或任意命令参数。

PowerShell 示例：

```powershell
Invoke-RestMethod http://127.0.0.1:8765/api/health
Invoke-RestMethod http://127.0.0.1:8765/api/status
Invoke-RestMethod http://127.0.0.1:8765/api/logs
Invoke-RestMethod http://127.0.0.1:8765/api/start -Method Post -ContentType 'application/json' -Body '{"mode":"mock","max_rounds":3}'
Invoke-RestMethod http://127.0.0.1:8765/api/pause -Method Post -ContentType 'application/json' -Body '{}'
```

错误响应格式为 `{"error":{"code":"conflict","message":"..."}}`。400 表示请求无效，403 表示 Host 或 Origin 不是该本地服务，404 表示路径不存在，409 表示当前项目状态冲突，500 表示服务读取或控制失败，501 表示安全停止尚未实现。

服务器要求本地 Host；浏览器跨来源控制请求会被拒绝。状态与事件可能包含工作流文本，因此只在可信的本机使用。仪表盘配置只返回角色的模型名称与推理级别，事件会过滤常见凭据字段。页面每三秒读取 `/api/dashboard`，控制区每两秒读取 `/api/status`。慢速按钮固定为每阶段 5 秒。

限制：管理器只能直接识别本服务启动的进程；启动前检查操作系统工作流锁，工作流进程本身也会再次获取锁。锁检查和子进程获取锁之间仍有短暂竞争窗口；因此 202 只表示已创建子进程，应继续查询 `/api/status`。暂停是协作式操作，需要工作流运行到安全检查点。停止目前没有安全的单项目实现。

## 浏览器暂停测试

为每次测试取一个从未用过的项目名，例如 `process_test_20261121_194000`。在仓库目录运行 `python dashboard_server.py --project process_test_20261121_194000 --port 8765`，打开 `http://127.0.0.1:8765/`。依次点击“启动慢速 Mock（每阶段 5 秒）”、“请求暂停”；等保存状态显示 `paused` 且实际进程显示“未运行”后，点击“恢复运行”。最终保存状态应为 `completed`，总执行轮数为 3，尝试次数为 TASK-001 两次、TASK-002 一次。暂停请求在当前模拟调用结束后的安全阶段边界生效；HTTP 202 只表示请求已接收。每次使用新项目名；不要在 `codex_demo` 启动 Mock。

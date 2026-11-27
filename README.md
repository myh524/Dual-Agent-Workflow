# Dual-Agent-Workflow

**基于 OpenAI Codex CLI 的本地双 Agent 自动化软件开发工作流**

Dual-Agent-Workflow 是一个使用 Python 构建的多智能体软件开发系统。它通过两个职责独立的 Codex Agent——**Reviewer（规划与审查）** 和 **Executor（执行与实现）**——实现从任务规划、代码编写、自动测试到最终验收的自动化开发闭环。

项目提供本地 Web Dashboard、进程管理、执行状态持久化、模型与推理强度配置、Token 使用统计，以及真实任务启动前的授权与预检机制。

## 1. 核心设计

传统的 AI 编程工作流通常由单个 Agent 同时承担规划、实现和自我验证。本项目将这些职责拆分为两个相互协作的角色：

| Agent | 职责 | 默认权限 |
|---|---|---|
| Reviewer | 分析工程目标、制定任务、审查代码与测试结果、决定是否继续 | `read-only` |
| Executor | 编写代码、修改文件、运行测试、汇报结果 | `workspace-write` |

**核心原则：规划者不直接修改代码，执行者不负责最终验收。**

Reviewer 根据工程目标和当前状态分配任务；Executor 实施任务并报告结果；Reviewer 根据实际交付物和测试证据决定下一步行动。

## 2. 工作流程

```mermaid
flowchart TD
    A[工程目标 Objective] --> B[Reviewer 分析目标]
    B --> C[分配具体任务]
    C --> D[Executor 执行任务]
    D --> E[代码实现与自动测试]
    E --> F[Executor 提交执行报告]
    F --> G[Reviewer 独立审查]
    G --> H{审查决策}
    H -->|continue| C
    H -->|revise| I[提出修订要求]
    I --> D
    H -->|complete| J[工程完成]
    H -->|blocked| K[记录阻塞原因并停止]
```

### Reviewer

- 阅读工程目标与总体计划。
- 根据当前工程状态制定具体任务。
- 检查 Executor 的执行报告与交付结果。
- 独立核实代码、文件和测试证据。
- 决定继续执行、要求修订、完成项目或报告阻塞。

Reviewer 使用只读权限。其自身不能修改文件，并不代表 Executor 不具备写入权限。

### Executor

- 接收 Reviewer 分配的任务。
- 在授权工作区内创建和修改代码文件。
- 运行必要的本地命令与自动测试。
- 汇报完成情况、变更内容、测试结果和遇到的问题。

Executor 不负责擅自扩大任务范围，也不应绕过工作区和权限限制。

### Orchestrator

Python Orchestrator 负责协调两个 Agent，维护任务状态、控制执行轮次、调用 Codex CLI、记录运行结果并处理停止条件。

## 3. 功能特性

- **双 Agent 协作：** Reviewer 与 Executor 使用独立角色说明和输出 Schema。
- **模型独立配置：** 分别配置两个 Agent 的模型与推理强度。
- **自动执行循环：** 根据审查决策继续实施或修订任务。
- **结构化交互：** 使用 JSON Schema 约束审查决策与执行报告。
- **工作区隔离：** Reviewer 使用只读沙箱，Executor 使用工作区写入权限。
- **本地 Dashboard：** 查看项目状态、运行阶段、Agent 调用情况和事件日志。
- **Token 统计：** 分别记录两个 Agent 的 Token 使用情况。
- **任务状态持久化：** 保存执行轮次、任务状态和相关运行记录。
- **启动授权机制：** 真实任务启动前进行 Dry Run 预检与一次性授权。
- **Mock 测试模式：** 不调用真实模型即可验证工作流的基础逻辑。

## 4. 技术架构

| 组件 | 技术或实现 |
|---|---|
| 编排与控制 | Python |
| AI 执行引擎 | OpenAI Codex CLI |
| Agent 角色定义 | Markdown |
| Agent 输出约束 | JSON Schema |
| Web Dashboard | 本地 HTTP 服务 |
| 状态管理 | 本地 JSON 文件 |
| 版本控制 | Git |
| 已验证平台 | Windows / PowerShell |

### 项目结构

以下展示主要目录和组件，具体文件以当前版本为准。

```text
Dual-Agent-Workflow/
├── agents/
│   ├── reviewer.md
│   └── executor.md
│
├── schemas/
│   └── ...
│
├── config/
│   └── config.json
│
├── projects/
│   └── <project_name>/
│       ├── objective.md
│       └── master_plan.md
│
├── workspace/
│   └── <project_name>/
│
├── runtime/
├── logs/
│
├── main.py
├── orchestrator.py
├── codex_runner.py
├── mock_runner.py
├── state_manager.py
├── process_manager.py
├── dashboard_server.py
└── README.md
```

其中：

- `agents/`：定义 Reviewer 和 Executor 的职责与行为规范。
- `schemas/`：约束 Agent 的结构化输出。
- `config/`：保存默认运行配置。
- `projects/`：保存各项目的目标和总体计划。
- `workspace/`：保存实际工程文件。
- `runtime/`：保存执行状态与运行记录。
- `logs/`：保存日志。
- `dashboard_server.py`：启动本地 Dashboard。
- `main.py`：工作流命令行入口。

## 5. 环境要求

当前版本主要在以下环境中完成开发与验证：

- Windows 10/11
- Python 3.12
- Git
- OpenAI Codex CLI
- 可正常使用 Codex 的账户与网络环境

建议先确认：

```powershell
python --version
git --version
codex --version
```

Codex CLI 需要完成账户认证，并确保能够正常运行真实模型调用。

## 6. 快速开始

### 6.1 克隆项目

```powershell
git clone https://github.com/myh524/Dual-Agent-Workflow.git
cd Dual-Agent-Workflow
```

### 6.2 启动 Dashboard

```powershell
python -u dashboard_server.py --port 8766
```

在浏览器中打开：

```text
http://127.0.0.1:8766/
```

端口 `8766` 是示例值，可以根据本机端口占用情况调整。

### 6.3 创建工程项目

在 Dashboard 中创建一个新项目，例如：

```text
demo_project
```

项目创建后，在对应目录中准备工程目标与总体计划：

```text
projects/demo_project/objective.md
projects/demo_project/master_plan.md
```

`objective.md` 用于描述工程要完成什么，`master_plan.md` 用于描述实施阶段和验收要求。

例如：

**objective.md**

```markdown
# Objective

Build a Python command-line text statistics tool.

Requirements:
- Accept a UTF-8 text file.
- Count lines, words, and characters.
- Output results as JSON.
- Include automated tests.
- Provide documentation.
```

**master_plan.md**

```markdown
# Master Plan

1. Analyze requirements.
2. Implement the CLI.
3. Write and run tests.
4. Review the deliverables.
5. Complete the project after verification.
```

### 6.4 配置两个 Agent

在 Dashboard 中分别设置 Reviewer 与 Executor 的模型和推理强度。

示例配置：

| 参数 | Reviewer | Executor |
|---|---|---|
| Model | `gpt-6.1-sol` | `gpt-6.1-sol` |
| Reasoning Effort | `high` | `medium` |
| Sandbox | `read-only` | `workspace-write` |

以上是已使用过的测试配置。实际运行时应选择当前 Codex CLI 和账户支持的模型。

### 6.5 启动真实工作流

1. 选择目标项目。
2. 设置最大执行轮次。
3. 执行 Dry Run 预检。
4. 检查项目文件、配置及权限。
5. 生成一次性运行授权。
6. 确认后启动真实 Codex 工作流。
7. 在 Dashboard 中查看运行状态和日志。

**注意：真实模式会消耗 Codex 使用额度，并可能修改授权工作区内的文件。**

## 7. 运行模式

### Mock 模式

Mock 模式用于验证编排逻辑、状态转换、任务执行控制和部分异常处理，不需要真实调用 Codex 模型。

### Codex 模式

Codex 模式调用真实 Codex Agent 完成任务。

Reviewer 与 Executor 分别以相应的沙箱权限运行，并通过 Orchestrator 交换结构化结果。

对于首次使用的新项目，建议先检查配置和授权范围，再启动真实模式。

## 8. 安全与权限

系统将 Reviewer 与 Executor 的权限职责分离：

**Reviewer**

```text
read-only
```

只进行分析与审查，不直接修改工程代码。

**Executor**

```text
workspace-write
```

可以在授权工作区内编写代码和运行必要的本地命令。

此外，真实运行前需要执行预检和授权，以降低误启动、配置错误和超出预期执行范围的风险。

沙箱和授权机制不能替代人工安全审查。涉及生产环境、敏感数据或重要基础设施时，应使用更严格的隔离与验收流程。

## 9. 测试与验证

### Mock 回归测试

当前版本已在本地完成 106 项 Mock 回归测试：

```text
Ran 106 tests

OK
```

### 真实双 Agent 端到端验收

2026-11-27，项目通过一次真实 Codex 工作流验收。

测试项目：

```text
acceptance_mxc_v2
```

测试目标：实现一个基于 Python 标准库的 UTF-8 文本统计命令行工具，并提供自动化测试和文档。

实际运行结果：

| 项目 | 结果 |
|---|---|
| Reviewer 首次规划 | `continue` |
| Executor 执行 | `completed` |
| Reviewer 独立审查 | `complete` |
| 最终工作流状态 | `completed` |
| 执行轮次 | 1 |
| 任务修订次数 | 0 |

验收完成后，独立执行：

```powershell
python -B -m unittest discover -s . -p "test_*.py" -v
```

结果：

```text
Ran 8 tests in 1.711s

OK
Test exit code: 0
```

该测试验证了系统能够完成 Reviewer 任务分配、Executor 代码实现、自动测试和 Reviewer 最终验收的完整链路。

**当前已验证一个小型真实工程任务；复杂项目、多轮返工及各种异常恢复场景仍需进一步验证。**

## 10. 当前限制

- 主要在 Windows 环境中完成验证，其他操作系统的兼容性尚未系统测试。
- 真实运行依赖 Codex CLI、账户权限和网络连接。
- Agent 的自动验收结果仍可能存在错误，重要代码需要额外验证。
- Token 统计不等同于账户剩余额度。
- 对复杂工程的长时间自主运行能力仍需进一步评估。
- 执行历史和工作区文件默认保存在本地，不一定纳入 Git 版本控制。

## 11. 后续规划

未来可以根据实际使用情况逐步完善：

- [ ] 增强多轮任务修订与异常恢复测试。
- [ ] 改进 Dashboard 中的任务进度展示。
- [ ] 完善 Token 和资源消耗分析。
- [ ] 增强长时间运行的稳定性。
- [ ] 支持更多工程类型和项目初始化模板。
- [ ] 完善跨平台兼容性。
- [ ] 增加复杂项目的端到端验收案例。

## 12. 项目定位

Dual-Agent-Workflow 的目标不是替代所有软件开发人员，而是探索一种更可靠、可观察、可控制的 AI 自动化编程流程。

项目重点研究三个问题：

1. 如何让多个 AI Agent 按职责协同完成工程任务？
2. 如何让代码实现与独立审查形成可重复的反馈闭环？
3. 如何在真实本地工程环境中管理 Agent 的权限、状态、运行成本和执行风险？

项目将持续围绕这些问题迭代。

---

**项目仓库：** https://github.com/myh524/Dual-Agent-Workflow

**当前状态：** 已通过首次真实双 Agent 端到端验收，处于持续开发与验证阶段。
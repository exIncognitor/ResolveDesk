<div align="center">
  <img src="docs/media/cover.svg" alt="ResolveDesk — From an IT request to a resolved workflow" width="100%" />
  <p><strong>企业 IT 服务 Agent · 查手册有出处，办申请有确认，任务中断可恢复。</strong></p>
  <p>
    <a href="https://github.com/exIncognitor/ResolveDesk/actions/workflows/ci.yml"><img src="https://github.com/exIncognitor/ResolveDesk/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI" /></a>
    <a href="docs/GETTING_STARTED.md"><img src="https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white" alt="Python 3.12" /></a>
    <a href="frontend/package.json"><img src="https://img.shields.io/badge/Vue-3-42B883?logo=vuedotjs&logoColor=white" alt="Vue 3" /></a>
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-245FE5" alt="MIT License" /></a>
  </p>
  <p><a href="#quick-start">快速开始</a> · <a href="#engineering">核心机制</a> · <a href="#quality">评测结果</a> · <a href="#preview">界面预览</a> · <a href="#architecture">系统架构</a> · <a href="docs/README.md">项目文档</a></p>
</div>

员工问「VPN 报错 691，先检查什么？」时，ResolveDesk 从员工有权阅读的已发布手册中查找依据，回答附上可复核的原文。员工说「申请九天只读权限」时，Agent 准备草稿，员工确认、支持人员审批后，系统写入授权记录。

项目以 **Python / FastAPI** 实现，覆盖账号权限、网络终端、软件授权和设备服务。内置模拟企业资源，可在本地走完权限开通、设备维修、软件席位三条流程。[三条业务演示](docs/BUSINESS_DEMOS.md)

<a id="engineering"></a>
## 核心机制

| 工程问题 | ResolveDesk 如何处理 | 实现与验证 |
| --- | --- | --- |
| 两个 worker 接手同一轮任务，谁能写结果？ | Redis 租约协调认领和续期，SQL 在写入时校验执行代次，拒绝已经失去资格的 worker。逐轮幂等回执和模型、工具检查点支持重试与恢复。 | [任务存储](resolvedesk/store.py) · [双 worker 集成测试](tests/test_turn_http.py) |
| 手册找对了，怎样避免只答对一半？ | BM25 和 E5 向量检索经 RRF 合并候选。排障时，对同一适用手册里的两个显式子问分别绑定引用和原文偏移，交付前复核访问范围、版本与发布状态。缺少设备现场值就交付已核实的部分并追问。 | [证据选择](resolvedesk/diagnostic_retrieval.py) · [逐题回答](reports/facet-http-after.json) |
| 员工换个说法，Agent 会不会一直搜？ | 有界工具循环跟踪成功读取的证据。遇到 A → B → A 的重复结果就停下来追问。上下文超限时优先移除可重读目录，保留最近一轮指代。个人设备画像按消息序号处理纠正与撤销。 | [循环与预算](resolvedesk/harness.py) · [记忆与恢复回归](tests/test_agent_harness.py) |
| 怎样证明本次申请真的生效？ | 草稿绑定员工确认，审批和资源变更受事务、版本与资源锁约束。评测会核对**本工单**对应的授权来源，员工原先已有同项权限也不能让空操作通过。 | [业务事务](resolvedesk/business.py) · [业务效果测试](tests/test_quality_workflow_evidence.py) |

<a id="preview"></a>
## 界面预览

<img src="docs/media/employee-desktop-enterprise.png" alt="ResolveDesk 员工工作区：四类 IT 服务入口、登录状态与本地身份切换" width="100%" />

<details>
<summary><strong>知识库：浏览已发布文档、预览正文与问题检索</strong></summary>

进入页面会自动展示当前账号可读的已发布文档，可分页和预览正文。未执行搜索时只表示检索尚未运行，不表示知识库没有数据。员工和支持人员均遵守租户、所有者、内容版本与发布有效期规则。

<img src="docs/media/knowledge-library-20261029.png" alt="已发布文档目录显示34篇文档、62个片段，支持分页与正文预览" width="100%" />

详见[知识浏览与发布](docs/KNOWLEDGE_PUBLICATION.md)。账号与会话通过登录管理，日常页面不再提供手工连接与Token弹窗。

</details>

<details>
<summary><strong>业务服务台：申请记录、处理状态与本人资源</strong></summary>

<img src="docs/media/service-desk-enterprise.png" alt="ResolveDesk 业务服务台，展示当前身份可见的服务概览与申请入口" width="100%" />

服务概览由当前身份可见的业务记录计算；每张单保留状态、操作人、处理说明和审计记录。

</details>

<details>
<summary><strong>账号登录与支持后台：模型、用量、账号和审计</strong></summary>

员工登录后查看本人服务、资源与知识；支持人员另外拥有知识治理、评测和支持后台。支持后台可维护模型、协议、服务地址、加密保存的API Key、单价、持久化用量与估算费用，以及账号启停与会话撤销。生产模式禁用测试身份切换。

<img src="docs/media/login-desktop-enterprise.png" alt="组织账号登录；测试环境显式开启两种身份快速体验" width="100%" />
<img src="docs/media/support-console-desktop-enterprise.png" alt="支持后台：模型配置、API Key输入、配置切换、Token用量与费用估算" width="100%" />

</details>

<details>
<summary><strong>手机布局</strong></summary>

<img src="docs/media/employee-mobile-enterprise.png" alt="390px 宽度下的 ResolveDesk 双身份手机工作台" width="300" />

</details>

## 能完成哪些服务

| 场景 | 示例需求 | 办理结果 |
| --- | --- | --- |
| 账号与权限 | “申请内部文档只读权限，使用9天。” | 核对草稿 → 确认 → 其他操作员批准 → 模拟开通有效权限 |
| 设备维修 | “我的 LT-1001 键盘失灵，需要报修。” | 本人资产核验 → 分诊派单 → 处理 → 本人验收或返工 |
| 软件授权 | “需要 IDEA Ultimate 五天，用于阅读项目代码。” | 查询实时席位 → 审批 → 预占 → 分配 → 到期或主动回收 |
| 网络与终端 | “VPN 错误691怎么排查？” | 检索适用知识 → 专业诊断建议 → 可追溯引用与必要追问 |

三条流程的角色、操作步骤和状态变化见 [业务演示](docs/BUSINESS_DEMOS.md)。

<a id="architecture"></a>
## 系统架构

```mermaid
flowchart TD
    UI["Vue 工作台 / HTTP CLI"] --> API["FastAPI · 身份与逐轮回执"]
    API --> CONTEXT["多轮字段 · 任务契约 · 会话记忆"]
    CONTEXT --> ROUTE["意图识别与专业角色"]
    ROUTE --> LOOP["有界 Agent 工具循环"]
    KB["发布知识 · BM25 / E5 / Chroma"] --> VERIFY["排障子问逐项核验与引用复核"]
    ROUTE --> VERIFY
    KB --> LOOP
    TOOLS["只读业务工具 · Skills · MCP"] --> LOOP
    VERIFY --> RESPONSE["回答 / 追问"]
    LOOP --> RESPONSE
    LOOP --> DRAFT["待确认草稿"]
    DRAFT --> HUMAN["申请人确认 · 操作员办理"]
    HUMAN --> BUSINESS["权限 / 维修 / 席位状态机"]
    BUSINESS --> PG[("PostgreSQL · 事务与审计")]
    REDIS[("Redis · 租约与共享缓存")] -.-> API
    PG -. "索引 outbox" .-> KB
    LOOP -.-> OBS["Trace · 评测 · Prometheus · Token 用量"]
```

| 层 | 技术与责任 |
| --- | --- |
| 界面与接口 | Vue 3 / Vite、FastAPI、SSE、HTTP CLI |
| 模型与检索 | 可配置的兼容模型服务（默认 DeepSeek Flash）、本地固定版本 multilingual-e5-small、BM25、RRF |
| 状态与数据 | PostgreSQL、SQLAlchemy 连接与事务、Redis、Chroma |
| 工具与运行 | MCP Python SDK、角色工具白名单、Skills、执行检查点 |
| 交付与观测 | Docker Compose、Nginx、Prometheus、GitHub Actions |

详细调用链和选型见 [当前架构](docs/CURRENT_ARCHITECTURE.md)。

<a id="quick-start"></a>
## 快速开始

准备 **Python 3.12、Node.js 22.12+、Docker Desktop / Compose**。可在宿主机调试 Python，用 Docker 管理 PostgreSQL、Redis、Chroma。

```powershell
git clone https://github.com/exIncognitor/ResolveDesk.git
cd ResolveDesk
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-dev.txt
```

接着按 [首次启动指南](docs/GETTING_STARTED.md) 初始化本地依赖与模型，执行 `python -m tools.setup_identity` 创建登录账号和本机加密密钥，构建前端后启动服务。指南包含 Windows 和 Linux/macOS 命令。

- 宿主机工作台：`http://127.0.0.1:8080`
- 完整 Compose 网关：`http://127.0.0.1:18080`
- 接口文档：`/docs`；依赖检查：`/ready`
- CLI：`python -m resolvedesk.cli --base-url http://127.0.0.1:8080 --actor learner`

首次登录凭据写入本机 `.codex-runtime/login-accounts.json`。测试环境可开启员工与支持人员快速切换。正式登录支持 8 小时会话、退出、撤销和账号禁用。支持人员可在后台配置兼容 Anthropic Messages 或 OpenAI Chat Completions 的模型服务，查看按实际 Token 和配置单价估算的费用。[模型与身份配置](docs/MODEL_CONFIGURATION.md)

<a id="quality"></a>
## 验证与质量

**Agentic RAG。** 在 86 个不同的合成问题上，用 DeepSeek Flash 对单次检索和自适应策略做了 122 次配对。首批 70 题正常首检时，两组分别通过 49 题和 50 题。另取 16 道网络与终端题，正常首检时两组全部通过；遮蔽首轮候选后，单次检索通过 0 题，自适应补查通过 14 题。[实验条件、逐题记录与扩展端到端回放](docs/FLASH_AGENTIC_E2E_DEC03.md)

**上下文压缩与恢复。** 在 12,000 token 窗口的受控工单回放中，将较早的长只读回执压缩为可定位原文的摘要，两组都答对状态和设备号。摘要让连续执行少一次回读，模型调用从 4 次降到 3 次；暂停期间审批再恢复，从 7 次降到 6 次。窗口放宽到 65,536 时调用数持平。[Harness 设计](docs/AGENT_HARNESS.md) · [窗口对照原始记录](reports/turn-context-replay.xml)

网络诊断另有固定的迁移测试。4 个新问法各调用 DeepSeek Flash 三次，3 题三次均通过，询问设备当前默认网关的一题三次均未达到回答质量门槛。[诊断依据、逐题轨迹与重复运行](docs/FLASH_SERVICE_EVALUATION.md#诊断回答的依据与重复运行)

DeepSeek Flash 在 112 条意图题上识别正确 107 条，六类 Macro-F1 为 0.929。对 12 组历史场景重跑业务执行和逐轮 LLM Judge，分别通过 11 组和 8 组；新增 8 组边界场景分别通过 6 组和 5 组。逐题记录可区分路由错误、未交付引用和回答不完整。[评测设计与失败样例](docs/FLASH_SERVICE_EVALUATION.md)

四轮状态冲突评测覆盖 9 段合成会话，包括修改草稿、确认后查询、文档撤回和同段多项事实。一个真实回放里，模型正确复述了草稿，裁判给出满分，但员工已无法点确认。逐轮检查数据库状态、确认凭据与引用原文，可定位这类差错。[四轮案例、修复与裁判分歧](docs/FLASH_SERVICE_EVALUATION.md#四轮状态冲突与逐项引用)

同一 HTTP 入口提交问题后，评测器读取任务状态，再以员工身份从 SQL 取回引用，检查答复里的每项事实能否在对应区间找到。以下两组使用合成手册、固定的网络排障路由、本地 E5 和 Qwen。

| 排障题组 | 改前 | 首版逐项核验 | 最终回归 | 逐题记录 |
| --- | ---: | ---: | ---: | --- |
| 三本短手册，双事实、现场缺值和平台冲突 | 2/8 | 8/8 | 8/8 | [改前](reports/facet-http-before.json) · [最终](reports/facet-http-after.json) |
| 四本长手册，跨段取证及共用交接说明 | 6/8 | 5/8 | 8/8 | [改前](reports/facet-cross-chunk-before.json) · [首次失败](reports/facet-cross-chunk-first-candidate.json) · [最终](reports/facet-cross-chunk-after.json) |

第一版在长手册上退步，是因为它引用了真实存在的「记下设备区别」，却用这句话回答某个产品的起始标识。修复后，候选选择优先考虑适用于目标产品的原文，并检查条件句的前提。长手册的失败题参与了修复。短手册八题的模型决策调用总数从 6 次降至 1 次。两组成绩只描述这些排障样例。[复现实验](docs/AGENT_HARNESS.md)

**发布版本 `02b741d` 的 CI** 同时运行 Windows、Linux、Vue 和真实依赖集成。两个 Python 平台各通过 517 项，PostgreSQL、Redis、Chroma 集成作业通过 558 项、跳过 1 项。[对应运行记录](https://github.com/exIncognitor/ResolveDesk/actions/runs/45995147112)

<details>
<summary><strong>历史验收记录：登录、浏览器业务演示与真实模型复验</strong></summary>

| 验证层 | 已记录结果 | 证据 |
| --- | --- | --- |
| 前端行为回归 | 58项通过，包含登录会话、角色入口、知识目录、身份/会话切换与SSE竞态 | [前端测试](frontend/tests) |
| 真实依赖集成 | 493项测试及14子测试通过 | [服务回归报告](reports/enterprise-login-models-final.xml) |
| 当前登录与权限部署验收 | 34/34接口、密钥与旧数据检查；14/14浏览器检查 | [本轮交付记录](docs/ENTERPRISE_LOGIN_ACCEPTANCE.md) |
| 浏览器业务演示 | 权限、维修、席位三条闭环，落库复核11/11 | [业务证据](reports/final-polish-ui-workflows.json) |
| 真实 Flash 复验 | 同12组合成对话两轮硬检查均12/12；含Judge分别11/12、10/12 | [第一轮](reports/iteration4-final-polish-live-r1.json) / [第二轮](reports/iteration4-final-polish-live-r2.json) |

前两行记录模型配置与权限更新时的回归。业务演示和 Flash 质量记录对应 `resolvedesk-demo-v1` 的业务引擎。[历史验收报告](docs/FINAL_POLISH_ACCEPTANCE.md)

</details>

系统内已具备账号停用、会话撤销、授权合并/撤销/到期、软件席位回收、目录派单/转派和停用申请人的审计代验收。内置资源仍为模拟企业数据，未连接真实企业目录、设备或供应商。试运行范围和外部接入前提见[企业使用边界](docs/ENTERPRISE_READINESS.md)。根目录统一使用本README；`docs/README.md`仅为专题文档索引。

```powershell
python -X utf8 -B -m pytest -q
npm --prefix frontend test
npm --prefix frontend run build
```

自动化回归默认使用模拟模型响应，禁止访问真实模型供应商网络。真实数据库等服务的集成测试与真实模型端到端评测分别运行，说明见 [开发与验证](docs/DEVELOPMENT.md)。

## 文档导航

| 我想了解 | 入口 |
| --- | --- |
| 从新机器启动 | [首次启动指南](docs/GETTING_STARTED.md) |
| 体验三条完整流程 | [业务演示](docs/BUSINESS_DEMOS.md) |
| 沿代码理解架构 | [当前架构](docs/CURRENT_ARCHITECTURE.md) |
| 查看 Agent 如何控制上下文、停止重复查询及纠正记忆 | [实现与逐项对照实验](docs/AGENT_HARNESS.md) |
| 导入、审核和发布知识 | [知识发布操作](docs/KNOWLEDGE_PUBLICATION.md) |
| 了解模块覆盖与技术范围 | [功能清单](docs/FEATURE_STATUS.md) · [技术范围](docs/TECHNICAL_SCOPE.md) |
| 接入 MCP 或使用 CLI | [MCP接入](docs/MCP_MIGRATION_2026-10-27.md) · [API与CLI](docs/API_CLI_MIGRATION_2026-10-27.md) |
| 查看历史实验与交付证据 | [文档中心](docs/README.md) |

## 参与开发

欢迎提交可复现的问题、知识与工作流改进。开始前阅读 [贡献指南](CONTRIBUTING.md)，给出具体输入、预期状态和观察结果。

项目当前使用模拟企业数据。真实 IAM、维修平台、厂商席位接入及外部告警送达属于后续集成范围。

## License

[MIT](LICENSE)

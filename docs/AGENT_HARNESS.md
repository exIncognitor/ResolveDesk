# 主 Agent 的上下文、停止条件与记忆

## 从一条消息跟踪一次模型调用

员工纠正了操作系统，几轮前的历史仍包含旧系统，目录工具又返回了一大段资料。主 Agent 首先核验引用和检查点，再把本次拟发送的系统提示、消息和工具定义一起计量。超过窗口时，只裁剪发送给模型的副本。当前用户消息、当前草稿、工具定义与工具调用配对保留。历史消息、记忆中的重复窗口、可按需读取的目录、重复证据正文和先前的长工具输出按条件缩减。仍然容纳不下时进入等待补充状态。检查点继续保存完整执行记录。[模型入口](../resolvedesk/agent.py) · [预算实现](../resolvedesk/harness.py)

主协调器与专员共用预算。支持人员可在模型配置中填写窗口 token 数，缺省按 65,536 估算。首次按序列化 UTF-8 字节保守估计。取得供应商总输入 token 后，同一轮、模型及已发送前缀完全一致时，可用实测前缀加新增消息的字节与协议余量估算。前缀变化、模型切换或明确超窗后重新估算。请求另受字节上限约束，已有 `RESOLVEDESK_CONTEXT_WINDOW` 会进一步收紧限制。主模型预留 1,536 个输出 token，专员按自己的输出上限预留。实际缓存命中量由供应商报告。[两层预算](../resolvedesk/harness.py) · [模型配置](MODEL_CONFIGURATION.md)

长日志的回执带版本和游标。模型可沿游标浏览，也可以用员工给出的错误码定位原文。业务页重新核对状态，知识页复核发布版本与访问权。两份合成中文日志的受控回放从中段取出两条记录。[业务回放](../tests/test_harness_service_replay.py) · [同一输入的裁剪对照](../reports/harness-projection-comparison.json)

## 怎样保留同一轮已经验证的事实

当 token 或字节预算的使用率达到 85%，主协调器和专员会在本轮已完成的只读工具批次中寻找切点，为较早回执生成较小的发送视图。每项保留原工具调用、参数、结果配对，以及可提取的状态、版本、错误码、下一步或短原文。最后一批仍按常规分页。可重读的原始结果与持久消息不受发送投影影响。短会话没有合适切点，或候选不能节省空间时，继续使用既有预算策略。[切点规则](../resolvedesk/turn_compaction.py) · [预算入口](../resolvedesk/harness.py)

主检查点保存覆盖范围、原前缀哈希和下一批工具 ID。相同历史可重建同一视图，来源撤回和实时办理状态仍按原执行边界重新核验。轮内摘要只替换已经分页的旧回执，能完整展示的许可证到期时间等字段继续保留。后台滚动摘要核对旧会话中的部分工单号、引用号和错误码，对审批、重启等特定措辞还要求原句支持。专业 Agent 的轮内切点只服务当前咨询。

同一服务台任务模板下，12,000 窗口配置的连续执行从四次受控决策降到三次，两组都取得正确的状态和设备。65,536 配置下两组调用数相同。本机 Qwen 单步决策探针另存每次实际输出。在 Pi 固定提交的压缩函数上运行两次工具读取的样例，切点落在后一个助手调用，保留其结果并定位本轮起始用户消息。另用上游的会话路径函数核对持久摘要和后缀的恢复行为。[执行回放](../reports/turn-context-replay.xml) · [模型决策](../reports/turn-context-local.json) · [Pi 切点与会话投影](../reports/pi-turn-context-reference.json)

## 什么时候提前停，什么时候允许重试

主循环最多五步。连续成功读取一直返回旧证据时，以 `no_progress` 结束并追问。当前角色可安全重试的只读 MCP 也参与比较。专员最多三轮行动选择，必要时追加一次禁止调用工具的收尾。供应商明确报告超窗且满足重试条件时，再发送一次更小的请求。断流、过滤与不完整工具参数分别记录失败原因。客户端先看到生成进度，收到完整终态并核验引用后才交付正文。[专员收尾](../tests/test_specialist_finalize.py) · [协议测试](../tests/test_provider_harness_contract.py)

## 用户改口时如何读取记忆

OS、IDE、开发语言和运行时字段检查本人原话、更正与按值撤回。旧记录可定位来源时，读取会复核原始消息。提取式摘要为样本内较早的错误码、约束和已试步骤预留空间，附上消息序号。词表和有界采样决定了能覆盖哪些表达。[来源校验](../resolvedesk/environment_memory.py) · [长会话与乱序撤回](../tests/test_source_bound_memory.py)

## 如何复现实验

配置项目 Python 依赖后，在仓库根目录执行以下命令。第二项使用改动前提交 `aca591a` 的独立本地检出目录。模拟模型不访问外部服务，每个场景使用临时 SQLite。

```sh
python -m tools.evaluate_agent_harness --out candidate.json
python -m tools.ablate_agent_harness --baseline-checkout /path/to/baseline-checkout --out comparison.json
python -m pytest -q tests/test_agent_harness.py tests/test_quality_workflow_evidence.py
```

固定的四个主循环用例覆盖大目录、重复读取、首次失败后恢复、读取到新结果。另外四个跨会话用例覆盖纠错、同事、临时环境及混合主体。逐项启用改进时通过数为 **3/8 → 4/8 → 5/8 → 8/8**。构造的大目录用例中，模型请求从 294574 字节降到 6360 字节；重复读取从五次模型调用降到两次。失败重试和读到新结果均保留三次模型调用并完成。该套件衡量宿主行为，未测量语言模型主观回答质量。[逐题消融](../reports/harness-controlled-ablation.json)

完整质量评测另走真实 HTTP 应用入口。评测器先保存操作前的工单集合，恢复时与实际集合对照。权限发放既检查本工单对应的有效授权来源，也检查员工可见的有效权限。同一员工之前取得过相同资源时，另一张工单不能借用之前的授权通过评测。[质量评测](../resolvedesk/quality.py) · [故障注入](../tests/test_quality_workflow_evidence.py)

## 设计参考

- 主循环的回合上限和终止条件参考 OpenAI Agents SDK；本项目额外观察连续只读结果。[Running agents](https://openai.github.io/openai-agents-python/running_agents/)
- 历史工具结果清理与保留最近上下文参考 Claude 的上下文编辑；本项目在宿主端执行，以兼容多种模型协议。[Context editing](https://platform.claude.com/docs/en/build-with-claude/context-editing)
- 会话内状态、跨会话语义记忆和画像的区分参考 LangGraph；本项目用 SQL 消息序号解决异步更新的先后关系。[Memory](https://docs.langchain.com/oss/python/langgraph/memory)
- 将可编程断言与模型评分分别解释参考 Inspect AI。这里单列可重放的结果及失败项。[Scorers](https://inspect.aisi.org.uk/scorers.html)
- 用上下文、工具、状态、反馈和恢复串起一次执行的阅读材料。[小林的 Harness Engineering](https://xiaolinnote.com/agent/engineering/harness-engineering.html)

## 复合排障问题怎样核验

员工一次问“恢复前记录什么，什么时候算恢复完成”。同一条命中可能只解释了第一步。服务端识别两个显式子问，在已发布、适用平台一致且问题中可识别的手册内选择原文。首尾步骤只有一个符合条件的候选时直接引用；仍有多个候选时，模型在最多六条原文中选择。一次可以展开同一节的相邻切片。答复前再校验访问范围和文档版本。事件中的每个 `facet_bindings` 条目记录问题序号、引用和字符区间。[检索决策](../resolvedesk/diagnostic_retrieval.py) · [主流程及证据复核](../resolvedesk/agent.py)

只找到其中一项时，员工先看到有据可查的步骤，同时得到剩余资料的追问，运行状态为 `awaiting_input`。手册可以说明应该记录哪个编号，设备此刻显示的编号需要员工提供。系统也会追问产品不明、多本手册同时匹配和超过两项的显式问题。产品简称、拆句和操作类型目前依赖有限的中文表达。[跨段、撤回、混合问题与误匹配回归](../tests/test_agent_section_read.py)

### 怎么复现这组结果

在各自检出的版本中安装项目依赖，再在独立测试环境准备 `llama-cpp-python==0.3.2`、Qwen2.5-1.5B-Instruct Q4_K_M GGUF 和项目使用的 multilingual-e5-small。运行以下命令。对照实现可检出 `48d4f6e23bdd85674ccda897f6db49b490bd8b70`。报告记录了 GGUF 和题集的 SHA-256。

```sh
python -m tools.evaluate_facet_http --model /path/to/model.gguf --embedding /path/to/multilingual-e5-small --out report.json
python -m pytest -q tests/test_agent_section_read.py tests/test_agent_harness.py
```

| 同一离线 HTTP 题组 | 对照版本 | 本次实现 |
| --- | ---: | ---: |
| 三册新手册上的八题通过数 | 2/8 | 8/8 |
| 八题的模型决策调用 | 6 | 1 |
| 本机八题的 P95（即最慢一题） | 6.750 秒 | 2.000 秒 |
| 另计的跨段开发回放 | 0/1 | 1/1 |

真实请求经过 FastAPI、任务执行、原生混合检索及 SQL 引用复核；意图固定为网络排障，关闭改写和重排，向量使用本机 E5。新手册是人工编写的合成资料，集中考察准备项、完成条件、混合实时值与平台冲突。八题不代表全部企业问题，单次计时也不足以估算并发延迟。[题集](../evaluation/facet_holdout_v1.json) · [对照逐题记录](../reports/facet-http-before.json) · [本次逐题记录](../reports/facet-http-after.json)

### 循环、上下文和设备记忆

- 主循环比较返回的引用、版本、正文和证据充足标志。空结果按查询参数分别记录。降级、失败和未纳入稳定读取范围的工具重置比较状态。[循环守卫](../resolvedesk/harness.py)
- 压缩只处理发给模型的副本。可以重新读取的业务目录优先让出预算，随后移除可选历史与低排名依据，最后按完整对话轮次删除最旧内容。若最近的指代对象和本轮必要输入都放不下，执行器追问，保留持久消息。[窗口预算及错误码回归](../tests/test_agent_harness.py)
- 本人明确说“工作电脑从 Windows 11 换成 Ubuntu 24”会更新当前系统。“已经不用 Windows 11”只撤销对应的值。SQL 按租户、用户、标准化系统值保存最新撤销序号，读取时和最新明确设置比较。较早异步任务重放不能复活旧值，后来重新确认可以重新启用。这处理的是当前设备画像，历史消息仍可追溯。[原话解析](../resolvedesk/environment_memory.py) · [SQL 读写](../resolvedesk/memory.py)

LlamaIndex 的子问题引擎可以把问题交给多个查询工具；ResolveDesk 目前限定单一适用手册和两项显式问题，强调每项摘录可复核。LangGraph 提供通用持久化图执行和线程状态，OpenAI Agents SDK 提供通用运行循环，本文指标只评估本项目的这些特定行为。尚无相同任务的框架横评。[LlamaIndex 源码](https://github.com/run-llama/llama_index/blob/main/llama-index-core/llama_index/core/query_engine/sub_question_query_engine.py) · [LangGraph 持久化](https://docs.langchain.com/oss/python/langgraph/persistence) · [OpenAI Agents SDK 运行机制](https://openai.github.io/openai-agents-python/running_agents/)

### 换成长手册会发生什么

在同一 HTTP 入口改用 `--suite cross-chunk`，四份手册含有相同的交接说明。四道题要求从同一节的不同位置各取两个事实，四道询问设备或企业的实时值，继续单列青禾开发回放。对照版本通过 **6/8**；第一版逐项核验通过 **5/8**。其中三题引用的确是真原文，却把「记下设备区别」错配给产品专用的起始标识。[原始对照](../reports/facet-cross-chunk-before.json) · [保留的回归记录](../reports/facet-cross-chunk-first-candidate.json)

最终版本优先选用能区分目标手册的适用原文，只有共用说明时仍保留该依据。对起始记录类问题，带有「若使用备用终端」一类先决条件的指引，需要当前问题提供匹配的条件。初始标记也可以用名词句陈述。八题回归通过 **8/8**，证据绑定全部通过，模型调用 6 次，本机最慢一题 12.516 秒。这里用到的失败题已参与修正，成绩代表回归修复。跨手册的全新自然问法和线上延迟还需要另测。[最终逐题记录](../reports/facet-cross-chunk-after.json) · [通用说明、适用条件与误匹配测试](../tests/test_agent_section_read.py)

复测旧行为时，保留相同版本的评测脚本，在对照检出目录运行，并确保 Python 优先从该目录导入 ResolveDesk。两组均采用本地 E5 与相同 SHA-256 的 GGUF。离线模型的原生推理在专用单线程中执行；请求超时后，后续解码和资源关闭继续串行，避免两个请求使用同一个正在计算的模型上下文。[超时和关闭回归](../tests/test_facet_http_model.py)

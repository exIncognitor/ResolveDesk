# 主 Agent 的上下文、停止条件与记忆

## 从一条消息跟踪一次模型调用

员工纠正了操作系统，几轮前的历史仍包含旧系统，目录工具又返回了一大段资料。主 Agent 首先核验引用和检查点，再把本次拟发送的系统提示、消息和工具定义一起计量。超过窗口时，只裁剪发送给模型的副本。当前用户消息、当前草稿、工具定义与工具调用配对保留。历史消息、记忆中的重复窗口、可按需读取的目录、重复证据正文和先前的长工具输出按条件缩减。仍然容纳不下时进入等待补充状态。检查点继续保存完整执行记录。[模型入口](../resolvedesk/agent.py) · [预算实现](../resolvedesk/harness.py)

`RESOLVEDESK_CONTEXT_WINDOW` 配置主模型路径可用的窗口，默认 65536，需按部署模型的上下文容量配置。没有统一的供应商分词器时，使用序列化 UTF-8 字节数作保守估算，预留 1536 个输出 token 和 256 个协议开销单位。不同供应商对工具协议的计量可能不同。每步的 `context_budget` 事件给出原始字节、发送字节、各部分大小及裁剪动作，`model_step` 记录供应商返回的实际 token 用量。专业角色、检索决策和摘要模型继续使用各自的输入策略。

## 什么时候提前停，什么时候允许重试

主循环最多五步。连续成功读取期间，当前内置只读工具没有提供此前未见的证据时，进入等待补充状态，原因为 `no_progress`。检索比对引用和内容，排除缓存标志与延迟的干扰。失败、降级和外部工具调用不触发这个判断。指纹与停止标志跟当前轮次一起保存，中断恢复后能继续识别已经发生的停滞。若下一次查询是在等待一个会自行变化的外部状态，应使用有截止时间的专门轮询机制。[中断恢复测试](../tests/test_agent_harness.py)

## 用户改口时如何读取记忆

个人桌面 OS 的快速提取和模型画像写入共用同一个来源校验。用户可以在同一句中说明自己的系统和同事的系统。明确属于个人设备的陈述保留原话和消息序号，临时服务器、他人设备和疑问句跳过长期写入。前台读记忆时，把最近窗口中比已保存画像更新的个人 OS 陈述投影为当前环境。摘要与召回片段仍可供追溯。该规则针对已列出的中英文系统名称和中文表达；IDE、偏好等字段采用各自既有规则。[来源校验](../resolvedesk/environment_memory.py) · [记忆读写](../resolvedesk/memory.py)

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

- 查询换了说法、顺序或在 A/B 之间切换时，宿主按返回的引用、版本、正文以及证据充足标志判断是否取得新信息。失败、降级、外部工具或写入清空比较状态，运行仍受总步数限制。空结果按查询参数分别记录。[循环守卫](../resolvedesk/harness.py)
- 压缩只处理发给模型的副本。可以重新读取的业务目录优先让出预算，随后移除可选历史与低排名依据，最后按完整对话轮次删除最旧内容。若最近的指代对象和本轮必要输入都放不下，执行器追问，保留持久消息。[窗口预算及错误码回归](../tests/test_agent_harness.py)
- 本人明确说“工作电脑从 Windows 11 换成 Ubuntu 24”会更新当前系统。“已经不用 Windows 11”只撤销对应的值。SQL 按租户、用户、标准化系统值保存最新撤销序号，读取时和最新明确设置比较。较早异步任务重放不能复活旧值，后来重新确认可以重新启用。这处理的是当前设备画像，历史消息仍可追溯。[原话解析](../resolvedesk/environment_memory.py) · [SQL 读写](../resolvedesk/memory.py)

LlamaIndex 的子问题引擎可以把问题交给多个查询工具；ResolveDesk 目前限定单一适用手册和两项显式问题，强调每项摘录可复核。LangGraph 提供通用持久化图执行和线程状态，OpenAI Agents SDK 提供通用运行循环，本文指标只评估本项目的这些特定行为。尚无相同任务的框架横评。[LlamaIndex 源码](https://github.com/run-llama/llama_index/blob/main/llama-index-core/llama_index/core/query_engine/sub_question_query_engine.py) · [LangGraph 持久化](https://docs.langchain.com/oss/python/langgraph/persistence) · [OpenAI Agents SDK 运行机制](https://openai.github.io/openai-agents-python/running_agents/)

### 换成长手册会发生什么

在同一 HTTP 入口改用 `--suite cross-chunk`，四份手册含有相同的交接说明。四道题要求从同一节的不同位置各取两个事实，四道询问设备或企业的实时值，继续单列青禾开发回放。对照版本通过 **6/8**；第一版逐项核验通过 **5/8**。其中三题引用的确是真原文，却把「记下设备区别」错配给产品专用的起始标识。[原始对照](../reports/facet-cross-chunk-before.json) · [保留的回归记录](../reports/facet-cross-chunk-first-candidate.json)

最终版本优先选用能区分目标手册的适用原文，只有共用说明时仍保留该依据。对起始记录类问题，带有「若使用备用终端」一类先决条件的指引，需要当前问题提供匹配的条件。初始标记也可以用名词句陈述。八题回归通过 **8/8**，证据绑定全部通过，模型调用 6 次，本机最慢一题 12.516 秒。这里用到的失败题已参与修正，成绩代表回归修复。跨手册的全新自然问法和线上延迟还需要另测。[最终逐题记录](../reports/facet-cross-chunk-after.json) · [通用说明、适用条件与误匹配测试](../tests/test_agent_section_read.py)

复测旧行为时，保留相同版本的评测脚本，在对照检出目录运行，并确保 Python 优先从该目录导入 ResolveDesk。两组均采用本地 E5 与相同 SHA-256 的 GGUF。离线模型的原生推理在专用单线程中执行；请求超时后，后续解码和资源关闭继续串行，避免两个请求使用同一个正在计算的模型上下文。[超时和关闭回归](../tests/test_facet_http_model.py)

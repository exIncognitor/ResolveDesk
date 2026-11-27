# 主 Agent 的上下文、停止条件与记忆

## 从一条消息跟踪一次模型调用

员工纠正了操作系统，几轮前的历史仍包含旧系统，目录工具又返回了一大段资料。主 Agent 首先核验引用和检查点，再把本次拟发送的系统提示、消息和工具定义一起计量。超过窗口时，只裁剪发送给模型的副本。当前用户消息、当前草稿、工具定义与工具调用配对保留。历史消息、记忆中的重复窗口、可按需读取的目录、重复证据正文和先前的长工具输出按条件缩减。仍然容纳不下时进入等待补充状态。检查点继续保存完整执行记录。[模型入口](../resolvedesk/agent.py) · [预算实现](../resolvedesk/harness.py)

`RESOLVEDESK_CONTEXT_WINDOW` 配置主模型路径可用的窗口，默认 65536，需按部署模型的上下文容量配置。没有统一的供应商分词器时，使用序列化 UTF-8 字节数作保守估算，预留 1536 个输出 token 和 256 个协议开销单位。不同供应商对工具协议的计量可能不同。每步的 `context_budget` 事件给出原始字节、发送字节、各部分大小及裁剪动作，`model_step` 记录供应商返回的实际 token 用量。专业角色、检索决策和摘要模型继续使用各自的输入策略。

## 什么时候提前停，什么时候允许重试

主循环最多五步。连续两轮内置只读工具的名称、参数与有效结果相同，进入等待补充状态，原因为 `no_progress`。检索比对引用和内容，排除缓存标志与延迟的干扰。失败、降级和外部工具调用不触发这个判断。指纹与停止标志跟当前轮次一起保存，中断恢复后能继续识别已经发生的停滞。若下一次查询是在等待一个会自行变化的外部状态，应使用有截止时间的专门轮询机制。[中断恢复测试](../tests/test_agent_harness.py)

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

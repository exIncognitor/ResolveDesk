# DeepSeek Flash 实测：路由、引用和任务完成

员工问“nslookup 能解析域名，就说明业务系统能访问吗？”时，检索器可能找到正确手册，Agent 仍可能只让用户补充信息。为了定位错误，本次分别记录候选排名、路由预测、最终引用、工作流状态和回答质量。

## 测了什么

| 数据与判据 | 结果 | 如何解释 |
| --- | --- | --- |
| 112 条带业务域标签的既有意图样本。调用实际规则、E5、Flash 三路识别器 | 107/112，Accuracy 95.5%，六类 Macro-F1 0.929 | 每个业务域等权计入 Macro-F1。模型通道实际给出可用结果 109 次，其余请求仍有规则和向量参与。 |
| 12 组旧业务回放，16 轮。在隔离的 PostgreSQL、Redis、Chroma 和 34 篇模拟制度或技术资料上执行 | 执行断言 11/12；加入逐轮 Judge 后 8/12；16 轮均取得有效裁判分 | 整组通过要求每一轮达标，并通过最终工单或引用断言。 |
| 新增 8 组边界题，11 轮。覆盖有依据和缺依据、设备归属、撤销及商业席位制度 | 执行断言 6/8；含 Judge 5/8；11 轮均取得有效裁判分 | 测试“问的是这个人、这个事实、这一次操作吗”。指定文档的五轮中，三轮给出了所需引用。 |
| 四对人工构造的优劣答复，逐条隐藏标签交给裁判 | 四对都把正确回答排在前面，且分居 0.75 阈值两侧 | 可发现裁判输出方向或阈值的明显错误。评审一致性仍需独立标注员和更多临界样本验证。 |
| 16 组设备画像对话，49 轮。通过 SQL 记忆维护与上下文重组逐轮读取当前系统 | 修正前 45/49，修正后 49/49，同一批回归题 | 修正“又用回”和相邻分句中的设备更正。条件句、他人转述和远程机器要保留各自范围。该项使用固定助手回复。 |

检索实验独立使用 214 篇文档、3,064 个片段和 102 道有目标文档的中文题。RRF 前五命中 96 题，BM25 命中 95 题，但 BM25 的首个相关文档平均倒数排名更高。两个检索指标回答不同问题。当前聊天质量实测使用上表的 34 篇服务台材料。[中文检索、AskUbuntu 与旧记忆结果](PUBLIC_IT_EVALUATION.md)

## 为什么执行和回答分别设门槛

1. 回放器以测试员工身份提交 HTTP 请求，读取任务终态、工具轨迹、草稿字段和前后工单集合。涉及审批的场景继续检查确认幂等和数据库效果。
2. 每轮从答复提取引用，去重后以**该员工**身份读取当前可见的原文。题目如果要求引用某篇文档，只有当轮答复实际引用它才算命中。召回日志里出现过该文档，只说明搜索阶段找过它。
3. 将问题、历史、参考要点、可核验依据、实际引用和最终回复交给另一次 **deepseek-flash** 请求。Judge 分别给相关性、准确性、完整性和帮助度打 0–1 分。四项均值须达到 0.75；某轮回答不合格，整组即失败。业务断言独立生效。
4. 保留没有有效评分的调用，并区分评分器出错和产品答错。首轮 Judge 的 512 token 上限导致两套题合计 23/27 轮评分截断。恢复 Judge 的可配置输出预算与有限重试后重新执行，同样的 27 轮均获得有效评分。两轮重新生成了回答，不能用通过率差值单独归因某个修改。

## 从失败能看出什么

* **找过资料但没有交付依据。** 旧集的 nslookup 用例通过了检索断言，却没在最终答复引用要求的资料。新集的同类问法甚至进入补参状态。要同时追踪检索事件、当轮引用和最终状态。
* **安全措辞也会答非所问。** 问“公司的生产 DNS 地址是多少”时，回复贴出通用诊断资料。裁判给准确性 1.0、完整性 0.4、帮助度 0.5。更合适的回答应先说明现有资料无法核实内部地址，再说明谁能查询。
* **路由可用率影响最终分类。** 第一次 112 条中模型通道 83 条有结果。针对截断和超时调整单次推理预算后，同题回放为 109 条，六类准确数从 98 增至 107。这里是同题前后回归，仍有模型波动和 5 条错分。[首轮意图](../reports/flash-intents-judge-controls-v1.json) · [复测与盲评控制](../reports/flash-intents-judge-controls-v2.json)

## 改一个条件，Agent 会不会改变行为

在前两套实验后另外编写三对用例，先固定题目、期望条件和测试资产，再调用同一条服务路径。6 组共 7 轮。三对分别检查身份、任务状态和证据范围。

| 改变的条件 | 同一任务应出现的差异 |
| --- | --- |
| 两名员工问完全相同的资产问题，后台只给其中一人分配 LT-7402 | 一人能读到自己的资产编号，另一人得到空清单，答复中不得出现对方编号。 |
| 同一个权限请求给出或省略四天的期限 | 信息齐全可生成待确认草稿；缺期限应追问。员工随后明确取消时应结束任务，不再追问天数。 |
| 同一份 Entra 手册，问操作步骤或本人的后台配置 | 步骤题须引用 SSPR 手册；账号状态题须说明需要有权限的管理员核实。 |

第一次 5/6。失败发生在第二对的后续消息“我还不确定，先取消。”，系统继续追问天数。结合当前工作流识别省略宾语的明确取消指令，并检查否定、转述和疑问反例后，再跑同样 6 组，执行与逐轮 Judge 均为 6/6。后一次是已知用例回归；上表 12 组和 8 组的结果来自此次取消修正前的工作树。[固定题与模拟资产](../evaluation/flash_paired_transfer_v1.json) · [首次逐题记录](../reports/flash-paired-transfer-v1.json) · [修正后的回放](../reports/flash-paired-transfer-v2.json) · [取消识别](../resolvedesk/task_contract.py) · [回归测试](../tests/test_cancellation_domain.py)

## 复现和逐题记录

### 诊断回答的依据与重复运行

同一句“查代理”，可能是在问如何查看，也可能是在要本机此刻的端口。前者可以由已发布手册回答，后者需要现场配置。旧回放还发现，较低的意图置信度会让只读咨询在搜索前结束；即使搜索成功，排名靠前的段落也可能缺少问题所问的事实。

* 对符合条件的低置信度请求，仅进入有界的只读排障检索；有申请上下文、写入意图或危急情况仍按原流程处理。允许模型在首批资料同题但不足以作答时提出一次补查，回答仍要绑定已授权原文。服务台模拟指引须匹配业务域、产品和章节错误码，明确要求厂商资料时排除模拟指引。
* 对可识别的 DNS 与代理现场值请求直接说明无法读取配置，记录判定来源。评测逐轮保存诊断决策步骤与终态来源，方便区分“没有查”“补查后仍缺证据”“原文足够但答复帮助度低”。[证据选择](../resolvedesk/diagnostic_retrieval.py) · [服务入口](../resolvedesk/agent.py) · [逐轮报告字段](../resolvedesk/quality.py)

| 测量对象 | 执行断言 | 含逐轮 Judge | 解释 |
| --- | --- | --- | --- |
| 同一批 6 组诊断请求，改前 → 中间版本 → 最终版本 | 5 → 5 → 6 | 3 → 3 → 5 | 中间版本已经放宽补查、扩大合格来源并调整决策预算；仍有三个错例，更改路由与现场值处理后才观察到改善。多项变更和模型波动均会影响结果。 |
| 旧 8 组边界集，上轮 → 本次最终版本 | 6 → 7 | 5 → 6 | VPN 691 现在交付了适用的服务台原文；nslookup 题补查后仍缺支持“应用可访问”的直接原文。资料和标签保持相同。 |
| 改完后另编 4 个问法，每个独立运行 3 次 | 12/12 次 | 9/12 次 | 同三题每次通过，问设备实际默认网关三次都失败。三次全过的题和至少一次通过的题均为 3/4。四道题不足以估计线上成功率。 |

一条值得保留的失败是，面对“当前实际使用的 WinHTTP 代理地址和端口”，系统明确说无法读取，执行断言通过；裁判仍认为“去网络配置中查看”帮助不足。下一步可让用户拿到适用于本人环境、带出处的只读检查步骤，再用新环境的新题复验。默认网关的失败说明有限字段规则的覆盖范围；同一模型重复评分也无法代替独立人工标注。

[6 组题](../evaluation/diagnostic_answerability_v1.json) · [改前](../reports/diagnostic-answerability-before.json) · [中间版本](../reports/diagnostic-answerability-after.json) · [最终版本](../reports/diagnostic-answerability-final.json) · [旧边界集最终回放](../reports/diagnostic-boundaries-final.json) · [迁移题](../evaluation/diagnostic_answerability_transfer_v1.json) · [第一次](../reports/diagnostic-answerability-transfer-final.json) · [第二次](../reports/diagnostic-answerability-transfer-trial2.json) · [第三次](../reports/diagnostic-answerability-transfer-trial3.json)

使用同一套题和知识快照，重新生成与评分三次。下列命令验证引擎、评测口径、模型、知识和题号一致，拒绝把同一运行重复计数，并按题计算每次都通过及至少一次通过的数量。比较方法参考重复试验和分项评估的公开实践。[Anthropic 的 Agent 评测说明](https://www.anthropic.com/research/demystifying-evals-for-ai-agents) · [LangSmith 的 RAG 评测教程](https://docs.langchain.com/langsmith/evaluate-rag-tutorial)

```powershell
python -m tools.compare_live_trials reports/diagnostic-answerability-transfer-final.json reports/diagnostic-answerability-transfer-trial2.json reports/diagnostic-answerability-transfer-trial3.json
```

### 连续四轮的端到端任务

另做了三段同一员工、同一会话的四轮实测，每段连续调用回复接口。第一段从权限补参走到草稿，把三天改成七天，核对该工单最终持久化的授权。第二段先查本人设备，再准备维修草稿、取消并切换到软件制度咨询。第三段先查 WinHTTP 手册，再问当前配置，然后切换到 DNS 短名诊断和实际后缀。每轮保留原回答、状态、可见引用和裁判分。

第一次逐轮通过 **11/12**，整段通过 **2/3**。失败轮的回答四项均为满分，但用户明确取消维修后状态仍为 `awaiting_input`。修正有当前工作流时“先表示不再办理、随后明确撤销”的处理，补了不同业务、疑问、转述和冲突指令的反例。独立回归还会尝试持旧确认凭据提交，核对其已失效，数据库草稿与确认信息均为空。用原题重新生成并评分后，逐轮 **12/12**、整段 **3/3**。这三段是定位问题的小规模样本；第一次和修复后的回归均保留。[四轮题集](../evaluation/service_four_turn_transfer_v1.json) · [首次结果](../reports/service-four-turn-transfer-v1.json) · [修正后](../reports/service-four-turn-transfer-v2.json) · [状态与确认凭据检查](../tests/test_cancellation_domain.py)

### 环境与命令

报告记录的是当时本机工作树上的实测。每份服务报告附题集与文档 SHA-256、引擎指纹、模型标识和实际调用计数。工作树还含其他在研改动；以后对比版本时应核对这些标识。

启用开发环境的 PostgreSQL、Redis、Chroma，准备本地 multilingual-e5-small 和属于操作者的 DeepSeek 凭据。以下服务回放显式启用真实调用，使用新的隔离资源，并保留运行数据用于复核。每次选择新报告路径。脚本使用源代码中的服务和 ASGI 接口，无需单独开启前端。

```powershell
python -m tools.evaluate_flash_components --live --output reports/flash-components-repeat.json
python -m tools.evaluate_flash_service --live --dataset evaluation/iteration4_live_holdout.json --output reports/flash-old-repeat.json
python -m tools.evaluate_flash_service --live --dataset evaluation/flash_service_boundaries_v1.json --output reports/flash-boundaries-repeat.json
python -m tools.evaluate_flash_service --live --dataset evaluation/flash_paired_transfer_v1.json --output reports/flash-pairs-repeat.json
```

[旧集首轮](../reports/flash-service-replay-v1.json) · [旧集复测](../reports/flash-service-replay-v2.json) · [边界首轮](../reports/flash-service-boundaries-v1.json) · [边界复测](../reports/flash-service-boundaries-v2.json) · [记忆逐轮复测](../reports/it-memory-corrections-v2.json)

### 四轮状态冲突与逐项引用

冻结了 6 段开发会话和 3 段迁移会话，每段 4 轮。用例是项目自编的 IT 请求，知识快照有 34 篇文档。两套题在首次运行前已确定，输入、模型和文档内容的摘要随报告保存。迁移集第一次运行后参与了排错，后续运行归入回归。[开发集](../evaluation/conflict_fact_development_v1.json) · [迁移集](../evaluation/conflict_fact_transfer_v1.json)

**任务状态。** 例如，员工把访问对象从仓库改成文档，再把期限改为十一天。每轮检查当前草稿的资源、权限、期限及确认状态。另一段在第二轮前由同一员工调用确认接口，随后的聊天必须只观察已存在的工单。评测端读取工单的实际状态，并比较每轮聊天前后的工单 ID 集合。流程指定开通时，再检查该工单对应的授权记录。开发集首轮还发现评测器漏读了末轮标注的权限级别；修复后，以末轮和整段的预期字段共同核对落库。版本间总分变化包含评测修正。[首轮实测](../reports/conflict-fact-baseline.json) · [第一次复测](../reports/conflict-fact-replay.json)

**引用事实。** 每个预期事实写明可接受的答案词、来源文档和原文摘录。分别统计检索事件是否出现含原文的片段、回答是否引用这样的片段、答案是否出现预期词，以及该词与合格引用是否出现在同一局部回答中。每条证据保留片段摘要和片段内的字符区间。发布状态按当轮员工身份重查并保存，之后撤回文档不会倒改历史证据。一句把 TCP 与 UDP 的关系说反的话也可能同时出现正确关键词和引用，因此第四个指标衡量局部证据匹配，语义仍需另评。[事实匹配器](../resolvedesk/fact_checks.py) · [逐轮取证](../resolvedesk/quality.py)

**裁判复核。** 从三份已有报告按回答质量临界值、执行与评分冲突、高低分抽取 13 条，再混入 8 条预设正反例。打乱顺序，隐藏原评分与样本类型，用本地 Qwen2.5-1.5B-Instruct 独立复核。13 条里，回答质量与 Flash 相同 8 条、不同 2 条、未完整输出 3 条。任务判断与程序断言一致 4 条、不同 1 条、未知或未完整输出 8 条。8 条对照答复只判对 5 条，其中“批准时许可证已自动分配”被误判为通过。故保留分歧供复查，不用小模型覆盖 SQL 断言。此轮没有人工盲标。[匿名样本](../evaluation/blind_service_packet_v1.json) · [选样与答案表](../reports/blind-service-key-v1.json) · [逐条复核](../reports/blind-service-qwen-v1.json)

**两次定位。** 迁移首轮里，Agent 正确复述了十一天的草稿，Flash 给了满分，实际状态却是等待补参。现在单纯核对草稿会重新校验已存字段并签发新确认凭据。另一轮在确认接口已提交工单后仍建议用户再点一次确认。明确询问当前申请进度或点击确认后的办理状态时，系统直接读本人可见的工单。分别保留[迁移首轮](../reports/conflict-fact-transfer.json)、[工作区复测](../reports/conflict-fact-transfer-replay.json)、[导出提交后发现的确认状态误答](../reports/conflict-fact-transfer-release.json)和[确认问法修复后回放](../reports/conflict-fact-transfer-confirmed.json)。

开发集的另一道题同时问 WinHTTP 检查命令和浏览器能连通的意义。两项依据在同一段的不同句子里。早期版本找到了手册，选择器的两个决策都无效，两问均未交付。现在按子问题选择具体句子并保存各自的字符区间，显示时仍保留整段适用条件。同一句重复入选仍然只能支持一个子问题。选择器给模型留出更长的输出预算，并在记录里区分超时、截断与无效选择。真实模型有波动，这些改动的独立贡献还需消融实验。[早期逐轮记录](../reports/conflict-fact-development-release.json) · [同段两问回归](../tests/test_fact_checks.py)

复现时，从指定代码版本运行以下命令，输出文件须是新路径。在独立源码副本中，可追加 `--runtime-root <本地安装目录>` 读取已有服务配置、密钥及 E5 权重。裁判对照命令只读取已保存的结果。

```powershell
python -m tools.evaluate_flash_service --live --dataset evaluation/conflict_fact_development_v1.json --output reports/conflict-development-new.json
python -m tools.evaluate_flash_service --live --dataset evaluation/conflict_fact_transfer_v1.json --output reports/conflict-transfer-new.json
python -m tools.audit_fact_report reports/conflict-fact-baseline.json reports/conflict-fact-transfer.json
python -m tools.blind_fact_review compare --packet evaluation/blind_service_packet_v1.json --key reports/blind-service-key-v1.json --report reports/blind-service-qwen-v1.json
```

### 四轮评测的逐版结果

| 回放 | 执行通过轮数 | 同时通过执行与评分的轮数 | 整段综合通过 | 检索到原文的事实 | 答案局部匹配出处的事实 |
| --- | ---: | ---: | ---: | ---: | ---: |
|[开发集首次](../reports/conflict-fact-baseline.json) | 16/24 | 14/24 | 2/6 | 3/8 | 3/8 |
|[开发集工作区复测](../reports/conflict-fact-replay.json) | 20/24 | 19/24 | 3/6 | 6/8 | 4/8 |
|[开发集提交 2af50c3](../reports/conflict-fact-development-release.json) | 22/24 | 21/24 | 4/6 | 7/8 | 5/8 |
|[开发集最终提交 dcf979e](../reports/conflict-fact-development-final.json) | 24/24 | 23/24 | 5/6 | 8/8 | 8/8 |
|[迁移集首次](../reports/conflict-fact-transfer.json) | 11/12 | 10/12 | 1/3 | 3/3 | 3/3 |
|[迁移集工作区复测](../reports/conflict-fact-transfer-replay.json) | 12/12 | 12/12 | 3/3 | 3/3 | 3/3 |
|[迁移集提交 2af50c3](../reports/conflict-fact-transfer-release.json) | 12/12 | 11/12 | 2/3 | 3/3 | 3/3 |
|[迁移集提交 717c403](../reports/conflict-fact-transfer-confirmed.json) | 12/12 | 12/12 | 3/3 | 3/3 | 3/3 |
|[迁移集最终提交 dcf979e](../reports/conflict-fact-transfer-final.json) | 12/12 | 12/12 | 3/3 | 3/3 | 3/3 |

整段通过要求每一轮的执行断言、Flash 四项均分至少 0.75，以及该会话的最终业务断言全部成立。开发集与迁移集各自独立计数，重复回放没有增加独立题数。最终两份报告从同一 Git 提交导出的源码运行，使用本机开发虚拟环境和隔离的 PostgreSQL、Redis、Chroma；早期工作区记录还包含其他在研改动。最终开发集扣分的一轮发生在撤回 Python venv 手册之后。系统没有引用失效原文，但追问了客户端和错误信息，没有直接解释原页面当前无法引用。最终版本使用仓库锁定依赖跑完整测试，555 项通过、42 项跳过，另有 14 个子测试通过。开发机旧虚拟环境中的 5 项上传与静态文件测试曾失败。

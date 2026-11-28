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

报告记录的是当时本机工作树上的实测。每份服务报告附题集与文档 SHA-256、引擎指纹、模型标识和实际调用计数。工作树还含其他在研改动；以后对比版本时应核对这些标识。

启用开发环境的 PostgreSQL、Redis、Chroma，准备本地 multilingual-e5-small 和属于操作者的 DeepSeek 凭据。以下服务回放显式启用真实调用，使用新的隔离资源，并保留运行数据用于复核。每次选择新报告路径。脚本使用源代码中的服务和 ASGI 接口，无需单独开启前端。

```powershell
python -m tools.evaluate_flash_components --live --output reports/flash-components-repeat.json
python -m tools.evaluate_flash_service --live --dataset evaluation/iteration4_live_holdout.json --output reports/flash-old-repeat.json
python -m tools.evaluate_flash_service --live --dataset evaluation/flash_service_boundaries_v1.json --output reports/flash-boundaries-repeat.json
python -m tools.evaluate_flash_service --live --dataset evaluation/flash_paired_transfer_v1.json --output reports/flash-pairs-repeat.json
```

[旧集首轮](../reports/flash-service-replay-v1.json) · [旧集复测](../reports/flash-service-replay-v2.json) · [边界首轮](../reports/flash-service-boundaries-v1.json) · [边界复测](../reports/flash-service-boundaries-v2.json) · [记忆逐轮复测](../reports/it-memory-corrections-v2.json)

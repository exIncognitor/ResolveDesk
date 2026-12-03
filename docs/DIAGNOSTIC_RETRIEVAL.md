# 网络与终端排障怎样选择证据

员工问「我的终端查域名失败，给我本机适用的命令」。首轮混合检索可以命中 Windows DNS 手册，但用户的系统仍未知。在网络与终端单领域的技术参考咨询中，宿主判断这一步需要设备环境后，直接询问操作系统。员工回复 Windows 11 时，服务会把原问题和补充条件一起交给路由，再次以该员工的身份检索。权限申请或报修另走办理流程。[接入位置](../resolvedesk/agent.py#L447) · [适用条件](../resolvedesk/diagnostic_retrieval.py#L76)

当首轮没有足够的适用证据，模型可以提议补充检索术语。宿主最多追加一次只读检索，保留原问题、身份与工具权限。回答时模型只能选择候选文档和原文片段的编号。短段落整体保留，以免丢掉操作的前提或禁止条件。交付前复核当前发布版本和可见性。该分支不提交业务工单。[执行循环](../resolvedesk/diagnostic_retrieval.py#L131) · [交付复核](../resolvedesk/agent.py#L553)

## 三种实验分别验证什么

| 输入与计量 | 结果 | 可作出的判断 |
| --- | --- | --- |
| 26 篇中文技术参考，冻结的 78 个正例与 2 个无依据问题。给参考实现的原始导入、搜索函数和本项目使用同一个本地 E5。仅对正例计文档排名 | 参考语义检索命中 77/78，MRR@5 为 0.9135。当前混合检索命中 78/78，MRR@5 为 0.9573 | 在这批 IT 问题上，当前实现召回多一题，首个相关文档的平均倒数排名更高。参考实现使用隔离 Chroma 集合和匹配的编码器，实验不含双方的生成或查询改写。[输入核验与运行方法](../tools/compare_reference_retrieval.py) · [逐题排名](../reports/diagnostic-matched-reference.json) |
| 同一台机器、本地 Qwen2.5-1.5B-Instruct Q4_K_M。两种策略使用相同候选、适用条件过滤和摘录格式。只改变宿主追问和是否允许模型补查 | 单轮与自适应依次为开发题 16/20、19/20，第二批题 7/12、10/12，最后留出题 3/6、3/6 | 前两批参与了迭代。最后六题里自适应正确追问一题、安全停止两题，同时漏答三道有依据题。三批自然首检中自适应实际补查零次，得分变化主要来自追问。[开发题](../reports/diagnostic-paragraph-diagnostic_contrast_v1.json) · [第二批](../reports/diagnostic-paragraph-diagnostic_transfer_v1.json) · [最后留出题](../reports/diagnostic-paragraph-diagnostic_paragraph_holdout.json) |
| 故意隐藏同一批 20 道开发题的首轮候选，保留真实的二次检索 | 单轮 8/20，自适应 9/20。模型两次发起补查，一次在 TCP 题找回可用答案，一次在 VPN 题转为追问 | 证明真实模型能走通恢复分支，也展示了大量未发起补查的情况。故障注入的发生率不能用作线上发生率。[完整轨迹](../reports/diagnostic-masked-recovery.json) |

生成评分使用预设动作、目标文档与答案锚词，同时回查 SQL 引用与原文偏移。因非法模型输出触发保守兜底会计失败，即便最终没有给错误指引。短段落更容易包含锚词，所以跨版本分数上升需要结合原文及逐题答复读。实验从原生混合首检的结果进入排障决策，跳过了聊天路由、服务层可选改写与重排。报告中的 P95 从收到首轮结果起计时，含实际发生的二次检索，不含首轮检索。

## 本地复现

### Top‑5 已经召回两块时，怎样核对两个子问题

联合选择得到两个有效相邻引用时直接交付。若明确的双问只选择了一块，或模型选择无效，且符合范围的同版本邻块已在结果中，服务会在已有原文内分别为两问挑选摘录。每个子问题都必须与自己选的摘录有独立的词项线索。无法区分两条证据时保留问题，由用户补充条件。这条补核最多增加两次模型调用。模型明确选择停止或发生超时时，保留原停止行为。哪些问题可以拆分、同义词能否对齐，都可能影响漏答率。[实现](../resolvedesk/diagnostic_retrieval.py#L131) · [补核后交付条件](../resolvedesk/diagnostic_retrieval.py#L369)

| 同一批 Top‑5 候选、相同初次选择 | 仅联合选择 | 按需补核 |
| --- | ---: | ---: |
| [四册开发题](../reports/guarded-joint-diagnostic_cross_chunk_v1.json) | 4/8 | 5/8 |
| [四册换问法](../reports/guarded-joint-diagnostic_cross_chunk_transfer.json) | 5/8 | 5/8 |
| [另两册手册](../reports/guarded-joint-diagnostic_new_manuals_v1.json) | 6/6 | 6/6 |
| [Windows 与 Linux 会议室](../reports/guarded-joint-diagnostic_meeting_rooms_v1.json) | 6/8 | 8/8 |
| [会议室换问法](../reports/guarded-joint-diagnostic_meeting_rooms_transfer.json) | 4/6 | 5/6 |
| [最后加入的证书轮换手册](../reports/guarded-joint-diagnostic_rotation_holdout.json) | 4/5 | 5/5 |

在 41 道合成题中，31 道实际请求了本地模型。配对程序交替安排两组顺序，完整请求相同时让另一组复用该题首次真实模型输出。两种策略按线上执行方式分别需要 31 和 51 次模型调用；10 题进入补核，没有追加数据库读窗。报告里的回放耗时不能估算部署延迟。

总分从 29/41 变为 34/41。只有 1 题新增了正确且完整的双事实答复，双事实答全从 10/16 变为 11/16。另外 4 题原来因为模型选择无效而兜底，补核后能明确判定手册缺项，员工看到的都是暂不提供处置。五套先前题集参与过开发或决策，最后的证书轮换 5 题预先定好，在最终保护条件写成后运行。此前无独立线索要求的版本会把两次选中同一句算作完成。[开发试验中漏掉的条件](../reports/paired-joint-diagnostic_meeting_rooms_transfer.json) · [当前端到端回归](../reports/guarded-joint-chat.xml)

复现最后一组用 `python -m tools.evaluate_diagnostic_contrast --port 18779 --compare-recalled-facets --cases evaluation/diagnostic_rotation_holdout.json --out reports/rotation-repeat.json`，使用下文的本地模型配置和新的输出文件名。若问题另存、复用旧手册，通过 `--manuals-from` 指定那套手册。

### 命中手册后怎样读上下文

在员工对话里点击知识引用，弹窗先显示命中的原文。如果同一节还有相邻片段，可以展开「查看上文」或「查看下文」，沿当前版本继续读。比如安装步骤在第 3 块，回滚条件在第 4 块，从这条引用就能找到限定条件。标题相同的独立章节有自己的阅读边界。

HTTP 接口为 `GET /knowledge/citations/{citation}/context`，默认在命中两侧各读一块，`radius=2` 时最多返回五块。专业 Agent 的 `read_knowledge_citation` 接受相同含义的 `context_radius` 参数。MCP 客户端可读取 `resolvedesk://knowledge/context/{citation}`。响应包括锚点、章节、版本、原文偏移、每块的引用及两侧是否还有正文。宿主只从收到的引用推导文档和版本，最后批量核实调用者此时仍可读的原文。若在两次读取之间撤回资料，本次读操作失败。[数据库实现](../resolvedesk/retrieval.py#L423) · [身份切换与跨版本用例](../tests/test_citation_context.py)

### 自动排障怎样发现半个答案

以模拟手册里的青禾同步为例。员工要知道开始观察时先记什么、什么条件算观察完毕。一个命中只记录「批次指纹」，同节下文才给出「连续三个周期均显示已对齐」。首检保留当前可见片段的邻接方向。若两块已经召回，决策器可以直接引用两块。若排名第一的适用片段缺少相邻原文，并且员工明确问了两个子问题，宿主按原引用读取同一版本的上下文，分别为两个问题核对摘录。每个子问题在窗口内用 BM25 排序，给本地或已配置模型至多六条原文供选择。两项都能找到依据才交付。每条引用保留原文的起止偏移。缺项时保守停止，模型选错句时仍可能输出不完整答复。

对于普通单问，模型也可以显式选择一次 `read_context`。该动作与补充检索共用一次额外读取预算。若读取前发生撤回，锚点失效，系统结束该轮并保留问题。明确询问某台设备的实际编号或现网配置值时，手册无法证明实时状态，宿主可要求用户提供脱敏观测值。询问怎样查看这些值仍可以参考手册。[决策入口](../resolvedesk/diagnostic_retrieval.py#L131) · [双问题证据选择](../resolvedesk/diagnostic_retrieval.py#L326) · [从实际 Agent 执行到两处原文偏移](../tests/test_agent_section_read.py)

### 同节阅读的配对评测

自动读窗的最终本地对照使用固定版本的 E5、PostgreSQL、Chroma 和本机 Qwen。两组使用完全相同的初始候选，以是否开放上下文读取为变量。表内为「禁用 → 启用」通过题数。双事实题必须交付两个不同引用，两处原文分别命中指定事实。脚本还会检查输出是否与当前 SQL 版本的正文偏移一致。

| 问题集合 | Top‑1 | Top‑5 | 启用时的实际读窗次数（Top‑1 / Top‑5） |
| --- | --- | --- | --- |
| 四册开发手册，8 题 | 4 → 5 | 3 → 4 | 4 / 0 |
| 同四册换问法，8 题，含一半可答一半缺实时值的问题 | 4 → 4 | 4 → 5 | 4 / 0 |
| 两册新模拟手册，6 题 | 4 → 5 | 4 → 4 | 2 / 0 |

默认 Top‑5 实验均未实际打开窗口，因此这些组间差异不能归因于多读了一段原文。新手册 Top‑1 的两个双事实题中，启用读窗答全一题，另一题仍只选到部分证据。普通正例通过不代表模型能稳定处理长手册。[开发题 Top‑1](../reports/section-final-diagnostic_cross_chunk_v1-top1.json) · [换问法 Top‑1](../reports/section-final-diagnostic_cross_chunk_transfer-top1.json) · [新册 Top‑1](../reports/section-final-diagnostic_new_manuals_v1-top1.json) · [新册 Top‑5](../reports/section-final-diagnostic_new_manuals_v1-top5.json)

复现新册对照可执行 `python -m tools.evaluate_diagnostic_contrast --port 18779 --compare-context --cases evaluation/diagnostic_new_manuals_v1.json --top-k 1 --out reports/new-manual-repeat.json`。把 `--top-k` 改为 5 并使用新文件名即可测试默认召回数量。正式报告以 `section-final-` 开头并记录实现、检索、评测程序的摘要，运行期间源码改变会中止出报告。早期 `section-read-local-`、`section-facets-` 和 `section-choice-` 是开发试验，不能与最终报告合并计算准确率。

### 同一小模型对提示措辞的敏感度

为区分资料遗漏与模型漏答，同主题问题配成对，例如「Windows 可以未经批准重置 WinHTTP 代理吗」与「公司的生产代理地址和端口是多少」。两题都能搜到 WinHTTP 手册。前者在原文有明确答案，后者缺少企业配置。逐题报告分别保留首检排名、通过适用性与证据信号的文档、最终动作和引用。在新编的 14 题里，现行提示通过 10 题，其中 4/6 道有依据题、4/6 道无依据题和 2/2 道追问。候选提示通过 8 题，六道有依据题全部漏答。产品保留现行提示。六题旧留出集同次对照为 4 比 3，20 道开发题为 20 比 14；相同模型在不同运行的个别结果发生变化，应优先看同次配对。[14 题原文与标注](../evaluation/diagnostic_evidence_pairs_v1.json) · [逐题证据](../reports/instruction-pair-diagnostic_evidence_pairs_v1.json)

可在下面的本地生成命令加上 `--compare-instructions evaluation/diagnostic_evidence_instruction.txt --cases evaluation/diagnostic_evidence_pairs_v1.json`，同时指定新的输出文件名。这时两组都采用相同的自适应策略并交替执行。批量核验只读本机模型，没有调用付费接口。

### 运行环境

#### 公开手册上的段落排名与章节阅读

对照使用公开数据手册搜索服务的 PM0056 解析文本和冻结的十道事实题。对端限制同一文档，本地把相同字节发布到隔离的 SQL 与 Chroma 集合，用 E5 + BM25 + RRF 返回五条。单条候选包含任一完整标注事实组才记命中。Yoma 的 Hit@1、Hit@5 均为 10/10，ResolveDesk 原索引分别为 8/10、9/10。给重复小标题补齐父标题后分别为 8/10、10/10，MRR@5 从 0.825 提至 0.870；对端为 1。翻页和生成均不计入这个指标。端到端成绩、全索引延迟与不同手册上的迁移效果需要另外取样。[题目](../evaluation/public_manual_pm0056.json) · [逐题结果](../reports/public-pm0056-section.json)

员工在知识引用中点击「阅读所在章节」，或专业工具传入 `section=true`，可用同一引用从节首开始分页。每页至多六块，续页仍受 SQL 发布状态、权限、版本及章节边界约束。MCP 提供 `resolvedesk://knowledge/sections/{citation}` 与带游标的续页资源。取整题首条是指令简介，阅读该章节第一页能补齐依据；WFE 题首条所在章节仍缺条件。重新运行同源对照可在仓库根目录执行 `python -m tools.compare_public_manual --reuse-peer reports/public-pm0056-peer.json --out reports/public-pm0056-repeat.json`。需要可访问公开手册和本地持久服务，新输出路径须不存在。[分页实现](../resolvedesk/manual_sections.py#L107) · [撤回与跨入口测试](../tests/test_manual_sections.py)

同册另外八道题在改动之后编写，问题和必要事实先于检索冻结。相同的本地 E5、Chroma、BM25 与原文片段上，关闭父标题得到 Hit@1 5/8，开启得到 6/8；对端为 7/8，三组 Hit@5 均为 8/8。复现时指定 `--suite evaluation/public_manual_pm0056_transfer.json --reuse-peer reports/public-pm0056-transfer-peer.json`，关闭父标题的对照加 `--flat-label-ablation`。父标题由导入流程写入索引，既有资料在下次重导时更新。[首组新版](../reports/public-pm0056-parent-index.json) · [新题关闭父标题](../reports/public-pm0056-transfer-flat.json) · [新题开启父标题](../reports/public-pm0056-transfer-parent-index.json)

#### 本机模型对照

使用项目固定的开发依赖，准备本地 E5、PostgreSQL 与 Chroma。真实生成实验单独启动带 OpenAI 兼容接口的本机 llama.cpp 服务，监听回环端口 18779，加载 Qwen/Qwen2.5-1.5B-Instruct-GGUF 的 Q4_K_M 文件，别名设为 `qwen-local`。模型文件 SHA-256 为 `6a1a2eb6d15622bf3c96857206351ba97e1af16c30d7a74ee38970e434e9407e`。程序使用温度 0 和固定种子 107。常规 pytest 继续用模拟客户端。

在仓库根目录运行以下命令。报告路径必须是新文件。每轮生成实验使用单独的随机 SQL schema 和向量集合，结束时只清理本次创建的这两个对象。

```powershell
python -m tools.evaluate_diagnostic_contrast --port 18779 --cases evaluation/diagnostic_paragraph_holdout.json --out reports/local-repeat.json
python -m tools.evaluate_diagnostic_contrast --port 18779 --mask-initial --out reports/local-recovery-repeat.json
```

大规模候选对齐另有 CPU 微基准。657,000 个合成 ID 下，48 题的 Top-5 均与原算法相同。此数只描述预生成语义候选与倒排词项的热排名阶段，首次读取 SQL 可见片段、构建快照、向量查询和模型推理需另外测量。[基准代码](../tools/benchmark_candidate_alignment.py) · [原始结果](../reports/diagnostic-candidate-alignment.json)

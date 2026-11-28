# 公开 IT 运维语料与 Agent 记忆评测

员工咨询的错误码常能直接命中，口语描述则可能和手册标题完全不同。这里分别测量全库找手册、给定候选后找相似问题，以及隔了几轮还能否沿用员工当前的设备信息。三项各有自己的分母。

## 中文全库检索

保留原有 26 篇 IT 手册与 78 道有目标文档的题，加入 Kubernetes 官方中文任务指南 188 篇和自编的 24 道集群运维题。除去目录页与复用片段，固定原始提交及每篇 Git 对象哈希。在读取评分前固定新增问法与预期文档，例如“容器能用 IP 连到数据库，但输入服务名一直提示解析失败”。每道正例仅标一个目标文档，其他同样有帮助的页面可能没有标签。原题集中另有两道无依据问题，保留排名记录，拒答能力需另测。[官方文档](https://kubernetes.io/zh-cn/docs/tasks/) · [语料清单](../evaluation/public_it_manuals_v1.json) · [新增题目](../evaluation/public_it_ops_queries_v1.json)

读取各页完整原始 Markdown，去掉翻译注释、页面元数据及 Hugo 模板标记，未展开远程引用。复用项目的章节切块、BM25、量化 multilingual-e5-small 与 RRF 实现。214 篇文档产生 3,064 个片段，每路取前 40 个，按排名归并到文档，记录前五篇。这里用精确向量相似度隔离排序效果。产品的 Chroma 近似索引、权限、补查、生成、引用核验分别有其他测试。[评分入口](../tools/evaluate_public_it.py) · [逐题前五名](../reports/public-it-chinese-v1.json)

| 102 道有标注题 | 前五命中 | MRR@5 | 其中 24 道新增运维题前五命中 |
| --- | ---: | ---: | ---: |
| BM25 | 95/102 | 0.887 | 18/24 |
| E5 | 84/102 | 0.729 | 20/24 |
| RRF | 96/102 | 0.835 | 21/24 |

Hit@5 问“前五篇里能否找到目标”。MRR@5 取第一个相关结果排名的倒数，前五无命中记零，再按题平均。混合排序在新增运维题上比词项召回多覆盖三题，但在整组合计上 BM25 更容易把正确手册放在前面。两项指标对应的阅读成本不同。

## AskUbuntu 人工标注的相似问题排序

使用 AskUbuntu 研究项目发布的英文 test.txt、原始候选与标注。200 个查询各有 20 个固定候选，共 3,834 个不同候选标题。186 个查询至少有一个标注相似项，其余 14 个按原数据说明从排序指标的分母剔除。使用标题作为输入，BM25 的词频统计基于候选标题并集，各题只能在自己已发布的 20 个候选内排序。没有训练或按测试集调整权重。中文全库实验与该实验的分数应分别解释。[数据集](https://github.com/taolei87/askubuntu/tree/4d0a9169ef0bfa4c93ff1aa9f25bc426a7fa559e) · [论文](https://arxiv.org/abs/1512.05726) · [逐题排名](../reports/public-it-askubuntu-v1.json)

| 186 道有正例题 | Hit@5 | MRR@5 |
| --- | ---: | ---: |
| 数据发布时的候选顺序 | 158/186 | 0.661 |
| ResolveDesk 的 BM25 | 160/186 | 0.646 |
| E5 | 167/186 | 0.708 |
| RRF | 164/186 | 0.691 |

Hit@5 衡量前五是否至少包含一个相似问题；报告中的 Recall@5 则衡量每个问题的全部标注相似项中找回多少。E5 在这组候选标题上排名最好。不能把这次评测描述成从十几万条帖子中完成全库检索。

## 多轮设备记忆

16 组合成对话共 49 轮，分别给出每轮说话人的预期操作系统，包括同租户不同员工、不同租户同名员工、转述同事设备、临时远程环境、纠正、撤销与重新声明。每组创建独立 SQLite 库，实际执行消息写入、记忆维护和上下文组装，核对当前画像。助手采用固定回复，本次不调用外部模型。逐轮通过 45/49，整段全部正确 13/16。漏掉“又用回 macOS”“这台其实跑的是 Ubuntu”和“重装后现在这台是 Ubuntu”的三个场景，其中一处错误延续到了下一轮。[对话与期望值](../evaluation/it_memory_dialogs_v1.json) · [逐轮结果](../reports/public-it-memory-v1.json)

完整工单业务另有演示版本的 DeepSeek Flash 历史验收，同一组 12 个场景的执行断言两轮各 12/12，含答复质量 Judge 分别 11/12、10/12。本次没有重跑这两轮。[历史验收](../docs/FINAL_POLISH_ACCEPTANCE.md)

## 复现

在仓库根目录、项目 Python 环境中执行，先按开发指南安装本地 E5。检索脚本从固定公开版本下载材料并验哈希，缓存于本机 `data/public-eval/`，不导入员工知识库。保留原报告，复现时选新输出路径。

```powershell
python -m tools.evaluate_public_it chinese --output reports/public-it-chinese-replay.json
python -m tools.evaluate_public_it askubuntu --output reports/public-it-askubuntu-replay.json
python -m tools.evaluate_it_memory_dialogs --output reports/public-it-memory-replay.json
```

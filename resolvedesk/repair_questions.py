"""Read-only service desk questions about a repair's recorded progress or lifecycle."""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass

CHOICE = "你想查本人维修单现在到了哪一步，还是了解维修状态的含义？请回复“查进度”或“解释规则”。"
NEED_ID = "请提供要查询的本人维修工单号（RD- 开头），我再核对实际进度。"
ID = re.compile(r"(?<![\w-])RD-[A-F0-9]{12}(?![A-Za-z0-9_-])", re.I | re.ASCII)
STAGE = re.compile(r"(?<![a-z_])(?:submitted|triaged|assigned|in_progress|resolved|closed|cancelled)(?![a-z_])|已提交|已分诊|已派单|处理中|待验收|已关闭|已解决|已取消", re.I)
REPAIR = re.compile(r"维修|报修|送修|修理单")
SAFETY = re.compile(r"冒烟|鼓包|起火|漏电|烫手|过热|泄[露漏]|外泄|勒索|被盗|生产中断|人工|紧急")
WRITE_VERB = r"(?:关闭|提交|确认|验收|取消|撤销|派单|创建|新建|重新打开|申请|报修|转派|改成|改为)"
ACTION = re.compile(r"(?:请|帮我|给我|替我|我要|我想|现在就|直接|顺便|同时|并且)\s*(?:把.{0,22})?"+WRITE_VERB+
                    r"|(?:把|将).{1,24}"+WRITE_VERB+r"|^"+WRITE_VERB+r".{0,12}(?:工单|维修单|报修单)")
MEANING = re.compile(r"什么意思|是什么(?:意思|含义)|指什么|意味着|代表|含义|区别|有什么不同|有何不同|差别|怎么理解|解释|等[于同]|相当于|是不是一回事|同一?个状态|满足什么条件|流程|有哪(?:些|几种)状态|状态.{0,5}有哪些")
PROGRESS = re.compile(r"进度|进展|到哪|哪一?步|哪.{0,2}阶段|当前状态|现在.{0,6}(?:状态|处理|修好|关单|关闭)|(?:查|看|核对).{0,18}(?:状态|修好|关闭)|修好了?吗")
PERSONAL = re.compile(r"我的?|本人|这[张个笔]|那[张个笔]|刚才|上次")
UNSURE = re.compile(r"状态|算.{0,3}(?:结束|完成|关单|关闭|修好)")
LABELS = {"submitted":"已提交","triaged":"已分诊","assigned":"已派单","in_progress":"处理中",
          "resolved":"待验收","closed":"已关闭","cancelled":"已取消"}


@dataclass(frozen=True)
class RepairQuestion:
    mode: str
    text: str


def classify(message, history=(), context=None):
    text=message.strip()
    if SAFETY.search(text) or ACTION.search(text) or re.search(r"同时|顺便|另外|并且|权限|席位|许可证",text):
        return None
    prior=list(history)
    if prior and prior[-1].get("role")=="user" and prior[-1].get("content")==message:
        prior.pop()
    previous=prior[-1].get("content","") if prior and prior[-1].get("role")=="assistant" else ""
    origin=prior[-2]["content"] if len(prior)>=2 and prior[-2].get("role")=="user" else ""
    if previous==CHOICE:
        reply=text.strip(" 。！？!?")
        positive="，".join(c for c in re.split(r"[，,。；;]",reply) if not re.match(r"^(?:我)?(?:不想|不需要|不要|不用|别|先不)",c.strip()))
        progress=bool(re.fullmatch(r"(?:选)?(?:前者|第一[项个种]|1)",positive) or
                      re.search(r"(?:查|看|核对|了解|想知道).{0,18}(?:进度|进展|哪一?步|到哪|当前状态|现在是什么状态)|^实际进度$",positive))
        meaning=bool(re.fullmatch(r"(?:选)?(?:后者|第二[项个种]|2)",positive) or
                     re.search(r"(?:解释|了解|知道|听听).{0,16}(?:规则|含义|区别|意思)|解释.{0,6}状态|状态.{0,8}(?:含义|区别|差别|不同|代表|什么意思)|^规则$",positive))
        if progress and not meaning:
            selected=text if ID.search(text) or "rd-" in text.lower() else origin+" "+text
            return RepairQuestion("progress",selected)
        if meaning and not progress:
            return RepairQuestion("meaning",origin)
        if progress and meaning:
            return RepairQuestion("clarify",origin)
    if (previous==CHOICE or previous.startswith(NEED_ID)) and ID.fullmatch(text):
        return RepairQuestion("progress",text)
    anchored=bool(REPAIR.search(text) or ("工单" in text and re.search(r"resolved|待验收",text,re.I)))
    stage=STAGE.search(text)
    if not anchored:
        pair=bool(re.search(r"\bresolved\b",text,re.I|re.ASCII) and re.search(r"\bclosed\b",text,re.I|re.ASCII))
        continuation=previous.startswith(("本人维修单 RD-","维修单 RD-")) or (context or {}).get("linked_repair")
        if not (pair or (continuation and (stage or PROGRESS.search(text) or MEANING.search(text) or UNSURE.search(text)))):
            return None
    if MEANING.search(text) and (stage or re.search(r"状态|阶段",text)):
        clauses=re.split(r"[，,。；;]|还想|也想",text)
        if any(PROGRESS.search(c) and not MEANING.search(c) for c in clauses):
            return RepairQuestion("clarify",text)
        return RepairQuestion("meaning",text)
    if stage and re.search(r"(?:是|就是|表示|就).{0,8}(?:关[闭单]|验收|结束).{0,4}[吗么？?]",text):
        # The user supplies a displayed state and asks what follows from it.
        if re.search(r"显示|进入|标为|变成|\bresolved\b",text,re.I|re.ASCII):
            return RepairQuestion("meaning",text)
    actual=bool(PROGRESS.search(text) or re.search(r"(?:查一下|查询|查看|查查|查).{0,12}(?:报修|维修)(?:工)?单|是什么状态|怎么样了|关(?:单|闭)?了吗",text))
    if "算" not in text and re.search(r"(?:处理完|修完|办完|结束)(?:了)?(?:吗|没)|(?:现在|目前)是什么情况",text):
        actual=True
    if stage and PERSONAL.search(text) and re.search(r"已经|是否|是不是|有没有",text[:stage.start()]):
        actual=True
    if actual or (ID.search(text) and (stage or "状态" in text)):
        if previous.startswith(("本人维修单 RD-","维修单 RD-")) and not ID.search(text) and not re.search(r"另|其他|换|所有",text):
            previous_id=ID.search(previous)
            if previous_id:
                text+=" "+previous_id[0]
        return RepairQuestion("progress",text)
    if PERSONAL.search(text) and (stage or UNSURE.search(text) or re.fullmatch(r"(?:我的|这张|那张)(?:设备)?(?:报修|维修)(?:工)?单[呢？?。]?",text)):
        if previous.startswith(("本人维修单 RD-","维修单 RD-")) and not re.search(r"另|其他|换",text) and not ID.search(text):
            previous_id=ID.search(previous)
            if previous_id:
                return RepairQuestion("progress",text+" "+previous_id[0])
        if (context or {}).get("linked_repair") and not stage:
            return RepairQuestion("progress",text)
        return RepairQuestion("clarify",text)
    return None


async def answer(question,principal,business,knowledge,linked_id=None):
    if question.mode=="clarify":
        return "awaiting_input",CHOICE,{}
    if question.mode=="meaning":
        # This is the published simulated policy used by the knowledge importer.
        found=await asyncio.to_thread(knowledge.search,principal,"维修处理流程 resolved 待验收 closed 已关闭",5,"bm25",document_id="devices")
        for item in found["items"]:
            meta=(item.get("publication") or {}).get("metadata",{})
            if ("维修处理流程" not in item["section"] or meta.get("material_type")!="simulated_policy"
                    or "device_service" not in meta.get("domains",[])):
                continue
            current=await asyncio.to_thread(knowledge.validate_citations,principal,[item["citation"]])
            cited=current.get(item["citation"])
            if not cited or any(item.get(k)!=v for k,v in cited.items()):
                continue
            paragraph=next((s for s in cited["content"].splitlines() if "resolved" in s and "closed" in s),None)
            if paragraph:
                asked={s.lower() for s in STAGE.findall(question.text)}
                if (asked & {"resolved","待验收"} and asked <= {"resolved","待验收","closed","已关闭"}
                        and "resolved（待验收）、closed（已关闭）" in paragraph
                        and "申请人负责验收" in paragraph):
                    return "completed",f"resolved 表示维修处理完成、等待申请人验收。验收通过后才进入 closed（已关闭）。 [{item['citation']}]",{"citations":[item["citation"]]}
                return "completed",f"依据已发布的维修流程，{paragraph} [{item['citation']}]",{"citations":[item["citation"]]}
        return "awaiting_input","当前可访问的已发布维修手册缺少可核实的状态说明，请联系支持人员核对当前流程。",{}
    ids=list(dict.fromkeys(s.upper() for s in ID.findall(question.text)))
    if re.search(r"同事|别人|其他人|他人|他[的那]|她[的那]",question.text) and not ids:
        return "awaiting_input","这里可以查询登录人本人的维修记录。"+NEED_ID,{}
    if len(ids)>1 or re.search(r"rd[-－_\s0-9]",ID.sub("",question.text),re.I):
        return "awaiting_input",NEED_ID,{}
    ticket_id=ids[0] if ids else linked_id
    personal=(principal.role!="support" or not ticket_id or
              bool(re.search(r"本人|我的|我(?:提交|申请|名下|那张|这张)",question.text)))
    rows=await asyncio.to_thread(business.repair_progress,principal,ticket_id,personal=personal)
    if not rows:
        return "awaiting_input",NEED_ID+" 当前没有找到可供你查询的匹配记录。",{}
    if len(rows)>1:
        return "awaiting_input",NEED_ID+" 可选工单包括 "+"、".join(r["ticket_id"] for r in rows)+"。",{}
    row=rows[0]
    stage=row["status"]
    prefix="本人维修单" if personal else "维修单"
    return "completed",f"{prefix} {row['ticket_id']} 当前为{LABELS.get(stage,stage)}（{stage}）。",{"ticket_id":row["ticket_id"],"status":stage}

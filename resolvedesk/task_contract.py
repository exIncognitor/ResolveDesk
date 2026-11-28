"""Literal request consent and server-owned workflow/fact-source decisions.

Intent fusion chooses expertise. It does not grant consent to create requests.
This small grammar records explicit request language and keeps it across omitted
slots; no model tool argument can change the resulting workflow.
"""
import re

WORKFLOWS={'access_request','device_repair','license_request'}
DRAFT_VIEW = re.compile(
    r'(?:请|麻烦)?(?:帮我)?(?:查看|展示|核对|显示|看一下)(?:一下)?(?:我|我的)?'
    r'(?:当前|现在|刚才|刚改好|这份|这个)?(?:的)?(?:申请草稿|维修草稿|权限草稿|席位草稿|草稿|申请)'
    r'(?:的)?(?:内容|信息|详情)?(?:[，,]\s*等我核对后再提交)?[。.!！]?')
CURRENT_CASE_STAGE = (
    r'(?:不要(?:再次|重复)?提交[，,]\s*)?(?:我)?(?:只想知道|想知道|想问|请问|请查(?:询)?|查看)?'
    r'(?:刚才|刚刚|当前|这份|这个|那张|我的|我提交的)?(?:的)?(?:申请|工单)'
    r'(?:现在|目前)?(?:是什么状态|状态如何|进度如何|到哪一步了|处于哪一步|进展如何)[。？?！!]?')
AFTER_CONFIRMATION = (
    r'(?:我)?(?:已经|刚刚|刚才|刚|已)?(?:点击|点|按)(?:了|过)?(?:确认|提交)(?:按钮)?(?:后|之后)?[，,。]\s*'
    r'(?:请问)?(?:现在|目前)?(?:是(?:不是|否))?(?:已经|已)?'
    r'(?:提交|受理|批准|审批通过|开通|分配|撤销|取消|完成|关闭)(?:了|成功)?(?:(?:吗|没有)[？?。]?|[？?])')
CASE_PROGRESS = re.compile(f"(?:{CURRENT_CASE_STAGE}|{AFTER_CONFIRMATION})")
REQUEST=re.compile(r'申请|报修|准备|提交|创建|开通')
QUESTION=re.compile(r'(?:怎么|如何|怎样|是否|能否|可以|需要|要不要|能不能|什么条件).{0,6}(?:申请|报修|提交|开通)|(?:申请|报修).{0,8}(?:流程|条件|要求|政策|手续)')
CONSULT=re.compile(r'(?:仅|只)(?:是|想)?(?:咨询|了解|解释|查询)|(?:不(?:要|用|需)?|别|先别|先不)[^，。；！？,.!?;]{0,5}(?:准备|创建|提交|申请|报修)')


def is_cancellation(message, *, pending_workflow=None):
    """Recognize an affirmative cancellation of the current request, not a negation.

    Possessives and demonstratives belong to the object, not a fixed list of
    entire utterances. Actual submitted cases still require the action API.
    """
    # An objectless imperative can refer back to the active workflow. Limit
    # its optional preamble to uncertainty about the requested information.
    if pending_workflow in WORKFLOWS and re.fullmatch(
        r'(?:(?:我|这个|时间|期限|天数)?(?:现在|目前|暂时|还)?(?:不确定|没想好|没定)[，,]\s*)?'
        r'(?:请|麻烦)?(?:帮我)?(?:先)?(?:取消|撤销|放弃)(?:吧|了)?[。！!.]?',
        message.strip(),
    ):
        return True
    text = message.strip()
    # A withdrawal followed by an explicit command can refer to the current
    # draft. Do not interpret a question, reported speech or a different
    # workflow as permission to clear it.
    withdrawal = re.fullmatch(
        r'我(?:决定|打算|现在|想好了[，,]?)?(?:不(?:再)?(?:修|报修|办理|申请|需要)(?:了)?|改变主意了)'
        r'[，,。；;]\s*([^，,。；;！？!?]+)[。！!.]?', text)
    if withdrawal and pending_workflow in WORKFLOWS:
        command = withdrawal[1].strip()
        target = request_workflow(command, "")
        if target in {None, pending_workflow}:
            text = command
    first = re.match(r'([^，。；！？,.!?;]+)([，。；！？,.!?;]?)', text)
    if not first or first[2] in {"?", "？"} or re.search(r'(?:不要|别|不想)(?:再)?(?:取消|撤销|放弃)', text):
        return False
    clause = first[1].strip()
    return bool(re.fullmatch(
        r'(?:(?:请|麻烦)(?:帮我)?|帮我|我想|我要)?\s*(?:取消|撤销|放弃)'
        r'(?:(?:我|之前|原来|刚才|本次|这次|这个|这份|那个|全部|当前|的|权限|维修|软件|席位|访问|报修|商业授权)\s*)*'
        r'(?:申请|草稿|任务|问题|处理)(?:吧|了)?',clause)
        or re.fullmatch(r'(?:先不处理|之前的全部取消)(?:了|吧)?',clause))


def request_workflow(message,domain):
    # The object of a request determines its workflow. A resource mentioned
    # only as its purpose must not turn a software request into a second task.
    clauses=re.split(r'[，。；！？,.;!?\n]',message)
    objects=[]
    for clause in clauses:
        purpose=re.search(r'用途\s*(?:是|为|[:：])\s*|用于|用来|目的是',clause)
        if purpose and not re.search(r'(?:并且?|同时|还要|另行|再)[^，。；]{0,6}(?:申请|准备|开通|报修)',clause[purpose.end():]):
            clause=clause[:purpose.start()]
        objects.append(clause)
    message='，'.join(objects)
    candidates=[]
    if re.search(r'权限|仓库|repo-|docs-',message,re.I):candidates.append('access_request')
    if re.search(r'报修|维修|修理|硬件|LT-',message,re.I):candidates.append('device_repair')
    if re.search(r'授权|席位|许可|Ultimate',message,re.I):candidates.append('license_request')
    if len(candidates)==1:return candidates[0]
    if len(candidates)>1:return 'ambiguous'
    return None


def update(previous,message,domain,turn_seq,*,reset=False,cancelled=False):
    previous=previous or {}
    if cancelled:return {'workflow':None,'consent':False,'source':'explicit_cancellation','turn_seq':turn_seq}
    consult=bool(CONSULT.search(message)) or bool(QUESTION.search(message) and not re.search(r'请(?:帮我)?(?:准备|提交|创建)|我要|我想|我需要|帮我申请',message))
    if consult:
        # Keeping a typed, unsubmitted request is useful when the user says
        # "先别准备草稿"; it never grants permission to prepare on this turn.
        explicit=bool(re.search(r'我要|我想|我需要|帮我',message))
        workflow=(request_workflow(message,domain) if explicit else None) or (previous.get('workflow') if not reset else None)
        return {'workflow':workflow,'consent':False,'source':'explicit_consultation','turn_seq':turn_seq}
    # Switching the draft's object invalidates old fields and approval. Carry
    # consent only for a direct edit of the same explicitly requested workflow.
    if (reset and previous.get('consent') and previous.get('workflow') in WORKFLOWS
            and re.match(r'^\s*(?:请)?(?:改成|改为|换成|更正为)\s*',message)
            and not re.search(r'[?？]|能否|是否|可以吗|的话|会不会',message)
            and request_workflow(message,domain)==previous['workflow']):
        return {'workflow':previous['workflow'],'consent':True,'source':'explicit_draft_revision','turn_seq':turn_seq}
    # A direct request for a named commercial seat can precede the verb 申请
    # by a turn. A question about needing a license is only a consultation.
    seat_request = re.match(r'^\s*(?:我需要|我要)\s*[A-Za-z][A-Za-z0-9 .+-]{1,64}\s*(?:的)?(?:商业)?席位',message)
    if seat_request and not re.search(r'[?？]|吗|是否|能否|政策|流程|条件|说明',message):
        return {'workflow':'license_request','consent':True,'source':'explicit_user_request','turn_seq':turn_seq}
    if REQUEST.search(message):
        workflow=request_workflow(message,domain)
        if workflow:return {'workflow':workflow,'consent':True,'source':'explicit_user_request','turn_seq':turn_seq}
        if previous.get('workflow') and not reset:return previous|{'consent':True}
        return {'workflow':None,'consent':True,'source':'explicit_generic_request','turn_seq':turn_seq}
    if not reset and previous:return previous
    return {'workflow':None,'consent':False,'source':'no_request_consent','turn_seq':turn_seq}


def facts(routing,contract):
    fine=routing.get('fine_intent')
    if routing.get('urgency')=='CRITICAL' or routing.get('intent')=='escalation':return 'handoff'
    if fine=='greeting':return 'greeting'
    if fine in {'ticket_status','asset_lookup'}:return 'business'
    if contract.get('workflow') and contract.get('consent'):return 'intake'
    return 'knowledge'


def missing_slots(contract,entities):
    keys={'access_request':('resource_id','access_level','duration_days'),'device_repair':('asset_id',),
          'license_request':('software','duration_days')}.get(contract.get('workflow'),())
    names={'resource_id':'资源 ID','access_level':'权限级别','duration_days':'使用天数','asset_id':'本人资产 ID','software':'商业软件产品与版本'}
    missing=[names[key] for key in keys if len(entities.get(key,[]))!=1]
    return missing

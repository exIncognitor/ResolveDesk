"""Source-bound personal desktop OS assertions used by both memory writers."""
import re


OS = re.compile(r"(?<![a-z0-9_])(?:Windows\s*(?:10|11)|Ubuntu(?:\s*\d+(?:\.\d+)*)?|macOS(?:\s*\d+(?:\.\d+)*)?)(?![a-z0-9_])", re.I)
PERSONAL = re.compile(r"(?:我(?:自己)?(?:的)?(?:工作电脑|电脑|系统|笔记本|工作机|本机)?|本机)(?:目前|现在|平时)?(?:上)?(?:的)?(?:用的(?:是)?|用|在用|装的是|装了|使用的是|使用|是|换成了?|改用)\s*$")
SCOPED = re.compile(r"同事|别人|临时|暂时|远程|服务器|虚拟机|曾经|之前|以前|如果|假如|是不是|是否|不是|不用|不再|还是|吗|[?？]")


OWNER = r"(?:我(?:自己)?(?:的)?(?:工作电脑|电脑|系统|工作机|笔记本)?|本机)"
CHANGE = re.compile(OWNER + r"(?:现在|已经)?从\s*" + OS.pattern + r"\s*(?:换成|切换到|改用|迁移到)了?\s*(?P<new>" + OS.pattern + r")", re.I)
REVOKE = re.compile(OWNER + r"(?:现在|已经)?(?:不再(?:使用|用)|不用|停用)\s*(?P<old>" + OS.pattern + r")", re.I)
CONDITIONAL = re.compile(r"同事|别人|临时|暂时|远程|服务器|虚拟机|曾经|以前|如果|假如|打算|计划|准备|可能|是否|是不是|还是|吗|[?？]")
CORRECTION_CUE = re.compile(r"(?:^|[。！!\n])\s*(?:说错了|(?:我(?:的电脑)?|昨天)?重装了)[，,]\s*$")
CORRECTED_DEVICE = re.compile(r"^\s*(?:我这台|我的电脑|现在这台)(?:其实)?(?:跑的是|是)\s*$")
REASSERT = re.compile(r"我(?:现在)?又用回(?:了)?\s*$")


def os_key(value):
    return re.sub(r"\s+", "", value.casefold())


def personal_os(text, seq):
    fact = None
    # A correction can omit “我的电脑” in the next clause. Bind the cue to
    # that single sentence and exclude reported speech and remote machines.
    for fragment in re.finditer(r"[^，,。；;！!\n]+", text):
        clause = fragment.group()
        if CONDITIONAL.search(clause):
            continue
        change, revoke = CHANGE.search(clause), REVOKE.search(clause)
        matches = list(OS.finditer(clause))
        if change and len(matches) == 2:
            quote, value, operation = change[0], change["new"], "set"
        elif revoke and len(matches) == 1:
            quote, value, operation = revoke[0], revoke["old"], "revoke"
        elif len(matches) == 1 and not SCOPED.search(clause):
            match = matches[0]
            prefix = clause[:match.start()].rstrip()
            subject = PERSONAL.search(prefix) or REASSERT.search(prefix)
            if not subject and CORRECTION_CUE.search(text[:fragment.start()]):
                subject = CORRECTED_DEVICE.fullmatch(prefix)
            if not subject:
                continue
            quote, value, operation = clause[subject.start():match.end()], match[0], "set"
        else:
            continue
        fact = {"category":"environment", "field":"os", "value":value,
                "source_seq":seq, "quote":quote, "operation":operation}
    return fact

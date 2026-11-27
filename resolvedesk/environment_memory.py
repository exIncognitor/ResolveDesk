"""Source-bound personal desktop OS assertions used by both memory writers."""
import re


OS = re.compile(r"(?<![a-z0-9_])(?:Windows\s*(?:10|11)|Ubuntu(?:\s*\d+(?:\.\d+)*)?|macOS(?:\s*\d+(?:\.\d+)*)?)(?![a-z0-9_])", re.I)
PERSONAL = re.compile(r"(?:我(?:自己)?(?:的)?(?:工作电脑|电脑|系统|笔记本|工作机|本机)?|本机)(?:目前|现在|平时)?(?:上)?(?:的)?(?:用的(?:是)?|用|在用|装的是|装了|使用的是|使用|是|换成了?|改用)\s*$")
SCOPED = re.compile(r"同事|别人|临时|暂时|远程|服务器|虚拟机|曾经|之前|以前|如果|假如|是不是|是否|不是|不用|不再|还是|吗|[?？]")


OWNER = r"(?:我(?:自己)?(?:的)?(?:工作电脑|电脑|系统|工作机|笔记本)?|本机)"
CHANGE = re.compile(OWNER + r"(?:现在|已经)?从\s*" + OS.pattern + r"\s*(?:换成|切换到|改用|迁移到)了?\s*(?P<new>" + OS.pattern + r")", re.I)
REVOKE = re.compile(OWNER + r"(?:现在|已经)?(?:不再(?:使用|用)|不用|停用)\s*(?P<old>" + OS.pattern + r")", re.I)
CONDITIONAL = re.compile(r"同事|别人|临时|暂时|远程|服务器|虚拟机|曾经|以前|如果|假如|打算|计划|准备|可能|是否|是不是|还是|吗|[?？]")


def os_key(value):
    return re.sub(r"\s+", "", value.casefold())


def personal_os(text, seq):
    fact = None
    for clause in re.split(r"[，,。；;！!\n]", text):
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
            subject = PERSONAL.search(clause[:match.start()].rstrip())
            if not subject:
                continue
            quote, value, operation = clause[subject.start():match.end()], match[0], "set"
        else:
            continue
        fact = {"category":"environment", "field":"os", "value":value,
                "source_seq":seq, "quote":quote, "operation":operation}
    return fact

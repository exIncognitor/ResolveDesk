"""Source-bound personal desktop OS assertions used by both memory writers."""
import re


OS = re.compile(r"(?<![a-z0-9_])(?:Windows\s*(?:10|11)|Ubuntu(?:\s*\d+(?:\.\d+)*)?|macOS(?:\s*\d+(?:\.\d+)*)?)(?![a-z0-9_])", re.I)
PERSONAL = re.compile(r"(?:我(?:自己)?(?:的)?(?:电脑|系统|笔记本|工作机|本机)?|本机)(?:目前|现在|平时)?(?:上)?(?:的)?(?:用的(?:是)?|用|在用|装的是|装了|使用的是|使用|是|换成了?|改用)\s*$")
SCOPED = re.compile(r"同事|别人|临时|暂时|远程|服务器|虚拟机|曾经|之前|以前|如果|假如|是不是|是否|不是|不用|不再|还是|吗|[?？]")


def personal_os(text, seq):
    fact = None
    for clause in re.split(r"[，,。；;！!\n]", text):
        if SCOPED.search(clause):
            continue
        matches = list(OS.finditer(clause))
        if len(matches) != 1:
            continue
        match = matches[0]
        subject = PERSONAL.search(clause[:match.start()].rstrip())
        if subject:
            fact = {"category":"environment","field":"os","value":match[0],
                    "source_seq":seq,"quote":clause[subject.start():match.end()]}
    return fact

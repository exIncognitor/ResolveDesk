"""Source-bound personal environment assertions used by both memory writers."""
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


ENVIRONMENT = {
    "ide": re.compile(r"(?<![\w.])(?:Visual\s+Studio\s+Code|VS\s*Code|IntelliJ(?:\s+IDEA)?|PyCharm|Eclipse|Visual\s+Studio|Android\s+Studio|WebStorm|GoLand|(?:JetBrains\s+)?Rider|Neovim|Vim|Cursor|Emacs|Sublime\s+Text)(?![a-z0-9_])", re.I | re.ASCII),
    "runtime": re.compile(r"(?<![a-z0-9_])(?P<family>Node(?:\.js)?|JDK|JRE|OpenJDK|Java|Python|CPython|\.NET|Ruby|PHP|Go)(?:\s*(?:v|版本)?\s*(?P<version>\d+(?:\.\d+){0,3}(?:u\d+)?))?(?![a-z0-9_])", re.I),
    "language": re.compile(r"(?<![a-z0-9_])(?:JavaScript|TypeScript|Python|Java|Kotlin|C\+\+|C#|C|Rust|Golang|Go|Ruby|PHP|Swift|Scala|Dart|Lua|Perl|R|SQL|JS|TS)(?![a-z0-9_+#.])", re.I),
}
ENVIRONMENT_FIELDS = ("os", *ENVIRONMENT)

_CLAUSE = re.compile(r"(?:[^.，,。；;！？!?\n]|\.(?!\s|$))+")
_SENTENCE_END = re.compile(r"[.。；;！？!?\n]")
_SELF = r"(?:我(?:自己|本人)?(?:的)?(?:开发电脑|工作电脑|电脑|本机|开发环境)?|本人|本机|I|my)"
_TIME = r"(?:(?:现在|目前|平时|平常|一直|长期|已经|日常|通常|主要|经常|常|其实|实际(?:上)?|又|重新|继续)\s*)*"
_LABEL = r"(?:IDE|(?:代码)?编辑器|开发工具|编程语言|开发语言|语言|运行时|运行环境|runtime)"
_AFFIRM = r"(?:换成|改用|改为|切换到|迁移到|用回|更喜欢|偏好|在用|使用|用|选用|是|装了|(?:prefer|use|is|switched\s+to)\b)"
_NEGATE = r"(?:使用的不是|用的不是|不再\s*(?:使用|用|喜欢)|没有\s*(?:使用|用)|不\s*(?:使用|用|喜欢|是)|停用|(?:no\s+longer\s+use|do\s+not\s+use|don't\s+use)\b)"
_ERASE = r"(?:忘掉|撤回|删除|删掉|别记|取消记录|不要(?:再)?记(?:住)?)"
_LABEL_LINK = r"(?:用的是|使用的是|是|为|is\b|[:：])?"
_OWNER_PREFIX = re.compile(rf"^\s*(?:更正[：:]\s*)?{_TIME}{_SELF}\s*{_TIME}(?:(?:的\s*)?(?P<label>{_LABEL})\s*)?(?P<verb>{_NEGATE}|{_AFFIRM})\s*(?:的)?\s*(?:是)?\s*(?:了)?\s*", re.I)
_OWNER_LABEL = re.compile(rf"^\s*{_SELF}\s*{_TIME}(?:的\s*)?(?P<label>{_LABEL})\s*{_LABEL_LINK}\s*", re.I)
_POST_LABEL = re.compile(rf"(?P<label>{_LABEL})\s*(?:(?P<neg>不是|不使用|不用)|{_LABEL_LINK})\s*", re.I)
_REPLACE = re.compile(rf"^\s*{_TIME}{_SELF}\s*{_TIME}(?:(?P<label>{_LABEL})\s*)?从\s*(?P<old>.+?)\s*(?:换成|改用|改为|切换到|迁移到)\s*了?\s*", re.I)
_FORGET = re.compile(rf"^\s*(?:(?:请|帮我)\s*)?{_ERASE}\s*(?:(?:我|本人)(?:之前|以前|原来)?(?:使用|用|喜欢))?\s*", re.I)
_CONTINUE = re.compile(rf"^\s*(?:而是(?:使用|用)?|实际(?:上)?(?:用的是|是)|改用|改成|更正为)\s*(?:(?P<label>{_LABEL})\s*{_LABEL_LINK}\s*)?", re.I)
_CORRECTION = re.compile(r"^\s*(?:更正|说错了|纠正一下)\s*[:：]?\s*$")
_CONDITION = re.compile(r"^\s*(?:如果|假如|要是|(?:only\s+)?if\b)", re.I)
_REPORTED = re.compile(r"^\s*(?:同事|客户|朋友|同学|团队).{0,20}(?:说|表示|反馈|告诉|问|写)")
_SCOPE = re.compile(r"非本人|别人的|同事|客户|朋友|同学|他们|他人|团队|(?:\b(?:coworker|colleague|team|someone)\b)|临时|暂时|这次|本次|偶尔|一次性|先用|远程|服务器|虚拟机|曾经|之前|以前|上次|如果|假如|要是|即使|虽然|是否|是不是|打算|计划|准备|可能|考虑|想用|要不要|(?:\b(?:if|maybe|temporarily|used\s+to)\b)|吗|么$", re.I)
_LIST_SEPARATOR = re.compile(r"\s*(?:、|和|与|及|以及|/|\band\b)\s*", re.I)
_TAIL_NEGATIVE = re.compile(r"\s*(?:我没(?:有)?(?:在)?用|我不(?:再)?(?:使用|用)|仅(?:作为|作)示例)")
_PREFERENCE = re.compile(rf"^\s*(?:(?P<owner>{_SELF})\s*{_TIME})?(?:更)?(?:偏好|喜欢|习惯|倾向于?|prefer\b)\s*[:：]?\s*", re.I)
_PREFERENCE_NEGATIVE = re.compile(r"不希望|不需要|不要|不喜欢|不偏好|不习惯|别|取消|撤回|^不|^没")


def environment_key(field, value):
    key = os_key(value)
    if field == "ide":
        return {"visualstudiocode": "vscode", "intellijidea": "intellij", "jetbrainsrider": "rider"}.get(key, key)
    if field == "language":
        return {"js": "javascript", "ts": "typescript", "golang": "go"}.get(key, key)
    if field == "runtime" and (match := ENVIRONMENT[field].fullmatch(value.strip())):
        family = match["family"].casefold()
        family = {"node.js": "node", "java": "jdk"}.get(family, family)
        return family + (match["version"] or "").casefold()
    return key


def revocation_keys(field, value):
    """An unversioned runtime withdrawal also covers versions of that family."""
    key = environment_key(field, value)
    if field == "runtime" and (match := ENVIRONMENT[field].fullmatch(value.strip())) and match["version"]:
        return key, environment_key(field, match["family"])
    return (key,)


def _field(label):
    if not label:
        return None
    if re.fullmatch(r"IDE|(?:代码)?编辑器|开发工具", label, re.I):
        return "ide"
    return "runtime" if re.fullmatch(r"运行时|运行环境|runtime", label, re.I) else "language"


def _member(text, field):
    matches = {name: pattern.match(text) for name, pattern in ENVIRONMENT.items() if not field or field == name}
    if not field and matches["runtime"] and matches["language"] and not re.search(r"\d", matches["runtime"][0]):
        matches.pop("runtime")
    return max(((name, match[0]) for name, match in matches.items() if match), key=lambda pair: len(pair[1]), default=None)


def _members(clause, start, field):
    """Parse only contiguous subjects of the assertion, before unrelated context."""
    while match := _member(clause[start:], field):
        name, value = match
        end = start + len(value)
        if _TAIL_NEGATIVE.match(clause[end:]):
            break
        yield name, value, end
        delimiter = _LIST_SEPARATOR.match(clause, end)
        if not delimiter:
            break
        start = delimiter.end()


def personal_environment(text, seq):
    """Return explicit set/revoke operations for IDEs, languages and runtimes."""
    facts = {}
    prior_end, continuation, conditional = 0, False, False
    for fragment in _CLAUSE.finditer(text):
        clause = fragment[0]
        new_sentence = bool(_SENTENCE_END.search(text[prior_end:fragment.start()]))
        before = continuation and not new_sentence
        prior_end, continuation = fragment.end(), False
        conditional = (conditional and not new_sentence) or bool(_CONDITION.match(clause) or _REPORTED.match(clause))
        if conditional:
            continue
        if _CORRECTION.fullmatch(clause):
            continuation = True
            continue
        owner = _OWNER_PREFIX.match(clause)
        replace = _REPLACE.match(clause)
        forget = _FORGET.match(clause)
        scoped = clause if not forget else clause[forget.end():]
        tail = text[fragment.end():fragment.end() + 1]
        if tail in ("?", "？") or _SCOPE.search(scoped):
            continue
        assertion = replace or owner or _OWNER_LABEL.match(clause) or forget or (before and _CONTINUE.match(clause))
        if not assertion or clause[assertion.end():].startswith(("不是", "不用", "不使用")):
            continue
        continuation = True
        field = _field(assertion.groupdict().get("label"))
        verb = assertion.groupdict().get("verb") or ""
        operation = "revoke" if forget or re.fullmatch(_NEGATE, verb, re.I) else "set"
        start = assertion.end()
        if not field and (post_label := _POST_LABEL.match(clause, start)):
            field, start = _field(post_label["label"]), post_label.end()
            if post_label["neg"]:
                operation = "revoke"
        # OS remains separately parsed. It may introduce a list of other tools.
        os_match = OS.match(clause, start) if not field else None
        if os_match and (delimiter := _LIST_SEPARATOR.match(clause, os_match.end())):
            start = delimiter.end()
        for name, value, end in _members(clause, start, field):
            quote = clause[:end].strip()
            if len(quote) > 240 or "[REDACTED]" in quote or (replace and not ENVIRONMENT[name].fullmatch(replace["old"])):
                continue
            key = environment_key(name, value)
            if operation == "set":
                facts = {k: fact for k, fact in facts.items() if k[0] != name or fact["operation"] != "set"}
            facts[name, key] = {"category": "environment", "field": name, "value": value, "source_seq": seq,
                                "quote": quote, "operation": operation}
    return list(facts.values())


def personal_preference(text, quote, value):
    """Validate a suggested response/workflow preference against its own clause."""
    previous = ""
    for fragment in _CLAUSE.finditer(text):
        clause = fragment[0]
        cue = _PREFERENCE.match(clause)
        owned = bool(cue and (cue["owner"] or not previous or _OWNER_PREFIX.match(previous) or _OWNER_LABEL.match(previous)))
        previous = clause
        if not owned or quote not in clause or value not in clause[cue.end():]:
            continue
        if _SCOPE.search(clause) or _PREFERENCE_NEGATIVE.search(clause[cue.end():]) or text[fragment.end():fragment.end() + 1] in ("?", "？"):
            continue
        # A model cannot bypass environment revocation by relabeling an IDE or runtime.
        if not any(pattern.search(value) for pattern in (OS, *ENVIRONMENT.values())):
            return clause.strip() if len(clause.strip()) <= 240 and "[REDACTED]" not in clause else None
    return None

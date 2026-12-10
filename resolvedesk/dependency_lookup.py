"""Bounded join between two published technical references for owner lookups."""
import re


OWNER_QUESTION = re.compile(r"(?:谁|哪个(?:组|团队|部门)|哪支团队).{0,6}(?:维护|负责|值班)|(?:维护|负责|值班)(?:团队|小组|部门|人)?(?:是|为)?(?:谁|哪)")
IDENTIFIER = r"[A-Za-z][A-Za-z0-9_.-]{1,63}"
DEPENDENCY = re.compile(rf"(?P<app>[\w.-]{{2,64}}?)\s*(?:依赖|使用)(?:的)?(?:组件|网关|服务)?[：:\s]+(?P<key>{IDENTIFIER})[。.]?",re.I)
OWNER = re.compile(rf"(?P<key>{IDENTIFIER})\s*(?:的)?(?:维护|值班|负责)(?:团队|小组|部门)\s*[：:]\s*(?P<team>[\w -]{{2,64}})[。.]?",re.I)


def facts(rows, pattern, eligible):
    for row in rows:
        if row.get("publication",{}).get("metadata",{}).get("material_type")!="technical_reference" or not eligible(row):
            continue
        for line in re.finditer(r"[^\r\n]+",row["content"]):
            stripped=line[0].strip()
            match=pattern.fullmatch(stripped)
            if match:
                offset=row["start"]+line.start()+line[0].index(stripped)
                yield match,row|{"diagnostic_span":{"start":offset,"end":offset+len(stripped)}},stripped


async def lookup_owner(query, initial, search, verify, eligible, no_evidence):
    if not OWNER_QUESTION.search(query) or not re.search(r"依赖|使用的(?:网关|组件|服务)",query):
        return None
    def mentioned(app):
        # The app must be the affirmative subject of the dependency clause.
        # A suffix of a longer Chinese product name is not an entity match.
        return re.search(r"(?:^|[，,。\s]|请问|想知道|查一下)"+re.escape(app)+
                         r"\s*(?:所)?(?:依赖|使用)的?",query,re.I)
    links=[f for f in facts(initial,DEPENDENCY,eligible) if mentioned(f[0]["app"])]
    stop=lambda reason:("awaiting_input",no_evidence,[],["dependency_lookup",reason])
    if not links:
        return stop("missing_dependency")
    if len({(m["app"].casefold(),m["key"].casefold()) for m,_,_ in links})!=1:
        return stop("ambiguous_dependency")
    link,anchor,premise=links[0]
    def owners(rows):
        return [f for f in facts(rows,OWNER,eligible) if f[0]["key"].casefold()==link["key"].casefold()
                and f[1]["document_id"]!=anchor["document_id"]]
    found=owners(initial)
    steps=["dependency_lookup"]
    if not found:
        steps.append("search_by_dependency")
        result=await search(link["key"]+" 维护团队 值班小组")
        if result.get("degraded"):
            return "awaiting_input",no_evidence,[],steps+["unavailable"]
        found=owners(result["items"])
    if len({m["team"].strip().casefold() for m,_,_ in found})!=1:
        return "awaiting_input",no_evidence,[],steps+["missing_or_conflicting_owner"]
    _,target,conclusion=found[0]
    if not await verify([anchor,target]):
        return "awaiting_input",no_evidence,[],steps+["source_changed"]
    return ("completed",f"{premise} [{anchor['citation']}]\n\n{conclusion} [{target['citation']}]",
            [anchor,target],steps+["answer"])

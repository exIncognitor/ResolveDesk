"""Literal fact witnesses for a frozen diagnostic evaluation. Offsets are chunk-local."""
import hashlib
import re


CITATIONS = re.compile(r'(?:\[C-[a-f0-9]{24}\](?:[ \t]*))+')


def local_claims(answer):
    """Attach adjacent citation groups to the immediately preceding claim, within a paragraph."""
    claims = []
    for paragraph in re.split(r'\n\s*\n', answer):
        end = 0
        for group in CITATIONS.finditer(paragraph):
            claims.append((paragraph[end:group.start()].strip(), set(re.findall(r'C-[a-f0-9]{24}', group[0]))))
            end = group.end()
    return claims


def witnesses(sources, rows):
    result = []
    for row in rows:
        for source in sources:
            start = row['content'].find(source['excerpt'])
            if source['document_id'] == row['document_id'] and start >= 0:
                result.append({'document_id':row['document_id'], 'citation':row['citation'],
                               'start':start,'end':start+len(source['excerpt']),
                               'chunk_sha256':hashlib.sha256(row['content'].encode()).hexdigest()})
    return result


def measure_facts(facts, answer, retrieved, cited):
    claims = local_claims(answer)
    results = []
    for fact in facts:
        terms = [term.casefold() for term in fact['answer_terms']]
        candidates = witnesses(fact['sources'], retrieved)
        citations = witnesses(fact['sources'], cited)
        ids = {w['citation'] for w in citations}
        # Alternative surface forms are annotated in advance. A keyword anywhere
        # in the answer plus an unrelated citation elsewhere cannot pass.
        grounded = any(refs & ids and any(t in claim.casefold() for t in terms) for claim, refs in claims)
        results.append(dict(id=fact['id'],retrieved=candidates,cited=citations,
                            mentioned=any(t in answer.casefold() for t in terms), grounded=grounded))
    return results

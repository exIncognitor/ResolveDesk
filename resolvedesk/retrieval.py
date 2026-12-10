"""SQL-authorized BM25 + Chroma HNSW, RRF and durable index projection.

Linear vectors are retained only for explicit offline fixtures. Service mode
uses Chroma, prefilters metadata and checks current SQL authorization/version.
"""
from __future__ import annotations

from collections import Counter
from functools import cached_property
import hashlib
import json
import math
from pathlib import Path
import re
import threading
import time
import uuid
from resolvedesk.section_directory import explicit_code, lookup_definition
from resolvedesk.store import encode
from resolvedesk.manual_sections import qualify_flat_sections, chapter_ends
from resolvedesk.knowledge_figures import prepare_figures, attach_descriptors
from resolvedesk.knowledge_governance import KnowledgeGovernance,KnowledgeMetadata,readable,clock_sql


class LocalEmbedding:
    model_id = "Xenova/multilingual-e5-small"
    revision = "761b726dd34fb83930e26aab4e9ac3899aa1fa78"

    def __init__(self, model_dir):
        import onnxruntime as ort
        from tokenizers import Tokenizer
        model_dir = Path(model_dir)
        self.tokenizer = Tokenizer.from_file(str(model_dir / "tokenizer.json"))
        self.tokenizer.enable_truncation(max_length=512)
        self.tokenizer.enable_padding()
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        self.session = ort.InferenceSession(str(model_dir / "model_quantized.onnx"), options,
                                           providers=["CPUExecutionProvider"])
        self.identity = self.model_id + "@" + self.revision

    def embed(self, texts, query=False):
        import numpy as np
        result = []
        for start in range(0, len(texts), 8):
            batch = self.tokenizer.encode_batch([("query: " if query else "passage: ") + t for t in texts[start:start+8]])
            ids = np.asarray([e.ids for e in batch], dtype=np.int64)
            mask = np.asarray([e.attention_mask for e in batch], dtype=np.int64)
            available = {"input_ids": ids, "attention_mask": mask, "token_type_ids": np.zeros_like(ids)}
            outputs = self.session.run(None, {i.name: available[i.name] for i in self.session.get_inputs()})
            hidden = outputs[0]
            if hidden.ndim != 3:
                raise ValueError("Unexpected embedding model output")
            pooled = (hidden * mask[:, :, None]).sum(axis=1) / np.maximum(mask.sum(axis=1)[:, None], 1)
            pooled /= np.maximum(np.linalg.norm(pooled, axis=1, keepdims=True), 1e-12)
            result.extend(pooled.tolist())
        return result


def download_embedding(model_dir):
    """Explicit setup operation; serving never silently downloads a model."""
    from huggingface_hub import hf_hub_download
    model_dir = Path(model_dir)
    model_dir.mkdir(parents=True, exist_ok=True)
    for name in ("tokenizer.json", "onnx/model_quantized.onnx"):
        target = model_dir / Path(name).name
        if target.exists():
            continue
        cached = hf_hub_download(LocalEmbedding.model_id, name, revision=LocalEmbedding.revision)
        # Only initial creation, never overwrite a local model file.
        with Path(cached).open("rb") as source, target.open("xb") as dest:
            import shutil
            shutil.copyfileobj(source, dest)


def markdown_chunks(text, size=700):
    """Contiguous source spans, heading paths, paragraph/fence-aware boundaries."""
    blocks, headings, offset, start, section, in_code = [], [], 0, 0, "", False
    for line in text.splitlines(keepends=True):
        heading = re.match(r"^(#{1,6})\s+(.+?)\s*$", line) if not in_code else None
        if heading:
            if offset > start:
                blocks.append((start, offset, section))
            level = len(heading[1])
            headings = [(n, h) for n, h in headings if n < level] + [(level, heading[2])]
            section, start = " / ".join(h for _, h in headings), offset
        if line.lstrip().startswith(("```", "~~~")):
            in_code = not in_code
        offset += len(line)
        if not line.strip() and not in_code and offset-start >= size//2:
            blocks.append((start, offset, section))
            start = offset
    if offset > start:
        blocks.append((start, offset, section))
    chunks = []
    for begin, end, section in blocks:
        while begin < end:
            stop = min(begin+size, end)
            if stop < end:
                boundary = text.rfind("\n", begin+size//2, stop)
                if boundary >= 0:
                    stop = boundary+1
            if text[begin:stop].strip():
                chunks.append({"content": text[begin:stop], "start": begin, "end": stop, "section": section})
            begin = stop
    return qualify_flat_sections(chunks)


def terms(text):
    text = text.lower()
    words = re.findall(r"[a-z0-9_]+(?:[-.][a-z0-9_]+)*", text)
    for group in re.findall(r"[\u3400-\u9fff]+", text):
        words.extend(group)
        words.extend(group[i:i+2] for i in range(len(group)-1))
    return words


class BM25Index:
    """Same tokenizer/formula/order as bm25, with reusable term postings."""
    def __init__(self,documents):
        self.lengths=[];self.postings={}
        for index,document in enumerate(documents):
            tokens=Counter(terms(document));self.lengths.append(sum(tokens.values()))
            for term,frequency in tokens.items():self.postings.setdefault(term,[]).append((index,frequency))
        self.average=sum(self.lengths)/len(self.lengths) or 1 if self.lengths else 1

    def scores(self,query):
        sparse=self.matching_scores(query)
        return [sparse.get(i,0.) for i in range(len(self.lengths))]

    def matching_scores(self,query):
        scores=Counter()
        for term in set(terms(query)):
            postings=self.postings.get(term,())
            idf=math.log(1+(len(self.lengths)-len(postings)+.5)/(len(postings)+.5))
            for index,frequency in postings:
                scores[index]+=idf*frequency*2.2/(frequency+1.2*(.25+.75*self.lengths[index]/self.average))
        return scores


def bm25(query, documents):return BM25Index(documents).scores(query)


def evidence_sufficient(query,items):
    """Development-calibrated retrieval signal, not a factual-answer guarantee."""
    anchors={t for t in terms(query) if len(t)>=2}
    for item in items:
        common=anchors & set(terms(item['title']+'\n'+item['section']+'\n'+item['content']))
        cosine=item.get('cosine')
        if common and cosine is not None and cosine>=.86:return True
        if cosine is None and len(common)>=3 and (item.get('bm25') or 0)>=3:return True
    return False


def rrf(rankings, k=60):
    scores = Counter()
    for ranking in rankings:
        for rank, item in enumerate(dict.fromkeys(ranking), 1):
            scores[item] += 1/(k+rank)
    return sorted(scores, key=lambda i: (-scores[i], i)), scores


# Public IT paired evaluation: favor the top of each channel for broad searches.
# This constant controls rank decay, not the number of returned results.
BROAD_HYBRID_RRF_K = 1


class HybridKnowledge:
    def __init__(self, store, embedding=None, vector_index=None):
        self.store, self.embedding, self.vector_index = store, embedding, vector_index
        self.lexical_cache={};self.lexical_lock=threading.Lock()
        if store.backend == "postgresql" and embedding and vector_index is None:
            raise ValueError("Service semantic retrieval requires a Chroma index")
        with store.database.schema_transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS chunks(
                id TEXT PRIMARY KEY, tenant TEXT NOT NULL, owner TEXT NOT NULL,
                visibility TEXT NOT NULL, document_id TEXT NOT NULL, title TEXT NOT NULL,
                version TEXT NOT NULL, section TEXT NOT NULL, start INTEGER NOT NULL,
                "end" INTEGER NOT NULL, content TEXT NOT NULL, vector TEXT, embedding TEXT,
                UNIQUE(tenant,document_id,version,start))""")
            db.execute("CREATE INDEX IF NOT EXISTS chunk_scope ON chunks(tenant,document_id)")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS knowledge_documents(tenant TEXT,document_id TEXT,owner TEXT,visibility TEXT,version TEXT,
                    generation INTEGER,updated REAL,PRIMARY KEY(tenant,document_id));
                CREATE TABLE IF NOT EXISTS index_outbox(id TEXT PRIMARY KEY,tenant TEXT,document_id TEXT,generation INTEGER,
                    state TEXT,attempts INTEGER,next_attempt REAL,error TEXT,created REAL);
                CREATE INDEX IF NOT EXISTS index_pending ON index_outbox(state,next_attempt);
                CREATE INDEX IF NOT EXISTS index_scope_state ON index_outbox(tenant,document_id,state);
            """)
            db.execute("INSERT INTO knowledge_documents SELECT tenant,document_id,MIN(owner),MIN(visibility),MIN(version),1,? FROM chunks GROUP BY tenant,document_id ON CONFLICT(tenant,document_id) DO NOTHING",(time.time(),))
        self.governance=KnowledgeGovernance(store)

    def add(self, p, document_id, title, content, visibility="tenant",metadata=None, *, chapter_ranges=None):
        return self.add_many(p,[{'document_id':document_id,'title':title,'content':content,'visibility':visibility,'metadata':metadata,'chapter_ranges':[] if chapter_ranges is None else chapter_ranges}])['results'][0]

    def publications(self,p):return self.governance.list(p)

    def publication_action(self,p,document_id,action,version,revision,note,metadata=None):
        result=self.governance.change(p,document_id,action,version,revision,note,metadata)
        if self.vector_index:self.drain_index(1,tenant=p.tenant,document_id=document_id)
        return result

    def add_many(self,p,documents):
        from resolvedesk.imports import MAX_IMPORT_BYTES,MAX_IMPORT_DOCUMENTS
        if p.role != "support":
            raise PermissionError("Support role required to import documents")
        if not isinstance(documents,list) or not 1<=len(documents)<=MAX_IMPORT_DOCUMENTS:raise ValueError('Expected 1-100 documents')
        if len({d.get('document_id') for d in documents})!=len(documents):raise ValueError('Duplicate document id')
        if sum(len(str(d.get('content','')).encode()) for d in documents)>MAX_IMPORT_BYTES:raise ValueError('Import exceeds 10 MiB of document content')
        prepared=[]
        prepared_size=0
        for doc in documents:
            document_id,title,content,visibility=(doc.get(k) for k in ('document_id','title','content','visibility'))
            metadata=KnowledgeMetadata.model_validate(doc['metadata']).model_dump() if doc.get('metadata') is not None else None
            if visibility not in {'tenant','private'} or not all(isinstance(v,str) and v.strip() for v in (document_id,title,content)) or len(document_id)>100 or len(title)>200:raise ValueError('Invalid document')
            chunks=markdown_chunks(content)
            ends = chapter_ends(doc.get("chapter_ranges", []), chunks, len(content))
            figures=prepare_figures(content,chunks,doc.get('figures',[]))
            prepared_size+=len(content.encode())+sum(len(f['png_base64']) for f in figures)
            if prepared_size>MAX_IMPORT_BYTES:raise ValueError('Document text and normalized figures exceed the import limit')
            identity=[title,content]
            if figures:identity.append([[f['start'],f['caption'],f['id']] for f in figures])
            if ends:
                identity.append({"chapter_ranges": list(ends.items())})
            version=hashlib.sha256(encode(identity).encode()).hexdigest()[:16]
            vectors=self._import_vectors(p, document_id, title, version, chunks)
            if len(vectors)!=len(chunks):raise ValueError('Embedding count mismatch')
            prepared.append((document_id,title,visibility,version,chunks,vectors,metadata,figures,ends))
        results={}
        with self.store.db(True) as db:
            # Same ordering in concurrent batches avoids document lock inversion.
            for document_id,title,visibility,version,chunks,vectors,metadata,figures,ends in sorted(prepared,key=lambda item:item[0]):
                db.execute("INSERT INTO knowledge_documents VALUES(?,?,?,?,?,0,?) ON CONFLICT(tenant,document_id) DO NOTHING",(p.tenant,document_id,p.user,visibility,version,time.time()))
                existing=db.execute(db.locked('SELECT * FROM knowledge_documents WHERE tenant=? AND document_id=?'),(p.tenant,document_id)).fetchone()
                if existing['visibility']=='private' and existing['owner']!=p.user:raise PermissionError('A private document can only be replaced by its owner')
                same_review = matching_publication(db, p, existing, visibility, version, metadata)
                if same_review and matches_chunk_layout(db, p.tenant, document_id, chunks, self.embedding):
                    results[document_id] = {'document_id': document_id, 'version': version, 'chunks': len(chunks),
                                            'unchanged': True, 'index_pending': False}
                    continue
                generation=existing['generation']+1
                db.execute('UPDATE knowledge_documents SET owner=?,visibility=?,version=?,generation=?,updated=? WHERE tenant=? AND document_id=?',(p.user,visibility,version,generation,time.time(),p.tenant,document_id))
                db.execute('DELETE FROM knowledge_chapter_ranges WHERE chunk_id IN (SELECT id FROM chunks WHERE tenant=? AND document_id=?)',(p.tenant,document_id))
                db.execute('DELETE FROM knowledge_figures WHERE chunk_id IN (SELECT id FROM chunks WHERE tenant=? AND document_id=?)',(p.tenant,document_id))
                db.execute('DELETE FROM chunks WHERE tenant=? AND document_id=?',(p.tenant,document_id))
                figure_chunks={}
                for f in figures:figure_chunks.setdefault(f['chunk_start'],[]).append(f)
                for chunk,vector in zip(chunks,vectors,strict=True):
                    cid=hashlib.sha256(encode([p.tenant,document_id,version,chunk['start']]).encode()).hexdigest()[:24]
                    db.execute('INSERT INTO chunks VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',(cid,p.tenant,p.user,visibility,document_id,title,version,chunk['section'],chunk['start'],chunk['end'],chunk['content'],vector,self.embedding.identity if vector is not None else None))
                    if chunk['start'] in ends:
                        db.execute('INSERT INTO knowledge_chapter_ranges VALUES(?,?)',(cid, ends[chunk['start']]))
                    for f in figure_chunks.get(chunk['start'],[]):
                        db.execute('INSERT INTO knowledge_figures VALUES(?,?,?,?,?,?,?)',
                                   (cid,f['id'],f['caption'],f['start'],f['width'],f['height'],f['png_base64']))
                if not same_review:
                    self.governance.import_metadata(db,p,document_id,version,metadata)
                if self.vector_index:
                    # An index-only rebuild must preserve a published review's timed jobs.
                    schedule = same_review if same_review and same_review['state']=='published' else None
                    self.governance.enqueue(db,p,document_id,generation,schedule)
                results[document_id]={'document_id':document_id,'version':version,'chunks':len(chunks),'unchanged':False,'index_pending':bool(self.vector_index)}
        for document_id in results:
            if self.vector_index:self.drain_index(1,tenant=p.tenant,document_id=document_id)
        with self.store.db() as db:
            for document_id in results:
                results[document_id]['index_pending']=bool(self.vector_index and db.execute("SELECT 1 FROM index_outbox WHERE tenant=? AND document_id=? AND state='pending' AND (next_attempt<=? OR error IS NOT NULL) LIMIT 1",(p.tenant,document_id,db.now())).fetchone())
            total=db.execute("SELECT COUNT(*) FROM chunks c WHERE tenant=? AND (visibility='tenant' OR owner=?) AND "+readable(db),(p.tenant,p.user)).fetchone()[0]
        return {'results':[results[d['document_id']] for d in documents],'documents':len(results),'added_chunks':sum(r['chunks'] for r in results.values() if not r['unchanged']),'total_chunks':total,'atomic_sql':True}

    def drain_index(self,limit=10,*,tenant=None,document_id=None):
        """Project latest SQL state, serialized per document. Retries never use stale payloads."""
        if not self.vector_index: return {"done":0,"failed":0,"pending":0}
        done,failed = 0,0
        for _ in range(limit):
            with self.store.db(True) as db:
                scope,params = (" AND d.tenant=? AND d.document_id=?",[tenant,document_id]) if tenant is not None else ("",[])
                # All writers lock document first. Locking a job before its
                # document lets another projector hold a later job while waiting
                # on us, then deadlock when we acknowledge coalesced jobs.
                statement = "SELECT d.* FROM knowledge_documents d WHERE EXISTS (SELECT 1 FROM index_outbox o WHERE o.tenant=d.tenant AND o.document_id=d.document_id AND o.state='pending' AND o.next_attempt<=?)"+scope+" ORDER BY d.updated LIMIT 1"
                if db.backend=="postgresql": statement += " FOR UPDATE SKIP LOCKED"
                now=db.now()
                document = db.execute(statement,[now]+params).fetchone()
                if document is None: break
                job = db.execute("SELECT * FROM index_outbox WHERE tenant=? AND document_id=? AND state='pending' AND next_attempt<=? ORDER BY created LIMIT 1",(document["tenant"],document["document_id"],now)).fetchone()
                rows = [dict(r) for r in db.execute("SELECT * FROM chunks c WHERE tenant=? AND document_id=? AND "+readable(db),(job["tenant"],job["document_id"]))]
                try:
                    for row in rows:
                        if row["embedding"] != self.embedding.identity or not row["vector"]: raise ValueError("Document requires reembedding")
                        row["vector"] = json.loads(row["vector"])
                    self.vector_index.replace(job["tenant"],job["document_id"],rows)
                except Exception as exc:
                    failed += 1
                    db.execute("UPDATE index_outbox SET attempts=attempts+1,next_attempt=?,error=? WHERE id=?",(time.time()+min(60,2**min(job["attempts"],5)),type(exc).__name__,job["id"]))
                else:
                    done += 1
                    db.execute("UPDATE index_outbox SET state='done',error=NULL WHERE tenant=? AND document_id=? AND generation<=? AND next_attempt<=?",(job["tenant"],job["document_id"],document["generation"],now))
        with self.store.db() as db:
            pending = db.execute("SELECT COUNT(*) FROM index_outbox WHERE state='pending' AND (next_attempt<=? OR error IS NOT NULL)",(db.now(),)).fetchone()[0]
        return {"done":done,"failed":failed,"pending":pending}

    def lexical_snapshot(self,p,document_id=None,figure_only=False):
        version=self.scope_version(p);key=(p.tenant,p.user,document_id,figure_only)
        with self.lexical_lock:
            previous=self.lexical_cache.get(key)
            if previous and previous[0]==version:return previous[1:]
            # Chroma owns vectors in service mode; don't transfer stored vector
            # JSON on every lexical read. Offline exact-cosine keeps its vectors.
            columns='id,tenant,owner,visibility,document_id,title,version,section,start,"end",content,embedding'
            if not self.vector_index or figure_only:columns+=',vector'
            with self.store.db() as db:
                criteria = "tenant=? AND (visibility='tenant' OR owner=?) AND " + readable(db)
                params = [p.tenant, p.user]
                if figure_only:
                    criteria += " AND EXISTS(SELECT 1 FROM knowledge_figures f WHERE f.chunk_id=c.id)"
                if document_id is not None:
                    criteria += " AND c.document_id=?"
                    params.append(document_id)
                rows=[dict(row) for row in db.execute('SELECT '+columns+" FROM chunks c WHERE "+criteria+" ORDER BY id",params)]
            index=BM25Index([r['title']+'\n'+r['section']+'\n'+r['content'] for r in rows])
            positions={row['id']:i for i,row in enumerate(rows)}
            documents=mark_context_neighbors(rows)
            snapshot=(rows,index,positions,documents)
            # Both checks are authoritative SQL reads. An import in the middle
            # may yield partial candidates, but can never populate a new revision.
            current=self.scope_version(p)
            self.lexical_cache.pop(key,None)
            if current==version and len(rows)<=20000:
                while self.lexical_cache and sum(len(value[1]) for value in self.lexical_cache.values())+len(rows)>20000:
                    self.lexical_cache.pop(next(iter(self.lexical_cache)))
                if len(self.lexical_cache)>=8:self.lexical_cache.pop(next(iter(self.lexical_cache)))
                self.lexical_cache[key]=(version,*snapshot)
            return snapshot

    def search(self, p, query, top_k=5, mode="hybrid", *, document_id=None, figure_only=False):
        if not isinstance(query, str) or not query.strip() or len(query) > 2000:
            raise ValueError("Query must contain 1-2000 characters")
        if type(top_k) is not int or not 1 <= top_k <= 20 or mode not in {"hybrid", "bm25", "vector"}:
            raise ValueError("Invalid retrieval options")
        if document_id is not None and (not isinstance(document_id,str) or not document_id.strip() or len(document_id)>100):
            raise ValueError("Invalid knowledge document id")
        if figure_only and not document_id:
            raise ValueError("Choose a document before searching its figures")
        if mode == "hybrid" and document_id and not figure_only and explicit_code(query):
            definition = lookup_definition(self, p, document_id, query, top_k)
            if definition is not None:
                return definition
        rows,index,positions,documents=self.lexical_snapshot(p,document_id,figure_only)
        if not rows:
            return {"items": [], "mode": mode, "degraded": False, "candidate_count": 0,"errors":[],"evidence_sufficient":False}
        lexical = index.matching_scores(query)
        lexical_rank = sorted(lexical, key=lambda i: (-lexical[i], rows[i]["id"]))[:40]
        vector_rank, semantic, degraded, errors = [], {}, False, []
        if mode != "bm25":
            if self.embedding is None:
                degraded = True
            else:
                vector = self.embedding.embed([query], query=True)[0]
                # A document contains at most twelve attached figures. Rank their authorized
                # chunks by exact cosine so unrelated prose cannot fill the vector shortlist.
                if self.vector_index and not figure_only:
                    try:
                        matches = self.vector_index.search(p,vector,document_ids=documents)
                        for match in matches:
                            i=positions.get(match["id"])
                            if i is None:continue
                            row=rows[i]
                            if match["metadata"]["version"]==row["version"] and row["embedding"]==self.embedding.identity:
                                semantic[i] = match["cosine"]
                        with self.store.db() as db:
                            pending = "SELECT 1 FROM index_outbox WHERE tenant=? AND state='pending' AND (next_attempt<=? OR error IS NOT NULL)"
                            params = [p.tenant, db.now()]
                            if document_id is not None:
                                pending += " AND document_id=?"
                                params.append(document_id)
                            degraded = bool(db.execute(pending+" LIMIT 1",params).fetchone())
                    except Exception as exc:
                        if mode=="vector": raise RuntimeError("Chroma vector retrieval unavailable") from exc
                        degraded=True;errors.append("chroma_"+type(exc).__name__)
                else:
                    for i, row in enumerate(rows):
                        if row["embedding"] == self.embedding.identity and row["vector"]:
                            stored = json.loads(row["vector"])
                            if len(stored) != len(vector): raise ValueError("Embedding dimensions differ; reimport document")
                            semantic[i] = sum(a*b for a,b in zip(stored, vector))
                    degraded = len(semantic) != len(rows)
                vector_rank = sorted(semantic, key=lambda i: (-semantic[i], rows[i]["id"]))[:40]
        rankings = [lexical_rank] if mode == "bm25" else [vector_rank] if mode == "vector" else [lexical_rank, vector_rank]
        channels = ["bm25", "vector"] if mode == "hybrid" else [mode]
        channel_positions = {name:{i:rank for rank,i in enumerate(indices,1)} for name,indices in zip(channels,rankings,strict=True)}
        order, scores = rrf(rankings, BROAD_HYBRID_RRF_K if mode=="hybrid" and not document_id else 60)
        items = []
        current=self.validate_citations(p,['C-'+rows[i]['id'] for i in order[:top_k]])
        for i in order[:top_k]:
            row = rows[i]
            citation='C-'+row['id']
            if citation not in current:continue  # Current SQL ACL and version remain authoritative.
            items.append(current[citation] | {
                "channel_ranks":{name:positions[i] for name,positions in channel_positions.items() if i in positions},
                "citation": citation, "score": scores[i], "bm25": lexical[i], "cosine": semantic.get(i), "has_context":bool(row.get("context_sides")), "context_sides":row.get("context_sides",[])})
        return {"items":items,"mode":mode,"degraded":degraded,"candidate_count":len(rows),"errors":errors,
                "evidence_sufficient":evidence_sufficient(query,items)}

    def citation(self, p, citation):
        result=self.validate_citations(p,[citation])
        if citation not in result:raise KeyError('Citation not found or no longer published/authorized')
        return result[citation]

    def validate_citations(self,p,citations):
        """One current SQL ACL/version read, also used on cache hits and output."""
        citations=list(dict.fromkeys(citations))
        if not citations:return {}
        if len(citations)>256 or any(not re.fullmatch(r"C-[a-f0-9]{24}",c) for c in citations):raise ValueError("Invalid citation batch")
        with self.store.db() as db:
            rows=db.execute('SELECT c.id,c.title,c.document_id,c.version,c.section,c.start,c."end",c.content,k.metadata,k.revision,k.state,k.reviewer,k.reviewed,k.note FROM chunks c '
                'LEFT JOIN knowledge_publications k ON k.tenant=c.tenant AND k.document_id=c.document_id '
                'WHERE c.tenant=? AND (c.visibility=\'tenant\' OR c.owner=?) AND '+readable(db)+' AND c.id IN ('+','.join('?' for _ in citations)+')',
                [p.tenant,p.user]+[c[2:] for c in citations])
            result={}
            for r in rows:
                value={k:r[k] for k in ('document_id','title','version','section','start','end','content')}
                if r['metadata'] is not None:value['publication']={'metadata':json.loads(r['metadata']),**{k:r[k] for k in ('revision','state','reviewer','reviewed','note')}}
                result['C-'+r['id']]=value
            attach_descriptors(db,result)
            return result

    def scope_version(self,p):
        """Cross-worker cache identity includes ACL, content and index revisions."""
        with self.store.db() as db:
            rows=[tuple(r) for r in db.execute("""SELECT d.document_id,d.version,d.owner,d.visibility,d.generation,
                COALESCE((SELECT COUNT(*) FROM index_outbox o WHERE o.tenant=d.tenant AND o.document_id=d.document_id AND o.state='pending' AND (o.next_attempt<="""+clock_sql(db)+""" OR o.error IS NOT NULL)),0)
                FROM knowledge_documents d WHERE d.tenant=? AND (d.visibility='tenant' OR d.owner=?) AND """+readable(db,'d')+" ORDER BY d.document_id",(p.tenant,p.user))]
        return hashlib.sha256(encode(['document-revisions-v2',self.embedding.identity if self.embedding else None,
            self.vector_index.name if self.vector_index else 'offline',rows]).encode()).hexdigest()

    def documents(self,p,limit=6,offset=0):
        """Browse current readable documents under the same SQL ACL as search."""
        with self.store.db() as db:
            scope=""" FROM chunks c JOIN knowledge_documents d ON d.tenant=c.tenant
                AND d.document_id=c.document_id AND d.version=c.version
                WHERE c.tenant=? AND (c.visibility='tenant' OR c.owner=?) AND """+readable(db)
            total=db.execute('SELECT COUNT(DISTINCT c.document_id)'+scope,(p.tenant,p.user)).fetchone()[0]
            rows=db.execute('SELECT c.document_id,c.version,MIN(c.title) AS title,COUNT(*) AS chunks'+scope+
                ' GROUP BY c.document_id,c.version ORDER BY MIN(c.title),c.document_id LIMIT ? OFFSET ?',
                (p.tenant,p.user,limit,offset))
            return {'items':[dict(row) for row in rows],'total':total,'limit':limit,'offset':offset}

    def document(self,p,document_id,limit=6,offset=0):
        with self.store.db() as db:
            scope=""" FROM chunks c JOIN knowledge_documents d ON d.tenant=c.tenant
                AND d.document_id=c.document_id AND d.version=c.version
                WHERE c.tenant=? AND c.document_id=? AND (c.visibility='tenant' OR c.owner=?) AND """+readable(db)
            total=db.execute('SELECT COUNT(*)'+scope,(p.tenant,document_id,p.user)).fetchone()[0]
            if not total:raise KeyError('Document unavailable')
            rows=db.execute('SELECT c.id,c.title,c.version,c.section,c.content,c.start,c."end"'+scope+
                ' ORDER BY c.start,c.id LIMIT ? OFFSET ?',(p.tenant,document_id,p.user,limit,offset))
            items=[dict(row) for row in rows]
            attach_descriptors(db,{'C-'+i.pop('id'):i for i in items})
            return {'document_id':document_id,'items':items,'total':total,'limit':limit,'offset':offset}

    def stats(self,p):
        with self.store.db() as db:
            count=db.execute("SELECT COUNT(*) FROM chunks c WHERE tenant=? AND (visibility='tenant' OR owner=?) AND "+readable(db),(p.tenant,p.user)).fetchone()[0]
        return {'total_chunks':count}

    def has_managed(self,p):
        with self.store.db() as db:
            return bool(db.execute("SELECT 1 FROM knowledge_publications k JOIN knowledge_documents d ON d.tenant=k.tenant AND d.document_id=k.document_id WHERE d.tenant=? AND (d.visibility='tenant' OR d.owner=?) LIMIT 1",(p.tenant,p.user)).fetchone())

    def status(self):
        with self.store.db() as db:
            count = db.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        return {"embedding": self.embedding.identity if self.embedding else None,
                "backend":"chroma-hnsw+bm25-rrf" if self.vector_index else "offline-exact-cosine+bm25-rrf", "chunks":count}

    def citation_context(self, p, citation, radius=1):
        """Read a bounded, ordered window around a live citation in the same section."""
        if type(radius) is not int or not 1 <= radius <= 2:
            raise ValueError("Context radius must be 1 or 2")
        anchor = self.citation(p, citation)
        params = (p.tenant, anchor["document_id"], anchor["version"], anchor["start"], radius + 1)
        before, after = [], []
        with self.store.db() as db:
            base = "SELECT id,section,content FROM chunks WHERE tenant=? AND document_id=? AND version=? AND start "
            for direction, order, adjacent in (("<", "DESC", before), (">", "ASC", after)):
                rows = db.execute(base + direction + "? ORDER BY start " + order + " LIMIT ?", params)
                previous = anchor["content"]
                for row in rows:
                    # Identical headings can recur. A fresh Markdown heading starts a new section.
                    boundary = previous if direction == "<" else row["content"]
                    if row["section"] != anchor["section"] or re.match(r"^#{1,6}\s", boundary):
                        break
                    adjacent.append("C-" + row["id"])
                    previous = row["content"]
        # Check the same snapshot of permissions for every returned chunk and the lookahead.
        current = self.validate_citations(p, before + [citation] + after)
        if current.get(citation) != anchor or len(current) != len(before) + len(after) + 1:
            raise KeyError("Citation context unavailable")
        ids = list(reversed(before[:radius])) + [citation] + after[:radius]
        return {"anchor": citation, "version": anchor["version"], "section": anchor["section"],
                "more_before": len(before) > radius, "more_after": len(after) > radius,
                "items": [{"citation": key, **current[key]} for key in ids]}


    def _import_vectors(self, principal, document_id, title, version, chunks):
        """Reuse passage vectors only. The write transaction decides whether approval still applies."""
        if self.embedding is None:
            return [None] * len(chunks)
        with self.store.db() as db:
            rows = db.execute(
                'SELECT start, "end", section, vector FROM chunks WHERE tenant=? AND document_id=? '
                "AND version=? AND (visibility='tenant' OR owner=?) AND embedding=? AND vector IS NOT NULL ORDER BY start",
                (principal.tenant, document_id, version, principal.user, self.embedding.identity)
            ).fetchall()
        if len(rows) == len(chunks) and all(same_span(r, c) for r, c in zip(rows, chunks)):
            return [r['vector'] for r in rows]
        texts = [title + '\n' + c['section'] + '\n' + c['content'] for c in chunks]
        return [encode(v) for v in self.embedding.embed(texts)]


    @cached_property
    def sections(self):
        from resolvedesk.manual_sections import SectionReader
        return SectionReader(self)


def mark_context_neighbors(rows):
    """Annotate contiguous, same-heading chunks while building the visible-document snapshot."""
    ends = {(r["document_id"], r["version"], r["end"]): r for r in rows}
    for row in rows:
        previous = ends.get((row["document_id"], row["version"], row["start"]))
        if previous and previous["section"] == row["section"] and not re.match(r"^#{1,6}\s", row["content"]):
            row.setdefault("context_sides",[]).append("before")
            previous.setdefault("context_sides",[]).append("after")
    return sorted({r["document_id"] for r in rows})


def matching_publication(db, principal, document, visibility, version, metadata):
    """Called under the document write lock shared with publication reviews."""
    if (document['owner'], document['visibility'], document['version']) != (principal.user, visibility, version):
        return None
    publication = db.execute(
        'SELECT content_version, metadata, state, effective_from, expires_at FROM knowledge_publications '
        'WHERE tenant=? AND document_id=?', (principal.tenant, document['document_id'])
    ).fetchone()
    if publication is None or publication['content_version'] != version:
        return None
    if metadata is not None and metadata != json.loads(publication['metadata']):
        return None
    return publication


def matches_chunk_layout(db, tenant, document_id, chunks, embedding):
    stored = db.execute(
        'SELECT start, "end", section, CASE WHEN vector IS NOT NULL THEN embedding END AS embedding '
        'FROM chunks WHERE tenant=? AND document_id=? ORDER BY start',
        (tenant, document_id)
    ).fetchall()
    return len(stored) == len(chunks) and all(
        same_span(row, chunk)
        and (embedding is None or row['embedding'] == embedding.identity)
        for row, chunk in zip(stored, chunks)
    )


def same_span(row, chunk):
    return all(row[key] == chunk[key] for key in ('start', 'end', 'section'))

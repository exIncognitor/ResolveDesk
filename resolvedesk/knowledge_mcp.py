"""Per-application standard MCP knowledge server with per-request API identity.

Stateless HTTP prevents connection/session identity reuse between workers or
users. Every request, tool and resource is scoped by the same account table as
the normal API; tenant/user are never accepted as tool arguments.
"""
import asyncio
from contextvars import ContextVar
import hashlib
import json
import os
import re
from typing import Annotated,Literal

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from mcp.types import TextContent, ImageContent
from pydantic import BaseModel,Field
from starlette.responses import JSONResponse

from resolvedesk.store import Principal


class KnowledgeResult(BaseModel):
    results:list[dict]
    source:str='resolvedesk_knowledge'
    mode:str
    effective_mode:str
    degraded:bool
    errors:list[str]
    evidence_sufficient:bool=False


def create_knowledge_mcp(api):
    actor=ContextVar("resolvedesk_knowledge_mcp_principal",default=None)
    hosts=os.getenv("RESOLVEDESK_MCP_ALLOWED_HOSTS","localhost,localhost:*,127.0.0.1,127.0.0.1:*,app,app:*,resolvedesk,resolvedesk:*,resolvedesk-python,resolvedesk-python:*")
    origins=os.getenv("RESOLVEDESK_MCP_ALLOWED_ORIGINS","http://localhost,http://localhost:*,http://127.0.0.1,http://127.0.0.1:*")
    server=FastMCP("ResolveDesk IT Knowledge",stateless_http=True,json_response=True,streamable_http_path="/",
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=True,
            allowed_hosts=[h.strip() for h in hosts.split(',') if h.strip()],allowed_origins=[h.strip() for h in origins.split(',') if h.strip()]))

    def principal():
        p=actor.get()
        if p is None:raise ToolError("Authenticated request identity required")
        return p

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True,destructiveHint=False,idempotentHint=True))
    async def search_local_knowledge(query:Annotated[str,Field(min_length=1,max_length=2000)],
                                     top_k:Annotated[int,Field(ge=1,le=20,strict=True)]=5,
                                     mode:Literal['hybrid','bm25','vector']='hybrid',
                                     document_id:Annotated[str|None,Field(min_length=1,max_length=100)]=None,
                                     figure_only:bool=False)->KnowledgeResult:
        """按当前身份检索 IT 知识。指定 document_id 后可用 figure_only 搜图，再用 view_figure 读图。"""
        p=principal()
        try:
            services=api.state.agent.services
            if services and not figure_only:
                data=await services.search(p,query,top_k,optimize=False,mode=mode,document_id=document_id)
            else:
                data=await asyncio.to_thread(api.state.knowledge.search,p,query,top_k,mode,document_id=document_id,figure_only=figure_only)
            return KnowledgeResult(results=data['items'],mode=data['mode'],effective_mode=data.get('effective_mode',data['mode']),
                degraded=data['degraded'],errors=data.get('errors',[]),evidence_sufficient=data.get('evidence_sufficient',False))
        except asyncio.CancelledError:raise
        except Exception:raise ToolError("Knowledge search unavailable or invalid request") from None

    @server.resource("resolvedesk://knowledge/stats")
    async def knowledge_stats()->str:
        """当前令牌可见的知识片段计数，不含其他用户私有片段。"""
        p=principal()
        def read():
            return api.state.knowledge.stats(p)['total_chunks']
        try:return json.dumps({'total_chunks':await asyncio.to_thread(read)})
        except Exception:raise ValueError('Knowledge stats unavailable') from None

    @server.resource("resolvedesk://knowledge/citations/{citation}")
    async def knowledge_citation(citation:str)->str:
        """读取当前权限和版本有效的引用原文；旧版本或无权限返回错误。"""
        p=principal()
        if not re.fullmatch(r"C-[a-f0-9]{24}",citation):raise ValueError("Invalid citation")
        try:return json.dumps(await asyncio.to_thread(api.state.knowledge.citation,p,citation),ensure_ascii=False)
        except Exception:raise ValueError("Citation unavailable") from None

    @server.resource("resolvedesk://knowledge/context/{citation}")
    async def knowledge_context(citation:str)->str:
        """读取此引用及同节相邻原文。每个片段保留独立引用，可用边缘引用继续读取。"""
        p=principal()
        try:return json.dumps(await asyncio.to_thread(api.state.knowledge.citation_context,p,citation),ensure_ascii=False)
        except (KeyError,ValueError):raise ValueError("Citation context unavailable") from None

    @server.resource("resolvedesk://knowledge/sections/{citation}")
    async def knowledge_section(citation:str)->str:
        """从当前引用所在章节的开头读取，next_cursor 表示下一页。"""
        return await read_section(citation)

    @server.resource("resolvedesk://knowledge/sections/{citation}/{cursor}")
    async def knowledge_section_page(citation:str,cursor:str)->str:
        """保留原引用，读取同一章节的下一页。"""
        return await read_section(citation,cursor)

    async def read_section(citation,cursor=None):
        try:return json.dumps(await asyncio.to_thread(api.state.knowledge.sections.read,principal(),citation,cursor),ensure_ascii=False)
        except (KeyError,ValueError):raise ValueError("Section unavailable") from None

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True,destructiveHint=False,idempotentHint=True))
    async def lookup_table_row(citation:Annotated[str,Field(pattern=r"^C-[a-f0-9]{24}$")],
                               row_key:Annotated[str,Field(min_length=1,max_length=200)],
                               column:Annotated[str|None,Field(min_length=1,max_length=200)]=None,
                               section:Annotated[str|None,Field(min_length=1,max_length=500)]=None,
                               row_start:Annotated[int|None,Field(ge=0,strict=True)]=None)->dict:
        """用可读引用定位手册，按首列行键和可选列名查值。重复行返回可选章节和偏移。"""
        from resolvedesk.table_lookup import lookup_table_row as resolve
        try:
            result, _ = await asyncio.to_thread(resolve,api.state.knowledge,principal(),citation,row_key,column,section,row_start)
            return result
        except (KeyError,ValueError):
            raise ToolError("Table unavailable or invalid selector") from None

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True,destructiveHint=False,idempotentHint=True))
    async def view_figure(citation:Annotated[str,Field(pattern=r"^C-[a-f0-9]{24}$")],
                          figure_id:Annotated[str,Field(pattern=r"^[a-f0-9]{64}$")]):
        """读取检索命中 figures 条目。按当前身份返回图题、引用和真实 PNG 图像。"""
        from resolvedesk.knowledge_figures import read_figure
        try:
            caption, image = await asyncio.to_thread(read_figure,api.state.knowledge,principal(),citation,figure_id)
            return [TextContent(type="text",text=f"{caption} [{citation}]"),
                    ImageContent(type="image",mimeType="image/png",data=image)]
        except (KeyError,ValueError):
            raise ToolError("Figure unavailable") from None

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True,destructiveHint=False,idempotentHint=True))
    async def find_manual_sections(document_id:Annotated[str,Field(min_length=1,max_length=100)],
                                   heading:Annotated[str|None,Field(min_length=1,max_length=500)]=None,
                                   offset:Annotated[int,Field(ge=0,strict=True)]=0,
                                   version:Annotated[str|None,Field(pattern=r"^[0-9a-f]{16}$")]=None)->dict:
        """列出已知手册的目录，或精确匹配章号、标题、路径、已知错误名、寄存器位名或“错误码 266”。同名时按路径选择。用返回的 citation 读取章节资源。翻页带 version。"""
        from resolvedesk.section_directory import section_directory
        try:
            return await asyncio.to_thread(section_directory,api.state.knowledge,principal(),document_id,heading,offset,version)
        except (ValueError,KeyError):
            raise ToolError("Manual directory unavailable or invalid selector") from None

    protocol=server.streamable_http_app()
    class AuthenticatedProtocol:
        async def __call__(self,scope,receive,send):
            if scope['type']!='http':return await protocol(scope,receive,send)
            headers=dict(scope.get('headers',[]));authorization=headers.get(b'authorization',b'').decode('latin-1')
            token=authorization[7:] if authorization.startswith('Bearer ') else ''
            from resolvedesk.identity import resolve_identity
            account=resolve_identity(api.state,token) if token else None
            if account is None:
                return await JSONResponse({'detail':'Bearer token required'},status_code=401,headers={'WWW-Authenticate':'Bearer'})(scope,receive,send)
            marker=actor.set(account)
            try:return await protocol(scope,receive,send)
            finally:actor.reset(marker)
    return server,AuthenticatedProtocol()

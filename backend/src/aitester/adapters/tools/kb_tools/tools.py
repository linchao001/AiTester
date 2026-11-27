"""四个 KB 工具：检索、列 KB、列文档、下载文件。"""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from aitester.knowledge.client import KnowledgeError

from .base import KbTool
from .errors import raise_kb_failed

# 单次检索返回给模型的最大字符数：超出就截断，保护上下文预算。
_MAX_SEARCH_CHARS = 8000
_MAX_LIST_CHARS = 4000


def _clip(text: str, limit: int) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    return text[:limit].rstrip() + "…", True


def _filename_from_headers(content_disposition: str, fallback: str) -> str:
    """从 Content-Disposition 抽 filename*=/filename=，失败用 fallback。"""
    if content_disposition:
        match = re.search(
            r"filename\*\s*=\s*[^']*'[^']*'(?P<v>[^;]+)", content_disposition, re.I
        ) or re.search(r'filename\s*=\s*"?(?P<v>[^";]+)"?', content_disposition, re.I)
        if match:
            name = match.group("v").strip().strip('"')
            if name:
                return name
    return fallback


def _safe_name(text: str) -> str:
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", text).strip() or "file"


# ── kb_search ─────────────────────────────────────────────────────


class KbSearchInput(BaseModel):
    query: str = Field(description="Natural-language search query against the knowledge base.")
    knowledge_base_ids: list[str] | None = Field(
        default=None,
        description=(
            "Restrict the search to these KB ids. Omit to use the project default set "
            "configured in Settings → Knowledge."
        ),
    )
    match_count: int = Field(default=10, ge=1, le=50, description="Max chunks to return.")


class KbSearchTool(KbTool):
    name: str = "kb_search"
    description: str = (
        "Search the configured WeKnora knowledge base and return the most relevant chunks "
        "(same recall + rerank pipeline as the in-product Q&A).\n\n"
        "Use it to look up business rules, field definitions, terminology, past defects, "
        "contract clauses, or anything the team has ingested into the knowledge base. "
        "Prefer it over asking the user when the answer is likely already documented."
    )
    args_schema: type[BaseModel] = KbSearchInput
    response_format: Literal["content", "content_and_artifact"] = "content_and_artifact"

    async def _arun(
        self,
        query: str,
        knowledge_base_ids: list[str] | None = None,
        match_count: int = 10,
    ) -> tuple[str, dict[str, Any]]:
        text = (query or "").strip()
        if not text:
            from langchain_core.tools import ToolException
            raise ToolException("kb_search requires a non-empty query.")

        started = time.perf_counter()
        try:
            body = await self.client.search(
                text,
                knowledge_base_ids=knowledge_base_ids,
                match_count=match_count,
            )
        except KnowledgeError as exc:
            raise_kb_failed(exc)

        data = body.get("data") if isinstance(body, dict) else None
        items = data if isinstance(data, list) else (
            data.get("items") if isinstance(data, dict) else []
        )
        items = items if isinstance(items, list) else []

        blocks: list[str] = []
        for index, item in enumerate(items, start=1):
            if not isinstance(item, dict):
                continue
            content = str(item.get("content") or "").strip()
            if not content:
                continue
            source = item.get("knowledge_id") or item.get("source") or ""
            score = item.get("score")
            head = f"[{index}]"
            if score is not None:
                head += f" score={score:.4f}" if isinstance(score, (int, float)) else ""
            if source:
                head += f" source={source}"
            blocks.append(f"{head}\n{content}")

        body_text = "\n\n".join(blocks) if blocks else "(no matching chunks)"
        clipped, truncated = _clip(body_text, _MAX_SEARCH_CHARS)
        artifact = {
            "query": text,
            "knowledge_base_ids": knowledge_base_ids or self.client.default_kb_ids,
            "match_count": match_count,
            "returned": len(blocks),
            "truncated": truncated,
            "durationMs": int((time.perf_counter() - started) * 1000),
            "raw": items,
        }
        return clipped, artifact


# ── kb_list_kbs ───────────────────────────────────────────────────


class KbListKbsInput(BaseModel):
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=50, ge=1, le=100)


class KbListKbsTool(KbTool):
    name: str = "kb_list_kbs"
    description: str = (
        "List the knowledge bases visible to the configured API key, with id / name / "
        "document count. Use it before kb_list_documents or kb_search to discover "
        "which KB ids are available."
    )
    args_schema: type[BaseModel] = KbListKbsInput
    response_format: Literal["content", "content_and_artifact"] = "content_and_artifact"

    async def _arun(self, page: int = 1, page_size: int = 50) -> tuple[str, dict[str, Any]]:
        try:
            body = await self.client.list_kbs(page=page, page_size=page_size)
        except KnowledgeError as exc:
            raise_kb_failed(exc)

        data = body.get("data") if isinstance(body, dict) else None
        items = data if isinstance(data, list) else (
            data.get("items") if isinstance(data, dict) else []
        )
        items = items if isinstance(items, list) else []

        lines: list[str] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            kb_id = str(item.get("id") or "").strip()
            name = str(item.get("name") or "").strip()
            desc = str(item.get("description") or "").strip()
            line = f"- id={kb_id}"
            if name:
                line += f" name={name}"
            if desc:
                line += f" — {desc}"
            lines.append(line)

        text = "\n".join(lines) if lines else "(no knowledge bases visible)"
        clipped, truncated = _clip(text, _MAX_LIST_CHARS)
        artifact = {
            "page": page,
            "page_size": page_size,
            "returned": len(lines),
            "truncated": truncated,
            "raw": items,
        }
        return clipped, artifact


# ── kb_list_documents ─────────────────────────────────────────────


class KbListDocumentsInput(BaseModel):
    kb_id: str = Field(description="Target knowledge base id (from kb_list_kbs).")
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=50, ge=1, le=100)


class KbListDocumentsTool(KbTool):
    name: str = "kb_list_documents"
    description: str = (
        "List documents (knowledges) inside a knowledge base, with id / file_id / filename / "
        "parse status. Use it before kb_download to discover the file_id of the document "
        "you want to pull locally."
    )
    args_schema: type[BaseModel] = KbListDocumentsInput
    response_format: Literal["content", "content_and_artifact"] = "content_and_artifact"

    async def _arun(
        self, kb_id: str, page: int = 1, page_size: int = 50
    ) -> tuple[str, dict[str, Any]]:
        if not (kb_id or "").strip():
            from langchain_core.tools import ToolException
            raise ToolException("kb_list_documents requires kb_id.")

        try:
            body = await self.client.list_documents(kb_id.strip(), page=page, page_size=page_size)
        except KnowledgeError as exc:
            raise_kb_failed(exc)

        data = body.get("data") if isinstance(body, dict) else None
        items = data if isinstance(data, list) else (
            data.get("items") if isinstance(data, dict) else []
        )
        items = items if isinstance(items, list) else []

        lines: list[str] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            kid = str(item.get("id") or "").strip()
            file_id = str(item.get("file_id") or "").strip()
            filename = str(item.get("filename") or item.get("name") or "").strip()
            status = str(item.get("parse_status") or item.get("status") or "").strip()
            line = f"- id={kid} file_id={file_id}"
            if filename:
                line += f" name={filename}"
            if status:
                line += f" status={status}"
            lines.append(line)

        text = "\n".join(lines) if lines else "(no documents in this knowledge base)"
        clipped, truncated = _clip(text, _MAX_LIST_CHARS)
        artifact = {
            "kb_id": kb_id,
            "page": page,
            "page_size": page_size,
            "returned": len(lines),
            "truncated": truncated,
            "raw": items,
        }
        return clipped, artifact


# ── kb_download ───────────────────────────────────────────────────


class KbDownloadInput(BaseModel):
    file_id: str = Field(description="Target file id (from kb_list_documents).")
    kb_id: str = Field(
        default="",
        description="Optional KB id, used to organize the local cache directory.",
    )
    knowledge_id: str = Field(
        default="",
        description="Optional knowledge id, used as the local filename prefix.",
    )
    filename: str = Field(
        default="",
        description=(
            "Optional filename override. Omit to use the server-provided filename "
            "(Content-Disposition), or file_id if absent."
        ),
    )


class KbDownloadTool(KbTool):
    """把 KB 文件落到工作空间 .AiTester/kb_cache/<kb_id>/<knowledge_id>-<filename>。

    工具持有 cwd：来自装配层（与其他文件工具同源），指向当前项目根。
    """

    name: str = "kb_download"
    description: str = (
        "Download a file from the knowledge base into the workspace cache "
        "(.AiTester/kb_cache/...) and return the absolute local path. After download, "
        "use the read / ocr / read_html tools to inspect the file."
    )
    args_schema: type[BaseModel] = KbDownloadInput
    response_format: Literal["content", "content_and_artifact"] = "content_and_artifact"

    cwd: str = "."

    async def _arun(
        self,
        file_id: str,
        kb_id: str = "",
        knowledge_id: str = "",
        filename: str = "",
    ) -> tuple[str, dict[str, Any]]:
        if not (file_id or "").strip():
            from langchain_core.tools import ToolException
            raise ToolException("kb_download requires file_id.")

        started = time.perf_counter()
        try:
            content, _content_type = await self.client.download_file(file_id.strip())
        except KnowledgeError as exc:
            raise_kb_failed(exc)

        # 文件命名：优先入参 filename，其次服务端 Content-Disposition，最后 file_id。
        # 这里不再读 content_type，因为 WeKnora /files 一般带 Content-Disposition，
        # 但本客户端方法暂未把响应头透出来；如需后续再加。
        fallback_name = filename.strip() or f"{file_id}.bin"
        safe_name = _safe_name(fallback_name)

        kb_part = _safe_name(kb_id) if kb_id else "_default"
        prefix = _safe_name(knowledge_id) + "-" if knowledge_id else ""
        target_dir = Path(self.cwd).resolve() / ".AiTester" / "kb_cache" / kb_part
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / f"{prefix}{safe_name}"
        target.write_bytes(content)

        text = (
            f"Downloaded {len(content)} bytes to {target}\n"
            f"Use the read tool (text/markdown) or ocr tool (images) to inspect it."
        )
        artifact = {
            "file_id": file_id,
            "kb_id": kb_id,
            "knowledge_id": knowledge_id,
            "path": str(target),
            "bytes": len(content),
            "durationMs": int((time.perf_counter() - started) * 1000),
        }
        return text, artifact

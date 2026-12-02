from __future__ import annotations

import json
import logging
from typing import Any, AsyncIterator, Dict, List

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

from brain.app.routes._deps import RouteDeps
from brain.wiki.store import RevisionConflictError

logger = logging.getLogger("qimingxing.wiki.api")

_PRESET_INSTRUCTIONS: Dict[str, str] = {
    "polish": "请润色选中的文本，使表达更清晰、流畅、克制，保持原意与 Markdown 格式。",
    "condense": "请精简选中的文本，去除冗余表述，保留核心信息，直接输出精简后的 Markdown。",
    "rewrite": "请改写选中的文本，使其结构更清晰、逻辑更紧凑，直接输出改写后的 Markdown。",
    "summarize": "请提炼选中文本的核心要点，输出简洁的 Markdown 摘要。",
    "continue": "请顺着当前文档的语境、语气与结构，自然续写下一段或下一节内容。",
    "tone": "请将内容调整为更克制、专业、去口语化的书面编辑风格。",
    "table": "请将核心对比维度整理为清晰的 Markdown 表格，字段紧凑准确。",
    "cite": "请结合当前文档已关联的主题与来源库信息补充论据，并用 [[页面标题]] 双链形式引用相关资料。",
}


def _build_inline_assist_messages(
    *,
    doc_title: str,
    doc_path: str,
    markdown: str,
    selected_text: str,
    instruction: str,
    preset: str,
    history: List[Dict[str, str]],
    linked_context: str,
) -> List[Dict[str, str]]:
    system_parts = [
        "你是启明星（Qimingxing）活文档编辑器内的行内写作协作者。",
        "你的输出将直接展示在文档光标处的行内卡片中，供用户一键插入或替换原文。",
        "严格遵守以下写作规范：",
        "1. 直接输出可落入文档的最终 Markdown 正文，不要加“好的”、“以下是修改结果”等寒暄前后缀，也不要用多余的外层 ```markdown 代码块包裹整段回答。",
        "2. 保持与当前文档一致的语言、术语和克制专业的编辑风格。",
    ]
    if selected_text.strip():
        system_parts.append(
            "3. 当前用户选中了一段文本。除非用户明确在提问，否则请直接给出用于替换该选区的完整 Markdown 文本。"
        )
    else:
        system_parts.append(
            "3. 当前未选中文本，请输出可直接插入到文档光标处的 Markdown 段落、列表或表格。"
        )

    doc_excerpt = (markdown or "").strip()
    if len(doc_excerpt) > 16000:
        doc_excerpt = doc_excerpt[:16000] + "\n…（后续内容已截断）"

    context_lines = [
        f"当前文档标题：{doc_title or '未命名文档'}",
        f"文档路径：{doc_path or '(未保存)'}",
    ]
    if linked_context.strip():
        context_lines.append(f"已关联的知识库上下文：\n{linked_context.strip()}")
    if doc_excerpt:
        context_lines.append(f"当前文档全文：\n{doc_excerpt}")
    if selected_text.strip():
        context_lines.append(f"当前选中文本：\n{selected_text.strip()[:4000]}")

    messages: List[Dict[str, str]] = [
        {"role": "system", "content": "\n".join(system_parts)},
        {"role": "system", "content": "\n\n".join(context_lines)},
    ]

    for turn in history[-6:]:
        role = str(turn.get("role") or "").strip().lower()
        content = str(turn.get("content") or "").strip()
        if role in ("user", "assistant") and content:
            messages.append({"role": role, "content": content[:4000]})

    resolved_instruction = (instruction or "").strip()
    if not resolved_instruction:
        resolved_instruction = _PRESET_INSTRUCTIONS.get(
            (preset or "").strip().lower(),
            "请结合当前文档内容给出下一段写作建议。",
        )
    messages.append({"role": "user", "content": resolved_instruction})
    return messages


def build_wiki_router(*, deps: RouteDeps) -> APIRouter:
    router = APIRouter()

    def _store():
        store = deps.wiki_store
        if store is None or not deps.config.wiki.enabled:
            raise HTTPException(status_code=404, detail="Wiki is disabled.")
        return store

    @router.get("/api/wiki/index")
    async def wiki_index(request: Request) -> JSONResponse:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(status_code=403, detail="Wiki is loopback-only.")
        kind = request.query_params.get("kind") or "topic"
        tag = request.query_params.get("tag") or ""
        try:
            limit = max(1, min(200, int(request.query_params.get("limit") or 100)))
        except ValueError:
            limit = 100
        items = await _store().list_pages(kind=kind, tag=tag, limit=limit)
        return JSONResponse({"items": items})

    @router.get("/api/wiki/page")
    async def wiki_page(request: Request) -> JSONResponse:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(status_code=403, detail="Wiki is loopback-only.")
        path = str(request.query_params.get("path") or "").strip()
        if not path:
            raise HTTPException(status_code=400, detail="path is required.")
        try:
            page = await _store().read_page(path)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail="Wiki read failed.") from exc
        return JSONResponse(page)

    @router.put("/api/wiki/page")
    async def wiki_page_update(request: Request) -> JSONResponse:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(status_code=403, detail="Wiki is loopback-only.")
        try:
            body = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Invalid JSON payload.") from exc
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="Payload must be an object.")
        path = str(body.get("path") or "").strip()
        if not path:
            raise HTTPException(status_code=400, detail="path is required.")
        if "markdown" not in body or not isinstance(body.get("markdown"), str):
            raise HTTPException(status_code=400, detail="markdown string is required.")
        base_revision = body.get("base_revision")
        if base_revision is not None and not isinstance(base_revision, str):
            raise HTTPException(status_code=400, detail="base_revision must be a string.")
        title = body.get("title")
        if title is not None and not isinstance(title, str):
            raise HTTPException(status_code=400, detail="title must be a string.")
        tags = body.get("tags")
        if tags is not None and not isinstance(tags, list):
            raise HTTPException(status_code=400, detail="tags must be a list of strings.")
        try:
            updated = await _store().update_page(
                path,
                body["markdown"],
                base_revision=base_revision,
                title=title,
                tags=tags,
            )
        except RevisionConflictError as exc:
            return JSONResponse(
                {
                    "detail": "Revision conflict",
                    "path": exc.path,
                    "current_revision": exc.current_revision,
                },
                status_code=409,
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail="Wiki update failed.") from exc
        return JSONResponse(updated)

    @router.post("/api/wiki/page")
    async def wiki_page_create(request: Request) -> JSONResponse:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(status_code=403, detail="Wiki is loopback-only.")
        try:
            body = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Invalid JSON payload.") from exc
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="Payload must be an object.")
        title = str(body.get("title") or "").strip()
        kind = str(body.get("kind") or "doc").strip().lower()
        markdown = str(body.get("markdown") or "")
        origin = str(body.get("origin") or "").strip().lower()
        tags = body.get("tags")
        if tags is not None and not isinstance(tags, list):
            raise HTTPException(status_code=400, detail="tags must be a list of strings.")
        try:
            created = await _store().create_page(
                title=title,
                kind=kind,
                markdown=markdown,
                tags=tags,
                origin=origin,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail="Wiki create failed.") from exc
        return JSONResponse(created, status_code=201)

    @router.delete("/api/wiki/page")
    async def wiki_page_delete(request: Request) -> JSONResponse:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(status_code=403, detail="Wiki is loopback-only.")
        path = str(request.query_params.get("path") or "").strip()
        if not path:
            raise HTTPException(status_code=400, detail="path is required.")
        try:
            result = await _store().delete_page(path)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail="Wiki delete failed.") from exc
        return JSONResponse(result)

    @router.post("/api/wiki/inline-assist")
    async def wiki_inline_assist(request: Request) -> StreamingResponse:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(status_code=403, detail="Wiki is loopback-only.")
        try:
            body = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Invalid JSON payload.") from exc
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="Payload must be an object.")

        doc_path = str(body.get("doc_path") or "").strip()
        doc_title = str(body.get("doc_title") or "").strip()
        markdown = str(body.get("markdown") or "")
        selected_text = str(body.get("selected_text") or "")
        instruction = str(body.get("instruction") or "")
        preset = str(body.get("preset") or "custom").strip().lower()
        raw_history = body.get("history")
        history: List[Dict[str, str]] = (
            [item for item in raw_history if isinstance(item, dict)]
            if isinstance(raw_history, list)
            else []
        )

        linked_lines: List[str] = []
        store = deps.wiki_store
        if store is not None and deps.config.wiki.enabled and doc_path:
            try:
                page = await store.read_page(doc_path)
                if not doc_title:
                    doc_title = str(page.get("title") or "")
                if not markdown.strip():
                    markdown = str(page.get("markdown") or "")
                neighbors = page.get("neighbors") or {}
                for group_label, key in (("主题", "topics"), ("来源", "sources")):
                    entries = neighbors.get(key) or []
                    for entry in entries[:6]:
                        label = str(entry.get("title") or entry.get("path") or "").strip()
                        summary = str(entry.get("summary") or "").strip()
                        if label:
                            line = f"- [{group_label}] [[{label}]]"
                            if summary:
                                line += f"：{summary[:120]}"
                            linked_lines.append(line)
            except Exception:
                pass

        messages = _build_inline_assist_messages(
            doc_title=doc_title,
            doc_path=doc_path,
            markdown=markdown,
            selected_text=selected_text,
            instruction=instruction,
            preset=preset,
            history=history,
            linked_context="\n".join(linked_lines),
        )

        llm_router = getattr(deps.hub, "llm_router", None) if deps.hub is not None else None

        async def _event_stream() -> AsyncIterator[str]:
            if llm_router is None:
                payload = json.dumps(
                    {"type": "error", "message": "当前未配置可用的语言模型。"},
                    ensure_ascii=False,
                )
                yield f"data: {payload}\n\n"
                return
            accumulated: List[str] = []
            try:
                profile = llm_router.get_profile()
                async for chunk in llm_router.stream_chat(messages, profile_name=profile.name):
                    if not chunk:
                        continue
                    accumulated.append(chunk)
                    payload = json.dumps(
                        {"type": "delta", "text": chunk},
                        ensure_ascii=False,
                    )
                    yield f"data: {payload}\n\n"
                done_payload = json.dumps(
                    {"type": "done", "text": "".join(accumulated)},
                    ensure_ascii=False,
                )
                yield f"data: {done_payload}\n\n"
            except Exception as exc:
                logger.warning("Inline assist stream failed: %s", exc)
                err_payload = json.dumps(
                    {"type": "error", "message": f"生成失败：{exc}"},
                    ensure_ascii=False,
                )
                yield f"data: {err_payload}\n\n"

        return StreamingResponse(
            _event_stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    @router.get("/api/wiki/search")
    async def wiki_search(request: Request) -> JSONResponse:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(status_code=403, detail="Wiki is loopback-only.")
        query = str(request.query_params.get("q") or "").strip()
        if not query:
            return JSONResponse({"items": []})
        try:
            limit = max(1, min(100, int(request.query_params.get("limit") or 30)))
        except ValueError:
            limit = 30
        items = await _store().search(query, limit=limit)
        return JSONResponse({"items": items})

    @router.post("/api/wiki/privacy")
    async def wiki_privacy(request: Request) -> JSONResponse:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(status_code=403, detail="Wiki is loopback-only.")
        try:
            body = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Invalid JSON payload.") from exc
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="Payload must be an object.")
        path = str(body.get("path") or "").strip()
        if not path:
            raise HTTPException(status_code=400, detail="path is required.")
        try:
            result = await _store().set_private(
                path, bool(body.get("private", True))
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return JSONResponse(result)

    return router

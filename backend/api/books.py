import hashlib
import logging
import os
import tempfile
from pathlib import Path
from time import monotonic
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, RedirectResponse
from pydantic import BaseModel, Field, StrictBool, field_validator
from starlette.requests import ClientDisconnect

from backend.books.pipeline import ARTIFACTS, ProcessingOptions
from backend.books.shelf import DEFAULT_ID, PublicationProblem, Shelf
from backend.config import FRONTEND, MAX_UPLOAD, UPLOAD_LIMIT_DETAIL
from backend.observability.diagnostics import book_ref, elapsed_ms, log_input, log_output
from backend.reading.graph import GRAPH_ERRORS, BuildConflict, GraphIndex
from backend.reading.learning import build_guide
from backend.reading.atlas import project_graph


router = APIRouter()
LOG = logging.getLogger("book_assistant.app")


class BookMetadataUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=120)
    author: str | None = Field(default=None, max_length=100)

    @field_validator("title", "author", mode="before")
    @classmethod
    def trim_text(cls, value):
        return value.strip() if isinstance(value, str) else value


class BookPublicationUpdate(BaseModel):
    published: StrictBool


@router.get("/", include_in_schema=False)
def home():
    return FileResponse(FRONTEND / "pages/shelf/index.html", headers={"Cache-Control": "no-cache"})


@router.get("/updates", include_in_schema=False)
def updates_page():
    return FileResponse(FRONTEND / "pages/updates/index.html", headers={"Cache-Control": "no-cache"})


@router.get("/roundtable", include_in_schema=False)
def roundtable_page():
    return FileResponse(FRONTEND / "pages/roundtable/index.html", headers={"Cache-Control": "no-cache"})


@router.get("/books/{book_id}", include_in_schema=False)
def reader(book_id: str, request: Request):
    book = get_book(request.app.state.shelf, book_id)
    if not book["published"]:
        return RedirectResponse(f"/?shelf={book['shelf_state']}", status_code=303)
    ensure_readable(book)
    return FileResponse(FRONTEND / "pages/reader/index.html", headers={"Cache-Control": "no-cache"})


@router.get("/books/{book_id}/processing", include_in_schema=False)
def book_processing_page():
    return FileResponse(FRONTEND / "pages/book-processing/index.html", headers={"Cache-Control": "no-cache"})


def get_book(shelf: Shelf, book_id, ready=False):
    book = shelf.get(book_id)
    if book is None:
        raise HTTPException(404, "书架中没有这本书")
    if ready:
        ensure_readable(book)
    return book


def ensure_readable(book):
    if not book["published"]:
        if book["shelf_state"] == "pending":
            raise HTTPException(409, "这本书还未上架，请在书架的「待上架」中完成加工并上架。")
        raise HTTPException(409, "这本书已下架，请在书架的「已下架」中重新上架后再使用。")
    if not book["can_read"]:
        raise HTTPException(409, "这本书还没有完成处理")


@router.get("/api/books")
def books(request: Request, include_unlisted: bool = False):
    return request.app.state.shelf.all(include_unlisted)


@router.post("/api/books", status_code=202)
async def upload_book(request: Request, filename: str = Query(max_length=255),
                      title: str = Query(default="", max_length=120), author: str = Query(default="", max_length=100)):
    filename = filename.replace("\\", "/").rsplit("/", 1)[-1].strip()
    media = request.headers.get("content-type", "").split(";")[0]
    supported = media in {"application/pdf", "application/octet-stream"}
    raw_length = request.headers.get("content-length", "")
    length_digits = raw_length.lstrip("0") or "0"
    has_length = raw_length.isascii() and raw_length.isdecimal()
    declared_length = int(length_digits) if has_length and len(length_digits) <= 20 else None
    log_input("api.books.upload", content_type=media if supported else "unsupported", declared_bytes=declared_length,
              extension="pdf" if filename.lower().endswith(".pdf") else "other", max_bytes=MAX_UPLOAD,
              title_override=bool(title.strip()), author_override=bool(author.strip()),
              previews={"filename": filename, "title": title, "author": author})
    if not supported:
        log_output(reason="unsupported_content_type")
        LOG.warning("upload.reject reason=unsupported_content_type")
        raise HTTPException(415, "请选择 PDF 文件")
    if not filename.lower().endswith(".pdf"):
        log_output(reason="invalid_extension")
        LOG.warning("upload.reject reason=invalid_extension")
        raise HTTPException(422, "文件名必须以 .pdf 结尾")
    new_title = title.strip() or filename[:-4].strip().strip("《》").strip() or "未命名书籍"
    if has_length and (declared_length is None or declared_length > MAX_UPLOAD):
        log_output(reason="declared_size_over_limit")
        LOG.warning("upload.reject reason=declared_size_over_limit limit_bytes=%s", MAX_UPLOAD)
        raise HTTPException(413, UPLOAD_LIMIT_DETAIL)

    shelf = request.app.state.shelf
    digest = hashlib.sha256()
    head = bytearray()
    length = 0
    start = monotonic()
    with tempfile.NamedTemporaryFile(dir=shelf.folder, prefix="upload-", suffix=".tmp", delete=False) as stream:
        temp = Path(stream.name)
        try:
            async for block in request.stream():
                length += len(block)
                if length > MAX_UPLOAD:
                    log_output(reason="received_size_over_limit", received_bytes=length)
                    LOG.warning("upload.reject reason=received_size_over_limit received_bytes=%s limit_bytes=%s", length, MAX_UPLOAD)
                    raise HTTPException(413, UPLOAD_LIMIT_DETAIL)
                head.extend(block[:1024 - len(head)])
                if len(head) == 1024 and b"%PDF-" not in head:
                    log_output(reason="invalid_pdf_header", received_bytes=length)
                    LOG.warning("upload.reject reason=invalid_pdf_header received_bytes=%s", length)
                    raise HTTPException(422, "文件内容不是有效的 PDF")
                digest.update(block)
                stream.write(block)
            if b"%PDF-" not in head:
                log_output(reason="invalid_pdf_header", received_bytes=length)
                LOG.warning("upload.reject reason=invalid_pdf_header received_bytes=%s", length)
                raise HTTPException(422, "文件内容不是有效的 PDF")
            stream.close()
            added, duplicate = shelf.register(temp, digest.hexdigest(), new_title[:120], author.strip(), filename,
                                               title_override=bool(title.strip()))
            log_output(book=book_ref(added["id"]), received_bytes=length, duplicate=duplicate, returned_status=added["status"],
                       returned_stage=added["stage"], can_read=added["can_read"])
            LOG.info("upload.accepted book=%s bytes=%s duplicate=%s state=%s time_ms=%s", book_ref(added["id"]),
                     length, duplicate, added["status"], elapsed_ms(start))
            return {"book": added, "duplicate": duplicate}
        except ClientDisconnect:
            log_output(reason="client_disconnected", received_bytes=length)
            LOG.info("upload.disconnected received_bytes=%s time_ms=%s", length, elapsed_ms(start))
            raise HTTPException(400, "文件上传中断，请重新上传。") from None
        finally:
            stream.close()
            temp.unlink(missing_ok=True)


@router.get("/api/book")
def default_book(request: Request):
    return {**book_detail(DEFAULT_ID, request), "pdf_url": "/api/book/pdf"}


@router.get("/api/books/{book_id}")
def book_detail(book_id: str, request: Request):
    models = request.app.state.models
    profile = models.active()
    if not profile.configured:
        profile = next(iter(models.candidates()), profile)
    return {**get_book(request.app.state.shelf, book_id), "model_configured": profile.configured,
            "graph_available": bool(os.getenv("BOOK_LIGHTRAG_URL", "").strip()),
            "model_label": profile.label if profile.configured else None}


@router.patch("/api/books/{book_id}")
def edit_book_metadata(book_id: str, changes: BookMetadataUpdate, request: Request):
    log_input("api.books.metadata", book=book_ref(book_id), title_changed=changes.title is not None,
              author_changed=changes.author is not None, previews={"title": changes.title, "author": changes.author})
    get_book(request.app.state.shelf, book_id)
    book = request.app.state.shelf.update_metadata(book_id, changes.title, changes.author)
    log_output(title_chars=len(book["title"]), author_chars=len(book["author"]),
               previews={"title": book["title"], "author": book["author"]})
    return book


@router.put("/api/books/{book_id}/publication")
def update_publication(book_id: str, changes: BookPublicationUpdate, request: Request):
    log_input("api.books.publication", book=book_ref(book_id), published=changes.published)
    try:
        book = request.app.state.shelf.set_published(book_id, changes.published)
    except PublicationProblem as error:
        raise HTTPException(409, str(error)) from None
    if book is None:
        raise HTTPException(404, "书架中没有这本书")
    log_output(published=book["published"], returned_status=book["status"])
    return book


@router.post("/api/books/{book_id}/retry", status_code=202)
def retry_book(book_id: str, request: Request):
    log_input("api.books.retry", book=book_ref(book_id))
    get_book(request.app.state.shelf, book_id)
    if not request.app.state.shelf.retry(book_id):
        log_output(reason="book_not_retryable")
        raise HTTPException(409, "只能重试处理失败或仍有待补录页的书籍")
    book = get_book(request.app.state.shelf, book_id)
    log_output(returned_status=book["status"], returned_stage=book["stage"], review_pages=len(book["review_pages"]))
    return book


@router.post("/api/books/{book_id}/processing", status_code=202)
def start_processing(book_id: str, options: ProcessingOptions, request: Request):
    shelf = request.app.state.shelf
    get_book(shelf, book_id)
    if options.wants_graph and not os.getenv("BOOK_LIGHTRAG_URL", "").strip():
        raise HTTPException(409, "知识图谱服务尚未配置，请先选择基础模式。")
    log_input("api.books.processing", book=book_ref(book_id), **options.model_dump())
    if not shelf.start_processing(book_id, options):
        raise HTTPException(409, "这本书已经在加工队列中。")
    book = get_book(shelf, book_id)
    log_output(returned_status=book["status"], returned_stage=book["stage"])
    return book


@router.get("/api/books/{book_id}/artifacts/{name}")
def processing_artifact(book_id: str, name: str, request: Request):
    shelf = request.app.state.shelf
    book = get_book(shelf, book_id)
    if name not in ARTIFACTS or not (path := shelf.artifact(book_id, name)) or not path.is_file():
        raise HTTPException(404, "这项加工成果暂未生成。")
    _, filename, media_type = ARTIFACTS[name]
    return FileResponse(path, media_type=media_type, filename=f"{book['title']}-{filename}",
                        headers={"Cache-Control": "no-cache"})


@router.get("/api/book/pdf", include_in_schema=False)
@router.get("/api/books/{book_id}/pdf", include_in_schema=False)
def pdf(request: Request, book_id: str = DEFAULT_ID):
    book = get_book(request.app.state.shelf, book_id)
    path = request.app.state.shelf.pdf(book_id)
    if not path.is_file():
        raise HTTPException(404, "找不到原书 PDF")
    return FileResponse(path, media_type="application/pdf", filename=book["filename"], content_disposition_type="inline")


@router.get("/api/books/{book_id}/cover", include_in_schema=False)
def cover(book_id: str, request: Request):
    book = get_book(request.app.state.shelf, book_id)
    if not book["can_read"]:
        raise HTTPException(409, "这本书还没有完成处理")
    path = request.app.state.shelf.cover(book_id)
    if not path.is_file():
        raise HTTPException(404, "找不到封面")
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})


@router.get("/api/books/{book_id}/guide")
def guide(book_id: str, request: Request):
    book = get_book(request.app.state.shelf, book_id, ready=True)
    return build_guide(book, request.app.state.shelf.library(book_id))


@router.post("/api/books/{book_id}/graph/{action}")
def graph_action(request: Request, book_id: str, action: Literal["status", "start", "stop", "mix", "hybrid", "pause-build", "resume-build"]):
    if request.headers.get("X-Book-Graph") != "1":
        raise HTTPException(403, "请从加工详情页操作。")
    shelf = request.app.state.shelf
    get_book(shelf, book_id, ready=True)
    if not os.getenv("BOOK_LIGHTRAG_URL", "").strip():
        return {"state": "disabled"}
    if action in {"pause-build", "resume-build"} and request.headers.get("X-Graph-Scope") != "workspace":
        raise HTTPException(403, "请确认操作会影响整个建图工作区。")
    graph = GraphIndex(shelf, book_id, shelf.library(book_id))
    try:
        return {"state": graph.update(action, monitor=True), "mode": graph.mode, "progress": graph.progress}
    except BuildConflict as exc:
        raise HTTPException(409, str(exc)) from None
    except GRAPH_ERRORS:
        raise HTTPException(502, "暂时无法读取知识图谱，请稍后重试。原文问答仍可使用。") from None


@router.get("/atlas", include_in_schema=False)
def atlas_page():
    return FileResponse(FRONTEND / "pages/atlas/index.html", headers={"Cache-Control": "no-cache"})


@router.get("/api/atlas/models")
def graph_models(request: Request):
    client = GraphIndex(request.app.state.shelf, "configuration", None)
    if not client.url:
        return {"state": "disabled"}
    try:
        result = client.request("/health")
        config = result["configuration"]
        return {"state": result["status"], "chat": config["llm_model"],
                "embedding": config["embedding_model"], "provider": config["embedding_binding"]}
    except GRAPH_ERRORS:
        return {"state": "offline"}


@router.get("/api/atlas")
def atlas(request: Request, focus: str = Query("", max_length=200)):
    from urllib.parse import quote

    shelf = request.app.state.shelf
    books, versions, mappings = [], {}, {}
    client = None
    for book in shelf.all():
        if not book["can_read"]:
            continue
        key = book["id"]
        graph = GraphIndex(shelf, key, None)
        state = "disabled" if not graph.url else "idle"
        if graph.path and graph.path.is_file():
            try:
                graph.library = shelf.library(key)
                state = graph.update(monitor=True)
                if state in {"ready", "paused"}:
                    versions[f"book-{graph.version}.txt"] = key
                    if graph.sources.get("document"):
                        mappings[graph.sources["document"]] = (key, graph.sources["ids"])
                    client = graph
            except GRAPH_ERRORS:
                state = "offline"
        books.append(dict(id=key, title=book["title"], state=state, mode=graph.mode, progress=graph.progress))
    view = dict(books=books, nodes=[], edges=[], truncated=False)
    if client:
        try:
            label = quote(focus, safe="") if focus else "*"
            raw = client.request(f"/graphs?label={label}&max_depth=2&max_nodes=1000")
            view.update(project_graph(raw, versions, mappings))
        except GRAPH_ERRORS:
            view["offline"] = True
    return view


@router.get("/api/books/{book_id}/mentions")
def mentions(request: Request, book_id: str, name: str = Query(min_length=1, max_length=200),
             chunks: list[str] = Query(default=[], max_length=5)):
    from backend.reading.atlas import matches

    shelf = request.app.state.shelf
    get_book(shelf, book_id, ready=True)
    return matches(shelf.library(book_id), name, chunks)

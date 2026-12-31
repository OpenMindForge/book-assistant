"""Opt-in LightRAG server adapter. Remote strings never become citation text."""
import hashlib
import json
import os
import re
import time
from functools import cached_property
from pathlib import Path
from threading import Lock

import httpx

from backend.reading.library import CHAPTER_OVERVIEW
from backend.reading.graph_document import GraphDocument


GRAPH_ERRORS = (httpx.HTTPError, httpx.InvalidURL, OSError, ValueError, KeyError, TypeError, AttributeError)
MARK = re.compile(r"\[BA:([a-f0-9]{24}):(\d{1,8})\]")
LOCKS = [Lock() for _ in range(32)]


CONTROL_LOCK = Lock()


class BuildConflict(Exception):
    """A stale UI request must not stop a different job."""


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def extraction_progress(doc, pipeline, previous=None):
    """Only count extraction messages carrying this document's chunk prefix."""
    meta = doc.get("metadata") or {}
    start = meta.get("process_start_time")
    total = doc.get("chunks_count") or 0
    key = doc.get("id")
    stage = "queued"
    if doc["status"] in ("parsing", "analyzing"):
        stage = "preparing"
    if doc["status"] == "processing":
        stage = "extracting"
    done = None
    if previous and previous.get("start") == start:
        done = previous.get("done")
    if key and total:
        pattern = re.compile(r"Chunk (\d+) of (\d+) extracted \d+ Ent \+ \d+ Rel "
                             + re.escape(key) + r"-chunk-\d+\s*$")
        for line in pipeline.get("history_messages") or []:
            hit = pattern.search(line)
            if hit and int(hit[2]) == total and int(hit[1]) <= total:
                done = int(hit[1])
            if f"Phase 0: Writing recovery indexes for {key}:" in line:
                done = total
        if done == total:
            stage = "merging"
    if pipeline.get("busy") is False and not pipeline.get("pending_enqueues") and not pipeline.get("scanning"):
        if start and time.time() - start > 30:
            stage = "interrupted"
    if pipeline.get("recovery_required"):
        stage = "interrupted"
    if pipeline.get("unavailable"):
        stage = "unavailable"
    return dict(stage=stage, start=start, total=total, done=done)


class GraphIndex:
    def __init__(self, shelf, book_id, library):
        self.url = os.getenv("BOOK_LIGHTRAG_URL", "").strip().rstrip("/")
        self.mode = os.getenv("BOOK_LIGHTRAG_MODE", "mix")
        if self.mode not in {"mix", "hybrid", "local", "global"}:
            self.mode = "mix"
        self.progress = None
        self.sources = {}
        self.library = library
        self.book_id = book_id
        key = digest(book_id)
        self.lock = LOCKS[int(key[:2], 16) % len(LOCKS)]
        self.path = Path(shelf.folder) / "graph" / (key + ".json") if self.url else None

    @cached_property
    def version(self):
        # Scope markers to this book and this exact local revision, even with shared servers.
        return digest(self.book_id + ":" + self.library.graph_revision)[:24]

    def document(self):
        return GraphDocument(self.version, self.library.passages).document()

    def request(self, route, payload=None):
        url = httpx.URL(self.url)
        if not url.host or url.userinfo or url.query or url.fragment or not (
            url.scheme == "https" or url.scheme == "http" and url.host in {"localhost", "127.0.0.1", "::1"}
        ):
            raise ValueError("Use HTTPS or loopback HTTP")
        key = os.getenv("BOOK_LIGHTRAG_API_KEY", "").strip()
        headers = {"X-API-Key": key} if key else {}
        timeout = 20 if route == "/documents/text" else 5
        if route == "/query/data":
            # Keyword extraction may require a separate LLM call.
            seconds = os.getenv("BOOK_LIGHTRAG_QUERY_TIMEOUT", "").strip()
            if re.fullmatch(r"[0-9]{1,3}", seconds) and 1 <= int(seconds) <= 300:
                timeout = int(seconds)
        with httpx.Client(headers=headers, trust_env=False, timeout=httpx.Timeout(timeout, connect=5)) as client:
            response = client.request("GET" if payload is None else "POST", self.url + route, json=payload)
            response.raise_for_status()
            result = response.json()
        if not isinstance(result, dict) or result.get("status") in ("failure", "error", "failed"):
            raise ValueError("LightRAG request failed")
        return result

    def read(self):
        if not self.path or not self.path.is_file():
            return {"state": "idle" if self.url else "disabled"}
        info = json.loads(self.path.read_text(encoding="utf8"))
        if info["version"] != self.version or info["server"] != digest(self.url):
            return {"state": "stale"}
        self.sources = info.get("sources", {})
        if info.get("mode") in {"mix", "hybrid", "global", "local"}:
            self.mode = info["mode"]
        return info

    def save(self, state, track, progress=None):
        info = dict(state=state, mode=self.mode, track=track, version=self.version, server=digest(self.url))
        if self.sources:
            info["sources"] = self.sources
        if progress:
            info["progress"] = progress
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps(info), encoding="utf8")
        temp.replace(self.path)
        return info

    def control(self, action, info, docs):
        # Both commands are workspace-wide. Verify this track is still eligible.
        with CONTROL_LOCK:
            pipeline = self.request("/documents/pipeline_status")
            if pipeline.get("destructive_busy") or pipeline.get("recovery_required"):
                raise BuildConflict("图谱服务正在维护，请稍后刷新。")
            previous = info.get("progress") or {}
            if len(docs) != 1:
                raise BuildConflict("当前任务状态已变化，请刷新进度。")
            doc = docs[0]
            progress = extraction_progress(doc, pipeline, previous)
            if action == "pause-build":
                if (not pipeline.get("busy") or pipeline.get("cancellation_requested")
                        or doc["status"] not in {"processing", "parsing", "analyzing"}):
                    raise BuildConflict("任务未运行或正在暂停，请刷新进度。")
                result = self.request("/documents/cancel_pipeline", {})
                if result.get("status") != "cancellation_requested":
                    raise BuildConflict("任务状态已变化，请刷新进度。")
                progress["stage"] = "pausing"
            else:
                if pipeline.get("busy") or pipeline.get("pending_enqueues"):
                    raise BuildConflict("工作区仍有任务运行，请等任务停止后再恢复。")
                if doc["status"] != "failed" and progress["stage"] != "interrupted":
                    raise BuildConflict("任务未暂停，请刷新进度。")
                if time.time() - previous.get("requested", 0) < 15:
                    raise BuildConflict("已提交恢复请求，请等待进度更新。")
                result = self.request("/documents/reprocess_failed", {})
                if result.get("status") != "reprocessing_started":
                    raise BuildConflict("服务未接受恢复请求，请刷新进度。")
                progress = dict(previous or progress, stage="resuming", requested=time.time())
            self.progress = progress
            self.save("building", info["track"], progress)
            return "building"

    def update(self, action="status", *, monitor=False):
        if not self.url:
            return "disabled"
        with self.lock:
            info = self.read()
            if action in {"pause-build", "resume-build"}:
                if info["state"] != "building":
                    raise BuildConflict("建图状态已变化，请刷新进度。")
                docs = self.request("/documents/track_status/" + info["track"])["documents"]
                return self.control(action, info, docs)
            if action in {"mix", "hybrid"} and info["state"] in {"ready", "paused"}:
                self.mode = action
                self.save("ready", info["track"])
                return "ready"
            if action == "stop":
                if info["state"] == "ready":
                    self.save("paused", info["track"])
                return self.read()["state"]
            if action == "start" and info["state"] == "paused":
                self.save("ready", info["track"])
                return "ready"
            if action == "start" and info["state"] in {"idle", "stale", "failed"}:
                document = GraphDocument(self.version, self.library.passages)
                result = self.request("/documents/text", document.payload())
                track = result.get("track_id")
                if not isinstance(track, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,200}", track):
                    raise ValueError("Missing track id")
                self.sources = {"ids": document.prepared[0]}
                self.save("building", track)
                return "building"
            if info["state"] == "building":
                track = info["track"]
                result = self.request("/documents/track_status/" + track)
                docs = result["documents"]
                statuses = [item["status"] for item in docs]
                previous = info.get("progress") or {}
                waiting = time.time() - previous.get("requested", 0) < 30
                if "failed" in statuses:
                    if waiting and previous.get("stage") == "resuming":
                        self.progress = previous
                        return "building"
                    if previous.get("stage") in {"pausing", "suspended"} or any(
                            "cancel" in str(d.get("error_msg", "")).lower() for d in docs):
                        self.progress = dict(previous, stage="suspended")
                        if previous != self.progress:
                            self.save("building", track, self.progress)
                        return "building"
                    self.save("failed", track)
                    return "failed"
                if statuses and all(item == "processed" for item in statuses):
                    # Only trust ordinal chunk IDs after verifying source and count.
                    doc = docs[0]
                    if (self.sources.get("ids") and len(docs) == 1 and doc.get("file_path") == f"book-{self.version}.txt"
                            and doc.get("chunks_count") == len(self.sources.get("ids", []))
                            and doc.get("id")):
                        self.sources["document"] = doc["id"]
                    else:
                        self.sources = {}
                    self.save("ready", track)
                    return "ready"
                if monitor and docs:
                    try:
                        pipeline = self.request("/documents/pipeline_status")
                    except GRAPH_ERRORS:
                        pipeline = {"unavailable": True}
                    self.progress = extraction_progress(docs[0], pipeline, previous)
                    if pipeline.get("cancellation_requested") and pipeline.get("busy"):
                        self.progress["stage"] = "pausing"
                    elif waiting and previous.get("stage") == "resuming" and self.progress["start"] == previous.get("start"):
                        self.progress = previous
                    if self.progress != previous:
                        self.save("building", track, self.progress)
            return info["state"]

    def hits(self, question):
        result = self.request("/query/data", {"mode": self.mode, "query": question,
                                             "top_k": 20, "chunk_top_k": 20})
        data = result["data"]
        self.stats = {"graph_entities": len(data.get("entities") or []),
                      "graph_relations": len(data.get("relationships") or []),
                      "graph_chunks": len(data["chunks"])}
        found = {}
        for chunk in result["data"]["chunks"]:
            for version, number in MARK.findall(chunk["content"]):
                i = int(number)
                if version == self.version and i < len(self.library.passages):
                    p = self.library.passages[i]
                    found[p.id] = p
        return list(found.values())[:6]


def augment(shelf, book_id, library, question, local, attributes):
    attributes["retrieval"] = "local"
    if (not os.getenv("BOOK_LIGHTRAG_URL") or re.search(r"第\s*\d+\s*页", question)
            or CHAPTER_OVERVIEW.search(re.sub(r"\s+", "", question))):
        return local
    try:
        graph = GraphIndex(shelf, book_id, library)
        state = graph.read()["state"]
        if state == "building":
            state = graph.update()
        if state != "ready":
            return local
        hits = graph.hits(question)
    except GRAPH_ERRORS:
        attributes["retrieval"] = "local_fallback"
        return local
    attributes.update(graph_hits=len(hits), graph_mode=graph.mode, **graph.stats)
    if not hits:
        return local
    if graph.mode == "hybrid":
        attributes["retrieval"] = "graph"
        return hits
    attributes["retrieval"] = "lightrag+local"
    # Keep the strongest lexical match and reserve room for semantic matches.
    merged = local[:1] + hits[:2] + local[1:4] + hits[2:] + local[4:]
    return list({p.id: p for p in merged}.values())[:15]

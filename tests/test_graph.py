import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from types import SimpleNamespace
from unittest.mock import patch

import httpx

from backend.app import app
from backend.reading import qa, roundtable
from backend.reading.graph import GraphIndex, augment
from backend.reading.library import Library


class GraphTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        self.path = folder / 'passages.jsonl'
        self.path.write_text('\n'.join(json.dumps(dict(chunk_id=f'C{i}', section_title='章节',
            chap_path=f'第{i}章', type='正文', text=t, pdf_page_span=[i, i]))
            for i, t in enumerate(['现金流分析', '学会倾听', '管理支出'], 1)), encoding='utf8')
        self.lib = Library(self.path)
        self.shelf = SimpleNamespace(folder=folder, library=lambda _: self.lib,
                                     get=lambda _: dict(published=True, can_read=True))
        self.enterContext(patch.object(app.state, 'shelf', self.shelf, create=True))
        self.enterContext(patch.dict(os.environ, BOOK_LIGHTRAG_URL='http://localhost:9621',
                                     BOOK_LIGHTRAG_API_KEY='fixture-graph', BOOK_LIGHTRAG_MODE='mix'))
        self.graph = GraphIndex(self.shelf, 'carnegie', self.lib)
        self.calls = []
        client = httpx.Client
        self.enterContext(patch('backend.reading.graph.httpx.Client', side_effect=lambda **kw:
                                client(transport=httpx.MockTransport(self.respond), **kw)))

    def respond(self, request):
        self.calls.append(request.url.path)
        self.assertEqual(request.headers['X-API-Key'], 'fixture-graph')
        if request.url.path == '/documents/text':
            self.document = json.loads(request.content)['text']
            return httpx.Response(200, json={'track_id': 'mock'})
        if request.url.path == '/documents/track_status/mock':
            return httpx.Response(200, json={'documents': [{'status': 'processed'}]})
        self.assertEqual(request.url.path, '/query/data')
        self.assertEqual(json.loads(request.content)['mode'], 'mix')
        other = GraphIndex(self.shelf, 'other', self.lib)
        mark = self.document.split('\n\n')[-1].split()[0]
        chunks = [other.document(), mark + '假的原文', mark, '无来源']
        return httpx.Response(200, json={'data': {'chunks': [{'content': s} for s in chunks]}})

    def test_graph_scope_and_sources(self):
        from backend.reading.atlas import project_graph, matches
        props = {"file_path": "allowed", "description": "public"}
        raw = {"nodes": [{"id": n, "properties": {"file_path": path, "description": "summary"}}
                         for n, path in [("A", "allowed"), ("B", "allowed<SEP>hidden"), ("C", "hidden")]],
               "edges": [{"source": "A", "target": n, "properties": props} for n in ["B", "C"]]}
        result = project_graph(raw, {"allowed": "book"})
        self.assertEqual([n["id"] for n in result["nodes"]], ["A", "B"])
        self.assertFalse(result["nodes"][1]["description"])
        self.assertEqual(len(result["edges"]), 1)
        self.assertEqual(matches(self.lib, "管理支出")[0]["pages"], (3, 3))
        self.assertFalse(matches(self.lib, "不存在"))

    def test_remote_chunk_reference_returns_original_verified_pages(self):
        from backend.reading.atlas import matches, project_graph
        from backend.reading.graph_document import GraphDocument
        from dataclasses import replace

        long = replace(self.lib.passages[1], text="正文。" * 2000)
        chunks = list(GraphDocument(self.graph.version, [long]).parts())
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(key == long.id and len(text.encode()) <= 4096 for key,text in chunks))
        self.assertEqual("".join(text.split("\n", 1)[1] for _, text in chunks), long.text)
        self.graph.update("start")
        source = f"book-{self.graph.version}.txt"
        ready = {"status":"processed", "file_path":source, "id":"doc-test", "chunks_count":3}
        with patch.object(GraphIndex, "request", return_value={"documents":[ready]}):
            self.assertEqual(self.graph.update(), "ready")
        refs = self.graph.read()["sources"]
        props = {"file_path":source, "source_id":"doc-test-chunk-001<SEP>doc-other-chunk-000"}
        graph = project_graph({"nodes":[{"id":"听取意见","properties":props}], "edges":[]},
                              {source:"book"}, {refs["document"]:("book",refs["ids"])})
        ids = graph["nodes"][0]["refs"]["book"]
        result = matches(self.lib, "听取意见", ids)
        self.assertEqual((result[0]["chunk"], result[0]["pages"], result[0]["text"]), ("C2",(2,2),"学会倾听"))

    async def test_build_controls_confirm_scope_and_keep_track(self):
        self.graph.save("building", "mock", dict(start=1, total=10, done=3))
        url = "/api/books/carnegie/graph/"
        headers = {"X-Book-Graph":"1"}
        doc = dict(status="processing", id="doc-1", chunks_count=10, metadata={"process_start_time":1})
        track = {"documents":[doc]}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost",
                                     headers=headers) as api:
            self.assertEqual((await api.post(url+"pause-build")).status_code, 403)
            api.headers["X-Graph-Scope"]="workspace"
            with patch.object(GraphIndex,"request",side_effect=[
                track, {"busy":True}, {"status":"cancellation_requested"}]) as send:
                self.assertEqual((await api.post(url+"pause-build")).json()["progress"]["stage"], "pausing")
                self.assertEqual(send.call_args.args, ("/documents/cancel_pipeline", {}))
            doc.update(status="failed", error_msg="User cancelled")
            with patch.object(GraphIndex,"request",return_value=track):
                response = (await api.post(url+"status")).json()
                self.assertEqual(response["progress"]["stage"], "suspended")
                self.assertEqual(response["progress"]["done"], 3)
            with patch.object(GraphIndex,"request",side_effect=[track,{"busy":True}]):
                self.assertEqual((await api.post(url+"resume-build")).status_code,409)
            with patch.object(GraphIndex,"request",side_effect=[
                track,{"busy":False},{"status":"reprocessing_started"}]) as send:
                self.assertEqual((await api.post(url+"resume-build")).json()["progress"]["stage"],"resuming")
                self.assertEqual(send.call_args.args, ("/documents/reprocess_failed", {}))
            with patch.object(GraphIndex,"request",return_value=track):
                self.assertEqual(self.graph.update(),"building")
            self.assertEqual(self.graph.read()["track"],"mock")
            doc.update(status="processed")
            with patch.object(GraphIndex,"request",return_value=track):
                self.assertEqual(self.graph.update(),"ready")

    def test_mode_persistence(self):
        self.graph.update("start")
        self.graph.update()
        for action, state, mode in [("hybrid","ready","hybrid"), ("stop","paused","hybrid"), ("mix","ready","mix")]:
            self.graph.update(action)
            graph = GraphIndex(self.shelf, "carnegie", self.lib)
            self.assertEqual(graph.read()["state"], state)
            self.assertEqual(graph.mode, mode)

    def test_progress_scoped_to_document_and_attempt(self):
        from backend.reading.graph import extraction_progress
        doc = dict(id="doc-a", status="processing", chunks_count=106, metadata={"process_start_time": 1})
        history = ["Chunk 6 of 106 extracted 8 Ent + 25 Rel doc-a-chunk-005",
                   "Chunk 99 of 106 extracted 2 Ent + 4 Rel doc-b-chunk-098"]
        p = extraction_progress(doc, dict(busy=True, history_messages=history))
        self.assertEqual((p["stage"], p["done"], p["total"]), ("extracting", 6, 106))
        stopped = extraction_progress(doc, dict(busy=False), p)
        self.assertEqual((stopped["stage"], stopped["done"]), ("interrupted", 6))
        doc["metadata"]["process_start_time"] = 2
        self.assertIsNone(extraction_progress(doc, dict(busy=True), stopped)["done"])
        history.append("Chunk 106 of 106 extracted 3 Ent + 1 Rel doc-a-chunk-092")
        self.assertEqual(extraction_progress(doc, dict(busy=True, history_messages=history))["stage"], "merging")

    def test_query_timeout(self):
        self.document = self.graph.document()
        for value, expected in [('60', 60), ('0', 5), ('301', 5), ('invalid', 5)]:
            with patch.dict(os.environ, BOOK_LIGHTRAG_QUERY_TIMEOUT=value):
                self.graph.hits('现金流')
                timeout = httpx.Client.call_args.kwargs['timeout']
                self.assertEqual((timeout.read, timeout.connect), (expected, 5))

    async def test_opt_in_and_both_reading_paths(self):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://localhost') as api:
            url = '/api/books/carnegie/graph/'
            self.assertEqual((await api.post(url+'start')).status_code, 403)
            self.assertEqual(self.calls, [])
            api.headers['X-Book-Graph'] = '1'
            for action, status in [('start','building'), ('status','ready'), ('start','ready')]:
                self.assertEqual((await api.post(url+action)).json()['state'], status)
            self.assertEqual(self.calls.count('/documents/text'), 1)
            req = SimpleNamespace(question='现金流', mode='ask', history=[])
            _, hits, _ = await qa.retrieve(self.shelf, 'carnegie', req, None, None, None, monotonic())
            table = roundtable.retrieve(self.shelf, 'carnegie', req.question, '')
            for result in [hits, table]:
                self.assertEqual([p.id for p in result], ['C1','C3'])
                self.assertEqual(result[1].pages, (3,3))
                self.assertEqual(result[1].text, '管理支出')
            self.assertEqual((await api.post(url+'stop')).json()['state'], 'paused')
            self.assertEqual(roundtable.retrieve(self.shelf,'carnegie','现金流',''), hits[:1])
            self.assertEqual(self.calls.count('/query/data'), 2)

    def test_stale_and_direct_questions(self):
        self.graph.update('start')
        self.graph.update()
        for q in ['第 2 页', '第一章讲了什么？']:
            self.assertEqual(augment(self.shelf,'carnegie',self.lib,q,[],{}), [])
        self.assertNotIn('/query/data', self.calls)
        self.path.write_text(self.path.read_text(encoding='utf8').replace('C1','C10'), encoding='utf8')
        self.assertEqual(GraphIndex(self.shelf,'carnegie',Library(self.path)).update(), 'stale')

    def test_failure_and_disabled(self):
        self.graph.save('ready','mock')
        with patch.object(GraphIndex, 'request', side_effect=httpx.ReadTimeout('offline')) as call:
            for url in ['http://localhost:9621','']:
                os.environ['BOOK_LIGHTRAG_URL'] = url
                self.assertEqual(roundtable.retrieve(self.shelf,'carnegie','现金流',''), self.lib.passages[:1])
            call.assert_called_once()

    def test_pending_failed_retry_and_changed_server(self):
        self.assertEqual(self.graph.update('start'), 'building')
        with patch.object(GraphIndex, 'request', side_effect=[
            {'documents': []}, {'documents': [{'status': 'failed'}]},
        ]):
            self.assertEqual(self.graph.update(), 'building')
            self.assertEqual(self.graph.update(), 'failed')
        self.assertEqual(self.graph.update('start'), 'building')
        self.assertEqual(self.graph.update(), 'ready')
        with patch.dict(os.environ, BOOK_LIGHTRAG_URL='https://other.example.test'):
            graph = GraphIndex(self.shelf, 'carnegie', self.lib)
            self.assertEqual(graph.update(), 'stale')

    def test_invalid_response_never_replaces_local_text(self):
        self.graph.save('ready', 'mock')
        with patch.object(GraphIndex, 'request', return_value={'data': {'chunks': [None]}}):
            attributes = {}
            hits = augment(self.shelf, 'carnegie', self.lib, '现金流', self.lib.passages, attributes)
            self.assertIs(hits, self.lib.passages)
            self.assertEqual(attributes['retrieval'], 'local_fallback')

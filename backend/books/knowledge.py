"""Dispatch a committed graph request without holding the PDF import worker."""
import logging

from backend.observability.diagnostics import book_ref
from backend.reading.graph import GraphIndex


LOG = logging.getLogger("book_assistant.app")


class GraphSubmission:
    def __init__(self, shelf, factory=GraphIndex):
        self.shelf = shelf
        self.factory = factory

    def __call__(self, book_id):
        with self.shelf.transaction() as db:
            row = db.execute("""SELECT generation FROM books WHERE id=? AND published=1
                                AND status='ready' AND graph_queue='pending'""", (book_id,)).fetchone()
        if not row:
            return
        result = "failed"
        try:
            index = self.factory(self.shelf, book_id, self.shelf.library(book_id))
            if index.update("start") in {"building", "ready"}:
                result = ""
        except Exception as exc:
            LOG.warning("graph.submit_failed book=%s type=%s", book_ref(book_id), type(exc).__name__)
        with self.shelf.transaction() as db:
            db.execute("""UPDATE books SET graph_queue=? WHERE id=? AND generation=?
                          AND graph_queue='pending'""", (result, book_id, row["generation"]))

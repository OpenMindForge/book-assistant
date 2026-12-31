"""Translate verified local passages to a boundary-preserving graph document."""
from dataclasses import dataclass
from functools import cached_property
from typing import Sequence

from backend.reading.library import Passage


@dataclass(frozen=True)
class GraphDocument:
    version: str
    passages: Sequence[Passage]

    @property
    def boundary(self):
        return f"[[BOOK-SPLIT-{self.version}]]"

    def parts(self):
        for i, p in enumerate(self.passages):
            prefix = f"[BA:{self.version}:{i}] [PDF:{p.pages[0]}-{p.pages[1]}] {p.title[:120]}\n"
            # UTF-8 bytes bound the token count without requiring a second tokenizer.
            # Repeat the original reference only when an oversized passage must split.
            limit = 4080 - len(prefix.encode())
            text = p.text
            while len(text[:limit + 1].encode()) > limit:
                part = text[:limit].encode()[:limit].decode(errors="ignore")
                cut = max(part.rfind("。"), part.rfind("\n"), part.rfind("！")) + 1
                if cut < len(part) // 2:
                    cut = len(part)
                yield p.id, prefix + text[:cut]
                text = text[cut:]
            yield p.id, prefix + text

    @cached_property
    def prepared(self):
        ids, chunks = [], []
        for cid, text in self.parts():
            ids.append(cid)
            chunks.append(text)
        return ids, ("\n" + self.boundary + "\n\n").join(chunks)

    def document(self):
        return self.prepared[1]

    def payload(self):
        return {"text": self.document(), "file_source": f"book-{self.version}.txt",
                "chunking": {"strategy": "fixed_token", "params": {
                    "chunk_token_size": 4096, "chunk_overlap_token_size": 0,
                    "split_by_character": self.boundary, "split_by_character_only": True}}}

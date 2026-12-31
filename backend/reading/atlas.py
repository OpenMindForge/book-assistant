"""Only expose graph records attributable to current, published book revisions."""
import re


def project_graph(raw, versions, mappings=None):
    def sources(props):
        paths = str(props.get("file_path", "")).split("<SEP>")
        return sorted({versions[p] for p in paths if p in versions}), all(p in versions for p in paths)

    nodes = {}
    for row in raw["nodes"]:
        props = row["properties"]
        books, complete = sources(props)
        name = row["id"]
        if books and isinstance(name, str) and 0 < len(name) <= 200:
            refs = {}
            for source in str(props.get("source_id", "")).split("<SEP>"):
                doc, _, order = source.rpartition("-chunk-")
                if not mappings or doc not in mappings or not re.fullmatch(r"[0-9]{1,8}", order):
                    continue
                book, ids = mappings[doc]
                if book in books and int(order) < len(ids):
                    group = refs.setdefault(book, [])
                    if len(group) < 5 and ids[int(order)] not in group:
                        group.append(ids[int(order)])
            nodes[name] = dict(id=name, books=books, refs=refs, type=str(props.get("entity_type") or "其他")[:40],
                               description=str(props.get("description") or "")[:800] if complete else "")
    edges = []
    for edge in raw["edges"]:
        a, b = edge["source"], edge["target"]
        if a not in nodes or b not in nodes:
            continue
        props = edge["properties"]
        books, complete = sources(props)
        shared = sorted(set(books).intersection(nodes[a]["books"], nodes[b]["books"]))
        if shared:
            edges.append(dict(a=a, b=b, books=shared,
                              label=str(props.get("keywords") or "")[:100] if complete else ""))
    return dict(nodes=list(nodes.values()), edges=edges, truncated=bool(raw.get("is_truncated")))


def matches(library, name, ids=()):
    # The PDF page span comes exclusively from the book's local index.
    results = []
    for cid in ids:
        p = library.by_id.get(cid)
        if p:
            hit = re.search(re.escape(name), p.text, re.IGNORECASE)
            offset = max(0, hit.start() - 38) if hit else 0
            results.append(dict(pages=p.pages, title=p.title, chunk=p.id, text=p.text[offset:offset+140]))
    if results:
        return results
    for p in library.passages:
        hit = re.search(re.escape(name), p.text, re.IGNORECASE)
        if hit:
            results.append(dict(pages=p.pages, title=p.title,
                                text=p.text[max(0, hit.start()-38):hit.end()+60]))
            if len(results) == 5:
                break
    return results

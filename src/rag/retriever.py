"""ReturnsDesk cited RAG knowledge store (Day 3).

Chunks two Markdown knowledge sources into self-contained, citable cards:

* `docs/scope-and-policy-v1.md` -> `POL-01..07` (customer-facing),
  `EXC-01..03` and `BND-01..05` (internal: applied by the agent and used for
  citations / handoff tickets, but never quoted to customers).
* `src/mock_data/sizing_and_store_info.md` -> `SZ-01..05` (sizing) and
  `ST-01..04` (stores / drop-off / care hours).  The source file uses the
  stable `SZ-*` / `ST-*` headings, so those exact IDs are kept.

Retrieval is a pure-Python BM25 ranker with a small domain synonym map, an IDF
weighted query-coverage factor (so off-topic queries score low), a `min_score`
confidence threshold (out-of-domain queries return `[]`) and a normalized-query
cache with hit/miss counters.

Standard library only, Python 3.10+.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
POLICY_PATH = ROOT / "docs" / "scope-and-policy-v1.md"
KB_PATH = ROOT / "src" / "mock_data" / "sizing_and_store_info.md"

HEADING_RE = re.compile(r"^#{2,3}\s+((?:POL|EXC|BND|SZ|ST)-\d{2})\s*[\u2014\u2013-]\s*(.+?)\s*$")
ANY_HEADING_RE = re.compile(r"^#{1,6}\s+")
TOKEN_RE = re.compile(r"[a-z0-9]+(?:\.[0-9]+)?")

STOPWORDS = {
    "a", "an", "the", "and", "or", "of", "to", "in", "on", "for", "is", "are", "was", "were", "be", "been",
    "it", "its", "this", "that", "these", "those", "i", "me", "my", "mine", "we", "our", "you", "your", "do",
    "does", "did", "can", "could", "would", "should", "will", "shall", "may", "have", "has", "had", "with",
    "at", "by", "from", "as", "if", "so", "but", "not", "no", "yes", "please", "hi", "hello", "hey", "what",
    "which", "who", "whom", "how", "when", "where", "there", "here", "they", "them", "their", "he", "she",
    "am", "about", "any", "some", "also", "just", "than", "then", "too", "very", "up", "out", "into", "get",
    "got", "want", "need", "like", "im", "ive", "dont", "cant", "item", "items", "order", "hl",
}

# Domain synonyms / normalisation applied to both documents and queries.
SYNONYMS = {
    "sizing": "size", "sizes": "size", "sized": "size", "fit": "size", "fits": "size", "fitting": "size",
    "runs": "size", "run": "size",
    "tight": "small", "snug": "small", "big": "large", "loose": "large",
    "larger": "large", "bigger": "large", "smaller": "small",
    "stores": "store", "shop": "store", "shops": "store", "instore": "store",
    "open": "hours", "opening": "hours", "close": "hours", "closing": "hours",
    "returns": "return", "returning": "return", "returned": "return",
    "exchanges": "exchange", "swap": "exchange", "swapping": "exchange", "swapped": "exchange",
    "refunds": "refund", "refunded": "refund",
    "fault": "faulty", "defect": "faulty", "defective": "faulty", "damaged": "faulty", "damage": "faulty",
    "broken": "faulty",
    "days": "day", "shipping": "postage",
    "auspost": "post",
    "labels": "label", "qr": "label",
    "gold": "vip", "loyalty": "vip", "member": "vip", "members": "vip",
}


def _stem(tok: str) -> str:
    tok = SYNONYMS.get(tok, tok)
    if len(tok) > 4 and tok.endswith("s") and not tok.endswith("ss"):
        tok = tok[:-1]
    return tok


def tokenize(text: str) -> list[str]:
    text = (text or "").lower().replace("in-store", "instore").replace("in store", "instore")
    text = re.sub(r"['\u2019](s|m|re|ve|ll|d)\b", "", text)  # drop contractions: "what's" -> "what"
    out = []
    for t in TOKEN_RE.findall(text):
        if t in STOPWORDS or (t.isdigit() and len(t) >= 5):
            continue
        out.append(_stem(t))
    return out


def normalize_query(query: str) -> str:
    return " ".join(tokenize(query))


@dataclass
class RetrievedChunk:
    chunk_id: str
    title: str
    source: str
    text: str
    score: float

    def to_dict(self) -> dict:
        return {"chunk_id": self.chunk_id, "title": self.title, "source": self.source,
                "text": self.text, "score": round(self.score, 4)}


@dataclass
class Chunk:
    chunk_id: str
    title: str
    source: str
    text: str
    internal: bool = False
    tokens: list = field(default_factory=list)
    title_tokens: set = field(default_factory=set)


def _parse_markdown(path: Path, source: str) -> list[Chunk]:
    chunks: list[Chunk] = []
    current: Chunk | None = None
    body: list[str] = []

    def close():
        if current is not None:
            current.text = "\n".join(body).strip()
            chunks.append(current)

    for line in path.read_text(encoding="utf-8").splitlines():
        m = HEADING_RE.match(line)
        if m:
            close()
            cid, title = m.group(1), m.group(2)
            current = Chunk(chunk_id=cid, title=title, source=source, text="",
                            internal=cid.startswith(("EXC-", "BND-")))
            body = []
            continue
        if ANY_HEADING_RE.match(line) or line.strip() == "---":
            close()
            current, body = None, []
            continue
        if current is not None:
            body.append(line)
    close()
    return chunks


class KnowledgeRetriever:
    """BM25 retriever over the cited policy + sizing/store chunks, with a query cache."""

    def __init__(self, policy_path: Path | str = POLICY_PATH, kb_path: Path | str = KB_PATH,
                 min_score: float = 1.2, k1: float = 1.5, b: float = 0.75):
        self.policy_path = Path(policy_path)
        self.kb_path = Path(kb_path)
        self.min_score = min_score
        self.k1, self.b = k1, b
        self.chunks: list[Chunk] = (
            _parse_markdown(self.policy_path, "docs/scope-and-policy-v1.md")
            + _parse_markdown(self.kb_path, "src/mock_data/sizing_and_store_info.md"))
        self._by_id = {c.chunk_id: c for c in self.chunks}
        for c in self.chunks:
            c.tokens = tokenize(c.title + " " + c.title + " " + c.text)  # title weighted x2
            c.title_tokens = set(tokenize(c.title)) | {c.chunk_id.lower()}
        self._n = len(self.chunks)
        self._avgdl = (sum(len(c.tokens) for c in self.chunks) / self._n) if self._n else 0.0
        self._df: dict[str, int] = {}
        for c in self.chunks:
            for t in set(c.tokens):
                self._df[t] = self._df.get(t, 0) + 1
        self._cache: dict[tuple, list[RetrievedChunk]] = {}
        self.cache_hits = 0
        self.cache_misses = 0
        self.queries = 0

    # ------------------------------------------------------------ lookups
    @property
    def chunk_ids(self) -> list[str]:
        return [c.chunk_id for c in self.chunks]

    def has_chunk(self, chunk_id: str) -> bool:
        return chunk_id in self._by_id

    def is_internal(self, chunk_id: str) -> bool:
        c = self._by_id.get(chunk_id)
        return bool(c and c.internal)

    def get_chunk(self, chunk_id: str) -> RetrievedChunk | None:
        c = self._by_id.get(chunk_id)
        return RetrievedChunk(c.chunk_id, c.title, c.source, c.text, 0.0) if c else None

    def get_chunks_by_ids(self, ids) -> list[RetrievedChunk]:
        """Fetch exact authoritative chunk text for tool / decision citations (includes internal rules)."""
        out = []
        for i in ids or []:
            c = self.get_chunk(i)
            if c is not None:
                out.append(c)
        return out

    # ------------------------------------------------------------ scoring
    def _idf(self, term: str) -> float:
        df = self._df.get(term, 0)
        return math.log(1 + (self._n - df + 0.5) / (df + 0.5))

    def _bm25(self, q_terms: list[str], c: Chunk) -> float:
        if not c.tokens:
            return 0.0
        tf: dict[str, int] = {}
        for t in c.tokens:
            tf[t] = tf.get(t, 0) + 1
        dl = len(c.tokens)
        score = 0.0
        for q in set(q_terms):
            f = tf.get(q, 0)
            if not f:
                continue
            score += self._idf(q) * (f * (self.k1 + 1)) / (f + self.k1 * (1 - self.b + self.b * dl / self._avgdl))
            if q in c.title_tokens:
                score += 0.5 * self._idf(q)  # title / ID match boost
        return score

    def retrieve(self, query: str, top_k: int = 3, include_internal: bool = False,
                 min_score: float | None = None, prefixes: tuple | None = None) -> list[RetrievedChunk]:
        """Return up to `top_k` confident chunks. Out-of-domain queries return `[]`."""
        threshold = self.min_score if min_score is None else min_score
        key = (normalize_query(query), top_k, include_internal, threshold, prefixes)
        self.queries += 1
        if key in self._cache:
            self.cache_hits += 1
            return [RetrievedChunk(**{**r.__dict__}) for r in self._cache[key]]
        self.cache_misses += 1

        q_terms = [t for t in key[0].split() if t]
        results: list[RetrievedChunk] = []
        if q_terms:
            # coverage: share of the query's IDF mass that the chunk matches (unknown terms count fully)
            weights = {q: (self._idf(q) if q in self._df else math.log(1 + (self._n + 0.5) / 0.5)) for q in q_terms}
            total_w = sum(weights.values()) or 1.0
            scored = []
            for c in self.chunks:
                if c.internal and not include_internal:
                    continue
                if prefixes and not c.chunk_id.startswith(tuple(prefixes)):
                    continue
                bm = self._bm25(q_terms, c)
                if bm <= 0:
                    continue
                matched = sum(w for q, w in weights.items() if q in c.tokens)
                coverage = matched / total_w
                scored.append((bm * (0.35 + 0.65 * coverage), c))
            scored.sort(key=lambda x: (-x[0], x[1].chunk_id))
            for sc, c in scored[:top_k]:
                if sc >= threshold:
                    results.append(RetrievedChunk(c.chunk_id, c.title, c.source, c.text, sc))
        self._cache[key] = results
        return [RetrievedChunk(**{**r.__dict__}) for r in results]

    # ------------------------------------------------------------ cache
    def get_cache_stats(self) -> dict:
        total = self.cache_hits + self.cache_misses
        return {"cache_hits": self.cache_hits, "cache_misses": self.cache_misses,
                "cached_queries": len(self._cache), "queries": self.queries,
                "hit_rate": round(self.cache_hits / total, 3) if total else 0.0}

    def clear_cache(self) -> None:
        """Call after a knowledge-base edit so stale answers are never served."""
        self._cache.clear()


if __name__ == "__main__":
    r = KnowledgeRetriever()
    print("chunks:", r.chunk_ids)
    for q in ["Does the Bondi Merino Crew run small?", "What are your Sydney store opening hours?",
              "How long does a refund take?", "What is the weather in Paris tomorrow?",
              "Can I return underwear?", "Do you sell gift cards for wholesale orders?"]:
        print(q, "->", [(c.chunk_id, round(c.score, 2)) for c in r.retrieve(q)])
    r.retrieve("How long does a refund take?")
    print(r.get_cache_stats())

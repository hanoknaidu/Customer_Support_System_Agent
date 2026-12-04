"""Knowledge Base: loads `_KB/*.md`, chunks by H2 section, and ranks chunks with field-weighted BM25.

Why lexical BM25 rather than embeddings: the corpus is ~90 short, single-topic articles written for
retrieval (front-loaded answers, exact numbers, stable policy IDs, tag lists). BM25 over title/tags/
section/body with light stemming and a support-domain synonym map retrieves the right article for
the eval questions, needs no embedding provider, and is deterministic for tests. ``Retriever`` is a
protocol, so a vector or hybrid retriever can replace it without touching callers.
"""

from __future__ import annotations

import hashlib
import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

import yaml

from app.core.logging import get_logger

log = get_logger(__name__)

_FRONT_MATTER = re.compile(r"\A---\s*\n(.*?)\n---\s*\n", re.S)
_TOKEN = re.compile(r"[a-z0-9]+(?:-\d{3})?")
_STOP = frozenset(
    ["a", "an", "and", "are", "as", "at", "be", "but", "by", "can", "could", "did", "do", "does", "for", "from", "had", "has", "have", "how", "i", "if", "in", "into", "is", "it", "its", "me", "my", "of", "on", "or", "our", "so", "than", "that", "the", "their", "them", "then", "there", "these", "they", "this", "to", "was", "we", "were", "what", "when", "where", "which", "who", "why", "will", "with", "would", "you", "your", "yours", "please", "hi", "hello", "thanks", "get", "want", "need"]
)
SYNONYMS: dict[str, tuple[str, ...]] = {
    "money": ("refund",), "reimburse": ("refund",), "refunded": ("refund",), "chargeback": ("dispute",),
    "broken": ("damaged",), "cracked": ("damaged",), "shattered": ("damaged",), "smashed": ("damaged",),
    "faulty": ("defective",), "dead": ("defective",), "doa": ("defective",),
    "late": ("delay",), "delayed": ("delay",), "slow": ("delay",), "compensation": ("credit", "goodwill"),
    "wismo": ("tracking", "status"), "track": ("tracking",), "package": ("parcel", "delivery"),
    "parcel": ("package",), "stolen": ("lost",), "missing": ("lost", "missing"), "never": ("received",),
    "cancel": ("cancellation",), "exchange": ("exchange", "return"), "send": ("return",),
    "wrong": ("wrong", "incorrect"), "charged": ("charge", "payment"), "twice": ("duplicate",),
    "double": ("duplicate",), "declined": ("decline",), "delete": ("privacy", "deletion"),
    "data": ("privacy",), "lawyer": ("legal",), "sue": ("legal",), "fire": ("safety",), "injury": ("safety",),
    "hurt": ("safety",), "human": ("escalation",), "manager": ("escalation",), "agent": ("escalation",),
    "coupon": ("promo",), "discount": ("promo",), "giftcard": ("gift",), "laptop": ("electronics",),
    "phone": ("electronics",), "perfume": ("fragrance", "hygiene"), "makeup": ("beauty",),
    "where": ("tracking", "status"), "got": ("received",), "arrived": ("received", "delivery"),
    "rejected": ("decline", "denied"), "denied": ("decline",), "refused": ("decline",),
    "policy": ("eligibility", "overview"), "eligible": ("eligibility",), "refund": ("eligibility",),
    "shoes": ("apparel", "footwear"), "shoe": ("footwear",), "shirt": ("apparel",), "dress": ("apparel",),
    "clothes": ("apparel",), "clothing": ("apparel",),
}


def _stem(tok: str) -> str:
    if len(tok) <= 4 or tok[0].isdigit():
        return tok
    for suf, rep in (("ies", "y"), ("ing", ""), ("ed", ""), ("es", ""), ("s", "")):
        if tok.endswith(suf) and len(tok) - len(suf) >= 3:
            return tok[: -len(suf)] + rep
    return tok


def tokenize(text: str) -> list[str]:
    return [_stem(t) for t in _TOKEN.findall(text.lower()) if t not in _STOP]


@dataclass
class Article:
    policy_id: str
    title: str
    category: str
    tags: list[str]
    related: list[str]
    path: str
    body: str
    last_updated: str | None
    agent_reference_only: bool


@dataclass
class Chunk:
    article: Article
    section: str
    text: str
    tf: Counter = field(default_factory=Counter)
    length: int = 0


@dataclass
class Hit:
    article: Article
    section: str
    text: str
    score: float


class Retriever(Protocol):
    def search(self, query: str, top_k: int = 5, category: str | None = None) -> list[Hit]: ...


class KnowledgeBase:
    FIELD_WEIGHTS = {"title": 3, "tags": 2, "section": 2, "policy": 3, "text": 1}
    K1, B = 1.4, 0.7

    def __init__(self, root: Path, placeholders: dict[str, str]) -> None:
        self.root = root
        self.placeholders = placeholders
        self.articles: dict[str, Article] = {}
        self.chunks: list[Chunk] = []
        self._df: Counter = Counter()
        self._avg_len = 1.0
        self.fingerprint = ""

    # ---- loading -------------------------------------------------------------------------
    def load(self) -> KnowledgeBase:
        if not self.root.is_dir():
            raise FileNotFoundError(f"KB_PATH {self.root} does not exist")
        digest = hashlib.sha256()
        for path in sorted(self.root.rglob("*.md")):
            rel = path.relative_to(self.root).as_posix()
            if rel.startswith("_eval/") or rel == "README.md":
                continue  # QA fixtures and the index are not customer-facing knowledge
            raw = path.read_text(encoding="utf-8")
            digest.update(raw.encode())
            article = self._parse(rel, raw)
            if article:
                self.articles[article.policy_id] = article
                self.chunks.extend(self._chunk(article))
        for ch in self.chunks:
            self._df.update(set(ch.tf))
        self._avg_len = sum(c.length for c in self.chunks) / max(1, len(self.chunks))
        self.fingerprint = digest.hexdigest()[:12]
        log.info("kb_loaded", articles=len(self.articles), chunks=len(self.chunks), fingerprint=self.fingerprint)
        return self

    def _fill(self, text: str) -> str:
        for key, value in self.placeholders.items():
            text = text.replace("{{" + key + "}}", value)
        return text

    def _parse(self, rel: str, raw: str) -> Article | None:
        m = _FRONT_MATTER.match(raw)
        if not m:
            log.warning("kb_article_without_front_matter", path=rel)
            return None
        meta = yaml.safe_load(m.group(1)) or {}
        if not meta.get("policy_id"):
            return None
        body = self._fill(raw[m.end():]).strip()
        return Article(
            policy_id=str(meta["policy_id"]), title=self._fill(str(meta.get("title", rel))),
            category=str(meta.get("category", rel.split("/")[0])), tags=[str(t) for t in meta.get("tags") or []],
            related=[str(r) for r in meta.get("related") or []], path=rel, body=body,
            last_updated=str(meta.get("last_updated")) if meta.get("last_updated") else None,
            agent_reference_only=rel.startswith("legal/"),
        )

    def _chunk(self, a: Article) -> list[Chunk]:
        sections: list[tuple[str, str]] = []
        current, buf = "Summary", []
        for line in a.body.splitlines():
            if line.startswith("## "):
                if buf:
                    sections.append((current, "\n".join(buf).strip()))
                current, buf = line[3:].strip(), []
            elif not line.startswith("# "):
                buf.append(line)
        if buf:
            sections.append((current, "\n".join(buf).strip()))
        chunks = []
        for section, text in sections:
            if not text:
                continue
            tf: Counter = Counter()
            for field_name, value in (("title", a.title), ("tags", " ".join(a.tags)), ("section", section),
                                      ("policy", a.policy_id), ("text", text)):
                for tok in tokenize(value):
                    tf[tok] += self.FIELD_WEIGHTS[field_name]
            chunks.append(Chunk(article=a, section=section, text=text, tf=tf, length=sum(tf.values())))
        return chunks

    # ---- querying ------------------------------------------------------------------------
    def _expand(self, query: str) -> list[str]:
        toks = tokenize(query)
        expanded = list(toks)
        for raw in _TOKEN.findall(query.lower()):
            expanded.extend(_stem(s) for s in SYNONYMS.get(raw, ()))
        return expanded

    def search(self, query: str, top_k: int = 5, category: str | None = None) -> list[Hit]:
        terms = self._expand(query)
        if not terms or not self.chunks:
            return []
        n = len(self.chunks)
        q = Counter(terms)
        explicit_ids = {m.upper() for m in re.findall(r"\b[A-Za-z]{2,6}-\d{3}\b", query)}
        scored: list[tuple[float, Chunk]] = []
        for ch in self.chunks:
            if category and ch.article.category != category:
                continue
            score = 0.0
            for term, qf in q.items():
                f = ch.tf.get(term)
                if not f:
                    continue
                idf = math.log(1 + (n - self._df[term] + 0.5) / (self._df[term] + 0.5))
                score += qf * idf * (f * (self.K1 + 1)) / (f + self.K1 * (1 - self.B + self.B * ch.length / self._avg_len))
            if ch.article.policy_id in explicit_ids:
                score += 25.0
            if ch.section == "Summary":
                score *= 1.15  # the answer is front-loaded in every article
            if score > 0:
                scored.append((score, ch))
        scored.sort(key=lambda s: s[0], reverse=True)

        hits, per_article = [], defaultdict(int)
        for score, ch in scored:
            if per_article[ch.article.policy_id] >= 2:
                continue
            per_article[ch.article.policy_id] += 1
            hits.append(Hit(article=ch.article, section=ch.section, text=ch.text, score=round(score, 3)))
            if len(hits) >= top_k:
                break
        return hits

    def get(self, policy_id: str) -> Article | None:
        return self.articles.get(policy_id.upper())

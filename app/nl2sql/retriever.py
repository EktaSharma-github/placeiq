"""
Retrieval for the text-to-SQL assistant: a small, dependency-free BM25 index.

Why BM25 and not embeddings? The corpus is tiny (about 70 documents), the
vocabulary is domain-specific ("CTC", "PPO", "PGDBA"), and BM25 is fully
explainable: every retrieved document comes with the words that matched,
which the UI shows. An executive's synonyms ("salary", "package", "firm")
are mapped to schema words by a synonym table before scoring.

Upgrade path: swap `BM25Index` for pgvector embeddings without changing the
interface (`search(query, k) -> list[Hit]`).
"""

import math
import re
from collections import Counter
from dataclasses import dataclass, field

from .knowledge import EXAMPLES, GLOSSARY, TABLE_DOCS

_STOP = set("""a an and are as at be by do does for from has have how i in is it its many me much of on or
show tell the their them there these this to was we were what when which who whom why will with list give
get our all each per vs versus please can could would should my any most more than top made best highest
biggest largest number total overall final""".split())

# Executive vocabulary -> schema vocabulary (query expansion).
SYNONYMS = {
    "salary": "ctc", "salaries": "ctc", "package": "ctc", "packages": "ctc", "pay": "ctc",
    "compensation": "ctc", "lpa": "ctc", "paid": "ctc", "paying": "ctc", "earn": "ctc", "earning": "ctc",
    "firm": "company", "firms": "company", "employer": "company", "employers": "company",
    "recruiters": "company", "companies": "company", "organisations": "company", "organizations": "company",
    "industry": "sector", "industries": "sector", "domain": "sector", "domains": "sector",
    "batch": "program", "batches": "program", "course": "program", "courses": "program",
    "programme": "program", "programmes": "program", "programs": "program",
    "hired": "placed", "hiring": "placed", "hire": "placed", "recruited": "placed", "placement": "placed",
    "gpa": "cgpa", "grades": "cgpa", "grade": "cgpa", "marks": "cgpa",
    "internship": "stipend", "internships": "stipend", "intern": "stipend", "interns": "stipend",
    "summer": "stipend", "jobs": "job", "roles": "job", "role": "job", "openings": "job",
    "interviews": "interview", "rounds": "round", "eliminated": "eliminates", "rejected": "not_cleared",
    "accepted": "accepted", "acceptance": "accepted", "declined": "declined", "pending": "pending",
    "students": "student", "candidates": "student", "candidate": "student",
    "skills": "skill", "demand": "required", "requirements": "required",
    "applications": "application", "applied": "application", "applicants": "application",
    "conversion": "conversion", "funnel": "conversion", "offers": "offer",
    "sponsors": "sponsorship", "sponsor": "sponsorship", "funding": "sponsorship",
    "daily": "day", "trend": "day", "timeline": "day", "over": "day",
}


# Values that change the meaning of a question when present.
ENTITIES = ("pgdba", "pgpex", "pgp", "consulting", "bfsi", "technology", "fmcg", "analytics", "e-commerce",
            "manufacturing")


def tokenize(text: str) -> list[str]:
    words = re.findall(r"[a-z0-9_]+", text.lower())
    out = []
    for w in words:
        if w in _STOP or len(w) < 2:
            continue
        w = SYNONYMS.get(w, w)
        if len(w) > 4 and w.endswith("s") and not w.endswith("ss"):
            w = SYNONYMS.get(w[:-1], w[:-1])              # crude plural stemming
        if w not in _STOP:
            out.append(w)
    return out


@dataclass
class Doc:
    doc_id: str
    kind: str            # "table" | "glossary" | "example"
    title: str
    text: str            # what gets indexed
    payload: dict = field(default_factory=dict)


@dataclass
class Hit:
    doc: Doc
    score: float
    matched: list[str]


class BM25Index:
    def __init__(self, docs: list[Doc], k1: float = 1.4, b: float = 0.75):
        self.docs = docs
        self.k1, self.b = k1, b
        self.tfs = [Counter(tokenize(d.text)) for d in docs]
        self.lengths = [sum(tf.values()) for tf in self.tfs]
        self.avg_len = sum(self.lengths) / max(len(docs), 1)
        df = Counter(t for tf in self.tfs for t in tf)
        n = len(docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def search(self, query: str, k: int = 5, kind: str | None = None) -> list[Hit]:
        q = set(tokenize(query))
        hits = []
        for doc, tf, length in zip(self.docs, self.tfs, self.lengths):
            if kind and doc.kind != kind:
                continue
            score, matched = 0.0, []
            for t in q:
                f = tf.get(t)
                if not f:
                    continue
                matched.append(t)
                score += self.idf[t] * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * length / self.avg_len))
            if score > 0:
                hits.append(Hit(doc, score, sorted(matched)))
        hits.sort(key=lambda h: h.score, reverse=True)
        return hits[:k]

    def confidence(self, query: str, hit: Hit) -> float:
        """0-1 match quality for offline mode: how much of the query's meaning
        (IDF-weighted) is covered by the document AND how much of the document
        is covered by the query. Both must be high, so "average package for
        PGDBA" does not confidently match "average CTC by sector"."""
        q = set(tokenize(query))
        d = set(tokenize(hit.doc.payload.get("question", hit.doc.text)))
        for alt in hit.doc.payload.get("aka", []):                   # best-matching phrasing wins
            alt_t = set(tokenize(alt))
            if len(q & alt_t) / max(len(alt_t), 1) > len(q & d) / max(len(d), 1):
                d = alt_t
        weight = lambda terms: sum(self.idf.get(t, 4.0) for t in terms) or 1.0  # unseen word = rare
        both = q & d
        coverage_q, coverage_d = weight(both) / weight(q), weight(both) / weight(d)
        score = coverage_q ** 0.65 * coverage_d ** 0.35          # the user's words matter most
        # Entity check: if the question names a program or sector that the
        # verified SQL does not mention, the example answers a different
        # question ("average CTC for PGDBA" is not "average CTC overall").
        sql = hit.doc.payload.get("sql", "").lower()
        for ent in ENTITIES:
            if re.search(rf"\b{re.escape(ent)}\b", query.lower()) and ent not in sql:
                score *= 0.5
        return score


def build_corpus() -> list[Doc]:
    docs = []
    for name, d in TABLE_DOCS.items():
        docs.append(Doc(f"table:{name}", "table", name,
                        f"{name} {name.replace('_', ' ')} {d['about']} {d['columns']}",
                        {"name": name, **d}))
    for i, g in enumerate(GLOSSARY):
        docs.append(Doc(f"glossary:{i}", "glossary", g["term"], f"{g['term']} {g['meaning']}", g))
    for i, e in enumerate(EXAMPLES):
        text = " ".join([e["question"], *e.get("aka", [])])      # paraphrases improve recall
        docs.append(Doc(f"example:{i}", "example", e["question"], text, e))
    return docs


INDEX = BM25Index(build_corpus())


def retrieve(question: str) -> dict:
    """The context bundle handed to the LLM (and shown in the UI)."""
    tables = INDEX.search(question, k=6, kind="table")
    names = {h.doc.title for h in tables}
    # The two views answer most executive questions; always offer them.
    for view in ("v_placement_status", "v_job_details"):
        if view not in names:
            tables.append(Hit(INDEX.docs[[d.doc_id for d in INDEX.docs].index(f"table:{view}")], 0.0, []))
    return {
        "tables": tables,
        "glossary": INDEX.search(question, k=4, kind="glossary"),
        "examples": INDEX.search(question, k=4, kind="example"),
    }

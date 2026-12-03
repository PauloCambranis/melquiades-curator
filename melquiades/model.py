"""Data model, session persistence and export. No GUI code lives here.

Offsets are character offsets into the locked document text, with an exclusive
end (Python slicing semantics), which matches Hugging Face `offset_mapping`.
"""

from __future__ import annotations

import copy
import csv
import difflib
import json
import random
import re
import shutil
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

SESSION_VERSION = 1

# Distinct pastel colors that keep black text readable.
PALETTE = [
    "#ffd166", "#8ecae6", "#b5e48c", "#f4a6c6", "#cdb4db", "#ffadad",
    "#a0e7e5", "#fdffb6", "#caffbf", "#ffc6ff", "#bdb2ff", "#ffd6a5",
]

TOKEN_RE = re.compile(r"\w+|[^\w\s]")
WORD_RE = re.compile(r"\w")


@dataclass
class EntityType:
    name: str
    color: str


@dataclass
class RelationType:
    name: str
    bidirectional: bool = False


@dataclass
class Entity:
    id: int
    type: str
    start: int
    end: int
    text: str


@dataclass
class Relation:
    id: int
    type: str
    head: int  # entity id
    tail: int  # entity id


@dataclass
class Doc:
    row_index: int
    doc_id: str
    original_text: str
    text: str
    step: int = 1  # 1 = inspect, 2 = entities, 3 = relations
    done: bool = False
    entities: list[Entity] = field(default_factory=list)
    relations: list[Relation] = field(default_factory=list)
    # Variants: edited copies of a document, e.g. with the relation negated. They live
    # in the original's `variants`; `variant` is their name, `variant_of` the original id.
    variants: list[Doc] = field(default_factory=list)
    variant: str = ""
    variant_of: str = ""

    @property
    def locked(self) -> bool:
        return self.step >= 2

    def entity(self, eid: int) -> Entity:
        for e in self.entities:
            if e.id == eid:
                return e
        raise KeyError(eid)

    def add_entity(self, etype: str, start: int, end: int) -> Entity:
        """Add a span; surrounding whitespace is trimmed. Overlaps are allowed."""
        start, end = sorted((start, end))
        start, end = max(start, 0), min(end, len(self.text))
        while start < end and self.text[start].isspace():
            start += 1
        while end > start and self.text[end - 1].isspace():
            end -= 1
        if start == end:
            raise ValueError("The selection is empty.")
        for e in self.entities:
            if (e.type, e.start, e.end) == (etype, start, end):
                raise ValueError(f"'{e.text}' is already a {etype}.")
        ent = Entity(_next_id(self.entities), etype, start, end, self.text[start:end])
        self.entities.append(ent)
        return ent

    def delete_entity(self, eid: int) -> None:
        self.entities = [e for e in self.entities if e.id != eid]
        self.relations = [r for r in self.relations if eid not in (r.head, r.tail)]

    def add_relation(self, rtype: str, head: int, tail: int, bidirectional: bool = False) -> Relation:
        if head == tail:
            raise ValueError("An entity cannot be related to itself.")
        self.entity(head), self.entity(tail)  # validate ids
        for r in self.relations:
            if r.type != rtype:
                continue
            if (r.head, r.tail) == (head, tail) or (bidirectional and (r.head, r.tail) == (tail, head)):
                raise ValueError("That relation already exists.")
        rel = Relation(_next_id(self.relations), rtype, head, tail)
        self.relations.append(rel)
        return rel

    def delete_relation(self, rid: int) -> None:
        self.relations = [r for r in self.relations if r.id != rid]

    def sorted_entities(self) -> list[Entity]:
        return sorted(self.entities, key=lambda e: (e.start, e.end, e.id))

    def lock(self, text: str) -> list[Entity]:
        """Lock the text. Entities carried into step 1 by a new variant point into
        `original_text`; they move with the edit, and the ones whose text was edited
        are dropped (and returned)."""
        dropped = []
        if self.entities and self.step == 1:
            dropped = remap_entities(self.original_text, text, self.entities)
            for e in dropped:
                self.delete_entity(e.id)
        self.text = text
        self.step = 2
        return dropped

    def unlock(self) -> None:
        """Back to step 1. Annotations are dropped because offsets would go stale."""
        self.entities.clear()
        self.relations.clear()
        self.step = 1
        self.done = False


def _next_id(items) -> int:
    return max((i.id for i in items), default=0) + 1


def remap_entities(old: str, new: str, entities: list[Entity]) -> list[Entity]:
    """Shift entities from `old` to `new` text in place. An entity survives only if all
    of its characters are in a stretch the edit left untouched; the rest are returned."""
    if old == new:
        return []
    # Diff words and punctuation, ignoring whitespace: a character diff can line
    # "fragment not and" up against "fragment and" in ways that cut through a word,
    # and whitespace tokens are so common that they get matched in the wrong place.
    a, b = list(TOKEN_RE.finditer(old)), list(TOKEN_RE.finditer(new))
    matcher = difflib.SequenceMatcher(None, [m.group() for m in a], [m.group() for m in b], autojunk=False)
    moved = {}  # old token index -> new token index
    for tag, i1, i2, j1, _ in matcher.get_opcodes():
        if tag == "equal":
            moved.update((i1 + k, j1 + k) for k in range(i2 - i1))
    dropped = []
    for e in entities:
        idx = [i for i, m in enumerate(a) if m.start() < e.end and m.end() > e.start]
        # Every token of the entity must survive, side by side, with the text intact.
        if idx and all(i in moved for i in idx) and moved[idx[-1]] - moved[idx[0]] == idx[-1] - idx[0]:
            start = b[moved[idx[0]]].start() + (e.start - a[idx[0]].start())
            if new[start:start + len(e.text)] == e.text:
                e.start, e.end = start, start + len(e.text)
                continue
        dropped.append(e)
    return dropped


@dataclass
class Session:
    csv_path: str
    text_column: str
    id_column: str | None = None
    entity_types: list[EntityType] = field(default_factory=list)
    relation_types: list[RelationType] = field(default_factory=list)
    docs: dict[int, Doc] = field(default_factory=dict)
    current_index: int = 0
    random_order: bool = False
    shuffle_seed: int = 0  # fixed per session, so the random order survives restarts
    # Loaded from csv_path; never written to the session file.
    columns: list[str] = field(default_factory=list, repr=False)
    rows: list[dict] = field(default_factory=list, repr=False)
    _order: list[int] | None = field(default=None, repr=False, compare=False)
    _position: dict[int, int] | None = field(default=None, repr=False, compare=False)
    _order_key: tuple | None = field(default=None, repr=False, compare=False)

    @classmethod
    def from_csv(cls, csv_path: str, text_column: str, id_column: str | None = None) -> Session:
        s = cls(str(Path(csv_path).resolve()), text_column, id_column)
        s.columns, s.rows = load_csv(csv_path)
        return s

    def __len__(self) -> int:
        return len(self.rows)

    def set_random_order(self, on: bool) -> None:
        self.random_order = on
        if on and not self.shuffle_seed:
            self.shuffle_seed = random.randrange(1, 2**31)

    def shuffled(self) -> list[int]:
        if self._order is None or self._order_key != (self.shuffle_seed, len(self.rows)):
            self._order = list(range(len(self.rows)))
            random.Random(self.shuffle_seed).shuffle(self._order)
            self._position = {row: pos for pos, row in enumerate(self._order)}
            self._order_key = (self.shuffle_seed, len(self.rows))
        return self._order

    def neighbor(self, delta: int) -> int | None:
        """Row index of the next (+1) or previous (-1) document, or None at the end.

        Sequential order steps through rows. Random order walks a fixed shuffle in a
        circle, so wherever it starts every document is reachable; going forward skips
        finished documents (None once all are finished), going back does not.
        """
        cur = self.current_index
        if not self.random_order:
            i = cur + delta
            return i if 0 <= i < len(self.rows) else None
        order = self.shuffled()
        start = self._position[cur]
        for step in range(1, len(order)):
            row = order[(start + step * delta) % len(order)]
            if delta < 0 or not (row in self.docs and self.docs[row].done):
                return row
        return None

    def all_docs(self):
        """Every stored document, variants included."""
        for d in self.docs.values():
            yield d
            yield from d.variants

    def add_variant(self, original: Doc, source: Doc, name: str, keep_relations: bool = False) -> Doc:
        """A new variant of `original`, starting from `source`'s current text and entities
        (and relations, if asked). It starts in step 1 so the text can be edited."""
        name = _clean_name(name)
        if any(v.variant == name for v in original.variants):
            raise ValueError(f"This document already has a variant called '{name}'.")
        entities, relations = copy.deepcopy(source.entities), copy.deepcopy(source.relations)
        if not source.locked:
            # A variant still in step 1 carries entities that point into its starting
            # text; move them onto its edited text, as locking it would.
            dropped = {e.id for e in remap_entities(source.original_text, source.text, entities)}
            entities = [e for e in entities if e.id not in dropped]
            relations = [r for r in relations if r.head not in dropped and r.tail not in dropped]
        v = Doc(original.row_index, f"{original.doc_id}-{name}", source.text, source.text,
                entities=entities, relations=relations if keep_relations else [],
                variant=name, variant_of=original.doc_id)
        original.variants.append(v)
        return v

    def delete_variant(self, original: Doc, name: str) -> None:
        original.variants = [v for v in original.variants if v.variant != name]

    def doc(self, i: int) -> Doc:
        if i not in self.docs:
            row = self.rows[i]
            text = row.get(self.text_column) or ""
            doc_id = str(row.get(self.id_column, "")) if self.id_column else str(i)
            self.docs[i] = Doc(i, doc_id, text, text)
        return self.docs[i]

    # --- entity types ---
    def entity_type(self, name: str) -> EntityType:
        return next(t for t in self.entity_types if t.name == name)

    def add_entity_type(self, name: str) -> EntityType:
        name = _clean_name(name)
        if any(t.name == name for t in self.entity_types):
            raise ValueError(f"Entity type '{name}' already exists.")
        t = EntityType(name, PALETTE[len(self.entity_types) % len(PALETTE)])
        self.entity_types.append(t)
        return t

    def rename_entity_type(self, old: str, new: str) -> str:
        """Rename a type and every entity using it, in all documents."""
        new = _clean_name(new)
        if new != old and any(t.name == new for t in self.entity_types):
            raise ValueError(f"Entity type '{new}' already exists.")
        self.entity_type(old).name = new
        for d in self.all_docs():
            for e in d.entities:
                if e.type == old:
                    e.type = new
        return new

    def delete_entity_type(self, name: str) -> None:
        self.entity_types = [t for t in self.entity_types if t.name != name]
        for d in self.all_docs():
            for e in [e for e in d.entities if e.type == name]:
                d.delete_entity(e.id)

    def entity_type_usage(self, name: str) -> int:
        return sum(e.type == name for d in self.all_docs() for e in d.entities)

    def known_spans(self) -> dict[str, dict[str, int]]:
        """Every entity text in the session -> {type: how many times it was marked}.
        Variants are left out: their entities are mostly copies."""
        known: dict[str, dict[str, int]] = {}
        for d in self.docs.values():
            for e in d.entities:
                counts = known.setdefault(e.text, {})
                counts[e.type] = counts.get(e.type, 0) + 1
        return known

    # --- relation types ---
    def relation_type(self, name: str) -> RelationType:
        return next(t for t in self.relation_types if t.name == name)

    def add_relation_type(self, name: str, bidirectional: bool = False) -> RelationType:
        name = _clean_name(name)
        if any(t.name == name for t in self.relation_types):
            raise ValueError(f"Relation type '{name}' already exists.")
        t = RelationType(name, bidirectional)
        self.relation_types.append(t)
        return t

    def rename_relation_type(self, old: str, new: str) -> str:
        """Rename a type and every relation using it, in all documents."""
        new = _clean_name(new)
        if new != old and any(t.name == new for t in self.relation_types):
            raise ValueError(f"Relation type '{new}' already exists.")
        self.relation_type(old).name = new
        for d in self.all_docs():
            for r in d.relations:
                if r.type == old:
                    r.type = new
        return new

    def delete_relation_type(self, name: str) -> None:
        self.relation_types = [t for t in self.relation_types if t.name != name]
        for d in self.all_docs():
            d.relations = [r for r in d.relations if r.type != name]

    def relation_type_usage(self, name: str) -> int:
        return sum(r.type == name for d in self.all_docs() for r in d.relations)

    def add_relation(self, doc: Doc, rtype: str, head: int, tail: int) -> Relation:
        return doc.add_relation(rtype, head, tail, self.relation_type(rtype).bidirectional)

    def expand_relations(self, doc: Doc) -> list[tuple[str, Entity, Entity]]:
        """Directed (type, head, tail) triples; bidirectional pairs appear twice."""
        out = []
        for r in doc.relations:
            head, tail = doc.entity(r.head), doc.entity(r.tail)
            out.append((r.type, head, tail))
            if self.relation_type(r.type).bidirectional:
                out.append((r.type, tail, head))
        return out

    def to_record(self, doc: Doc) -> dict:
        # Exported ids follow reading order (T1 = first entity in the text); the
        # internal ids reflect creation order and stay unchanged in the session.
        ordered = doc.sorted_entities()
        tid = {e.id: f"T{n}" for n, e in enumerate(ordered, start=1)}
        spans = token_spans(doc.text)
        rec = {
            "id": doc.doc_id,
            "row": doc.row_index,
            "text": doc.text,
            "status": "done" if doc.done else "in_progress",
        }
        if doc.variant:
            rec |= {"variant_of": doc.variant_of, "variant": doc.variant}
        return rec | {
            "entities": [
                {"id": tid[e.id], "type": e.type, "start": e.start, "end": e.end, "text": e.text,
                 **token_range(spans, e)}
                for e in ordered
            ],
            "relations": [
                {"type": t, "head": tid[h.id], "tail": tid[tl.id], "head_text": h.text, "tail_text": tl.text}
                for t, h, tl in self.expand_relations(doc)
            ],
            "tokens": [doc.text[a:b] for a, b in spans],
        }


def _clean_name(name: str) -> str:
    name = "_".join(name.split())  # BIO tags and CoNLL files dislike spaces
    if not name:
        raise ValueError("The name cannot be empty.")
    return name


# --- CSV ---

def load_csv(path: str) -> tuple[list[str], list[dict]]:
    csv.field_size_limit(sys.maxsize)
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        # Rows with more cells than the header put extras under the key None; drop them.
        rows = [{k: v for k, v in r.items() if k is not None} for r in reader]
        return list(reader.fieldnames or []), rows


def guess_text_column(columns: list[str], rows: list[dict]) -> str:
    for c in columns:
        if c.strip().lower() in ("text", "texto", "document", "doc", "content", "body"):
            return c
    sample = rows[:50]
    return max(columns, key=lambda c: sum(len(r.get(c) or "") for r in sample))


# --- session persistence ---

BACKUPS = 5  # <session>.1 (newest) .. <session>.5
BACKUP_EVERY = 10 * 60  # seconds; autosave runs on every step, so rotate on time instead


def rotate_backups(path: str, keep: int = BACKUPS, every: float = BACKUP_EVERY) -> bool:
    """Copy the session file to `<path>.1`, shifting older copies up to `<path>.<keep>`,
    unless the newest copy is less than `every` seconds old."""
    src = Path(path)
    if not src.exists():
        return False
    newest = Path(f"{path}.1")
    if newest.exists() and time.time() - newest.stat().st_mtime < every:
        return False
    for n in range(keep - 1, 0, -1):
        if Path(f"{path}.{n}").exists():
            Path(f"{path}.{n}").replace(f"{path}.{n + 1}")
    shutil.copyfile(src, newest)  # copyfile, not copy2: the copy's mtime is the backup time
    return True


def save_session(session: Session, path: str) -> None:
    rotate_backups(path)
    data = {
        "version": SESSION_VERSION,
        "csv_path": session.csv_path,
        "text_column": session.text_column,
        "id_column": session.id_column,
        "current_index": session.current_index,
        "random_order": session.random_order,
        "shuffle_seed": session.shuffle_seed,
        "entity_types": [asdict(t) for t in session.entity_types],
        "relation_types": [asdict(t) for t in session.relation_types],
        "docs": [
            asdict(d) for _, d in sorted(session.docs.items())
            if d.step > 1 or d.done or d.text != d.original_text or d.variants
        ],
    }
    tmp = Path(path).with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)  # atomic: a crash mid-write never corrupts the session


def load_session(path: str, csv_override: str | None = None) -> Session:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    csv_path = csv_override or data["csv_path"]
    if not Path(csv_path).exists():
        # Fall back to a CSV with the same name next to the session file.
        sibling = Path(path).parent / Path(csv_path).name
        if not sibling.exists():
            raise FileNotFoundError(csv_path)
        csv_path = str(sibling)
    s = Session.from_csv(csv_path, data["text_column"], data.get("id_column"))
    s.entity_types = [EntityType(**t) for t in data["entity_types"]]
    s.relation_types = [RelationType(**t) for t in data["relation_types"]]
    for d in data["docs"]:
        doc = _doc_from_dict(d)
        s.docs[doc.row_index] = doc
    s.current_index = min(data.get("current_index", 0), max(len(s) - 1, 0))
    s.random_order = data.get("random_order", False)
    s.shuffle_seed = data.get("shuffle_seed", 0)
    return s


def _doc_from_dict(d: dict) -> Doc:
    d["entities"] = [Entity(**e) for e in d["entities"]]
    d["relations"] = [Relation(**r) for r in d["relations"]]
    d["variants"] = [_doc_from_dict(v) for v in d.get("variants", [])]
    return Doc(**d)


# --- hints ---

@dataclass
class Hint:
    start: int
    end: int
    types: dict[str, int]  # type -> times this text was marked as it, most frequent first


def find_hints(text: str, known: dict[str, dict[str, int]], entities: list[Entity]) -> list[Hint]:
    """Places in `text` that match an already-marked entity text, as whole words.

    Only a visual hint: the same words often play a different role. Spans that are
    already an entity in this document are left out. Longer matches win.
    """
    # Index known texts by their first token; a whole-word match must start at a token
    # whose text is exactly that first token.
    by_first: dict[str, list[str]] = {}
    for k in known:
        first = TOKEN_RE.match(k)
        if first:
            by_first.setdefault(first.group(), []).append(k)
    for ks in by_first.values():
        ks.sort(key=len, reverse=True)
    taken = {(e.start, e.end) for e in entities}
    hints, pos = [], 0
    for tok in TOKEN_RE.finditer(text):
        if tok.start() < pos:
            continue  # inside the previous hint
        start = tok.start()
        for k in by_first.get(tok.group(), ()):
            end = start + len(k)
            if not text.startswith(k, start):
                continue
            if WORD_RE.match(k[-1]) and WORD_RE.match(text, end):
                continue  # would end in the middle of a word
            if (start, end) not in taken:
                hints.append(Hint(start, end, dict(sorted(known[k].items(), key=lambda kv: -kv[1]))))
            pos = end
            break
    return hints


# --- export ---

def token_spans(text: str) -> list[tuple[int, int]]:
    """Character spans of the export tokens (the ones in the BIO file)."""
    return [(m.start(), m.end()) for m in TOKEN_RE.finditer(text)]


def token_range(spans: list[tuple[int, int]], e: Entity) -> dict:
    """The tokens an entity touches, as {"token_start", "token_end"} with the end exclusive.
    A token the entity only partly covers counts whole, as in the BIO file."""
    idx = [i for i, (s, t) in enumerate(spans) if s < e.end and t > e.start]
    return {"token_start": idx[0], "token_end": idx[-1] + 1} if idx else {}


def bio_tags(text: str, entities: list[Entity]) -> tuple[list[str], list[str], int]:
    """Tokenize and BIO-tag. Overlaps are flattened: longer span wins, then earlier.

    Returns (tokens, tags, number_of_dropped_spans).
    """
    spans = token_spans(text)
    tags = ["O"] * len(spans)
    dropped = 0
    for e in sorted(entities, key=lambda e: (-(e.end - e.start), e.start, e.id)):
        r = token_range(spans, e)
        if not r or any(tags[i] != "O" for i in range(r["token_start"], r["token_end"])):
            dropped += 1
            continue
        tags[r["token_start"]] = f"B-{e.type}"
        for i in range(r["token_start"] + 1, r["token_end"]):
            tags[i] = f"I-{e.type}"
    return [text[s:t] for s, t in spans], tags, dropped


def export(session: Session, jsonl_path: str, only_done: bool = False,
           bio: bool = True, annotated_csv: bool = False) -> dict:
    """Write <name>.jsonl and optionally <name>.bio.txt / <name>.annotated.csv."""
    jsonl_path = Path(jsonl_path)
    stem = jsonl_path.with_suffix("")
    # Each original is followed by its variants.
    docs = [d for _, orig in sorted(session.docs.items()) for d in [orig, *orig.variants]
            if d.locked and (d.done or not only_done)]
    stats = {"docs": len(docs), "variants": sum(bool(d.variant) for d in docs), "entities": 0,
             "relations": 0, "bio_dropped": 0, "files": [str(jsonl_path)]}

    records: dict[int, list[dict]] = {}  # row -> records of the original and its variants
    with open(jsonl_path, "w", encoding="utf-8") as f:
        for d in docs:
            rec = session.to_record(d)
            records.setdefault(d.row_index, []).append(rec)
            stats["entities"] += len(rec["entities"])
            stats["relations"] += len(rec["relations"])
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    if bio:
        bio_path = stem.with_suffix(".bio.txt")
        with open(bio_path, "w", encoding="utf-8") as f:
            for d in docs:
                tokens, tags, dropped = bio_tags(d.text, d.entities)
                stats["bio_dropped"] += dropped
                f.writelines(f"{tok}\t{tag}\n" for tok, tag in zip(tokens, tags))
                f.write("\n")
        stats["files"].append(str(bio_path))

    if annotated_csv:
        csv_path = stem.with_suffix(".annotated.csv")
        extra = ["curated_text", "entities_json", "relations_json", "variant_of"]
        with open(csv_path, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=session.columns + extra)
            w.writeheader()
            for i, row in enumerate(session.rows):
                recs = records.get(i, [])
                if not recs or "variant_of" in recs[0]:  # original not exported
                    w.writerow(row | dict.fromkeys(extra, ""))
                for rec in recs:
                    # A variant row copies the original row, with the variant's id.
                    ids = {session.id_column: rec["id"]} if rec.get("variant_of") and session.id_column else {}
                    w.writerow(row | ids | {
                        "curated_text": rec["text"],
                        "entities_json": json.dumps(rec["entities"], ensure_ascii=False),
                        "relations_json": json.dumps(rec["relations"], ensure_ascii=False),
                        "variant_of": rec.get("variant_of", ""),
                    })
        stats["files"].append(str(csv_path))

    return stats

import json
from pathlib import Path

import pytest

from melquiades.model import (TOKEN_RE, Session, bio_tags, export, find_hints, guess_text_column, load_table,
                           load_session, save_session)

SAMPLE = Path(__file__).parent.parent / "sample.csv"
EDITED = ("Angela Aguilar and her husband Cristian Nodal went viral as they interpreted "
          "'Amor Eterno' authored by Juan Gabriel")


def span(text, sub):
    i = text.index(sub)
    return i, i + len(sub)


@pytest.fixture
def annotated():
    s = Session.from_file(str(SAMPLE), "text", "id")
    doc = s.doc(0)
    doc.lock(EDITED)  # step 1: "aguilar" -> "Aguilar"
    s.add_entity_type("Person")
    s.add_entity_type("Song")
    ents = {}
    for name, etype in [("Juan Gabriel", "Person"), ("Angela Aguilar", "Person"),
                        ("Cristian Nodal", "Person"), ("Amor Eterno", "Song")]:
        ents[name] = doc.add_entity(etype, *span(EDITED, name))
    doc.step = 3
    s.add_relation_type("is_married_to", bidirectional=True)
    s.add_relation_type("is_authored_by")
    s.add_relation(doc, "is_married_to", ents["Angela Aguilar"].id, ents["Cristian Nodal"].id)
    s.add_relation(doc, "is_authored_by", ents["Amor Eterno"].id, ents["Juan Gabriel"].id)
    doc.done = True
    return s, doc, ents


def test_csv_loading():
    cols, rows = load_table(str(SAMPLE))
    assert cols == ["id", "source", "text"]
    assert len(rows) == 3
    assert guess_text_column(cols, rows) == "text"
    s = Session.from_file(str(SAMPLE), "text", "id")
    assert s.doc(1).doc_id == "a2"
    assert "aguilar" in s.doc(0).original_text


def test_entity_offsets_and_trimming(annotated):
    s, doc, ents = annotated
    e = ents["Angela Aguilar"]
    assert (e.start, e.end) == (0, 14)
    assert doc.text[e.start:e.end] == e.text == "Angela Aguilar"
    # A sloppy selection with surrounding spaces is trimmed.
    a, b = span(EDITED, " Cristian Nodal ")
    trimmed = doc.add_entity("Song", a, b)  # same span, different type: allowed
    assert trimmed.text == "Cristian Nodal"
    with pytest.raises(ValueError):
        doc.add_entity("Person", a, b)  # exact duplicate
    with pytest.raises(ValueError):
        doc.add_entity("Person", 14, 15)  # only whitespace


def test_sorted_entities(annotated):
    _, doc, _ = annotated
    assert [e.text for e in doc.sorted_entities()] == \
        ["Angela Aguilar", "Cristian Nodal", "Amor Eterno", "Juan Gabriel"]


def test_bidirectional_expansion(annotated):
    s, doc, ents = annotated
    triples = [(t, h.text, tl.text) for t, h, tl in s.expand_relations(doc)]
    assert triples == [
        ("is_married_to", "Angela Aguilar", "Cristian Nodal"),
        ("is_married_to", "Cristian Nodal", "Angela Aguilar"),
        ("is_authored_by", "Amor Eterno", "Juan Gabriel"),
    ]
    # The reverse of a bidirectional pair counts as a duplicate.
    with pytest.raises(ValueError):
        s.add_relation(doc, "is_married_to", ents["Cristian Nodal"].id, ents["Angela Aguilar"].id)
    with pytest.raises(ValueError):
        s.add_relation(doc, "is_authored_by", ents["Juan Gabriel"].id, ents["Juan Gabriel"].id)


def test_deletes_cascade(annotated):
    s, doc, ents = annotated
    doc.delete_entity(ents["Angela Aguilar"].id)
    assert [r.type for r in doc.relations] == ["is_authored_by"]
    s.delete_entity_type("Song")
    assert doc.relations == []
    assert {e.type for e in doc.entities} == {"Person"}
    doc.unlock()
    assert doc.step == 1 and doc.entities == [] and not doc.done


def test_bio_with_overlap():
    s = Session.from_file(str(SAMPLE), "text")
    s.add_entity_type("Org")
    s.add_entity_type("Person")
    doc = s.doc(0)
    doc.lock("The Juan Gabriel Foundation opened.")
    doc.add_entity("Org", *span(doc.text, "Juan Gabriel Foundation"))
    doc.add_entity("Person", *span(doc.text, "Juan Gabriel"))  # nested
    tokens, tags, dropped = bio_tags(doc.text, doc.entities)
    assert list(zip(tokens, tags)) == [
        ("The", "O"), ("Juan", "B-Org"), ("Gabriel", "I-Org"),
        ("Foundation", "I-Org"), ("opened", "O"), (".", "O"),
    ]
    assert dropped == 1


def test_names_are_normalized():
    s = Session.from_file(str(SAMPLE), "text")
    assert s.add_relation_type("  is married  to ").name == "is_married_to"
    with pytest.raises(ValueError):
        s.add_entity_type("   ")


def test_session_roundtrip(annotated, tmp_path):
    s, doc, _ = annotated
    s.current_index = 0
    path = tmp_path / "x.curation.json"
    save_session(s, str(path))
    s2 = load_session(str(path))
    assert s2.entity_types == s.entity_types
    assert s2.relation_types == s.relation_types
    assert s2.docs == {0: doc}
    assert len(s2) == 3


def test_export(annotated, tmp_path):
    s, doc, _ = annotated
    s.doc(1).lock(s.doc(1).text)  # locked but not done
    out = tmp_path / "out.jsonl"
    stats = export(s, str(out), only_done=True, bio=True, annotated_csv=True)
    assert stats["docs"] == 1 and stats["relations"] == 3
    lines = out.read_text(encoding="utf-8").splitlines()
    rec = json.loads(lines[0])
    assert rec["id"] == "a1" and rec["status"] == "done"
    assert rec["entities"][0] == {"id": "T1", "type": "Person", "start": 0, "end": 14, "text": "Angela Aguilar",
                                  "token_start": 0, "token_end": 2}
    assert (tmp_path / "out.bio.txt").read_text(encoding="utf-8").startswith("Angela\tB-Person\nAguilar\tI-Person\n")
    _, rows = load_table(str(tmp_path / "out.annotated.csv"))
    assert rows[0]["curated_text"] == EDITED and rows[1]["curated_text"] == ""

    assert export(s, str(out), only_done=False)["docs"] == 2


def test_export_ids_follow_reading_order(annotated):
    s, doc, ents = annotated
    # Entities were created out of order (Juan Gabriel first); export renumbers by position.
    assert ents["Juan Gabriel"].id == 1
    rec = s.to_record(doc)
    assert [(e["id"], e["text"]) for e in rec["entities"]] == [
        ("T1", "Angela Aguilar"), ("T2", "Cristian Nodal"), ("T3", "Amor Eterno"), ("T4", "Juan Gabriel")]
    by_id = {e["id"]: e["text"] for e in rec["entities"]}
    for r in rec["relations"]:  # every reference resolves to the right text
        assert by_id[r["head"]] == r["head_text"] and by_id[r["tail"]] == r["tail_text"]
    assert [(r["head"], r["tail"]) for r in rec["relations"]] == [("T1", "T2"), ("T2", "T1"), ("T3", "T4")]
    # Internal ids are untouched.
    assert ents["Juan Gabriel"].id == 1 and doc.relations[1].tail == 1


def test_export_ids_with_same_start():
    s = Session.from_file(str(SAMPLE), "text")
    s.add_entity_type("Org")
    s.add_entity_type("Person")
    doc = s.doc(0)
    doc.lock("Juan Gabriel Foundation")
    org = doc.add_entity("Org", 0, 23)
    per = doc.add_entity("Person", 0, 12)
    rec = s.to_record(doc)
    assert [(e["id"], e["text"]) for e in rec["entities"]] == [("T1", "Juan Gabriel"), ("T2", "Juan Gabriel Foundation")]
    assert len({e["id"] for e in rec["entities"]}) == 2


def test_export_token_offsets_match_the_bio_tokens(annotated):
    s, doc, _ = annotated
    rec = s.to_record(doc)
    tokens, tags, _ = bio_tags(doc.text, doc.entities)
    assert rec["tokens"] == tokens
    for e in rec["entities"]:
        assert " ".join(tokens[e["token_start"]:e["token_end"]]) == " ".join(TOKEN_RE.findall(e["text"]))
        assert tags[e["token_start"]] == f"B-{e['type']}"
    # A span covering part of a token takes the whole token, as in the BIO file.
    d = s.doc(2)
    d.lock("ompTp is regulated")
    d.add_entity("Person", 0, 4)
    rec = s.to_record(d)
    assert rec["tokens"][:2] == ["ompTp", "is"] and (rec["entities"][0]["token_start"], rec["entities"][0]["token_end"]) == (0, 1)


def test_rename_entity_type(annotated):
    s, doc, _ = annotated
    other = s.doc(2)
    other.lock(other.text)
    other.add_entity("Person", *span(other.text, "Marie Curie"))
    color = s.entity_type("Person").color
    assert s.rename_entity_type("Person", "  human being ") == "human_being"
    assert [t.name for t in s.entity_types] == ["human_being", "Song"]
    assert s.entity_type("human_being").color == color
    assert {e.type for d in (doc, other) for e in d.entities} == {"human_being", "Song"}
    assert s.entity_type_usage("Person") == 0 and s.entity_type_usage("human_being") == 4
    assert len(doc.relations) == 2  # relations are untouched
    with pytest.raises(ValueError):
        s.rename_entity_type("Song", "human_being")  # clash
    with pytest.raises(ValueError):
        s.rename_entity_type("Song", "  ")
    assert s.rename_entity_type("Song", "Song") == "Song"  # no-op is fine


def test_rename_case_only(annotated):
    s, doc, _ = annotated
    s.rename_entity_type("Song", "song")
    s.rename_entity_type("song", "Song")
    assert s.entity_type("Song") and {e.type for e in doc.entities} == {"Person", "Song"}


def test_rename_relation_type(annotated, tmp_path):
    s, doc, _ = annotated
    s.rename_relation_type("is_married_to", "spouse_of")
    assert s.relation_type("spouse_of").bidirectional
    assert [r.type for r in doc.relations] == ["spouse_of", "is_authored_by"]
    assert [t for t, _, _ in s.expand_relations(doc)] == ["spouse_of", "spouse_of", "is_authored_by"]
    with pytest.raises(ValueError):
        s.rename_relation_type("spouse_of", "is_authored_by")
    # Renamed types survive a save / load.
    path = tmp_path / "r.curation.json"
    save_session(s, str(path))
    s2 = load_session(str(path))
    assert [t.name for t in s2.relation_types] == ["spouse_of", "is_authored_by"]
    assert s2.docs[0] == doc


def test_rename_then_bio(annotated):
    s, doc, _ = annotated
    s.rename_entity_type("Person", "PER")
    tokens, tags, _ = bio_tags(doc.text, doc.entities)
    assert tags[:2] == ["B-PER", "I-PER"]


def test_sequential_neighbor():
    s = Session.from_file(str(SAMPLE), "text")
    assert s.neighbor(-1) is None and s.neighbor(+1) == 1
    s.current_index = 2
    assert s.neighbor(+1) is None and s.neighbor(-1) == 1
    s.doc(1).done = True
    assert s.neighbor(-1) == 1  # sequential order never skips


def test_random_neighbor(tmp_path):
    rows = tmp_path / "many.csv"
    rows.write_text("text\n" + "".join(f"doc {i}\n" for i in range(50)), encoding="utf-8")
    s = Session.from_file(str(rows), "text")
    s.set_random_order(True)
    assert s.shuffle_seed
    order = s.shuffled()
    assert sorted(order) == list(range(50)) and order != list(range(50))
    # Finishing docs while walking forward visits every doc once, from any start, wrapping around.
    start = 37
    s.current_index, seen = order[start], [order[start]]
    s.doc(order[start]).done = True
    while (n := s.neighbor(+1)) is not None:
        s.current_index = n
        s.doc(n).done = True
        seen.append(n)
    assert seen == order[start:] + order[:start]
    assert s.neighbor(-1) == order[start - 2]  # Prev still steps back through finished docs
    s.current_index = order[0]
    assert s.neighbor(-1) == order[-1]  # backwards wraps too
    for d in s.docs.values():
        d.done = False
    # Forward skips finished docs; backward does not.
    s.current_index = order[10]
    s.doc(order[11]).done = True
    s.doc(order[12]).done = True
    assert s.neighbor(+1) == order[13]
    s.current_index = order[13]
    assert s.neighbor(-1) == order[12]
    # Same seed -> same order after save/load; turning random off and on keeps it.
    s.set_random_order(False)
    s.set_random_order(True)
    path = tmp_path / "m.curation.json"
    save_session(s, str(path))
    s2 = load_session(str(path))
    assert s2.random_order and s2.shuffled() == order


def test_old_session_files_still_load(annotated, tmp_path):
    s, _, _ = annotated
    path = tmp_path / "old.curation.json"
    save_session(s, str(path))
    data = json.loads(path.read_text(encoding="utf-8"))
    del data["random_order"], data["shuffle_seed"]  # written before random order existed
    path.write_text(json.dumps(data), encoding="utf-8")
    s2 = load_session(str(path))
    assert s2.random_order is False and s2.neighbor(+1) == 1


def test_known_spans_and_hints(annotated):
    s, doc, _ = annotated
    known = s.known_spans()
    assert known["Juan Gabriel"] == {"Person": 1} and known["Amor Eterno"] == {"Song": 1}
    text = "Juan Gabriel sang. Juan Gabriela did not. Gabriel Juan Gabriel. amor eterno; Amor Eterno!"
    hints = find_hints(text, known, [])
    assert [text[h.start:h.end] for h in hints] == ["Juan Gabriel", "Juan Gabriel", "Amor Eterno"]
    assert hints[0].types == {"Person": 1}
    # Already an entity at that exact span -> no hint there, the other occurrence still gets one.
    doc2 = s.doc(1)
    doc2.lock(text)
    doc2.add_entity("Person", 0, 12)
    assert [h.start for h in find_hints(text, s.known_spans(), doc2.entities)] == [text.index("Juan Gabriel.")
                                                                                    , text.index("Amor Eterno")]
    assert s.known_spans()["Juan Gabriel"] == {"Person": 2}


def test_hints_prefer_longer_matches_and_sort_types():
    known = {"lac": {"Gene": 1}, "lac operon": {"Operon": 2}, "CyaR": {"gene": 2, "regulator": 3}, "3' UTR": {"Region": 1}}
    text = "The lac operon, lacZ, CyaR and the 3' UTR (3' UTRs)."
    hints = find_hints(text, known, [])
    assert [(text[h.start:h.end], next(iter(h.types))) for h in hints] == [
        ("lac operon", "Operon"), ("CyaR", "regulator"), ("3' UTR", "Region")]  # not inside "UTRs"
    assert list(hints[1].types) == ["regulator", "gene"]
    assert find_hints(text, {}, []) == []


NEGATED = ("Angela Aguilar and her friend Cristian Nodal went viral as they interpreted "
           "'Amor Eterno', a song not written by Juan Gabriel")


def test_remap_entities_follow_edits():
    from melquiades.model import Entity, remap_entities
    old = "CyaR represses ompX in E. coli"
    new = "CyaR does not repress the gene ompX in E. coli"
    ents = [Entity(1, "reg", 0, 4, "CyaR"), Entity(2, "gene", 15, 19, "ompX"), Entity(3, "verb", 5, 14, "represses")]
    dropped = remap_entities(old, new, ents)
    assert [e.text for e in dropped] == ["represses"]
    assert [new[e.start:e.end] for e in ents[:2]] == ["CyaR", "ompX"]
    assert remap_entities(new, new, ents) == []


def test_variant_lifecycle(annotated, tmp_path):
    s, doc, ents = annotated
    v = s.add_variant(doc, doc, "  neg ")
    assert (v.variant, v.doc_id, v.variant_of, v.step) == ("neg", "a1-neg", "a1", 1)
    assert len(v.entities) == 4 and v.relations == [] and v.original_text == doc.text
    with pytest.raises(ValueError):
        s.add_variant(doc, doc, "neg")
    kept = s.add_variant(doc, doc, "para", keep_relations=True)
    assert len(kept.relations) == 2
    # Editing the variant never touches the original.
    dropped = v.lock(NEGATED)
    assert [e.text for e in dropped] == [] and v.step == 2
    assert all(NEGATED[e.start:e.end] == e.text for e in v.entities)
    assert doc.text == EDITED and doc.entities[0].start == ents["Juan Gabriel"].start
    v.step, v.done = 3, True
    # A word inside an entity edited -> that entity and its relations are dropped.
    dropped = kept.lock(EDITED.replace("Juan Gabriel", "Juan G."))
    assert [e.text for e in dropped] == ["Juan Gabriel"] and [r.type for r in kept.relations] == ["is_married_to"]
    # Type renames and usage reach variants.
    s.rename_entity_type("Person", "PER")
    assert {e.type for e in v.entities} == {"PER", "Song"}
    assert s.entity_type_usage("PER") == 3 + 3 + 2
    assert "Juan Gabriel" in s.known_spans() and s.known_spans()["Angela Aguilar"] == {"PER": 1}  # variants left out
    # Save / load keeps variants; old files without them still load.
    path = tmp_path / "v.curation.json"
    save_session(s, str(path))
    s2 = load_session(str(path))
    assert s2.docs[0] == doc and [x.variant for x in s2.docs[0].variants] == ["neg", "para"]
    s.delete_variant(doc, "para")
    assert [x.variant for x in doc.variants] == ["neg"]


def test_variant_from_an_unlocked_variant_keeps_its_entities(annotated):
    """A variant made from another variant still in step 1 used to start with no entities."""
    s, doc, _ = annotated
    neg = s.add_variant(doc, doc, "neg", keep_relations=True)
    neg.text = NEGATED  # edited, not locked yet
    abs_ = s.add_variant(doc, neg, "abs", keep_relations=True)
    assert len(abs_.entities) == 4 and len(abs_.relations) == 2
    assert all(NEGATED[e.start:e.end] == e.text for e in abs_.entities)
    assert abs_.lock(NEGATED) == []


def test_variant_of_untouched_row_is_saved(tmp_path):
    s = Session.from_file(str(SAMPLE), "text", "id")
    d = s.doc(1)
    s.add_variant(d, d, "v1")  # original still in step 1, untouched
    path = tmp_path / "u.curation.json"
    save_session(s, str(path))
    assert load_session(str(path)).docs[1].variants[0].doc_id == "a2-v1"


def test_export_with_variants(annotated, tmp_path):
    s, doc, _ = annotated
    v = s.add_variant(doc, doc, "neg")
    v.lock(NEGATED); v.step, v.done = 3, True
    s.add_variant(doc, doc, "draft")  # still in step 1: not exported
    out = tmp_path / "out.jsonl"
    stats = export(s, str(out), only_done=True, bio=True, annotated_csv=True)
    assert stats["docs"] == 2 and stats["variants"] == 1
    recs = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    assert [r["id"] for r in recs] == ["a1", "a1-neg"]
    assert "variant_of" not in recs[0] and (recs[1]["variant_of"], recs[1]["variant"]) == ("a1", "neg")
    assert recs[1]["text"] == NEGATED and recs[1]["relations"] == [] and len(recs[1]["entities"]) == 4
    assert all(NEGATED[e["start"]:e["end"]] == e["text"] for e in recs[1]["entities"])
    assert (tmp_path / "out.bio.txt").read_text(encoding="utf-8").count("\n\n") == 2
    cols, rows = load_table(str(tmp_path / "out.annotated.csv"))
    assert cols[-1] == "variant_of" and len(rows) == 4  # 3 CSV rows + the variant, right after its original
    assert [r["id"] for r in rows] == ["a1", "a1-neg", "a2", "a3"]
    assert rows[1]["source"] == rows[0]["source"] and rows[1]["variant_of"] == "a1"
    assert rows[1]["curated_text"] == NEGATED and rows[0]["curated_text"] == EDITED
    # Variant exported while its original is not: the original row stays, empty.
    doc.done = False
    _, rows = load_table(str(tmp_path / "o.annotated.csv")) if export(
        s, str(tmp_path / "o.jsonl"), only_done=True, bio=False, annotated_csv=True) else (None, None)
    assert [r["id"] for r in rows][:2] == ["a1", "a1-neg"] and rows[0]["curated_text"] == ""


def test_backups_rotate_on_time_not_on_every_save(annotated, tmp_path, monkeypatch):
    import os
    from melquiades import model as M
    s, _, _ = annotated
    path = tmp_path / "b.curation.json"
    save_session(s, str(path))
    assert not (tmp_path / "b.curation.json.1").exists()  # nothing to back up yet
    save_session(s, str(path))
    assert (tmp_path / "b.curation.json.1").exists()
    save_session(s, str(path))  # the newest backup is fresh: no new one
    assert not (tmp_path / "b.curation.json.2").exists()
    for n in range(7):
        os.utime(tmp_path / "b.curation.json.1", (0, 0))  # pretend it is old
        save_session(s, str(path))
    names = sorted(p.name for p in tmp_path.glob("b.curation.json.*"))
    assert names == [f"b.curation.json.{n}" for n in range(1, M.BACKUPS + 1)]
    assert load_session(str(tmp_path / "b.curation.json.5")).docs == s.docs


# --- other input formats ---

def test_delimiters_and_encodings(tmp_path):
    rows = 'id;text\n1;"Lrp, a regulator; of YojI"\n2;Señal\n'
    (tmp_path / "semi.csv").write_bytes(rows.encode("cp1252"))  # Excel in a Spanish locale
    cols, got = load_table(str(tmp_path / "semi.csv"))
    assert cols == ["id", "text"] and got[0]["text"] == "Lrp, a regulator; of YojI" and got[1]["text"] == "Señal"
    (tmp_path / "t.tsv").write_text("id\ttext\n1\tCRP, cAMP\n", encoding="utf-8")
    assert load_table(str(tmp_path / "t.tsv"))[1] == [{"id": "1", "text": "CRP, cAMP"}]
    (tmp_path / "pipe.csv").write_text("﻿id|text\n1|a, b; c\n", encoding="utf-8")  # BOM is stripped
    assert load_table(str(tmp_path / "pipe.csv")) == (["id", "text"], [{"id": "1", "text": "a, b; c"}])
    (tmp_path / "one.csv").write_text("text\nno delimiter at all\n", encoding="utf-8")
    assert load_table(str(tmp_path / "one.csv"))[1] == [{"text": "no delimiter at all"}]


def test_txt_and_plain_jsonl(tmp_path):
    (tmp_path / "d.txt").write_text("First doc.\n\n  Second doc.  \r\n", encoding="utf-8")
    assert load_table(str(tmp_path / "d.txt")) == (["text"], [{"text": "First doc."}, {"text": "Second doc."}])
    lines = [{"pmid": 1, "sentence": "CRP activates lacZ.", "meta": {"year": 2001}},
             {"pmid": 2, "sentence": "Nothing here.", "extra": None}]
    (tmp_path / "d.jsonl").write_text("\n".join(json.dumps(x) for x in lines) + "\n\n", encoding="utf-8")
    cols, rows = load_table(str(tmp_path / "d.jsonl"))
    assert cols == ["pmid", "sentence", "meta", "extra"]
    assert rows[0] == {"pmid": "1", "sentence": "CRP activates lacZ.", "meta": '{"year": 2001}'} and rows[1]["extra"] == ""
    s = Session.from_file(str(tmp_path / "d.jsonl"), "sentence", "pmid")
    assert s.doc(0).doc_id == "1" and s.doc(0).text == "CRP activates lacZ."


def test_exported_jsonl_imports_back(annotated, tmp_path):
    from melquiades.model import count_annotations, read_jsonl
    s, doc, _ = annotated
    v = s.add_variant(doc, doc, "neg", keep_relations=True)
    v.lock(v.text); v.step, v.done = 3, True
    out = tmp_path / "out.jsonl"
    export(s, str(out))
    records = read_jsonl(str(out))
    assert count_annotations(records) == (2, 8)
    s2 = Session.from_file(str(out), "text", "id")
    assert len(s2) == 1  # the variant is not a row of its own
    stats = s2.import_annotations(records)
    assert stats == {"docs": 2, "entities": 8, "relations": 4, "variants": 1,
                     "skipped_entities": 0, "skipped_relations": 0, "skipped_variants": 0}
    d2 = s2.doc(0)
    assert (d2.doc_id, d2.step, d2.done) == ("a1", 3, False)  # opens for review
    assert {(e.type, e.text) for e in d2.entities} == {(e.type, e.text) for e in doc.entities}
    # The bidirectional pair, exported both ways, comes back as one relation of a bidirectional type.
    assert {t.name: t.bidirectional for t in s2.relation_types} == {"is_married_to": True, "is_authored_by": False}
    names = lambda d: sorted((r.type, d.entity(r.head).text, d.entity(r.tail).text) for r in d.relations)
    assert names(d2) == names(doc)
    assert [(x.doc_id, x.variant, x.variant_of) for x in d2.variants] == [("a1-neg", "neg", "a1")]
    assert names(d2.variants[0]) == names(v)
    # Re-exporting gives the same records.
    export(s2, str(tmp_path / "again.jsonl"))
    strip = lambda rs: [{k: x for k, x in r.items() if k not in ("status", "row")} for r in rs]
    assert strip(read_jsonl(str(tmp_path / "again.jsonl"))) == strip(records)
    assert s2.import_annotations([{"id": "a1", "text": doc.text}], keep_done=True)["docs"] == 0


def test_import_skips_what_does_not_fit(tmp_path):
    recs = [{"id": "1", "text": "CRP activates lacZ.", "status": "done",
             "entities": [{"id": "T1", "type": "regulator", "start": 0, "end": 3, "text": "CRP"},
                          {"id": "T2", "type": "gene", "start": 14, "end": 18, "text": "lacY"},  # wrong text
                          {"id": "T3", "type": "gene", "start": 14, "end": 99}],                # out of range
             "relations": [{"type": "activates", "head": "T1", "tail": "T2"}]},
            {"id": "x-v", "text": "?", "variant_of": "nope"}]
    path = tmp_path / "pred.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in recs), encoding="utf-8")
    s = Session.from_file(str(path), "text", "id")
    stats = s.import_annotations(recs, keep_done=True)
    assert (stats["entities"], stats["skipped_entities"], stats["skipped_relations"], stats["skipped_variants"]) == (1, 2, 1, 1)
    assert s.doc(0).done and s.doc(0).step == 2 and [t.name for t in s.entity_types] == ["regulator"]


def test_export_never_overwrites_its_source(tmp_path):
    path = tmp_path / "data.jsonl"
    path.write_text('{"id": "1", "text": "CRP activates lacZ."}\n', encoding="utf-8")
    s = Session.from_file(str(path), "text", "id")
    s.doc(0).lock(s.doc(0).text)
    with pytest.raises(ValueError):
        export(s, str(path))
    assert export(s, str(tmp_path / "data.curated.jsonl"))["docs"] == 1


def test_gliner_export(annotated, tmp_path):
    from melquiades.model import gliner_record
    s, doc, _ = annotated
    out = tmp_path / "out.jsonl"
    stats = export(s, str(out), gliner=True)
    recs = json.loads((tmp_path / "out.gliner.json").read_text(encoding="utf-8"))
    assert stats["files"][-1].endswith("out.gliner.json") and len(recs) == 1
    r = recs[0]
    words = r["tokenized_text"]
    assert r["id"] == "a1" and words[:2] == ["Angela", "Aguilar"]
    # Inclusive token ends; every span reads back as its entity.
    assert [" ".join(words[a:b + 1]) for a, b, _ in r["ner"]] == [
        "Angela Aguilar", "Cristian Nodal", "Amor Eterno", "Juan Gabriel"]
    assert {lab for *_, lab in r["ner"]} == {"Person", "Song"}
    # Relations point into the `ner` list, sorted.
    names = [" ".join(words[a:b + 1]) for a, b, _ in r["ner"]]
    assert r["relations"] == sorted(r["relations"])
    assert {(lab, names[h], names[t]) for h, t, lab in r["relations"]} == {
        ("is married to", "Angela Aguilar", "Cristian Nodal"),
        ("is married to", "Cristian Nodal", "Angela Aguilar"),
        ("is authored by", "Amor Eterno", "Juan Gabriel")}
    assert r["ner_labels"] == ["Person", "Song"] and r["rel_labels"] == ["is married to", "is authored by"]

    # Hyphenated words stay whole, as in GLiNER, unless an entity covers part of one.
    s.add_entity_type("gene_regulator")
    d = s.doc(2)
    d.lock("CRP-mediated repression of gadY-gadW and lacZ-lacY")
    for sub in ("CRP", "gadY", "gadW"):
        d.add_entity("gene_regulator", *span(d.text, sub))
    rec, splits = gliner_record(s, d)
    assert splits == 2
    assert rec["tokenized_text"] == ["CRP", "-mediated", "repression", "of", "gadY", "-", "gadW", "and", "lacZ-lacY"]
    assert [(a, b, lab) for a, b, lab in rec["ner"]] == [(0, 0, "gene regulator"), (4, 4, "gene regulator"),
                                                         (6, 6, "gene regulator")]


def test_link_all_mentions():
    s = Session.from_file(str(SAMPLE), "text")
    s.add_entity_type("regulator"); s.add_entity_type("gene")
    s.add_relation_type("represses"); s.add_relation_type("binds", bidirectional=True)
    d = s.doc(0)
    d.lock("inhibition by IciA protein ; binding of IciA protein to the IciA I site of dnaA ; "
           "by two IciA protein dimers on dnaA")
    import re
    iciA = [d.add_entity("regulator", m.start(), m.end()) for m in re.finditer("IciA protein", d.text)]
    dnaA = [d.add_entity("gene", m.start(), m.end()) for m in re.finditer("dnaA", d.text)]
    other = d.add_entity("gene", *span(d.text, "IciA I"))  # different text: not a mention of IciA protein
    r = s.add_relation(d, "represses", iciA[0].id, dnaA[0].id)
    added = s.link_all_mentions(d, r.id)
    assert len(added) == 5 and len(d.relations) == 6  # 3 x 2 pairs
    assert {(x.head, x.tail) for x in d.relations} == {(h.id, t.id) for h in iciA for t in dnaA}
    assert s.link_all_mentions(d, r.id) == []  # nothing left to add
    assert all(other.id not in (x.head, x.tail) for x in d.relations)
    # Bidirectional: a reversed pair counts as existing; an entity is never paired with itself.
    b = s.add_relation(d, "binds", iciA[0].id, iciA[1].id)
    added = s.link_all_mentions(d, b.id)
    assert {frozenset((x.head, x.tail)) for x in added} == {frozenset((iciA[0].id, iciA[2].id)),
                                                            frozenset((iciA[1].id, iciA[2].id))}

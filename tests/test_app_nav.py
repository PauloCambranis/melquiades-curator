import tkinter as tk

import pytest

from melquiades import app as A
from melquiades import model


@pytest.fixture
def ui(tmp_path, monkeypatch):
    monkeypatch.setattr(A, "SETTINGS", tmp_path / "settings.json")
    monkeypatch.setattr(A, "OLD_SETTINGS", tmp_path / "old-settings.json")
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    csv = tmp_path / "docs.csv"
    csv.write_text("text\n" + "".join(f"document number {i}\n" for i in range(30)), encoding="utf-8")
    app = A.App(root)
    app.session = model.Session.from_file(str(csv), "text")
    app._write_session(str(tmp_path / "docs.curation.json"))  # autosave is on from here
    app.render()
    root.update()
    yield app
    root.destroy()


@pytest.mark.parametrize("random_order", [False, True])
def test_switching_docs_never_copies_the_previous_text(ui, random_order):
    """Autosave used to run after the index changed but before the new text was shown,
    so the previous document's text was written into the next one."""
    ui.session.set_random_order(random_order)
    for _ in range(5):
        prev = ui.session.current_index
        ui.advance(); ui.advance(); ui.advance()  # lock -> relations -> finish
        ui.root.update()
        assert ui.session.current_index != prev
        d = ui.doc
        assert d.text == d.original_text and ui.text.content() == d.text
    for delta in (+1, -1, -1):
        ui.go(delta)
        assert ui.doc.text == ui.doc.original_text == ui.text.content()
    saved = model.load_session(ui.session_path)
    assert all(d.text == d.original_text for d in saved.docs.values())


def test_finishing_an_empty_document_with_hints_asks_first(ui, monkeypatch):
    s = ui.session
    t = s.add_entity_type("Thing")
    first = ui.doc
    first.lock(first.text); first.add_entity(t.name, 0, 8)  # "document"
    first.step = 3
    ui.finish_doc()
    d = ui.doc
    assert d is not first
    d.lock(d.text); d.step = 3
    asked = []
    monkeypatch.setattr(A.messagebox, "askyesno", lambda *a, **k: asked.append(a[1]) or False)
    ui.finish_doc()
    assert ui.doc is d and not d.done and d.step == 2 and "document" in asked[0]
    d.step = 3
    monkeypatch.setattr(A.messagebox, "askyesno", lambda *a, **k: True)
    ui.finish_doc()
    assert d.done

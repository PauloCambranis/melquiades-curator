import tkinter as tk

import pytest

from melquiades.app import ReadOnlyText
from melquiades.vim import Vim

KEYSYMS = {" ": "space", "$": "dollar", "^": "asciicircum", ".": "period", ",": "comma",
           "'": "apostrophe", "-": "minus", "_": "underscore", "(": "parenleft", ")": "parenright",
           "!": "exclam"}
SHIFTED = set('~!@#$%^&*()_+{}|:"<>?')
TEXT = "Angela Aguilar and her husband Cristian Nodal went viral"


@pytest.fixture
def ed():
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    t = ReadOnlyText(root, undo=True, width=60, height=5)
    t.pack()
    state = {"editable": True, "mode": "", "numbers": [], "escapes": 0, "returns": 0}
    vim = Vim(t, editable=lambda: state["editable"], on_mode=lambda m: state.update(mode=m))
    # Stand-ins for the app's own bindings, to check what Vim lets through.
    t.bind("1", lambda e: state["numbers"].append(1) or "break")
    t.bind("<Return>", lambda e: state.update(returns=state["returns"] + 1) or "break")
    root.bind("<Escape>", lambda e: state.update(escapes=state["escapes"] + 1))
    t.set_content(TEXT)
    t.mark_set("insert", "1.0")
    root.update()
    t.focus_force()
    vim.enable(True)

    class Ed:
        pass
    e = Ed()
    e.root, e.t, e.vim, e.state = root, t, vim, state

    def keys(*seq, ctrl=False):
        for k in seq:
            if k.startswith("<"):
                ks = k[1:-1]
            else:
                ks = KEYSYMS.get(k, k)
            shift = len(k) == 1 and (k.isupper() or k in SHIFTED)
            t.event_generate("<KeyPress>", keysym=ks, state=(4 if ctrl else 0) | (1 if shift else 0), when="now")
            root.update()
    e.keys = lambda s, ctrl=False: keys(*([s] if s.startswith("<") else list(s)), ctrl=ctrl)
    e.cur = lambda: t.offset("insert")
    e.text = t.content
    e.sel = lambda: t.get("sel.first", "sel.last") if t.tag_ranges("sel") else ""
    yield e
    root.destroy()


def test_starts_in_normal_mode_and_letters_do_not_insert(ed):
    assert ed.vim.mode == "normal" and ed.state["mode"] == "-- NORMAL --"
    assert str(ed.t.cget("blockcursor")) in ("1", "True", "true")
    ed.keys("z")
    ed.keys("<Tab>")
    ed.keys("d", ctrl=True)  # Tk's Emacs binding would delete a character
    ed.keys("k", ctrl=True)
    assert ed.text() == TEXT


def test_word_motions(ed):
    ed.keys("w"); assert ed.cur() == 7            # Aguilar
    ed.keys("e"); assert ed.cur() == 13           # end of Aguilar
    ed.keys("b"); assert ed.cur() == 7
    ed.keys("3w"); assert TEXT[ed.cur():].startswith("husband")
    ed.keys("$"); assert ed.cur() == len(TEXT) - 1
    ed.keys("0"); assert ed.cur() == 0
    ed.keys("fC"); assert TEXT[ed.cur():].startswith("Cristian")
    ed.keys("tN"); assert ed.cur() == TEXT.index("Nodal") - 1
    ed.keys("FA"); assert ed.cur() == TEXT.index("Aguilar")
    ed.keys("G"); ed.keys("gg"); assert ed.cur() == 0
    ed.keys("l"); ed.keys("h"); ed.keys("h"); assert ed.cur() == 0  # h stops at line start


def test_visual_selection_for_entities(ed):
    ed.state["editable"] = False  # step 2: locked text
    ed.keys("fC")
    ed.keys("v")
    assert ed.state["mode"] == "-- VISUAL --" and ed.sel() == "C"
    ed.keys("e"); ed.keys("e")
    assert ed.sel() == "Cristian Nodal"
    ed.keys("o")  # jump to the other end; selection unchanged
    assert ed.sel() == "Cristian Nodal" and ed.cur() == TEXT.index("Cristian")
    ed.keys("<Return>")  # passes through to the app's Add, selection still there
    assert ed.state["returns"] == 1 and ed.sel() == "Cristian Nodal" and ed.vim.mode == "normal"


def test_locked_text_cannot_be_edited(ed):
    ed.state["editable"] = False
    for k in ("dw", "x", "D", "dd", "cw", "i", "o", "p", "rX"):
        ed.keys(k)
        ed.keys("<Escape>")
    assert ed.text() == TEXT and ed.vim.mode == "normal"


def test_digits_switch_types_when_locked_but_count_when_editing(ed):
    ed.state["editable"] = False
    ed.keys("1")
    assert ed.state["numbers"] == [1]
    ed.state["editable"] = True
    ed.keys("1"); ed.keys("w")  # count 1, not a type switch
    assert ed.state["numbers"] == [1] and ed.cur() == 7


def test_escape_reaches_app_only_when_vim_has_nothing_to_cancel(ed):
    ed.keys("v"); ed.keys("<Escape>")       # leaves visual
    ed.keys("d"); ed.keys("<Escape>")       # cancels the pending operator
    assert ed.state["escapes"] == 0
    ed.keys("<Escape>")                     # nothing pending: app gets it
    assert ed.state["escapes"] == 1


def test_editing_commands(ed):
    ed.keys("dw"); assert ed.text() == TEXT[7:]
    ed.keys("u"); assert ed.text() == TEXT
    ed.keys("r", ctrl=True); assert ed.text() == TEXT[7:]
    ed.keys("u")
    ed.keys("3x"); assert ed.text() == TEXT[3:]
    ed.keys("u")
    ed.keys("cw"); assert ed.vim.mode == "insert"
    ed.keys("Paula"); ed.keys("<Escape>")
    assert ed.text() == "Paula" + TEXT[6:] and ed.vim.mode == "normal"
    assert ed.cur() == 4  # Esc steps back onto the last typed character
    ed.keys("u"); assert ed.text() == TEXT
    ed.keys("w"); ed.keys("rX"); assert ed.text() == TEXT.replace("Aguilar", "Xguilar")
    ed.keys("u")
    ed.keys("A"); ed.keys("!"); ed.keys("<Escape>"); assert ed.text() == TEXT + "!"
    ed.keys("u")
    ed.keys("0"); ed.keys("D"); assert ed.text() == ""
    ed.keys("u"); assert ed.text() == TEXT


def test_lines_yank_and_paste(ed):
    ed.t.set_content("one\ntwo\nthree")
    ed.t.mark_set("insert", "1.0")
    ed.keys("yy"); ed.keys("j"); ed.keys("p")
    assert ed.text() == "one\ntwo\none\nthree"
    ed.keys("dd"); assert ed.text() == "one\ntwo\nthree"
    ed.keys("G"); ed.keys("dd"); assert ed.text() == "one\ntwo"
    ed.keys("gg"); ed.keys("o"); ed.keys("new"); ed.keys("<Escape>")
    assert ed.text() == "one\nnew\ntwo"
    ed.keys("2dd"); assert ed.text() == "one"


def test_insert_mode_types_normally(ed):
    ed.keys("i"); ed.keys("Hi "); ed.keys("<Escape>")
    assert ed.text() == "Hi " + TEXT


def test_disabled_vim_is_transparent(ed):
    ed.vim.enable(False)
    assert ed.state["mode"] == ""
    ed.keys("xy")
    assert ed.text() == "xy" + TEXT


def test_arrow_rects_cover_the_path_and_heads():
    from melquiades.app import arrow_rects
    rects = arrow_rects([(10, 40), (10, 10), (100, 10), (100, 40)], radius=6, heads=(False, True))
    covered = {(x + i, y + j) for x, y, w, h in rects for i in range(w) for j in range(h)}
    assert (50, 10) in covered and (10, 30) in covered and (100, 30) in covered   # the three straight runs
    assert (10, 10) not in covered                                                  # corner is rounded off
    assert (97, 37) in covered and (95, 30) not in covered                          # arrowhead only at the end
    assert not {(6, 37), (5, 37)} & covered                                         # no head at the start
    assert len(rects) < 40                                                          # runs are merged
    both = arrow_rects([(10, 40), (10, 10), (100, 10), (100, 40)], radius=6, heads=(True, True))
    assert len(both) > len(rects)

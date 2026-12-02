"""Optional Vim key bindings for the document editor: normal, insert and visual modes.

The handler sits on its own bindtag in front of the Text widget. Returning "break"
consumes a key; returning None lets the widget and the app handle it as usual
(Enter to add a selection, 1-9 to pick a type, Ctrl+Enter, Escape, ...).
"""

from __future__ import annotations

from tkinter import font as tkfont
from typing import Callable

# Ctrl shortcuts that keep their meaning in normal/visual mode: the app's own
# shortcuts, copy and undo. Every other Ctrl key is swallowed so Tk's Emacs-style
# bindings (Ctrl+d deletes, Ctrl+k kills a line, ...) cannot edit the text.
CTRL_PASS = {"Return", "KP_Enter", "s", "c", "z", "Z", "plus", "equal", "minus", "0",
             "KP_Add", "KP_Subtract", "KP_0", "KP_Insert"}
NAV_PASS = {"Left", "Right", "Up", "Down", "Home", "End", "Prior", "Next"}
LABELS = {"normal": "-- NORMAL --", "insert": "-- INSERT --", "visual": "-- VISUAL --"}


def char_class(c: str, big: bool) -> int:
    """0 = blank, 1 = punctuation (or any non-blank for WORDs), 2 = word character."""
    if c.isspace():
        return 0
    if big:
        return 1
    return 2 if c.isalnum() or c == "_" else 1


def next_word_start(s: str, i: int, big: bool) -> int:
    n = len(s)
    if i >= n:
        return n
    c = char_class(s[i], big)
    if c:
        while i < n and char_class(s[i], big) == c:
            i += 1
    while i < n and s[i].isspace():
        i += 1
    return i


def word_end(s: str, i: int, big: bool) -> int:
    n = len(s)
    i += 1
    while i < n and s[i].isspace():
        i += 1
    if i >= n:
        return max(n - 1, 0)
    c = char_class(s[i], big)
    while i + 1 < n and char_class(s[i + 1], big) == c:
        i += 1
    return i


def word_start_back(s: str, i: int, big: bool) -> int:
    i -= 1
    while i > 0 and s[i].isspace():
        i -= 1
    if i <= 0:
        return 0
    c = char_class(s[i], big)
    while i > 0 and char_class(s[i - 1], big) == c:
        i -= 1
    return i


class Vim:
    def __init__(self, text, editable: Callable[[], bool], on_mode: Callable[[str], None]):
        """`text` needs offset(index) and index_of(offset), as ReadOnlyText provides."""
        self.t = text
        self.editable = editable
        self.on_mode = on_mode
        self.enabled = False
        self.mode = "normal"
        self.register = ("", False)  # (text, linewise)
        self.anchor = 0
        self.count = self.op_count = self.prefix = ""
        self.op = ""
        self.in_change = False
        tag = f"vim{text}"
        text.bindtags((tag,) + text.bindtags())
        text.bind_class(tag, "<Key>", self.on_key)
        text.bind_class(tag, "<Button-1>", self.on_click)

    # ---------------------------------------------------------------- state
    def enable(self, on: bool) -> None:
        self.enabled = on
        self.reset()

    def reset(self) -> None:
        """Back to normal mode, e.g. after loading another document."""
        self.end_change()
        self.clear_pending()
        self.set_mode("normal")

    def begin_change(self) -> None:
        """Group everything until Esc into one undo step, as Vim does (cw + typing = one u)."""
        if not self.in_change:
            self.t.edit_separator()
            self.t.configure(autoseparators=False)
            self.in_change = True

    def end_change(self) -> None:
        if self.in_change:
            self.t.edit_separator()
            self.t.configure(autoseparators=True)
            self.in_change = False

    def set_mode(self, mode: str) -> None:
        self.mode = mode
        self.t.configure(blockcursor=self.enabled and mode != "insert")
        self.show()

    def clear_pending(self) -> None:
        self.count = self.op_count = self.prefix = self.op = ""
        self.show()

    def show(self) -> None:
        pending = f"  {self.op_count}{self.op}{self.count}{self.prefix}"
        self.on_mode(LABELS[self.mode] + pending.rstrip() if self.enabled else "")

    def on_click(self, _event):
        if self.enabled and self.mode == "visual":
            self.set_mode("normal")  # the click itself clears the selection
        return None

    # -------------------------------------------------------------- helpers
    def text(self) -> str:
        return self.t.get("1.0", "end-1c")

    def cur(self) -> int:
        return self.t.offset("insert")

    @staticmethod
    def line_bounds(s: str, i: int) -> tuple[int, int]:
        start = s.rfind("\n", 0, i) + 1
        end = s.find("\n", i)
        return start, len(s) if end == -1 else end

    def set_cursor(self, off: int) -> None:
        s = self.text()
        off = max(0, min(off, len(s)))
        ls, le = self.line_bounds(s, off)
        if self.mode != "insert" and off == le and le > ls:
            off -= 1  # normal/visual mode sits on a character, never past the line end
        self.t.mark_set("insert", self.t.index_of(off))
        self.t.see("insert")

    def update_visual(self) -> None:
        cur, n = self.cur(), len(self.text())
        a, b = min(self.anchor, cur), min(max(self.anchor, cur) + 1, n)
        self.t.tag_remove("sel", "1.0", "end")
        if a < b:
            self.t.tag_add("sel", self.t.index_of(a), self.t.index_of(b))

    def exit_visual(self) -> None:
        self.t.tag_remove("sel", "1.0", "end")
        self.set_mode("normal")

    def times(self) -> int:
        return max(1, int(self.op_count or 1) * int(self.count or 1))

    def undo(self, action: str) -> None:
        before = self.text()
        try:
            self.t.edit_undo() if action == "undo" else self.t.edit_redo()
        except Exception:
            return  # nothing to undo / redo
        after = self.text()
        # Like Vim, put the cursor where the change starts (Tk leaves it at the end).
        # With repeated letters the change could start at several places; take the earliest.
        short = min(len(before), len(after))
        prefix = next((k for k in range(short) if before[k] != after[k]), short)
        suffix = next((k for k in range(short) if before[-1 - k] != after[-1 - k]), short)
        self.set_cursor(min(prefix, short - suffix))

    # ------------------------------------------------------------------ keys
    def on_key(self, e):
        if not self.enabled:
            return None
        ks, ch = e.keysym, e.char
        if self.mode == "insert":
            if ks == "Escape":
                self.end_change()
                self.set_mode("normal")
                cur = self.cur()
                if cur > self.line_bounds(self.text(), cur)[0]:
                    self.set_cursor(cur - 1)
                return "break"
            return None
        if e.state & 0x8:  # Alt shortcuts (document navigation)
            return None
        if e.state & 0x4:
            return self.ctrl_key(ks)
        if ks == "Escape":
            if self.op or self.count or self.prefix:
                self.clear_pending()
                return "break"
            if self.mode == "visual":
                self.exit_visual()
                return "break"
            return None  # the app uses Escape to stop extracting
        if ks in ("Return", "KP_Enter"):
            self.clear_pending()
            if not self.editable():
                if self.mode == "visual":
                    self.set_mode("normal")  # keep the selection: Enter adds it as an entity
                return None
            self.set_cursor(self.cur())
            self.t.mark_set("insert", "insert +1 display lines")
            return "break"
        if ks in NAV_PASS:
            self.clear_pending()
            return None
        if ks == "BackSpace":
            ch = "h"
        elif ks == "Delete":
            ch = "x"
        if not ch:
            return None  # bare modifier keys
        if not ch.isprintable():
            return "break"  # Tab etc. must not insert text
        if (ch in "123456789" and not self.editable()
                and not (self.count or self.op or self.prefix)):
            return None  # 1-9 pick the entity / relation type
        self.command(ch)
        return "break"

    def ctrl_key(self, ks: str):
        if ks == "r":
            self.undo("redo")
        elif ks in ("d", "u"):  # half a page down / up
            line = tkfont.Font(root=self.t, font=self.t.cget("font")).metrics("linespace")
            half = max(1, self.t.winfo_height() // line // 2)
            self.t.mark_set("insert", f"insert {'+' if ks == 'd' else '-'} {half} display lines")
            self.t.see("insert")
        elif ks in ("e", "y"):
            self.t.yview_scroll(1 if ks == "e" else -1, "units")
        elif ks in CTRL_PASS:
            return None
        return "break"

    # -------------------------------------------------------------- commands
    def command(self, ch: str) -> None:
        if self.prefix:
            p, self.prefix = self.prefix, ""
            if p == "g":
                if ch == "g":
                    self.apply(self.line_start_of(int(self.count or 1)), False, True)
                else:
                    self.clear_pending()
            elif p == "r":
                self.replace_char(ch)
            else:
                target = self.find_char(p, ch)
                if target is None:
                    self.clear_pending()
                else:
                    self.apply(target, p in "ft")
            return
        if ch.isdigit() and (ch != "0" or self.count):
            self.count += ch
            self.show()
            return
        if ch in "fFtTg" or (ch == "r" and self.mode == "normal" and not self.op):
            self.prefix = ch
            self.show()
            return
        motion = self.motion(ch)
        if motion:
            self.apply(*motion)
        elif self.op:
            if ch == self.op:
                self.linewise_op()
            else:
                self.clear_pending()
        elif self.mode == "visual":
            self.visual_command(ch)
        else:
            self.normal_command(ch)

    def motion(self, ch: str):
        """(target offset, inclusive, linewise) for a motion key, or None."""
        s, cur, n = self.text(), self.cur(), self.times()
        ls, le = self.line_bounds(s, cur)
        if ch == "h":
            return max(ls, cur - n), False, False
        if ch == "l" or ch == " ":
            return min(le, cur + n), False, False
        if ch in "jk":
            sign = "+" if ch == "j" else "-"
            return self.t.offset(self.t.index(f"insert {sign} {n} display lines")), False, True
        if ch in "wW":
            if self.op == "c" and cur < len(s) and not s[cur].isspace():
                ch = "e" if ch == "w" else "E"  # Vim's special case: cw acts like ce
            else:
                for _ in range(n):
                    cur = next_word_start(s, cur, ch == "W")
                return cur, False, False
        if ch in "eE":
            for _ in range(n):
                cur = word_end(s, cur, ch == "E")
            return cur, True, False
        if ch in "bB":
            for _ in range(n):
                cur = word_start_back(s, cur, ch == "B")
            return cur, False, False
        if ch == "0":
            return ls, False, False
        if ch == "^":
            i = ls
            while i < le and s[i] in " \t":
                i += 1
            return i, False, False
        if ch == "$":
            for _ in range(n - 1):
                _, le = self.line_bounds(s, min(le + 1, len(s)))
            return max(le - 1, ls), True, False
        if ch == "G":
            return self.line_start_of(int(self.count) if self.count else None), False, True
        return None

    def line_start_of(self, line: int | None) -> int:
        """Offset of the start of a 1-based line; None means the last line."""
        s = self.text()
        starts = [0] + [i + 1 for i, c in enumerate(s) if c == "\n"]
        return starts[-1] if line is None else starts[max(1, min(line, len(starts))) - 1]

    def find_char(self, p: str, ch: str) -> int | None:
        s, cur = self.text(), self.cur()
        ls, le = self.line_bounds(s, cur)
        pos = cur
        for _ in range(self.times()):
            pos = s.find(ch, pos + 1, le) if p in "ft" else s.rfind(ch, ls, pos)
            if pos == -1:
                return None
        return {"f": pos, "t": pos - 1, "F": pos, "T": pos + 1}[p]

    def apply(self, target: int, inclusive: bool, linewise: bool = False) -> None:
        cur = self.cur()
        if self.op:
            s = self.text()
            if linewise:
                a = self.line_bounds(s, min(cur, target))[0]
                b = self.line_bounds(s, max(cur, target))[1] + 1
            else:
                a, b = sorted((cur, target))
                b += inclusive
            self.operate(self.op, a, min(b, len(s)), linewise)
        else:
            self.set_cursor(target)
            if self.mode == "visual":
                self.update_visual()
        self.clear_pending()

    def linewise_op(self) -> None:
        s, cur = self.text(), self.cur()
        start, end = self.line_bounds(s, cur)[0], cur
        for _ in range(self.times()):
            end = self.line_bounds(s, end)[1] + 1
        self.operate(self.op, start, min(end, len(s)), True)
        self.clear_pending()

    def operate(self, op: str, a: int, b: int, linewise: bool) -> None:
        s = self.text()
        chunk = s[a:b]
        if linewise and not chunk.endswith("\n"):
            chunk += "\n"
        self.register = (chunk, linewise)
        if op == "y":
            self.t.clipboard_clear()
            self.t.clipboard_append(chunk)
            self.set_cursor(a)
            return
        if not self.editable():
            return
        if linewise and op == "c" and b > a and s[b - 1] == "\n":
            b -= 1  # cc keeps the line break
        elif linewise and op == "d" and b == len(s) and a > 0 and not s.endswith("\n"):
            a -= 1  # deleting the last line removes the break before it instead
        if op == "c":
            self.begin_change()
        else:
            self.t.edit_separator()
        self.t.delete(self.t.index_of(a), self.t.index_of(b))
        if op == "c":
            self.t.mark_set("insert", self.t.index_of(a))
            self.set_mode("insert")
        else:
            self.set_cursor(a)

    def replace_char(self, ch: str) -> None:
        s, cur, n = self.text(), self.cur(), self.times()
        le = self.line_bounds(s, cur)[1]
        if self.editable() and cur + n <= le:
            self.begin_change()
            self.t.delete(self.t.index_of(cur), self.t.index_of(cur + n))
            self.t.insert(self.t.index_of(cur), ch * n)
            self.end_change()
            self.set_cursor(cur + n - 1)
        self.clear_pending()

    def paste(self, before: bool) -> None:
        chunk, linewise = self.register
        if not chunk or not self.editable():
            return
        chunk *= self.times()
        s, cur = self.text(), self.cur()
        ls, le = self.line_bounds(s, cur)
        self.t.edit_separator()
        if linewise:
            if before:
                at = ls
            elif le < len(s):
                at = le + 1
            else:
                at, chunk = len(s), "\n" + chunk.rstrip("\n")
            self.t.insert(self.t.index_of(at), chunk)
            self.set_cursor(at + (chunk[0] == "\n"))
        else:
            at = cur if before or le == ls else cur + 1
            self.t.insert(self.t.index_of(at), chunk)
            self.set_cursor(at + len(chunk) - 1)

    def start_insert(self, at: int) -> None:
        self.begin_change()
        self.t.mark_set("insert", self.t.index_of(at))
        self.set_mode("insert")

    def normal_command(self, ch: str) -> None:
        if ch in "dcy":
            self.op, self.op_count, self.count = ch, self.count, ""
            self.show()
            return
        if ch == "v":
            self.anchor = self.cur()
            self.set_mode("visual")
            self.update_visual()
            self.clear_pending()
            return
        if ch == "u":
            self.undo("undo")
        elif ch in "pP":
            self.paste(ch == "P")
        elif self.editable():
            s, cur = self.text(), self.cur()
            ls, le = self.line_bounds(s, cur)
            if ch in "xXDCs":
                self.op = "c" if ch in "Cs" else "d"
                motion = {"x": "l", "X": "h", "D": "$", "C": "$", "s": "l"}[ch]
                self.apply(*self.motion(motion))
                return
            if ch == "S":
                self.op = "c"
                self.linewise_op()
                return
            if ch == "i":
                self.start_insert(cur)
            elif ch == "a":
                self.start_insert(min(cur + 1, le))
            elif ch == "I":
                self.start_insert(self.motion("^")[0])
            elif ch == "A":
                self.start_insert(le)
            elif ch in "oO":
                at = le if ch == "o" else ls
                self.begin_change()
                self.t.insert(self.t.index_of(at), "\n")
                self.start_insert(at + (ch == "o"))
        self.clear_pending()

    def visual_command(self, ch: str) -> None:
        if ch == "v":
            self.exit_visual()
        elif ch == "o":
            cur = self.cur()
            self.set_cursor(self.anchor)
            self.anchor = cur
            self.update_visual()
        elif ch in "dxcsy":
            cur, n = self.cur(), len(self.text())
            a, b = min(self.anchor, cur), min(max(self.anchor, cur) + 1, n)
            self.exit_visual()
            self.operate({"x": "d", "s": "c"}.get(ch, ch), a, b, False)
        self.clear_pending()

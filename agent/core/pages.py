"""Reading and searching what is longer than its window.

A list hands over only the rows it has on screen. An agent asked to add up the
unpaid invoices was given 19 of 30, was not told, and submitted a wrong sum.
So a partial list says it is partial, and `read_all` turns the pages and puts
the rows together.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import re
import time

from . import actuator, locator
from .locator import Element

user32 = ctypes.windll.user32
LISTS = ("ListControl", "TableControl", "DataGridControl", "TreeControl")
_CELL = re.compile(r"^(.+) Row (\d+)$")


def _until(test, seconds: float) -> bool:
    end = time.time() + seconds
    while True:
        if test():
            return True
        if time.time() > end:
            return False
        time.sleep(0.03)


def scrollable(hwnd: int, inside: Element | None = None):
    """(what scrolls, its scroll pattern or None, the rectangle it shows in).

    A pattern turns pages without the mouse or the focus. Lists and tables
    come before other scrolling parts, and those before a whole document.
    """
    client = locator.auto.uiautomation._AutomationClient.instance().IUIAutomation
    root = inside.control if inside is not None and inside.control is not None \
        else locator.uia_root(hwnd)
    best, best_key = None, None
    try:
        found = root.Element.FindAll(7, client.CreatePropertyCondition(30034, True))
        for i in range(min(found.Length, 60)):
            c = locator.auto.Control.CreateControlFromElement(found.GetElement(i))
            r, p = locator._rect_of(c), c.GetPattern(10004)
            if r is None or p is None or not p.VerticallyScrollable or c.IsOffscreen:
                continue
            rank = 2 if c.ControlTypeName in LISTS else 0 if c.ControlTypeName == "DocumentControl" else 1
            key = (rank, (r[2] - r[0]) * (r[3] - r[1]))
            if best_key is None or key > best_key:
                best, best_key = (c, p, r), key
    except Exception:
        pass
    if best:
        return best
    if inside is not None:
        return inside.control, None, inside.rect
    page = None
    for c in locator.walk(locator.uia_root(hwnd), max_nodes=1500, budget_s=0.8):
        kind = locator.said(c, "ControlTypeName")
        if kind not in LISTS and kind != "DocumentControl":
            continue
        r = locator._rect_of(c)
        if r is None:
            continue
        area = (r[2] - r[0]) * (r[3] - r[1])
        if kind == "DocumentControl":
            # Browsers wrap the page in empty documents of the same size: the
            # innermost is the page, and comes last.
            if page is None or area >= page[1] * 0.98:
                page = ((c, None, r), area)
        elif best is None or area > best[1]:
            best = ((c, None, r), area)
    # In a browser the page is the thing to turn: a list in it is laid out at
    # its full length, most of it outside the window.
    chosen = page or best
    return chosen[0] if chosen else (None, None, locator.window_rect(hwnd))


#: Longer than a browser is silent about its rows while it glides.
STILL = 0.25


def moved(before: list, now: list) -> int:
    """How far the rows both have went, 0 when that cannot be told."""
    was: dict = {}
    for k, t, top in before:
        was[(k, t)] = None if (k, t) in was else top
    steps: dict[int, int] = {}
    for k, t, top in now:
        old = was.get((k, t))
        if old is not None and old != top:
            steps[top - old] = steps.get(top - old, 0) + 1
    return max(steps, key=steps.get) if steps else 0


class Pages:
    """Turns the pages of one scrolling part of a window."""

    def __init__(self, hwnd: int, inside: Element | None = None):
        self.hwnd = hwnd
        self.distance: dict[str, int] = {}          # of one turn, once known
        #: Browsers glide, and are late to tell of it. Others are done when they
        #: have answered the wheel, so they need no such patience.
        self.glides = locator.window_class(hwnd) in ("Chrome_WidgetWin_1", "MozillaWindowClass")
        self.rows: list | None = None               # as last read by turn()
        self.read_at = 0.0
        self.control, self.pattern, r = scrollable(hwnd, inside)
        w = locator.window_rect(hwnd)
        self.rect = (max(r[0], w[0]), max(r[1], w[1]), min(r[2], w[2]), min(r[3], w[3]))
        scale = user32.GetDpiForWindow(ctypes.wintypes.HWND(hwnd)) / 96 or 1
        # A notch is about 100 px at 100%. Under a page at a time: nothing skipped.
        self.notches = max(1, int((self.rect[3] - self.rect[1]) * 0.6 / (100 * scale)))

    def holds(self, r) -> bool:
        return r is not None and self.rect[1] <= (r[1] + r[3]) // 2 <= self.rect[3] \
            and self.rect[0] <= (r[0] + r[2]) // 2 <= self.rect[2]

    def picture(self) -> bytes:
        import mss
        l, t, r, b = self.rect
        with mss.mss() as sct:
            return sct.grab({"left": l, "top": t, "width": max(r - l, 1),
                             "height": max(b - t, 1)}).raw

    def turn(self, direction: str = "down", times: int = 1) -> bool:
        """False once there is nothing further that way."""
        if self.pattern is not None:
            try:
                before, view = self.pattern.VerticalScrollPercent, self.pattern.VerticalViewSize
                # Four fifths of a page, so that pages overlap.
                step = 80 * view / max(100 - view, 1) * times if view < 100 else 0
                to = before + (step if direction == "down" else -step)
                try:
                    self.pattern.SetScrollPercent(-1, max(0, min(100, to)), waitTime=0)
                except Exception:
                    for _ in range(times):
                        self.pattern.Scroll(2, 3 if direction == "down" else 0, waitTime=0)
                return _until(lambda: abs(self.pattern.VerticalScrollPercent - before) > 1e-6, 0.4)
            except Exception:
                self.pattern = None                     # the wheel, then
        if not actuator.focus_window(actuator._root_owner(self.hwnd)):
            return False
        # Whether it moved shows in the rows themselves, fifty times quicker
        # than in a picture. Only what has no rows is watched as a picture, and
        # that there is no more: a program may be slow to tell of its rows.
        fresh = self.rows is not None and time.time() - self.read_at < 0.5
        before = self.rows if fresh else self._read()
        if len(before) >= 3:
            self._wheel(direction, times)
            if _until(lambda: self._read() != before, 0.35 if self.glides else 0.2):
                self._arrive(before, direction if times == 1 else "")
                return True
        picture = self.picture()
        self._wheel(direction, times)
        if not _until(lambda: self.picture() != picture, 0.5 if self.glides else 0.3):
            return False
        self._stand_still(self.picture, 0.0)
        self._read()
        return True

    def _read(self) -> list:
        self.rows, self.read_at = rows_in_view(self), time.time()
        return self.rows

    def _arrive(self, before: list, way: str) -> None:
        """Wait for the scrolling to end. A browser glides, and tells of its
        rows only now and then on the way: standing still for a moment proves
        nothing. But one turn always goes equally far, so once that distance is
        known, a page is there as soon as its rows have moved that much."""
        far = self.distance.get(way)
        if far and _until(lambda: moved(before, self._read()) == far, 0.4 if self.glides else 0.0):
            return
        self.rest()
        if way:
            self.distance[way] = moved(before, self.rows)

    def rest(self) -> None:
        self._stand_still(self._read, STILL if self.glides else 0.08)

    def _wheel(self, direction: str, times: int) -> None:
        l, t, r, b = self.rect
        nx, ny = actuator._norm((l + r) // 2, (t + b) // 2)
        actuator._send([actuator._mouse(nx, ny, actuator.MOUSEEVENTF_MOVE | actuator.MOUSEEVENTF_ABSOLUTE
                                        | actuator.MOUSEEVENTF_VIRTUALDESK)])
        time.sleep(0.02)
        for _ in range(times):          # a browser takes a page per event at most
            actuator.scroll(None, direction, self.notches)

    @staticmethod
    def _stand_still(look, still_for: float) -> None:
        """Smooth scrolling: read only once it stands still."""
        end, last, since = time.time() + 1.2, look(), time.time()
        while time.time() < end:
            time.sleep(0.02)
            now = look()
            if now != last:
                last, since = now, time.time()
            elif time.time() - since >= still_for:
                return

    def to_top(self) -> None:
        if self.pattern is not None:
            try:
                self.pattern.SetScrollPercent(-1, 0, waitTime=0)
                time.sleep(0.1)
                return
            except Exception:
                self.pattern = None
        for _ in range(40):
            if not self.turn("up", 25):
                return


def rows_in_view(pages: Pages) -> list[tuple[str, str, int]]:
    """(key, text, top) of every line of text in view, cells joined left to
    right. By where things are, not by how a program nests them: the same for a
    Windows list, a table and a web page."""
    root = pages.control if pages.control is not None else locator.uia_root(pages.hwnd)
    if pages.control is not None:
        root.whole_window = -pages.hwnd             # read in one answer, like a window
    bits = []                                   # rect, text, key, is it a row's own name
    for c in locator.walk(root, max_nodes=6000, budget_s=4.0):
        snap = getattr(c, "snapshot", None)
        if snap is None:
            continue
        kind, name, r = snap["ControlTypeName"], " ".join(snap["Name"].split()), snap["rect"]
        # Out of sight counts as not there yet: pages keep a few rows ready
        # just outside the list, on top of whatever else is there.
        if r[2] <= r[0] or r[3] <= r[1] or snap["offscreen"] or not pages.holds(r):
            continue
        cell = _CELL.match(name)
        if kind == "DataItemControl" and cell:
            v = snap["value"]
            bits.append((r, v if isinstance(v, str) else "", cell[2], False))
        elif kind == "TextControl" and name:
            bits.append((r, name, "", False))
        elif kind in ("ListItemControl", "DataItemControl", "TreeItemControl") and name:
            bits.append((r, name, snap["AutomationId"], True))
    bits.sort(key=lambda b: (b[0][1] + b[0][3], b[0][0]))
    lines: list[list] = []
    for b in bits:
        r = b[0]
        mid = (r[1] + r[3]) / 2
        if lines and abs(mid - lines[-1][0]) < 0.4 * min(r[3] - r[1], lines[-1][1]):
            lines[-1][2].append(b)
        else:
            lines.append([mid, r[3] - r[1], [b]])
    out = []
    for _, _, cells in lines:
        cells.sort(key=lambda b: b[0][0])
        words = [t for _, t, _, own in cells if t and not own]
        # The row's own name is either one of its cells, or all of them in one.
        for _, t, _, own in cells:
            if own and not any(w in t or t in w for w in words):
                words.insert(0, t)
        key = next((k for _, _, k, _ in cells if k), "")
        if words:
            out.append((key, " · ".join(words), int(cells[0][0][1])))
    return out


def join(seen: list, page: list) -> tuple[int, list, bool]:
    """(rows to drop from the end of `seen`, rows of `page` to add, is it sure).

    The pages must overlap: without rows in common there may be a gap between
    them, and with rows that all look alike it cannot be told how many are new.
    A row cut in half at the edge of the list may read differently; the other
    page has it whole. So up to two rows at the edges may differ, if at least
    three others agree.
    """
    tail = [(k, t) for k, t, _ in seen]
    new = [(k, t) for k, t, _ in page]
    for spoilt in range(5):
        fits = []
        for drop in range(min(spoilt, 2) + 1):
            skip = spoilt - drop
            if skip > 2:
                continue
            old, now = tail[:len(tail) - drop], new[skip:]
            for n in range(min(len(old), len(now)), 0 if spoilt == 0 else 2, -1):
                if old[-n:] == now[:n]:
                    fits.append((n, drop, skip))
        if fits:
            n, drop, skip = max(fits)
            return drop, page[skip + n:], len(fits) == 1 or bool(new[0][0])
    return 0, page, False


def _fit(rows: list, last: list, now: list):
    """(places in `rows` to drop, rows to add, is it sure) for the next page,
    or None when nothing in it moved."""
    # What did not move is not part of the list: a heading, a toolbar.
    fixed = set(now) & set(last)
    if len(fixed) == len(now):
        return None
    still = {(k, t) for k, t, _ in fixed}
    body = [i for i, r in enumerate(rows) if (r[0], r[1]) not in still]
    drop, more, certain = join([rows[i] for i in body[-200:]],
                               [r for r in now if r not in fixed])
    return body[len(body) - drop:][::-1], more, certain


def read_all(hwnd: int, stop=lambda: False, budget_s: float = 40.0,
             most: int = 3000) -> tuple[list[tuple[str, str]], bool, int]:
    """(rows, is that surely all of them, pages). From the top, each row once."""
    pages = Pages(hwnd)
    pages.to_top()

    def settled(before: list | None) -> list:
        """The rows once the program has finished telling about them: a browser
        is a moment behind its own picture."""
        if not pages.glides and before is not None and pages.rows is not None:
            return pages.rows
        end, last = time.time() + 1.0, rows_in_view(pages)
        while time.time() < end:
            time.sleep(0.03)
            now = rows_in_view(pages)
            if now == last and now != before:
                return now
            last = now
        return last
    end, count, sure = time.time() + budget_s, 1, True
    last = settled(None)
    rows, ended = list(last), False
    while len(rows) < most and time.time() < end and not stop():
        if not pages.turn("down"):
            ended = True
            break
        count += 1
        now = settled(last)
        fits = _fit(rows, last, now)
        if fits is not None and not fits[2]:
            # Read while it was still moving, so it went too far: a step back.
            # Then the rows in between are in view, and it goes on from there.
            for _ in range(2):
                if not pages.turn("up"):
                    break
                back = settled(now)
                again = _fit(rows, last, back)
                if again is None or again[2]:
                    fits, now = again, back
                    break
        if fits is None:
            last = now
            continue
        drop, more, certain = fits
        for i in drop:
            del rows[i]
        sure = sure and certain
        rows += more
        last = now
    if pages.pattern is not None:
        pages.to_top()
    return [(k, t) for k, t, _ in rows], ended and sure and bool(rows), count


_NUMBER = re.compile(r"^-?\d+([.,]\d+)?$")


def _order(a: str, b: str, language: str | None = None) -> int:
    """-1, 0 or 1, the way that language sorts words (None: this Windows's own),
    any case; numbers by size."""
    if _NUMBER.match(a) and _NUMBER.match(b):
        x, y = float(a.replace(",", ".")), float(b.replace(",", "."))
        return (x > y) - (x < y)
    return ctypes.windll.kernel32.CompareStringEx(language, 0x10, a, -1, b, -1, None, None, None) - 2


def side(rows: list[str], text: str) -> int | None:
    """Where `text` lies when these rows are part of a sorted list: -1 further
    up, 1 further down, 0 among them; None when nothing here is sorted."""
    cells = [r.split(" · ") for r in rows]
    for col in range(3):
        words = [c[col] for c in cells if len(c) > col]
        if len(words) < 6 or len(set(words)) < 3 \
                or bool(_NUMBER.match(text)) != all(_NUMBER.match(w) for w in words):
            continue
        # A Turkish list on an English Windows: Ç comes after C, not among it.
        for language in (None, "tr-TR"):
            steps = {_order(a, b, language) for a, b in zip(words, words[1:])} - {0}
            if len(steps) != 1:
                continue
            way = 1 if steps == {-1} else -1
            if _order(text, words[0], language) == -way:
                return -1
            return 1 if _order(text, words[-1], language) == way else 0
    return None


def _jump(pages: Pages, text: str, visible, busy) -> list:
    """In a sorted list, go towards `text` in leaps instead of page by page.
    Only a short cut: what it does not find is still looked for properly."""
    step, way, closing = 4, 0, False
    before = rows_in_view(pages)
    if not pages.turn("down") and not pages.turn("up"):
        return []
    for _ in range(16):
        names = visible()
        if names or busy():
            return names
        now = rows_in_view(pages)
        there = side([t for r in now if r not in before for t in [r[1]]], text)
        if there is None:
            return []
        if there == 0:
            # Here, but not in view: among others of the same name, or cut in
            # half at an edge. So on the page before or after this one.
            for direction in ("up", "down", "down"):
                pages.turn(direction)
                names = visible()
                if names:
                    return names
            return []
        if way and there != way:
            closing = True
        step = max(1, step // 2) if closing else step * 2 if way else step
        way, before = there, now
        if not pages.turn("down" if there > 0 else "up", min(step, 64)):
            return []
    return []


def scroll_until(hwnd: int, text: str, inside: Element | None = None,
                 direction: str = "down", stop=lambda: False,
                 budget_s: float = 25.0) -> tuple[bool, str]:
    """Turn pages until something named or holding `text` can be seen. With
    "a · b" that is a row holding both."""
    from .setter import find_text
    if inside is not None:
        # Agents also name a row they can see. That says where to scroll, not
        # what scrolls: taken literally it moved one notch at a time.
        w = locator.window_rect(hwnd)
        if inside.control_type not in LISTS and inside.size[1] < (w[3] - w[1]) / 4:
            inside = None
    pages = Pages(hwnd, inside)
    parts = [p.strip() for p in text.split("·") if p.strip()]

    def visible() -> list:
        if len(parts) > 1:
            return [t[:80] for _, t, _ in rows_in_view(pages)
                    if all(p.casefold() in t.casefold() for p in parts)]
        seen = []
        for c in find_text(hwnd, text):
            if not pages.holds(locator._rect_of(c)) or c.IsOffscreen:
                p = None if seen else c.GetPattern(10017)
                if p is None:
                    continue
                try:
                    p.ScrollIntoView(waitTime=0)
                    # Pages glide there too, and tell of it late.
                    if not _until(lambda: pages.holds(locator._rect_of(c)) and not c.IsOffscreen, 0.8):
                        continue
                except Exception:
                    continue
            seen.append((c.Name or "").strip()[:60])
        return seen
    end, turned = time.time() + budget_s, 0

    def found(names: list) -> tuple[bool, str]:
        return True, f"{names[0]!r} is in view" \
            + (f", {len(names)} matches in view" if len(names) > 1 else "")
    names = visible() or _jump(pages, parts[0] if parts else text, visible,
                               lambda: stop() or time.time() > end)
    if names:
        pages.rest()            # it may still be gliding: nobody can click that
        return found(visible() or names)
    # One way to the end, then all the way back: every page is seen.
    gap = False
    for way in (direction, "up" if direction == "down" else "down"):
        gap = False
        while True:
            names = visible()
            if names:
                return found(names)
            if stop():
                return False, "stopped"
            if time.time() > end:
                return False, f"not there in the first {turned} pages; repeat the step to go on from here"
            before = rows_in_view(pages)
            if not pages.turn(way):
                break
            turned += 1
            if len(before) >= 3 and not moved(before, rows_in_view(pages)):
                gap = True      # no row in common with the page before
    if gap:
        return False, ("not seen, but some rows may have been skipped: do not take it as missing; "
                       "look with find_controls(all=true)")
    return False, "it is not there: searched to both ends; try a shorter text"

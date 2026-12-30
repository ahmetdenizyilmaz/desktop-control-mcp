"""Put a control into a state directly, and read it back.

Click-then-type needs the window in front, the mouse, and several steps per
field, and it types into whatever has the focus. Most controls can simply be
given their new value. `set_value` tries that first, checks what the control
holds afterwards, and falls back to real input only when that did not work.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import re
import time

from . import actuator, locator
from .locator import Element

user32 = ctypes.windll.user32
_ON = {"on", "true", "yes", "1", "checked", "selected", "tick", "ticked"}
_OFF = {"off", "false", "no", "0", "unchecked", "untick", "unticked"}
CB_SETCURSEL, CB_FINDSTRINGEXACT, CBN_SELCHANGE, CBN_SELENDOK = 0x014E, 0x0158, 1, 9
LB_SETCURSEL, LB_FINDSTRINGEXACT, LBN_SELCHANGE = 0x0186, 0x01A2, 1
WM_COMMAND, WM_GETTEXT, SMTO_ABORTIFHUNG = 0x0111, 0x000D, 2


def _message(hwnd: int, msg: int, w, l) -> int:
    """SendMessage that cannot hang on a busy program. -1 when it failed."""
    out = ctypes.c_size_t(0)
    ok = user32.SendMessageTimeoutW(
        ctypes.wintypes.HWND(hwnd), msg, ctypes.c_size_t(w & 0xFFFFFFFFFFFFFFFF), l,
        SMTO_ABORTIFHUNG, 2000, ctypes.byref(out))
    return ctypes.c_int(out.value & 0xFFFFFFFF).value if ok else -1


def _same(a: str, b: str) -> bool:
    return locator.norm_name(a) == locator.norm_name(b)


def _pattern(ctrl, name: str):
    try:
        return getattr(ctrl, f"Get{name}Pattern")()
    except Exception:
        return None


def _value(ctrl) -> str | None:
    p = _pattern(ctrl, "Value")
    try:
        return None if p is None else (p.Value or "")
    except Exception:
        return None


def _hwnd_of(ctrl, cls: str) -> int:
    try:
        h = ctrl.NativeWindowHandle
        return h if h and cls in (ctrl.ClassName or "").upper() else 0
    except Exception:
        return 0


def _until(test, seconds: float = 0.6) -> bool:
    end = time.time() + seconds
    while True:
        if test():
            return True
        if time.time() > end:
            return False
        time.sleep(0.03)


def _choose_native(hwnd: int, text: str, find: int, choose: int, notes: tuple) -> bool:
    """An ordinary Windows list: pick by text, then tell the program, which
    Windows itself only does for a person's choice."""
    i = _message(hwnd, find, -1, ctypes.c_wchar_p(text))
    if i < 0 or _message(hwnd, choose, i, None) < 0:
        return False
    parent, cid = user32.GetParent(hwnd), user32.GetDlgCtrlID(hwnd) & 0xFFFF
    for n in notes:
        user32.PostMessageW(ctypes.wintypes.HWND(parent), WM_COMMAND,
                            ctypes.c_size_t((n << 16) | cid), ctypes.c_ssize_t(hwnd))
    return True


def _choose_item(ctrl, text: str) -> bool:
    """Select a list entry through UI Automation, if it is exposed."""
    for c in locator.walk(ctrl, max_depth=4, max_nodes=600, budget_s=1.5):
        try:
            if not _same(c.Name, text) or c.ControlTypeName == "TextControl":
                continue
            p = _pattern(c, "ScrollItem")
            if p is not None:
                p.ScrollIntoView(waitTime=0)
            p = _pattern(c, "SelectionItem")
            if p is not None:
                p.Select(waitTime=0)
                return True
        except Exception:
            continue
    return False


def _type_into(ctrl, el: Element, text: str, clear: bool = True) -> bool:
    """Real input, for a control that takes nothing else."""
    top = actuator._root_owner(el.hwnd) if el.hwnd else 0
    if top and not actuator.focus_window(top):
        return False
    try:
        ctrl.SetFocus()
    except Exception:
        pass
    time.sleep(0.05)
    try:
        focused = bool(ctrl.HasKeyboardFocus)
    except Exception:
        focused = False
    if not focused:
        x, y = el.click_point()
        actuator.click_injected(x, y)
        time.sleep(0.1)
    if clear:
        actuator.send_keys("ctrl+a")
    return bool(actuator.type_text(text).ok)


def _date_order() -> str:
    """The order Windows shows a short date in, such as "dmy"."""
    buf = ctypes.create_unicode_buffer(80)
    ctypes.windll.kernel32.GetLocaleInfoEx(None, 0x1F, buf, 80)      # LOCALE_SSHORTDATE
    order = "".join(dict.fromkeys(ch for ch in buf.value.lower() if ch in "dmy"))
    return order if len(order) == 3 else "dmy"


def date_parts(text: str, order: str) -> list[int]:
    """A date as people write it, as numbers in the order of the box.

    2027-02-17 and 17.02.2027 say themselves which part is which. With slashes
    it is read in the box's own order, unless that is not a date.
    """
    n = [int(x) for x in re.findall(r"\d+", text)]
    if len(n) != 3:
        return n
    if n[0] > 31:
        given = "ymd"
    elif "." in text:
        given = "dmy"
    else:
        given = order
        month = n[order.index("m")]
        if month > 12:
            given = {"mdy": "dmy", "dmy": "mdy"}.get(order, order)
    part = dict(zip(given, n))
    return [part[k] for k in order]


def _set_date(ctrl, el: Element, hwnd: int, text: str) -> tuple[bool, str]:
    """A Windows date box takes digits part by part, in the order it shows."""
    def shown() -> str:
        buf = ctypes.create_unicode_buffer(128)
        _message(hwnd, WM_GETTEXT, 128, buf)
        return buf.value

    def parts() -> list[int]:
        return [int(n) for n in re.findall(r"\d+", shown())]
    want = date_parts(text, _date_order())
    if len(want) < 2 or len(want) != len(parts()):
        return False, "write the date the way the box shows it, such as " + repr(shown())
    # Twice from each part: day 31 is refused while the box still shows a
    # shorter month, and the box may have been left in its second part.
    for turn in range(2 * len(want)):
        if not _type_into(ctrl, el, "", clear=False):
            return False, "could not reach the date box"
        for n in want:
            actuator.type_text(f"{n:02d}")
            actuator.press_key("right")
        if _until(lambda: parts() == want, 0.25):
            return True, repr(shown())
        if turn % 2:
            actuator.press_key("right")
    return False, f"it now shows {shown()!r}"


def set_value(el: Element, value) -> tuple[bool, str]:
    """(did it work, what the control holds now)."""
    ctrl, text, h = el.control, str(value), 0
    if ctrl is None:
        return False, "this control cannot be set directly; click it instead"
    try:
        kind = (ctrl.ControlTypeName or "").replace("Control", "")
    except Exception:
        kind = ""
    actuator._announce("type", el.click_point())
    word = text.strip().lower()

    toggle = _pattern(ctrl, "Toggle")
    if toggle is not None and word in _ON | _OFF:
        want = word in _ON
        for _ in range(3):
            if (toggle.ToggleState == 1) == want and toggle.ToggleState != 2:
                return True, "on" if want else "off"
            before = toggle.ToggleState
            toggle.Toggle(waitTime=0)
            _until(lambda: toggle.ToggleState != before)
        ok = (toggle.ToggleState == 1) == want
        return ok, "on" if toggle.ToggleState == 1 else "off"

    pick = _pattern(ctrl, "SelectionItem")
    if pick is not None and word in _ON:
        pick.Select(waitTime=0)
        return _until(lambda: pick.IsSelected), "selected"

    h = _hwnd_of(ctrl, "DATETIMEPICK")
    if h:
        return _set_date(ctrl, el, h, text)

    if kind == "ComboBox":
        h = _hwnd_of(ctrl, "COMBOBOX")
        inner = next((c for c in locator.walk(ctrl, max_depth=2, max_nodes=12, budget_s=0.5)
                      if c.ControlTypeName == "EditControl"), None)
        if not h and inner is not None and _pattern(ctrl, "ExpandCollapse") is None:
            ctrl, kind = inner, "Spinner"       # a number box in a wrapper
    if kind == "ComboBox":
        if h:
            chose = _choose_native(h, text, CB_FINDSTRINGEXACT, CB_SETCURSEL,
                                   (CBN_SELENDOK, CBN_SELCHANGE))
            if chose and _until(lambda: _same(_value(ctrl) or "", text)):
                return True, repr(_value(ctrl))
            if inner is None:
                # Typing the letters of a missing entry would pick another one.
                return False, f"it holds {_value(ctrl)!r}; it has no choice named {text!r}"
        for how in ("item", "open", "type"):
            try:
                if how == "item":
                    if not _choose_item(ctrl, text):
                        continue
                elif how == "open":
                    p = _pattern(ctrl, "ExpandCollapse")
                    if p is None:
                        continue
                    p.Expand(waitTime=0)
                    time.sleep(0.15)
                    done = _choose_item(ctrl, text)
                    p.Collapse(waitTime=0)
                    if not done:
                        continue
                else:
                    v = _pattern(ctrl, "Value")
                    editable = h == 0 and v is not None and not v.IsReadOnly
                    if not _type_into(ctrl, el, text, clear=editable):
                        continue
                    actuator.press_key("enter") if not h else None
            except Exception:
                continue
            if _until(lambda: _same(_value(ctrl) or "", text)):
                return True, repr(_value(ctrl))
        return False, f"it holds {_value(ctrl)!r}; no choice named {text!r} could be selected"

    if kind == "List":
        h = _hwnd_of(ctrl, "LISTBOX")
        if h and _choose_native(h, text, LB_FINDSTRINGEXACT, LB_SETCURSEL, (LBN_SELCHANGE,)):
            return True, f"{text!r} selected"
        if _choose_item(ctrl, text):
            return True, f"{text!r} selected"
        return False, f"no entry named {text!r} in view; use scroll with until={text!r}"

    if re.fullmatch(r"\s*-?\d+([.,]\d+)?\s*", text):
        r = _pattern(ctrl, "RangeValue")
        try:
            if r is not None and not r.IsReadOnly:
                number = float(text.replace(",", "."))
                r.SetValue(number, waitTime=0)
                if _until(lambda: abs(r.Value - number) < 0.01):
                    return True, f"{r.Value:g}"
        except Exception:
            pass

    secret = False
    try:
        secret = bool(ctrl.IsPassword)
    except Exception:
        pass
    v = _pattern(ctrl, "Value")
    try:
        if v is not None and v.IsReadOnly:
            return False, "this field is read-only"
        if v is not None:
            v.SetValue(text, waitTime=0)
            if secret:
                return True, "set (hidden field)"
            if _until(lambda: (_value(ctrl) or "").replace("\r\n", "\n").strip() == text.strip()):
                return True, repr((_value(ctrl) or "")[:60])
    except Exception:
        pass
    if kind not in ("Edit", "Document", "Spinner", "Custom", "Group"):
        return False, f"a {kind or 'control'} like this has no value; click it instead"
    if not _type_into(ctrl, el, text):
        return False, "could not reach the field"
    if kind == "Spinner":                       # it takes the number on leaving
        actuator.press_key("tab")
    if secret:
        return True, "typed (hidden field)"
    if _until(lambda: (_value(ctrl) or "").strip() == text.strip()):
        return True, repr((_value(ctrl) or "")[:60])
    now = _value(ctrl)
    return now is None, ("typed; this control does not say what it holds" if now is None
                         else f"it holds {now[:60]!r}")


# ---------------------------------------------------------------------------
# Scroll until something shows
# ---------------------------------------------------------------------------

def _lines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def whole_text(ctrl) -> str | None:
    """All a text field holds, None when it does not say."""
    p = _pattern(ctrl, "Text")
    try:
        if p is not None:
            return _lines(p.DocumentRange.GetText(-1))
    except Exception:
        pass
    v = _value(ctrl)
    return None if v is None else _lines(v)


def replace_text(el: Element, old: str, new: str) -> tuple[bool, str]:
    """Change one part of a text and leave the rest alone: select it, type over
    it. Counting arrow keys to get there is how a neighbour gets overwritten,
    and setting the whole text again loses fonts and undo."""
    ctrl, old = el.control, _lines(old)
    before = whole_text(ctrl) if ctrl is not None else None
    if before is None:
        return False, "its text cannot be read; click into it and type"
    v = _pattern(ctrl, "Value")
    if v is not None and v.IsReadOnly:
        return False, "it is read-only"
    n = before.count(old)
    if n != 1:
        return False, (f"it does not hold {old[:60]!r}; nothing changed" if not n else
                       f"it holds {old[:60]!r} {n} times; nothing changed. Give more of the text around it")
    at = before.index(old)
    after = before[:at] + _lines(new) + before[at + len(old):]
    selected = lambda: [_lines(r.GetText(-1)) for r in p.GetSelection()] == [old]
    done, p = False, _pattern(ctrl, "Text")
    top = actuator._root_owner(el.hwnd) if el.hwnd else 0
    try:
        hit = p.DocumentRange.FindText(old, False, False)
        if hit is not None and (not top or actuator.focus_window(top)):
            ctrl.SetFocus()
            hit.Select(waitTime=0)
            # Typed text goes wherever the focus is: be sure it is this part.
            if _until(lambda: ctrl.HasKeyboardFocus and selected(), 0.4):
                done = (actuator.type_text(_lines(new)) if new else actuator.press_key("delete")).ok
    except Exception:
        pass
    if not done and whole_text(ctrl) == before and v is not None:
        try:
            v.SetValue(after.replace("\n", "\r\n") if "\r\n" in (v.Value or "") else after, waitTime=0)
        except Exception:
            return False, "it refused the change"
    ok = _until(lambda: (whole_text(ctrl) or "").rstrip("\n") == after.rstrip("\n"), 1.0)
    now = whole_text(ctrl) or ""
    a, b = now.rfind("\n", 0, at) + 1, now.find("\n", at + len(new))
    line = now[a:b if b >= 0 else None].strip()[:200]
    return ok, f"{line!r}" if ok else f"the text is not as intended now; this part reads {line!r}. Check it"


def find_text(hwnd: int, text: str) -> list:
    """Controls whose name or value contains `text`, asked for in one question
    instead of walking the tree. Fields are left out: a search box holding the
    word is not the thing being looked for."""
    client = locator.auto.uiautomation._AutomationClient.instance().IUIAutomation
    root = locator.uia_root(hwnd)
    some = client.CreateOrCondition(
        client.CreatePropertyConditionEx(30005, text, 3),       # name, any case, part
        client.CreatePropertyConditionEx(30045, text, 3))       # value
    found = root.Element.FindAll(4, some)
    out = []
    for i in range(min(found.Length, 40)):
        try:
            c = locator.auto.Control.CreateControlFromElement(found.GetElement(i))
            if c is not None and c.ControlTypeName not in (
                    "EditControl", "DocumentControl", "WindowControl", "PaneControl",
                    "TitleBarControl", "ToolTipControl"):
                out.append(c)
        except Exception:
            continue
    return out

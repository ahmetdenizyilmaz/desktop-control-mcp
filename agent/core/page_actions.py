"""Doing things on a web page so that they really happen.

`set_field` puts a value into whatever the field turns out to be: a text box,
a dropdown, a radio group, a list of suggestions, a calendar. Then it reads
the value back. Typing into a city field and not picking the suggestion looks
finished and is not: the site searches for nothing, and the open list covers
the next button. That was the commonest way a form failed.

Everything here works from what the page shows. Nothing names a site.
"""

from __future__ import annotations

import datetime as _dt
import itertools
import re
import time
import unicodedata
from typing import Callable

from .page_reader import OPTIONS_JS

#: Given (question, option texts), the index that fits, or None.
Chooser = Callable[[str, list[str]], "int | None"]


def fold(s: str) -> str:
    """Lower case without accents, so "Izmir" finds "İzmir"."""
    s = (s or "").replace("İ", "i").replace("I", "i").replace("ı", "i")
    s = unicodedata.normalize("NFKD", s)
    return " ".join("".join(c for c in s if not unicodedata.combining(c)).lower().split())


def words(s: str) -> list[str]:
    return re.findall(r"[^\W_]+", fold(s))


def best_match(wanted: str, names: list[str], choose: Chooser | None = None,
               what: str = "") -> int | None:
    """Which of these names is the wanted one? Exact, then whole words, then
    the chooser. None when nothing is close: a wrong pick is worse."""
    w, folded = fold(wanted), [fold(n) for n in names]
    if not w:
        return None
    for n, f in enumerate(folded):
        if f == w:
            return n
    ww = words(wanted)
    if w.isdigit():                                     # "2" is "02", "3" is "03 - Mar"
        same = [n for n, f in enumerate(folded) if words(f) and words(f)[0].isdigit() and int(words(f)[0]) == int(w)]
        if len(same) == 1:
            return same[0]
    starts = [n for n, f in enumerate(folded) if words(f)[:len(ww)] == ww]
    if starts:
        # "Ankara" before "Ankara Esenboğa Airport": the plainest one.
        return min(starts, key=lambda n: (len(folded[n]), n))
    holds = [n for n, f in enumerate(folded) if ww and all(x in words(f) for x in ww)]
    if len(holds) == 1:
        return holds[0]
    if choose is not None and names:
        few = holds or list(range(len(names)))
        got = choose(what or wanted, [names[n] for n in few])
        return few[got] if got is not None and 0 <= got < len(few) else None
    return holds[0] if holds else None


# -- dates --------------------------------------------------------------------
_MONTHS = {}
for _n, _names in enumerate((
        "january jan ocak", "february feb subat", "march mar mart", "april apr nisan",
        "may mayis", "june jun haziran", "july jul temmuz", "august aug agustos",
        "september sep sept eylul", "october oct ekim", "november nov kasim",
        "december dec aralik"), 1):
    for _name in _names.split():
        _MONTHS[_name] = _n


def parse_date(text: str) -> _dt.date | None:
    """2027-02-20, 20 February 2027, 20 Şubat 2027, Feb 20, 2027, 20.02.2027."""
    t = fold(str(text)).replace(",", " ")
    try:
        m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", t)
        if m:
            return _dt.date(*map(int, m.groups()))
        m = re.fullmatch(r"(\d{1,2})[./](\d{1,2})[./](\d{4})", t)
        if m:
            return _dt.date(int(m[3]), int(m[2]), int(m[1]))
        p = t.split()
        if len(p) == 3:
            month = next((_MONTHS[x] for x in p if x in _MONTHS), None)
            nums = [int(x) for x in p if x.isdigit()]
            if month and len(nums) == 2:
                return _dt.date(max(nums), month, min(nums))
    except ValueError:
        pass
    return None


def like_format(day: _dt.date, hint: str) -> str:
    """The date written as the field's own hint shows it, such as dd/mm/yyyy."""
    m = re.search(r"([dgjt]{1,2}|m{1,4}|[yaj]{2,4})([./ -])([dgjt]{1,2}|m{1,4})\2([yaj]{2,4}|[dgjt]{1,2})",
                  fold(hint))
    if not m:
        return ""
    sep, out = m[2], []
    for part in (m[1], m[3], m[4]):
        if part[0] == "m":
            out.append(f"{day.month:02d}")
        elif len(part) > 2 or part in ("yy", "aa"):
            out.append(str(day.year) if len(part) > 2 else f"{day.year % 100:02d}")
        else:
            out.append(f"{day.day:02d}")
    return sep.join(out)


#: Finds the open calendar and marks what to press next: the day itself, or
#: the arrow towards its month. Month names come from the browser, in the
#: page's language, so no list of languages is kept here.
CALENDAR_JS = r"""([Y, M, D]) => {
  document.querySelectorAll('[data-da-cal]').forEach(e => e.removeAttribute('data-da-cal'));
  const fold = s => (s || '').replace(/[İIı]/g, 'i').normalize('NFKD').replace(/[\u0300-\u036f]/g, '')
    .toLowerCase().replace(/\s+/g, ' ').trim();
  const shown = e => { const r = e.getBoundingClientRect(), c = getComputedStyle(e);
    return r.width > 2 && r.height > 2 && c.visibility !== 'hidden' && c.display !== 'none' && c.opacity !== '0'; };
  const names = [];
  for (const lang of [document.documentElement.lang || 'en', 'en', 'tr'])
    for (const month of ['long', 'short']) try {
      const f = new Intl.DateTimeFormat(lang, {month});
      for (let m = 0; m < 12; m++) names.push([fold(f.format(new Date(2026, m, 15))).replace('.', ''), m + 1]);
    } catch { /* a language the browser does not know */ }
  names.sort((a, b) => b[0].length - a[0].length);
  const monthIn = t => { const w = fold(t);
    for (const [n, m] of names) if (n.length > 2 && new RegExp('(^|[^a-z])' + n + '([^a-z]|$)').test(w)) return m; return 0; };
  const yearIn = t => { const m = /\b(20\d\d|19\d\d)\b/.exec(t || ''); return m ? +m[1] : 0; };

  const first = e => { const m = /^\s*(\d{1,2})(?!\d)/.exec(e.innerText || ''); return m ? +m[1] : 0; };
  let cells = Array.from(document.querySelectorAll('td,button,a,div,span,li,[role=gridcell]')).filter(e => {
    const t = (e.innerText || '').trim();
    return t && t.length < 16 && /^\d{1,2}(\D|$)/.test(t) && first(e) >= 1 && first(e) <= 31 && shown(e); });
  cells = cells.filter(e => !cells.some(o => o !== e && o.contains(e)));   // the outermost of each day
  const grids = [];
  for (const c of cells) {
    if (first(c) !== 15 || grids.some(g => g.box.contains(c))) continue;
    for (let p = c.parentElement, d = 0; p && p !== document.body && d < 9; p = p.parentElement, d++) {
      const mine = cells.filter(x => p.contains(x));
      if (new Set(mine.map(first)).size >= 28) { grids.push({box: p, cells: mine}); break; }
    }
  }
  if (!grids.length) return {open: false};
  const said = [];
  for (const g of grids) {
    for (let p = g.box, d = 0; p && p !== document.body && d < 6 && !g.m; p = p.parentElement, d++) {
      if (grids.some(o => o !== g && p.contains(o.box))) break;
      const sel = Array.from(p.querySelectorAll('select')).filter(shown).map(s => (s.selectedOptions[0] || {}).text || '');
      let text = sel.join(' ');
      if (!monthIn(text)) {
        const c = p.cloneNode(true); c.querySelectorAll('select').forEach(x => x.remove()); text = c.textContent + ' ' + text;
        // textContent glues words together, so read the parts one by one.
        const w = document.createTreeWalker(p, NodeFilter.SHOW_TEXT); const parts = [];
        for (let n = w.nextNode(); n; n = w.nextNode()) parts.push(n.nodeValue);
        text = parts.join(' | ') + ' ' + sel.join(' ');
      }
      g.m = monthIn(text); g.y = yearIn(text); g.frame = p;
    }
    said.push((g.y || '?') + '-' + (g.m || '?'));
  }
  const stamp = (e, what) => { e.setAttribute('data-da-cal', what); };
  const iso = Y + '-' + String(M).padStart(2, '0') + '-' + String(D).padStart(2, '0');
  const off = e => { for (let p = e, d = 0; p && d < 3; p = p.parentElement, d++)
      if (p.disabled || p.getAttribute('aria-disabled') === 'true' || /(^|[\s_-])(disabled|unavailable)/i.test(p.className && p.className.baseVal === undefined ? p.className : '')) return true;
    return false; };
  const exact = document.querySelector(`[data-date="${iso}"],[data-day="${iso}"],[datetime="${iso}"],[data-iso="${iso}"]`);
  if (exact && shown(exact)) { if (off(exact)) return {open: true, off: true, said}; stamp(exact, 'day'); return {open: true, press: 'day', said}; }
  for (const g of grids) {
    if (g.m !== M || (g.y && g.y !== Y)) continue;
    // Days of the neighbouring months sit before the first 1 and after the last day.
    const from = g.cells.findIndex(c => first(c) === 1);
    const day = g.cells.slice(Math.max(from, 0)).find(c => first(c) === D);
    if (!day) continue;
    if (off(day)) return {open: true, off: true, said};
    stamp(day, 'day'); return {open: true, press: 'day', said};
  }
  const g = grids[0], now = (g.y || Y) * 12 + (g.m || M), want = Y * 12 + M;
  const frame = (grids.length > 1 ? (() => { let p = g.box; while (p && !grids.every(o => p.contains(o.box))) p = p.parentElement; return p; })() : null) || g.frame || g.box;
  const selects = Array.from((g.frame || frame).querySelectorAll('select')).filter(shown);
  if (selects.length) {
    let changed = false;
    for (const s of selects) {
      const opt = Array.from(s.options), months = opt.filter(o => monthIn(o.text)).length > 6;
      const hit = months ? opt.find(o => monthIn(o.text) === M) : opt.find(o => o.text.trim() === String(Y));
      if (hit && s.value !== hit.value) {
        Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value').set.call(s, hit.value);
        s.dispatchEvent(new Event('input', {bubbles: true})); s.dispatchEvent(new Event('change', {bubbles: true})); changed = true;
        break;                                   // the page redraws; the other one follows next round
      }
    }
    if (changed) return {open: true, press: '', said};
  }
  if (!g.m) return {open: true, press: '', said, lost: true};
  const ahead = want > now, top = g.box.getBoundingClientRect();
  let around = frame;
  const arrows = () => Array.from(around.querySelectorAll('button,a,[role=button],th,td,li,span,div,i,svg')).filter(e => {
    if (!shown(e) || cells.some(c => c.contains(e) || e.contains(c))) return false;
    const r = e.getBoundingClientRect(); return r.width < 90 && r.height < 90 && getComputedStyle(e).cursor !== 'default'; });
  const NEXT = /next|ileri|sonraki|right|forward|nachst|suivant|siguiente|success/i, PREV = /prev|geri|onceki|left|back|zuruck|preced|anterior/i, YEAR = /year|yil|jahr|annee|ano/i;
  for (let d = 0; d < 4 && around; d++, around = around.parentElement) {
    const list = arrows(), says = e => fold([e.getAttribute('aria-label'), e.title, typeof e.className === 'string' ? e.className : '', e.id, e.getAttribute('data-testid')].join(' '));
    let hit = list.find(e => (ahead ? NEXT : PREV).test(says(e)) && !YEAR.test(says(e)))
      || list.find(e => (ahead ? /^[›»>→❯]$/ : /^[‹«<←❮]$/).test((e.innerText || '').trim()));
    if (!hit) {
      // No words at all: the arrow is the small thing level with the month's name, on the far side.
      const row = list.filter(e => { const r = e.getBoundingClientRect(); return r.bottom <= top.top + 12 && !(e.innerText || '').trim(); })
        .sort((a, b) => a.getBoundingClientRect().left - b.getBoundingClientRect().left);
      if (row.length > 1) hit = ahead ? row[row.length - 1] : row[0];
    }
    if (hit) { stamp(hit, ahead ? 'next' : 'prev'); return {open: true, press: ahead ? 'next' : 'prev', said}; }
  }
  return {open: true, press: '', said, lost: true};
}"""

#: Resolves once the page has been still for a moment.
STILL_JS = """([quiet, most]) => new Promise(done => {
  let timer = setTimeout(end, quiet); const limit = setTimeout(end, most);
  const o = new MutationObserver(() => { clearTimeout(timer); timer = setTimeout(end, quiet); });
  function end() { clearTimeout(timer); clearTimeout(limit); o.disconnect(); done(true); }
  o.observe(document, {subtree: true, childList: true, attributes: true, characterData: true});
})"""


def settle(b, quiet: int = 250, most: int = 1800) -> None:
    """Wait until the page stops changing, also across a navigation."""
    page = b._ensure()
    for _ in range(3):
        try:
            page.wait_for_load_state("domcontentloaded", timeout=8000)
            page.evaluate(STILL_JS, [quiet, most])
            for frame in b.inner_frames()[:2]:
                try:
                    frame.evaluate(STILL_JS, [quiet, most])
                except Exception:
                    pass                 # it is loading something else
            return
        except Exception:                 # the page went away under the question
            time.sleep(0.2)
            page = b._ensure()


def _line(e: Exception) -> str:
    """The useful part of a Playwright error."""
    text = str(e).strip()
    m = re.search(r"<[^>]{0,160}>[^\n]{0,80}intercepts pointer events", text)
    if m:
        return "something covers it: " + re.sub(r"\s+", " ", m.group(0))[:120]
    return (text.splitlines() or [type(e).__name__])[0][:110]


def press(loc, b, patience: int = 2500) -> str:
    """Click, and deal with what usually stops a click. "" when it worked."""
    why = ""
    for attempt in range(3):
        try:
            loc.click(timeout=patience if attempt == 0 else 1500)
            return ""
        except Exception as e:
            why = _line(e)
        try:
            if loc.count() == 0:
                return "it is gone from the page"
            if loc.evaluate("e => !!(e.labels && e.labels.length && /radio|checkbox|file/.test(e.type))"):
                loc.evaluate("e => e.labels[0].click()")   # the page draws its own box over it
                return ""
            if attempt == 0:
                # A sticky header or footer covers it at the edge of the window.
                loc.evaluate("e => e.scrollIntoView({block: 'center', inline: 'center'})")
            elif "covers it" in why:
                b._ensure().keyboard.press("Escape")       # an open list or popup
                time.sleep(0.25)
        except Exception:
            pass
    return why


_held = itertools.count(1)


def _hold(loc):
    """The same element, whatever happens to the numbers.

    Reading the page again numbers it again, and an opened list moves every
    number behind it: the value was then read from some other field."""
    if loc is None:
        return None
    try:
        mark = str(next(_held))
        loc.evaluate("(e, mark) => e.setAttribute('data-da-held', mark)", mark)
        return loc.element_handle().owner_frame().locator(f'[data-da-held="{mark}"]').first
    except Exception:
        return loc


def _key(e: dict) -> tuple:
    return (e["tag"], e["role"], e["name"], e["testid"], e["context"][:40])


#: Pages wait until typing stops before they ask for suggestions, most often
#: 0.2 to 0.3 seconds.
NO_LIST = 0.4
#: What these hold is never picked from a list.
PLAIN = ("email", "tel", "password", "number", "url")


def _fresh(b, before: set, wait: float, ok: Callable[[dict], bool] = lambda e: True,
           asked: list | None = None) -> list[dict]:
    """Controls that were not there before, as soon as there are any. `asked`
    fills up with what the page requests from its site: a page that asks for
    nothing in the first moment after typing has no suggestions to show."""
    t0 = time.time()
    while True:
        new = [e for e in b.snapshot(limit=400)["elements"]
               if _key(e) not in before and e["inview"] and not e["disabled"] and ok(e)]
        past = time.time() - t0
        if new or past > wait or (asked is not None and not asked and past > NO_LIST):
            return new
        time.sleep(0.08)


def pick_date(b, day: _dt.date) -> tuple[bool, str]:
    """Walk the open calendar to a day and press it."""
    page, last, same = b._ensure(), None, 0
    for _ in range(40):
        try:
            r = page.evaluate(CALENDAR_JS, [day.year, day.month, day.day])
        except Exception as e:
            return False, _line(e)
        if not r.get("open"):
            return False, "no calendar is open"
        if r.get("off"):
            return False, f"{day.isoformat()} cannot be chosen in the calendar"
        if r.get("lost"):
            return False, f"could not turn the calendar (it shows {', '.join(r['said'])})"
        if r.get("press"):
            why = press(page.locator(f"[data-da-cal={r['press']}]").first, b)
            if why:
                return False, f"calendar: {why}"
            if r["press"] == "day":
                return True, f"picked {day.isoformat()}"
        same = same + 1 if r["said"] == last else 0
        last = r["said"]
        if same >= 4:
            return False, f"the calendar stays at {', '.join(last)}"
        time.sleep(0.2)
    return False, "the calendar never reached that month"


#: Fields whose value is never repeated in a log.
CARD = re.compile(r"card ?(number|no)|kart ?(no|numara)|cc-?(number|csc)|\bcv[cv]2?\b|security code|guvenlik kodu")
TICKS = ("checkbox", "radio", "switch", "menuitemcheckbox", "menuitemradio")
NO = ("no", "off", "false", "0", "unchecked", "none", "hayir", "kapali")


def set_field(b, target: int, value: str, choose: Chooser | None = None,
              suggestions: bool | None = None) -> dict:
    """Give the control numbered `target` in the last snapshot this value.

    Returns {ok, did, value} or {ok: False, error}. `ok` means the page shows
    the value afterwards, not that a key was pressed.
    """
    value = str(value)
    row = next((e for e in (getattr(b, "_snap", None) or {}).get("elements", [])
                if e["i"] == target), None)
    loc = _hold(b._by_index(target))
    if row is None or loc is None:
        return {"ok": False, "error": f"no element for {target!r}", "hint": "read the page again"}
    page, kind, name = b._ensure(), row["type"], row["name"]
    fail = lambda why: {"ok": False, "error": f"{name!r}: {why}"}         # noqa: E731
    secret = bool(CARD.search(fold(f"{name} {row['hint']} {row['testid']}")))
    done = lambda now: {"ok": True, "did": f"filled {name!r}" if secret else f"set {name!r} to {now!r}",  # noqa: E731
                        "value": "(filled)" if secret else now}

    try:
        if row["tag"] == "select":
            options = [o for o in loc.evaluate(OPTIONS_JS) if not o["disabled"]]
            n = best_match(value, [o["text"] for o in options], choose, name)
            if n is None:
                return fail(f"no option {value!r}; it offers " + " | ".join(o["text"] for o in options[:25]))
            loc.select_option(index=options[n]["i"], timeout=4000)
            return done(options[n]["text"])

        if kind in TICKS or row["role"] in TICKS:
            want = fold(value) not in NO
            now = "e => !!e.checked || e.getAttribute('aria-checked') === 'true'"
            if loc.evaluate(now) != want:
                why = press(loc, b)
                if why:
                    return fail(why)
                until = time.time() + 0.4
                while loc.count() and loc.evaluate(now) != want:
                    if time.time() > until:
                        return fail("it was clicked and did not change")
                    time.sleep(0.05)
            return {"ok": True, "did": f"{'chose' if want else 'cleared'} {name!r}", "value": "on" if want else "off"}

        if kind == "file":
            loc.set_input_files([p.strip() for p in value.split("|")], timeout=4000)
            return done(value)

        day = parse_date(value)
        if kind in ("date", "month", "week", "time", "datetime-local", "color", "range"):
            loc.fill(day.isoformat() if day and kind == "date" else value, timeout=4000)
            return done(loc.input_value())

        editable = row["tag"] in ("input", "textarea") and not row["readonly"]
        if row["role"] in ("textbox", "searchbox") or (row["role"] == "" and row["tag"] not in ("input", "textarea", "a", "button")):
            editable = editable or bool(loc.evaluate("e => e.isContentEditable"))
        before = {_key(e) for e in b.snapshot(limit=400)["elements"]}
        datey = bool(day) and bool(re.search(r"date|tarih|gidis|donus|birth|dogum|depart|return|check|day|gun|[dgmy]{2}[./-]",
                                             fold(f"{name} {row['hint']} {row['testid']} {row['value']}")) or row["readonly"] or not editable)

        if not editable or datey:
            why = press(loc, b)
            if why:
                return fail(why)
            settle(b, 200, 900)
            if day:
                ok, said = pick_date(b, day)
                if ok:
                    settle(b, 150, 900)
                    return done(day.isoformat())
                if not editable:
                    return fail(said)
                text = like_format(day, row["hint"] or row["value"]) or value
                loc.fill(text, timeout=3000)
                page.keyboard.press("Tab")
                got = loc.input_value()
                return done(got) if got else fail(f"{said}, and it does not take typing")
            # A dropdown drawn by the page: it opened, now choose from it.
            new = _fresh(b, before, 2.0)
            if not new:
                return fail("it opened no list to choose from")
            n = best_match(value, [e["name"] for e in new], None)
            if n is None:
                # Long lists are often a search box first.
                box = next((e for e in new if e["tag"] == "input" and not e["type"] in ("radio", "checkbox")), None)
                if box is not None:
                    b._by_index(box["i"]).fill(value, timeout=3000)
                    settle(b, 200, 1200)
                    new = [e for e in _fresh(b, before, 1.5) if e["tag"] != "input"]
                n = best_match(value, [e["name"] for e in new], choose, name)
            if n is None:
                page.keyboard.press("Escape")
                return fail(f"no choice {value!r}; it offers " + " | ".join(e["name"] for e in new[:25]))
            why = press(b._by_index(new[n]["i"]), b)
            return fail(why) if why else done(new[n]["name"])

        # A text box. Suggestions count only if they are about what was typed.
        search = kind == "search" or row["role"] == "searchbox" or bool(re.search(r"search|ara(ma)?\b|\bq\b", fold(f"{name} {row['testid']}")))
        want_list = (row["suggests"] or (suggestions is not False and kind not in PLAIN and row["tag"] != "textarea")
                     ) if not search else bool(suggestions)
        head = (words(value) or [""])[0]
        about = lambda e: head in fold(e["name"]) and e["tag"] not in ("input", "textarea")  # noqa: E731
        asked: list = []
        hear = lambda r: asked.append(1) if r.resource_type in ("xhr", "fetch", "script") else None  # noqa: E731
        page.on("request", hear)
        try:
            loc.fill(value, timeout=4000)
            sure = bool(row["suggests"] or suggestions)
            new = _fresh(b, before, 2.0 if sure else 0.7, about, None if sure else asked) if want_list else []
        finally:
            page.remove_listener("request", hear)
        if want_list and not new and (row["suggests"] or suggestions):
            # Some lists only open for real key presses.
            loc.fill("", timeout=3000)
            loc.press_sequentially(value, delay=45, timeout=9000)
            new = _fresh(b, before, 2.5, about)
        if new:
            n = best_match(value, [e["name"] for e in new], choose, name)
            if n is None:
                return fail(f"no suggestion fits {value!r}: " + " | ".join(e["name"] for e in new[:12]))
            why = press(b._by_index(new[n]["i"]), b)
            if why:
                return fail(f"suggestion {new[n]['name']!r}: {why}")
            settle(b, 150, 900)
            return {**done(new[n]["name"]), "list": True}
        got = (loc.input_value() if row["tag"] in ("input", "textarea") else loc.inner_text()).strip()
        if kind == "password":
            return {"ok": bool(got), "did": f"filled {name!r}", "value": "(filled)", "list": False}
        # Fields that format what is typed (phone, card number) keep the same characters.
        bare = lambda s: re.sub(r"[\W_]+", "", fold(s))                        # noqa: E731
        if bare(got) != bare(value) and not (bare(value) and bare(value) in bare(got)):
            return fail(f"it now holds {got[:60]!r} instead of {value[:60]!r}")
        return {**done(got), "list": False}
    except Exception as e:
        return fail(_line(e))

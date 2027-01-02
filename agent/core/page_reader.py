"""What a web page offers, read the way a person reads it.

One function runs in every frame of the page and lists its controls. Each rule
below exists because a real page needed it, and none of them names a site:

  * A field is called what its LABEL says. `<label><input type=radio
    name=size> Medium</label>` used to be listed as "size", three times.
    Without a label, the text just before the field is its name ("Nereden"),
    and the placeholder is only a hint.
  * A radio or checkbox drawn by CSS hides the real input (opacity 0, or one
    pixel). It is listed while its label is visible, and the label is clicked.
  * Repeated buttons ("Add to cart" x 20) carry the text of their own row or
    card, because the name alone cannot say which one is the cheapest.
  * A control under an overlay says what covers it. That needs no ARIA: the
    browser is asked what is on top at the control's middle.
  * Shadow roots and frames are read too: cookie notices and payment fields
    live there.
  * Errors, alerts and headings come along as text, so a form that was
    refused does not look like a form that was sent.

A password is never read, only whether the field is filled.
"""

from __future__ import annotations

#: Frames that only ever hold advertising. They add rows nobody asked for.
AD_HOSTS = ("doubleclick.", "googlesyndication.", "googleadservices.",
            "adservice.", "safeframe.", "amazon-adsystem.", "adnxs.",
            "criteo.", "taboola.", "outbrain.", "teads.", "rubiconproject.")

#: (start index, most rows) -> {elements, title, url, headings, messages, ...}
READ_JS = r"""([start, maxN]) => {
  const ATTR = 'data-da-idx';
  const SEL = 'a[href],button,input,select,textarea,summary,'
    + '[role=button],[role=link],[role=tab],[role=checkbox],[role=radio],'
    + '[role=menuitem],[role=menuitemradio],[role=menuitemcheckbox],'
    + '[role=option],[role=switch],[role=combobox],[role=textbox],'
    + '[role=searchbox],[role=spinbutton],[role=slider],[role=treeitem],'
    + '[contenteditable=true],[contenteditable=""],[onclick],a[onclick]';
  const clean = s => (s || '').replace(/[\uE000-\uF8FF]/g, ' ').replace(/\s+/g, ' ').trim();   // icon fonts are not words
  const vh = innerHeight, vw = innerWidth;

  // Every element, through open shadow roots.
  const all = [];
  const gather = root => {
    for (const el of root.querySelectorAll('*')) {
      all.push(el);
      if (el.shadowRoot) gather(el.shadowRoot);
    }
  };
  gather(document);
  for (const el of all) if (el.hasAttribute(ATTR)) el.removeAttribute(ATTR);

  const style = new Map();
  const css = el => { let c = style.get(el);
                      if (!c) style.set(el, c = getComputedStyle(el)); return c; };
  const up = el => el.parentElement
    || (el.getRootNode() instanceof ShadowRoot ? el.getRootNode().host : null);
  const shown = el => {
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) return false;
    const c = css(el);
    if (c.visibility === 'hidden' || c.display === 'none') return false;
    if (c.clip === 'rect(0px, 0px, 0px, 0px)' || c.clipPath === 'inset(50%)') return false;   // cut away to nothing
    for (let p = el, d = 0; p && d < 12; p = up(p), d++) {
      if (css(p).opacity === '0') return false;
      if (p.getAttribute && (p.getAttribute('aria-hidden') === 'true' || p.inert)) return false;
    }
    return true;
  };
  const isField = el => /^(input|select|textarea)$/i.test(el.tagName)
    || /^(textbox|searchbox|combobox|spinbutton|slider)$/.test(el.getAttribute('role') || '')
    || el.isContentEditable;
  const kind = el => (el.getAttribute('type') || '').toLowerCase();
  const isTick = el => el.tagName === 'INPUT' && /^(radio|checkbox)$/.test(kind(el));
  const isPress = el => el.tagName === 'INPUT' && /^(submit|button|reset|image)$/.test(kind(el));

  // The text of a label without the text of the field inside it.
  const labelText = lab => {
    const c = lab.cloneNode(true);
    c.querySelectorAll('input,select,textarea,script,style,svg title').forEach(x => x.remove());
    return clean(c.textContent);
  };
  const labelsOf = el => {
    try { return Array.from(el.labels || []); } catch { return []; }
  };
  const byIds = (el, attr) => clean((el.getAttribute(attr) || '').split(/\s+/)
    .map(id => { const t = id && el.getRootNode().getElementById
                   ? el.getRootNode().getElementById(id) : null;
                 return t && t !== el ? (t.innerText || t.textContent) : ''; }).join(' '));

  // The words just before an unlabelled field: in its own small box, before
  // reaching a box that holds other fields as well.
  const FIELDS = 'input:not([type=hidden]),select,textarea,[role=combobox],[role=textbox]';
  // "Mobile <small>(10 digits)</small>" is one label: pieces that stand on
  // one line, with no field or line break between them, belong together.
  const block = h => { while (up(h) && /^inline/.test(css(h).display)) h = up(h); return h; };
  const spoken = (el, box) => {
    const w = document.createTreeWalker(box, NodeFilter.SHOW_TEXT | NodeFilter.SHOW_ELEMENT);
    let last = '', run = '', from = null;
    for (let n = w.nextNode(); n && n !== el; n = w.nextNode()) {
      if (n.nodeType === 1) {
        if (n.matches(FIELDS)) last = run = '';
        if (n.tagName === 'BR') from = null;
        continue;
      }
      const t = clean(n.nodeValue), h = n.parentElement;
      if (!t || !/[\p{L}]/u.test(t) || !h || /^(SCRIPT|STYLE|OPTION)$/.test(h.tagName)
          || css(h).display === 'none' || css(h).visibility === 'hidden') continue;
      const b = block(h);
      run = run && b === from ? run + ' ' + t : t;
      last = t; from = b;
    }
    return run.length <= 60 ? run : last.length <= 60 ? last : '';
  };
  const before = el => {
    for (let p = up(el), d = 0; p && d < 9 && p !== document.body; p = up(p), d++) {
      if (!p.querySelectorAll) continue;
      const t = spoken(el, p);
      // In a table row, or "City [____] Zip [____]", only the words between
      // the previous field and this one belong to it: look no further out.
      if (t || p.querySelectorAll(FIELDS).length > 1) return t;
    }
    return '';
  };
  const wrapper = el => {
    for (let p = up(el), d = 0; p && d < 3; p = up(p), d++) {
      const t = clean(p.getAttribute && p.getAttribute('aria-label'));
      if (t) return t;
    }
    return '';
  };
  const pictured = el => {
    const i = el.querySelector && el.querySelector('img[alt],svg title,[aria-label],[title]');
    return i ? clean(i.getAttribute('alt') || i.getAttribute('aria-label')
                     || i.getAttribute('title') || i.textContent) : '';
  };
  // A button that is only a picture drawn by a style: "fa fa-search" and
  // "SearchIcon" say what it shows. Last of all the name its maker gave it.
  const SIZES = /^(lg|xs|sm|md|xl|fw|solid|regular|brands?|light|bold|button|btn|only|wrapper|container|root|size|color|large|small|medium|default|primary|left|right)$/;
  const icon = el => {
    for (const n of [el, ...el.querySelectorAll('i,svg,use,span,img')].slice(0, 8)) {
      const c = n.className, said = [typeof c === 'string' ? c : (c && c.baseVal) || '', n.getAttribute('data-icon') ? 'icon-' + n.getAttribute('data-icon') : '',
        n.getAttribute('data-testid') || '', n.getAttribute('href') && n.tagName === 'use' ? n.getAttribute('href') : ''].join(' ');
      for (const m of said.matchAll(/(?:^|[\s_#-])(?:icon|ico|fa|bi|mdi|ti|ri|glyphicon|lucide|octicon|feather)[-_]+([a-z][a-z-]{1,24})|(?:^|[\s_#-])([a-z][a-z-]{1,24}?)[-_]?icon\b/gi)) {
        const w = (m[1] || m[2]).toLowerCase().replace(/-+/g, ' ').trim();
        if (w.length > 2 && !SIZES.test(w)) return '(icon: ' + w + ')';
      }
    }
    const own = el.id || el.getAttribute('name') || '';
    return /^[a-z]{3,}([-_][a-z]{2,}){0,3}$/i.test(own) ? '(' + own.replace(/[-_]/g, ' ') + ')' : '';
  };
  const group = el => {
    const f = el.closest && el.closest('fieldset,[role=radiogroup],[role=group]');
    if (!f) return '';
    const l = f.querySelector('legend');
    return clean(f.getAttribute('aria-label')) || byIds(f, 'aria-labelledby')
      || (l ? clean(l.innerText) : '');
  };

  // What is really on top at the middle of this element.
  const onTop = el => {
    const r = el.getBoundingClientRect();
    const x = Math.min(Math.max(r.left + r.width / 2, 0), vw - 1);
    const y = Math.min(Math.max(r.top + r.height / 2, 0), vh - 1);
    let root = document, hit = root.elementFromPoint(x, y);
    while (hit && hit.shadowRoot) {
      const inner = hit.shadowRoot.elementFromPoint(x, y);
      if (!inner || inner === hit) break;
      hit = inner;
    }
    return hit;
  };
  const inside = (a, b) => { for (let p = a; p; p = up(p)) if (p === b) return true; return false; };

  const picked = [], seen = new Set();
  const add = (el, role) => { if (!seen.has(el)) { seen.add(el); picked.push([el, role]); } };
  for (const el of all) {
    if (el.matches(SEL)) {
      if (kind(el) === 'hidden' && el.tagName === 'INPUT') continue;
      if (shown(el)) add(el, '');
      else if ((isTick(el) || kind(el) === 'file') && labelsOf(el).some(shown)) add(el, '');
      continue;
    }
    // Clickable without saying so: the cursor turns into a hand. Only the
    // outermost such element, and only with no real control in or around it.
    if (el.draggable && el.getAttribute('draggable') === 'true' && shown(el) && clean(el.innerText)) { add(el, 'draggable'); continue; }
    if (css(el).cursor !== 'pointer' || /^(HTML|BODY|LABEL|OPTION)$/.test(el.tagName)) continue;
    const p = up(el);
    if (p && css(p).cursor === 'pointer') continue;
    if (el.closest(SEL) || el.closest('label') || el.querySelector(SEL) || !shown(el)) continue;
    const t = clean(el.getAttribute('aria-label') || el.innerText) || pictured(el) || clean(el.title)
      || (/^\(icon/.exec(icon(el)) || {input: ''}).input;      // a cross or a menu sign is often just this
    if (t && t.length <= 160) add(el, 'clickable');
  }

  const modals = all.filter(el => el.matches('[role=dialog],[role=alertdialog],[aria-modal=true],dialog[open]')
    && shown(el) && el.getBoundingClientRect().width > 80 && el.getBoundingClientRect().height > 60);

  const out = [], els = [];
  let i = start;
  for (const [el, role] of picked) {
    if (out.length >= maxN) break;
    const tag = el.tagName.toLowerCase(), type = kind(el);
    const secret = type === 'password';
    const labels = labelsOf(el), face = shown(el) ? el : labels.find(shown) || el;
    const field = isField(el) && !isPress(el);
    const said = byIds(el, 'aria-labelledby') || clean(el.getAttribute('aria-label'));
    const own = field ? '' : clean(el.innerText) || (isPress(el) ? clean(el.value) : '');
    const label = clean(labels.map(labelText).join(' '))
      || clean(labels.map(l => l.getAttribute('aria-label') || l.title || pictured(l)).join(' '));   // a label that is only a picture
    const placeholder = clean(el.placeholder || el.getAttribute('data-placeholder'));
    const name = said || label || own || wrapper(el) || (field ? before(el) : '')
      || placeholder || clean(el.title) || pictured(el) || (field ? '' : icon(el)) || clean(el.getAttribute('name')) || '';
    const r = face.getBoundingClientRect();
    const inview = r.top < vh && r.bottom > 0 && r.left < vw && r.right > 0;
    let value = '';
    if (secret) value = el.value ? '(filled)' : '';
    else if (isTick(el) || isPress(el)) value = '';
    else if (tag === 'select') value = clean((el.selectedOptions[0] || {}).text);
    else if (type === 'file') value = Array.from(el.files || []).map(f => f.name).join(', ');
    else if (tag === 'input' || tag === 'textarea') value = String(el.value || '');
    else if (field) value = clean(el.innerText) || clean(el.getAttribute('aria-valuetext') || el.getAttribute('aria-valuenow'));
    const aria = n => el.getAttribute('aria-' + n);
    let covered = '';
    if (inview) {
      const hit = onTop(face);
      if (hit && !inside(hit, face) && !inside(face, hit)
          && !labels.some(l => inside(hit, l))) {
        // Name the whole layer, not the one letter under the point.
        let layer = hit;
        for (let p = hit, d = 0; p && p !== document.body && d < 12; p = up(p), d++) {
          if (/^(fixed|sticky|absolute)$/.test(css(p).position)) { layer = p; if (css(p).position === 'fixed') break; }
        }
        covered = clean(layer.innerText).slice(0, 60) || layer.tagName.toLowerCase();
      }
    }
    const dialog = modals.findIndex(m => inside(el, m));
    el.setAttribute(ATTR, String(i));
    els.push(el);
    out.push({
      i: i, tag: tag, type: type, role: el.getAttribute('role') || role,
      name: name.slice(0, 90),
      value: value.slice(0, 60),
      hint: field && placeholder && placeholder !== name ? placeholder.slice(0, 50) : '',
      group: (isTick(el) || /radio|checkbox/.test(el.getAttribute('role') || '')) ? group(el).slice(0, 50) : '',
      checked: !!el.checked || aria('checked') === 'true',
      selected: aria('selected') === 'true' || aria('pressed') === 'true'
                || (!!aria('current') && aria('current') !== 'false'),
      expanded: aria('expanded') === 'true',
      suggests: field && (aria('autocomplete') === 'list' || aria('autocomplete') === 'both'
                || aria('haspopup') === 'listbox' || (el.getAttribute('role') === 'combobox')
                || !!el.getAttribute('list')),
      readonly: !!el.readOnly || aria('readonly') === 'true',
      required: !!el.required || aria('required') === 'true',
      invalid: aria('invalid') === 'true',
      disabled: !!el.disabled || aria('disabled') === 'true',
      testid: el.getAttribute('data-testid') || el.getAttribute('data-test') || el.id || '',
      inview: inview, covered: covered, dialog: dialog,
      x: Math.round(r.left), y: Math.round(r.top + scrollY), w: Math.round(r.width), h: Math.round(r.height),
      options: tag === 'select' ? Array.from(el.options).slice(0, 8).map(o => clean(o.text)) : [],
      context: ''
    });
    i++;
  }

  // Which one is it? For a name that repeats, the text of the largest box
  // that still holds only one of them: its table row, its product card.
  const same = new Map();
  out.forEach((o, n) => { const k = o.tag + '|' + o.name; (same.get(k) || same.set(k, []).get(k)).push(n); });
  for (const list of same.values()) {
    if (list.length < 2 || list.length > 80) continue;
    const mine = new Set(list.map(n => els[n]));
    for (const n of list) {
      let box = null;
      for (let p = up(els[n]), d = 0; p && p !== document.body && d < 12; p = up(p), d++) {
        let others = 0;
        for (const e of mine) if (e !== els[n] && inside(e, p)) { others++; break; }
        if (others) break;
        box = p;
      }
      if (!box) continue;
      let t = clean(box.innerText);
      if (out[n].name && t.endsWith(out[n].name)) t = clean(t.slice(0, -out[n].name.length));
      if (t && t !== out[n].name) out[n].context = t.slice(0, 140);
    }
  }

  const texts = (sel, most, long) => {
    const got = [];
    for (const el of all) {
      if (got.length >= most) break;
      if (!el.matches(sel) || !shown(el)) continue;
      const r = el.getBoundingClientRect();
      if (r.top > vh * 1.5 || r.bottom < -50) continue;
      const t = clean(el.innerText).slice(0, long);
      if (t && !got.includes(t)) got.push(t);
    }
    return got;
  };
  return {
    elements: out, title: document.title, url: location.href,
    lang: document.documentElement.lang || '',
    headings: texts('h1,h2,h3,[role=heading]', 8, 90),
    messages: texts('[role=alert],[role=status],[aria-live=assertive],[role=alertdialog],'
      + '[class*=error i]:not(input):not(form):not(body),[class*=invalid i]:not(input):not(form),'
      + '[class*=success i]:not(button):not(form),[class*=warning i]:not(body)', 6, 160),
    dialogs: modals.map(m => clean(m.getAttribute('aria-label')) || byIds(m, 'aria-labelledby')
      || clean((m.querySelector('h1,h2,h3,h4,[role=heading]') || {}).innerText).slice(0, 80) || 'untitled'),
    scrollY: Math.round(scrollY),
    scrollMax: Math.max(0, (document.scrollingElement || document.body).scrollHeight - innerHeight)
  };
}"""

#: Every option of a native dropdown, with its index.
OPTIONS_JS = """e => Array.from(e.options || []).map((o, i) =>
  ({i: i, text: (o.text || '').replace(/\\s+/g, ' ').trim(), value: o.value, disabled: o.disabled}))"""


def is_ad(url: str) -> bool:
    from urllib.parse import urlsplit
    host = (urlsplit(url or "").hostname or "") + "."
    return any(h in host for h in AD_HOSTS)


def usable(elements: list[dict]) -> list[dict]:
    """What can be used right now: everything, or only the layer on top.

    An open dialog blocks the page behind it. Two ways to know: the page says
    so (ARIA), or most of what should be visible is covered by something else.
    """
    top = max((e.get("dialog", -1) for e in elements), default=-1)
    if top >= 0:
        # A list opened by the dialog is often appended outside of it.
        return [e for e in elements if e.get("dialog") == top
                or (e.get("inview") and not e.get("covered"))]
    seen = [e for e in elements if e.get("inview")]
    hidden = [e for e in seen if e.get("covered")]
    if len(seen) >= 6 and len(hidden) >= 0.6 * len(seen):
        return [e for e in seen if not e.get("covered")] or elements
    return elements


def trim(elements: list[dict], limit: int) -> list[dict]:
    """The most useful `limit` rows, in page order.

    Cutting a long page off after N rows in page order lost whatever came
    last: dialogs, search results, the submit button.
    """
    if len(elements) <= limit:
        return elements

    def rank(e: dict) -> tuple:
        field = e["tag"] in ("input", "select", "textarea") or e["role"] in (
            "combobox", "textbox", "searchbox")
        return (e.get("dialog", -1) < 0, not (e.get("inview") and not e.get("covered")),
                not field, e["tag"] == "a")
    keep = sorted(range(len(elements)), key=lambda n: (rank(elements[n]), n))[:limit]
    return [elements[n] for n in sorted(keep)]

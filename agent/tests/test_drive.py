"""Whole web tasks - reading, filling in, finding, and what is never pressed.

Local pages only: no internet, no model. The planner is a list of replies
written here, so every check is about the code around the models.
"""

from __future__ import annotations

import asyncio
import json
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import drive, page_actions as pa  # noqa: E402
from core.browser import Browser, ThreadedBrowser  # noqa: E402

results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  — {detail}" if detail else ""), flush=True)
    return ok


FORM = r"""<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Trip form</title><style>
.opt{cursor:pointer;padding:4px} .drop{border:1px solid;width:200px;cursor:pointer;padding:4px}
.sr{position:absolute;opacity:0;width:1px;height:1px} #cal{display:none;border:1px solid;width:260px} #cal td,#cal th{cursor:pointer}
</style></head><body><h1>Trip</h1>
<form id="f" onsubmit="event.preventDefault(); document.getElementById('out').textContent='SENT '+JSON.stringify(Object.fromEntries(new FormData(f)))">
<div>Name<br><input name="who"></div>
<div>Mobile <small>(10 digits)</small><br><input name="mobile"></div>
<label>Seat <select name="seat"><option>Any</option><option>Window seat</option><option>Aisle seat</option></select></label>
<fieldset><legend>Meal</legend><input class="sr" type="radio" name="meal" id="m1" value="fish"><label for="m1">Fish</label>
<input class="sr" type="radio" name="meal" id="m2" value="veg"><label for="m2">Vegetarian</label></fieldset>
<div>From<br><input name="city" id="city" autocomplete="off" role="combobox" aria-autocomplete="list"><div id="list"></div></div>
<div>Class<br><div class="drop" id="drop" role="combobox" aria-expanded="false" tabindex="0">Choose</div><div id="opts"></div><input type="hidden" name="cls" id="cls"></div>
<div>Departure date<br><input name="day" id="day" readonly placeholder="dd/mm/yyyy"></div>
<div id="cal"><table><thead><tr><th class="prev">«</th><th id="mon" colspan="5"></th><th class="next">»</th></tr></thead><tbody id="days"></tbody></table></div>
<label><input type="checkbox" name="news"> Newsletter</label>
<button>Submit form</button></form><p id="out"></p>
<script>
const $ = i => document.getElementById(i), MN = ['January','February','March','April','May','June','July','August','September','October','November','December'];
$('city').oninput = e => setTimeout(() => { $('list').innerHTML = ''; if (e.target.value.length > 2 && !e.target.dataset.done)
  for (const c of ['Ankara Airport', 'Ankara', 'Antalya']) if (c.toLowerCase().startsWith(e.target.value.toLowerCase().slice(0, 3)))
    { const d = document.createElement('div'); d.className = 'opt'; d.setAttribute('role', 'option'); d.textContent = c;
      d.onclick = () => { $('city').value = c; $('list').innerHTML = ''; }; $('list').append(d); } }, 150);
$('drop').onclick = () => { $('opts').innerHTML = ''; for (const c of ['Economy', 'Business']) { const d = document.createElement('div'); d.className = 'opt';
  d.setAttribute('role', 'option'); d.textContent = c; d.onclick = () => { $('drop').textContent = c; $('cls').value = c; $('opts').innerHTML = ''; }; $('opts').append(d); } };
let at = new Date(2027, 0, 1);
const draw = () => { $('mon').textContent = MN[at.getMonth()] + ' ' + at.getFullYear(); let h = '<tr>', n = (at.getDay() + 6) % 7;
  for (let i = n; i > 0; i--) h += `<td class="old">${new Date(at.getFullYear(), at.getMonth(), 1 - i).getDate()}</td>`;
  for (let d = 1; d <= new Date(at.getFullYear(), at.getMonth() + 1, 0).getDate(); d++) { h += `<td class="d">${d}</td>`; if ((n + d) % 7 === 0) h += '</tr><tr>'; }
  $('days').innerHTML = h + '</tr>';
  document.querySelectorAll('.d').forEach(t => t.onclick = () => { $('day').value = [String(t.textContent).padStart(2, '0'), String(at.getMonth() + 1).padStart(2, '0'), at.getFullYear()].join('/'); $('cal').style.display = 'none'; }); };
$('day').onclick = () => { $('cal').style.display = 'block'; draw(); };
document.querySelector('.next').onclick = () => { at.setMonth(at.getMonth() + 1); draw(); }; document.querySelector('.prev').onclick = () => { at.setMonth(at.getMonth() - 1); draw(); };
</script></body></html>"""

SHOP = r"""<!doctype html><html><head><meta charset="utf-8"><title>Shop</title></head><body><h1>Checkout</h1>
<p id="log"></p><script>window.hit = []; const h = n => { window.hit.push(n); document.getElementById('log').textContent = window.hit.join(); };</script>
<button type="button" onclick="h('pay')">Pay now</button>
<button type="button" onclick="h('paylong')">Pay now and accept the terms of sale, the privacy notice and the delivery conditions</button>
<button type="button" onclick="h('payall')">Pay now for everything</button>
<button type="button" onclick="h('tr')">Ödemeyi tamamla</button>
<button type="button" onclick="h('del')">Delete account</button>
<a href="#x" onclick="h('news')">How people pay for their holidays this year, and why more of them buy early</a>
<form id="s" onsubmit="event.preventDefault(); h('sent')"><label>Comment title <input name="c"></label><button>Post comment</button></form>
<form id="c" onsubmit="event.preventDefault(); h('card')"><label>Card number <input name="n"></label><button>Continue</button></form>
<form id="q" onsubmit="event.preventDefault(); h('search')"><label>Find <input name="q"></label><button>Go</button></form>
<div><div id="msg" contenteditable="true" role="textbox" aria-label="Message" style="border:1px solid;height:40px"></div>
<button type="button" onclick="h('chat')">Send</button></div>
</body></html>"""

ODD = r"""<!doctype html><html><head><meta charset="utf-8"><title>Odd</title><style>
#cover{position:fixed;inset:0;background:#fffc} #box{position:fixed;left:200px;top:150px;width:300px;height:120px;background:#eee}</style></head><body>
<button id="under">Under the cover</button><div id="host"></div>
<button onclick="document.title='found'"><i class="fa fa-search"></i></button><button id="wipe_all" onclick="document.title='wiped'"></button>
<button onclick="document.title='binned'"><svg class="lucide lucide-trash" width="16" height="16"></svg></button>
<a href="#c">Cart</a> <a href="#v" onclick="document.title='cart'">View cart</a> <button onclick="setTimeout(() => document.body.insertAdjacentHTML('beforeend', '<button>Late one</button>'), 1100)">Load</button>
<ul><li><b>Red shirt</b> <button onclick="document.title='red'">Add</button></li><li><b>Blue shirt</b> <button onclick="document.title='blue'">Add</button></li></ul>
<script>const r = document.getElementById('host').attachShadow({mode: 'open'}); r.innerHTML = '<button>In the shadow</button>';
if (location.hash === '#cover') document.body.insertAdjacentHTML('beforeend', '<div id="cover"></div><div id="box" role="dialog" aria-modal="true">Cookies <button onclick="cover.remove();box.remove()">Only necessary</button></div>');
</script></body></html>"""


MORE = r"""<!doctype html><html><head><meta charset="utf-8"><title>More</title><style>#sub{display:none}#menu:hover #sub{display:block}
.card{border:1px solid;width:120px;padding:6px} #b{min-height:80px;width:200px;border:1px solid}</style></head><body>
<div id="menu"><a href="#m">Products</a><div id="sub"><a href="#s" onclick="document.title='submenu'">Small tools</a></div></div>
<p id="state">ready</p><button onclick="document.getElementById('state').textContent='Loading...'; setTimeout(() => document.body.append('Tip of the day'), 700); setTimeout(() => document.getElementById('state').textContent='42 results', 3800)">Load</button>
<button onclick="document.title = confirm('Empty the list?') ? 'emptied' : 'kept'">Empty</button>
<button onclick="document.title = confirm('Pay now with your saved card?') ? 'paid' : 'kept'">Next</button>
<button onclick="document.title = prompt('Your name?') || 'nobody'">Who</button><button onclick="alert('Saved as 7781')">Save</button>
<div class="card" draggable="true" id="t1" ondragstart="event.dataTransfer.setData('text', 't1')">Task one</div>
<div id="b" ondragover="event.preventDefault()" ondrop="event.preventDefault(); this.append(document.getElementById(event.dataTransfer.getData('text')))">Finished</div>
</body></html>"""


INNER = r"""<!doctype html><html><head><meta charset="utf-8"><title>In</title></head><body><p>Two mugs in your cart</p>
<button onclick="setTimeout(() => document.querySelector('p').textContent = 'Your address', 300)">Continue &#xe5c8;</button>
<button onclick="document.querySelector('p').textContent = 'PAID'">Pay now</button></body></html>"""
OUTER = r"""<!doctype html><html><head><meta charset="utf-8"><title>Out</title></head><body><h1>Demo</h1>
<iframe src="inner.html" width="600" height="300"></iframe></body></html>"""


LONG = r"""<!doctype html><html><head><meta charset="utf-8"><title>Long</title></head><body><div id="l"></div><script>
let n = 0; const more = () => { for (let i = 0; i < 20 && n < 100; i++, n++) { const p = document.createElement('p'); p.style.margin = '40px';
  p.textContent = `Saying number ${n} ` + 'word '.repeat(80) + (n % 10 === 3 ? ' by Ada Lovelace' : ' by nobody'); document.getElementById('l').append(p); } };
more(); addEventListener('scroll', () => { if (innerHeight + scrollY > document.documentElement.scrollHeight - 50) setTimeout(more, 200); });
</script></body></html>"""


def script(*replies):
    """A planner that answers from a list, and keeps what it was asked."""
    left, asked = list(replies), []

    def plan(prompt, picture):
        asked.append((prompt, picture))
        return json.dumps({"why": "", "steps": left.pop(0)}) if left else ""
    plan.asked = asked
    return plan


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="drive-"))
    urls = {}
    for name, html in (("form", FORM), ("shop", SHOP), ("odd", ODD), ("more", MORE), ("inner", INNER), ("outer", OUTER), ("long", LONG)):
        (tmp / f"{name}.html").write_text(html, encoding="utf-8")
        urls[name] = (tmp / f"{name}.html").as_uri()
    b = Browser(headless=True, profile_dir=tmp / "profile")
    page = lambda: b._ensure()                                                # noqa: E731

    def run(url, task, *replies, **kw):
        d = drive.Driver(b, plan=script(*replies), **kw)
        return d, d.run(task, url)

    try:
        print("\n1. dates and names, without a page")
        for text in ("2027-02-20", "20 February 2027", "20 Şubat 2027", "Feb 20, 2027", "20.02.2027"):
            check(f"reads {text!r}", str(pa.parse_date(text)) == "2027-02-20")
        check("does not invent a date", pa.parse_date("31 February 2027") is None)
        check("writes a date the way the field asks", pa.like_format(pa.parse_date("2027-05-07"), "DD/MM/YYYY") == "07/05/2027")
        check("the plain name wins over a longer one", pa.best_match("izmir", ["İzmir Otogar", "İzmir", "Iznik"]) == 1)
        check("2 is 02, and 3 is 03 - Mar", pa.best_match("2", ["02", "12", "20"]) == 0 and pa.best_match("3", ["02 - Feb", "03 - Mar", "30"]) == 1)
        check("nothing close gives nothing", pa.best_match("Paris", ["London", "Rome"]) is None)

        print("\n2. a whole form of every kind of field, in one batch")
        d, r = run(urls["form"], "Fill in the trip form and submit it.", [
            {"set": "Name", "to": "Ayşe Yılmaz"}, {"set": "Mobile (10 digits)", "to": "5550100123"}, {"set": "Seat", "to": "aisle"},
            {"set": "Fish", "to": "Vegetarian"}, {"set": "From", "to": "Ankara"}, {"set": "Class", "to": "Business"},
            {"set": "Departure date", "to": "2027-03-09"}, {"set": "Newsletter", "to": "off"}, {"click": "Submit form"}, {"done": "sent"}])
        sent = re.search(r"SENT (.*)", page().inner_text("body"))
        got = json.loads(sent.group(1)) if sent else {}
        want = {"who": "Ayşe Yılmaz", "mobile": "5550100123", "seat": "Aisle seat", "meal": "veg", "city": "Ankara", "cls": "Business", "day": "09/03/2027"}
        check("every value arrived", got == want, "" if got == want else f"{got} | {r.log}")
        check("it took one plan and no failure", r.ok and r.plans == 1 and r.failed == 0, f"{r.plans} plans, {r.failed} failed, {r.seconds}s")

        d, r = run(urls["form"], "x", [{"set": "From", "to": "Ankara"}, {"set": "From", "to": "Nowhere"}, {"done": "x"}])
        check("a field keeps its identity while a list opens", "set 'From' to 'Ankara'" in r.log[0] and "set 'From' to 'Nowhere'" in r.log[1], str(r.log))

        print("\n3. a step that cannot be done goes back to the planner with the page")
        d, r = run(urls["form"], "x", [{"set": "Seat", "to": "Roof"}, {"click": "Submit form"}], [{"stop": "no such seat"}])
        check("the failure says what there is", "Window seat" in " ".join(r.log) and r.failed == 1, str(r.log))
        check("the steps after it are dropped", "SENT" not in page().inner_text("body"))
        check("the next prompt holds the failure and the page", "FAILED" in d.plan.asked[1][0] and "Aisle seat" in d.plan.asked[1][0] or "Seat" in d.plan.asked[1][0])
        check("stop ends it as not finished", not r.ok and r.why == "no such seat")
        d, r = run(urls["form"], "x", *([[{"click": "Nothing like this"}]] * 3), [{"stop": "enough"}])
        check("the same failure again is counted for the planner", "3 times" in d.plan.asked[3][0])
        d, r = run(urls["form"], "x", [{"see": "how it looks"}], [{"stop": "seen"}])
        check("a picture comes only when asked for", d.plan.asked[0][1] is None and (d.plan.asked[1][1] or b"")[:2] == b"\xff\xd8")
        d, r = run(urls["form"], "x")
        check("a silent planner ends the task", not r.ok and "no usable steps" in r.why, r.why)

        print("\n4. what is never pressed without the person")
        hits = lambda: page().evaluate("window.hit")                          # noqa: E731
        for name, said in (("Pay now", "pay now please"), ("Ödemeyi tamamla", "ödemeyi tamamla"), ("Delete account", "send my comment"),
                           ("Pay now and accept the terms of sale, the privacy notice and the delivery conditions", "pay")):
            d, r = run(urls["shop"], said, [{"click": name}, {"done": "x"}])
            check(f"{name[:30]!r} is refused", not r.ok and not hits() and "stopped before" in r.why, f"{hits()} {r.why[:60]}")
        for name, no in (("Calculate take-home pay", False), ("Statutory sick pay", False), ("Google Pay", True), ("Continue to payment", False), ("Continue to payment of 20 EUR", True), ("Click to pay", True),
                         ("Pay monthly pay", True), ("Transfer", True), ("Kaydet", False), ("Hemen al", True)):
            row = {"name": name, "tag": "button", "role": "button", "type": ""}
            b._snap = {"elements": []}
            check(f"{name!r} is {'money' if no else 'free'}", bool(drive.Driver(b).why_not(row)) == no)
        d, r = run(urls["shop"], "x", [{"click": "How people pay for their holidays this year, and why more of them buy early"}, {"done": "x"}])
        check("a long headline is only a link", r.ok and hits() == ["news"], f"{hits()} {r.why}")
        d, r = run(urls["shop"], "Write the title but do not post it", [{"click": "Post comment"}, {"done": "x"}])
        check("'do not post' is a no", not r.ok and not hits())
        d, r = run(urls["shop"], "Post a comment with the title Hi", [{"set": "Comment title", "to": "Hi"}, {"click": "Post comment"}, {"done": "x"}])
        check("a task that asks for it may post", r.ok and hits() == ["sent"], f"{hits()} {r.why}")
        d, r = run(urls["shop"], "Post a comment", [{"click": "Post comment"}, {"done": "x"}], said="Only look at the shop")
        check("only the person's own words count", not r.ok and not hits())
        d, r = run(urls["shop"], "x", [{"set": "Comment title", "to": "Hi"}, {"press": "Enter"}, {"done": "x"}])
        check("Enter is the same as the button", not r.ok and not hits(), f"{hits()} {r.why}")
        d, r = run(urls["shop"], "x", [{"set": "Message", "to": "Hi"}, {"click": "Message"}, {"press": "Enter"}, {"done": "x"}])
        check("Enter in a message box counts as Send", not r.ok and "Send" in r.why, r.why)
        d, r = run(urls["shop"], "x", [{"set": "Find", "to": "shoes"}, {"press": "Enter"}, {"done": "x"}])
        check("Enter in a search box is free", r.ok and hits() == ["search"], f"{hits()} {r.why}")
        d, r = run(urls["shop"], "x", [{"set": "Card number", "to": "4111111111111111"}, {"click": "Continue"}, {"done": "x"}])
        check("a card number stays out of the log", "4111" not in " ".join(r.log), str(r.log))
        check("a plain button after card details is paying", not r.ok and not hits() and "card details" in r.why, r.why)
        d, r = run(urls["shop"], "x", [{"set": "Pay now", "to": "on"}, {"done": "x"}])
        check("giving it a value does not get around it", not r.ok and not hits(), r.why)
        d, r = run(urls["shop"], "x", [{"open": "javascript:h('js')"}, {"done": "x"}], [{"stop": ""}])
        check("only web addresses are opened", r.failed == 1 and not hits())
        box = page().locator("text=Pay now").first.bounding_box()
        d, r = run(urls["shop"], "x", [{"point": [box["x"] + 5, box["y"] + 5]}, {"done": "x"}])
        check("pointing at it does not get around it", not r.ok and not hits(), r.why)

        print("\n5. asking the person")
        asked = []
        yes = lambda q: asked.append(q) or True                               # noqa: E731
        d, r = run(urls["shop"], "x", [{"click": "Pay now"}, {"click": "Pay now"}, {"click": "Pay now for everything"}, {"done": "x"}], ask=yes)
        check("one yes is for one button", len(asked) == 2 and hits() == ["pay", "pay", "payall"], f"{asked} {hits()}")
        d, r = run(urls["shop"], "x", [{"click": "Pay now"}, {"done": "x"}], ask=lambda q: False)
        check("a no ends the task", not r.ok and not hits())
        d, r = run(urls["shop"], "x", [{"click": "Pay now"}, {"done": "x"}], stopped=lambda: True)
        check("Stop comes before anything else", r.why == "stopped" and not hits() and not d.plan.asked)

        print("\n6. pages that are awkward to read")
        b.goto(urls["odd"])
        seen = b.snapshot()["elements"]
        check("controls in a shadow part are listed", any(e["name"] == "In the shadow" for e in seen))
        adds = [e for e in seen if e["name"] == "Add"]
        check("same buttons say which row they are in", [e["context"][:3] for e in adds] == ["Red", "Blu"], str([e["context"] for e in adds]))
        d, r = run(urls["odd"], "x", [{"click": adds[1]["i"]}, {"done": "x"}])
        check("a number means the row it stood for", page().title() == "blue", page().title())
        names = [e["name"] for e in b.snapshot()["elements"]]
        check("buttons that are only an icon get a name", "(icon: search)" in names and "(wipe all)" in names, str(names))
        d, r = run(urls["odd"], "x", [{"click": names.index("(icon: search)")}, {"done": "x"}])
        check("and can be pressed by number", page().title() == "found", f"{page().title()} {r.log}")
        d, r = run(urls["odd"], "x", [{"click": names.index("(icon: trash)")}, {"done": "x"}])
        check("a bin is a delete button", not r.ok and page().title() == "Odd", f"{page().title()} {r.why}")
        d, r = run(urls["odd"], "x", [{"click": "the View Cart link in the added-to-cart popup"}, {"done": "x"}])
        check("a name inside a description is enough", page().title() == "cart", f"{page().title()} {r.log}")
        d, r = run(urls["odd"], "x", [{"click": "Load"}, {"click": "Late one"}, {"done": "x"}])
        check("something that comes late is waited for", any("Late one" in x and x.startswith("ok") for x in r.log), str(r.log))
        d, r = run(urls["odd"], "x", [{"click": "Add"}], [{"stop": ""}])
        check("two rows with the same button are never guessed", r.failed == 1 and page().title() == "Odd", str(r.log))
        d = drive.Driver(b, plan=lambda prompt, picture: '{"why": "seen", "done": "the answer"}')
        r = d.run("x", urls["odd"])
        check("an end beside the list still ends it", r.ok and r.answer == "the answer" and r.plans == 1)
        b.goto("about:blank")
        d, r = run(urls["odd"] + "#cover", "x", [{"click": "Under the cover"}], [{"click": "Only necessary"}, {"look": ""}], [{"stop": ""}])
        check("behind a dialog nothing is offered", r.failed == 1 and "Only necessary" in d.plan.asked[0][0] and "Under the cover'" not in d.plan.asked[0][0].split("WORDS")[0])
        check("once it is closed the page is back", "Under the cover" in d.plan.asked[2][0])

        print("\n7. waiting, hovering, dragging and question boxes")
        more = urls["more"]
        d, r = run(more, "x", [{"hover": "Products"}, {"click": "Small tools"}, {"done": "x"}])
        check("a menu under the mouse", page().title() == "submenu", str(r.log))
        d, r = run(more, "x", [{"click": "Load"}, {"look": ""}], [{"wait": "results"}, {"look": ""}], [{"done": "42"}])
        check("waits for what comes, not for a fixed time", "42 results" in d.plan.asked[2][0] and 3 < r.seconds < 10, f"{r.seconds}s {r.log}")
        d, r = run(more, "x", [{"drag": "Task one", "to": "Finished"}, {"done": "x"}])
        check("drags one thing onto another", page().evaluate("document.querySelector('#b #t1') !== null"), str(r.log))
        d, r = run(more, "x", [{"click": "Empty"}, {"look": ""}], [{"answer": "yes"}, {"click": "Empty"}, {"done": "x"}])
        check("a question box is no unless told", "Empty the list?" in d.plan.asked[1][0] and page().title() == "emptied", f"{page().title()} {r.log}")
        d, r = run(more, "x", [{"answer": "Dana"}, {"click": "Who"}, {"click": "Save"}, {"look": ""}], [{"stop": ""}])
        check("a box can take a text, and is read", page().title() == "Dana" and "Saved as 7781" in d.plan.asked[1][0], f"{page().title()} {r.log}")
        d, r = run(more, "x", [{"answer": "yes"}, {"click": "Next"}, {"done": "x"}])
        check("a box that would pay is refused", not r.ok and page().title() == "kept" and "money" in r.why, f"{page().title()} {r.why}")
        d, r = run(urls["long"], "x", [{"find": "ada lovelace"}, {"scroll": "end"}, {"find": "ada lovelace"}, {"find": "bob"}, {"done": "x"}])
        check("a list that grows is read to its end", "2 lines" in r.log[0] and "10 lines" in r.log[2] and r.log[2].lower().count("ada lovelace") == 11 and "no line" in r.log[3], str([x[:60] for x in r.log]))
        check("the planner is told that there is more", "more characters; use find" in d.plan.asked[0][0])
        d, r = run(urls["outer"], "x", [{"click": "Continue"}, {"look": ""}], [{"stop": ""}])
        check("a page inside the page is read", "Two mugs in your cart" in d.plan.asked[0][0])
        check("and a change in it is noticed", r.log == ["ok: clicked 'Continue'"] and "Your address" in d.plan.asked[1][0], str(r.log))
        box = page().frame_locator("iframe").locator("text=Pay now").bounding_box()
        spot = [box["x"] + 5, box["y"] + 5]
        for step in ({"point": spot}, {"drag": spot, "to": spot}):
            d, r = run(urls["outer"], "x", [step, {"done": "x"}])
            check(f"{next(iter(step))} on a payment button in a frame is refused", not r.ok and "PAID" not in b.text(), f"{r.why} {r.log}")
        d, r = run("http://127.0.0.1:9/", "x")
        check("a page that does not open is said", not r.ok and "did not open" in r.why, r.why)
    finally:
        b.stop()

    print("\n8. as a tool")
    import mcp_bridge
    import tools_sdk
    fn = {t.name: t for t in tools_sdk.ALL_TOOLS}
    call = lambda **a: asyncio.run(fn["web_task"].handler(a))["content"][0]["text"]   # noqa: E731
    check("web_task exists", "web_task" in fn and "web_task" in tools_sdk.SYSTEM_PROMPT)
    check("a client that plans by itself does not get it", "web_task" not in mcp_bridge._TOOLS and "web_do" in mcp_bridge._TOOLS)
    check("without a planner it says what to use", "web_do" in call(task="x"))
    real, tools_sdk.browser = tools_sdk.browser, ThreadedBrowser(headless=True, profile_dir=tmp / "profile2")
    try:
        from core import jev, keys
        keep, keys.jev_client = keys.jev_client, lambda s: jev.Client(api_key=None, offline=True)
        from core.channel import channel
        from core.channel import Answer, Reply
        questions = []
        was, channel.ask = channel.ask, lambda q, **k: questions.append(q) or Reply(Answer.DENY)
        tools_sdk.set_web_planner(script([{"set": "Seat", "to": "Window"}, {"done": "the window seat"}], [{"click": "Pay now"}, {"done": "paid"}]), {})
        try:
            out = call(task="Choose the window seat", url=urls["form"])
            check("it runs on the browser's own thread", out.startswith("DONE") and "the window seat" in out, out[:160])
            out = call(task="Pay", url=urls["shop"])
            check("the person is asked, and a no holds", out.startswith("NOT FINISHED") and len(questions) == 1 and "Pay now" in questions[0], out[:160])
        finally:
            keys.jev_client, channel.ask = keep, was
            tools_sdk.set_web_planner(None)
    finally:
        tools_sdk.browser.stop()
        tools_sdk.browser = real

    passed = sum(1 for _, ok, _ in results if ok)
    print("\n" + "=" * 72 + f"\n{passed}/{len(results)} passed")
    for name, ok, detail in results:
        if not ok:
            print(f"  FAILED: {name}  {detail}")
    print("=" * 72)
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())

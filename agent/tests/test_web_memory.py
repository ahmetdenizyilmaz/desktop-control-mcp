"""Web tasks that were done before, the guard's questions, and the calls to the models.

Local pages only: no internet, no model. The models are functions written
here, and the Claude program is a small script that answers like it.
"""

from __future__ import annotations

import json
import re
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import drive, jev  # noqa: E402
from core.browser import Browser  # noqa: E402
from core.web_memory import SECRET, Memory, describe  # noqa: E402

results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  — {detail}" if detail else ""), flush=True)
    return ok


TRIP = r"""<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Trip</title><style>
.cut{position:absolute;clip:rect(0,0,0,0)} label.i{display:inline-block;width:30px;height:30px;background:#ccc}</style></head><body><h1>Trip</h1>
<p>User <input name="user"></p><p>Password <input name="pw" type="password"></p>
<p>From <input name="from" id="from"></p><p>To <input name="to" id="to"></p>
<label>Seat <select name="seat"><option>Aisle</option><option>Window</option></select></label>
<input type="radio" class="cut" name="modes" id="car"><label class="i" for="car" title="Car"></label>
<input type="radio" class="cut" name="modes" id="bike"><label class="i" for="bike" title="Bicycle"></label>
<input type="radio" class="cut" name="modes" id="car2">
<button id="basket" data-testid="basket" type="button">Cart, empty</button>
<button type="button" onclick="document.getElementById('basket').textContent = 'Cart, 1 item'">Add</button>
<button type="button" onclick="document.getElementById('out').textContent = 'Trip from ' + document.getElementById('from').value + ' to ' + document.getElementById('to').value + ' found'">Search</button>
<button type="button" onclick="window.sent = 1; document.getElementById('out').textContent = 'Signed up'">Register</button>
<p id="out"></p></body></html>"""


def script(*replies):
    left, asked = list(replies), []

    def plan(prompt, picture):
        asked.append(prompt)
        got = left.pop(0) if left else ""
        return got if isinstance(got, str) else json.dumps(got if isinstance(got, dict) else {"why": "", "steps": got})
    plan.asked = asked
    return plan


class Decider:
    """Answers like the fast model; `says` maps a question's key to a choice."""
    offline = False

    def __init__(self, **says):
        self.says, self.asked = says, []

    def ask(self, state, questions):
        out = {}
        for key, q in questions.items():
            self.asked.append(key)
            said = self.says.get(key, "none")
            said = said(state, q) if callable(said) else said
            ranked = said if isinstance(said, dict) else {said: 0.95}
            best = max(ranked, key=ranked.get)
            out[key] = jev.ChoiceAnswer(choice=best, confidence=ranked[best], probabilities=ranked)
        return type("D", (), {"answers": out, "real": True})()


FAKE = r'''
import json, os, sys, time
open(os.environ["FAKE_LOG"], "a").write(f"start {os.getpid()} {time.time()} {os.environ.get('DISABLE_PROMPT_CACHING')}\n")
time.sleep(0.6)
line = sys.stdin.readline()
if not line: sys.exit(0)
text = json.loads(line)["message"]["content"][0]["text"]
if text == "hang": time.sleep(30)
if text == "die": sys.exit(3)
print("noise"); print(json.dumps({"type": "system"}))
print(json.dumps({"type": "result", "result": "got " + text, "total_cost_usd": 0.5}), flush=True)
'''


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="webmem-"))
    (tmp / "trip.html").write_text(TRIP, encoding="utf-8")
    url = (tmp / "trip.html").as_uri()
    b = Browser(headless=True, profile_dir=tmp / "profile")
    page = lambda: b._ensure()                                                # noqa: E731
    OLD = "Log in as ada with password hunter22 and find a trip from Ankara to Bolu, window seat."
    NEW = "Trip from Izmir to Bursa on the aisle, user bob, password s3cret99."
    first = [{"set": "User", "to": "ada"}, {"set": "Password", "to": "hunter22"}, {"set": "From", "to": "Ankara"},
             {"set": "To", "to": "Bolu"}, {"set": "Seat", "to": "Window"}, {"click": "Search"}, {"look": ""}]
    changes = {"same": True, "change": {"0": "bob", "1": "s3cret99", "2": "Izmir", "3": "Bursa", "4": "Aisle"}}
    try:
        print("\n1. what is kept")
        mem = Memory(tmp / "m.json")
        d = drive.Driver(b, plan=script(first, [{"done": "Ankara to Bolu"}]), memory=mem)
        r = d.run(OLD, url)
        rows = mem.rows()
        kept = (tmp / "m.json").read_text(encoding="utf-8") if rows else ""
        check("a task that worked is kept with its steps", r.ok and len(rows) == 1 and len(rows[0]["steps"]) == 6, str(r.log))
        check("no password, neither in the steps nor in the words", "hunter22" not in kept and kept.count(SECRET) == 2, kept[:200])
        check("a step keeps the control it used", rows[0]["steps"][2]["set"]["testid"] == "from")
        check("a field without a list is known as one", rows[0]["steps"][2]["list"] is False)
        check("steps are told in one line", describe(rows[0]["steps"][2]) == "set 'From' = 'Ankara'", describe(rows[0]["steps"][2]))
        d = drive.Driver(b, plan=script([{"click": "Nothing here"}], [{"stop": "no"}]), memory=(m2 := Memory(tmp / "m2.json")))
        d.run("x", url)
        check("a task that failed is not kept", m2.rows() == [])
        b.goto(url)
        box = page().locator("text=Add").bounding_box()
        d = drive.Driver(b, plan=script([{"point": [box["x"] + 4, box["y"] + 4]}, {"set": "From", "to": "a"}, {"done": "x"}]), memory=m2)
        d.run("x", url)
        check("a click by picture cannot be repeated", m2.rows() == [])
        (tmp / "m3.json").write_text("{broken", encoding="utf-8")
        check("a broken file is an empty memory", Memory(tmp / "m3.json").rows() == [])

        print("\n2. the same kind of task with other values")
        which = lambda s, q: "0" if "earlier" in str(q.instructions) else "none"     # noqa: E731
        yes = dict(which=which, end="done")
        quick = script(changes, [{"done": "Izmir to Bursa"}])
        d = drive.Driver(b, plan=(plan := script()), quick=quick, client=Decider(**yes), memory=mem)
        r = d.run(NEW, url)
        check("it runs without the planner", r.ok and r.repeated and plan.asked == [] and len(quick.asked) == 2, f"{r.why} {r.log}")
        check("with the new values on the page", "Trip from Izmir to Bursa found" in page().inner_text("body") and page().evaluate("document.querySelector('[name=pw]').value") == "s3cret99")
        check("the small model never saw the old password", "hunter22" not in quick.asked[0])
        check("nothing new is kept for a plain repeat", len(mem.rows()) == 1 and mem.rows()[0]["task"].startswith("Log in as ada"))
        d = drive.Driver(b, plan=(plan := script([{"done": "looked myself"}])), quick=script(changes, [{"done": "fine"}]), client=Decider(which=which, end="other"), memory=mem)
        r = d.run(NEW, url)
        check("when the two small models disagree the planner looks", r.ok and r.answer == "looked myself" and len(plan.asked) == 1)
        d = drive.Driver(b, plan=(plan := script([{"done": "planner"}])), quick=script(changes, [{"click": "Register"}]), client=Decider(**yes), memory=mem)
        r = d.run(NEW, url)
        check("the small model cannot press anything", r.answer == "planner" and not page().evaluate("window.sent"))
        for name, reply in (("another kind of job", {"same": False, "why": "no"}), ("no usable answer", "hm"), ("a missing password", {"same": True, "change": {"2": "Izmir"}})):
            d = drive.Driver(b, plan=(plan := script([{"done": "normal"}])), quick=script(reply), client=Decider(**yes), memory=mem)
            r = d.run(NEW, url)
            check(f"{name}: planned as usual", r.ok and not r.repeated and r.steps == 0 and len(plan.asked) == 1, str(r.log))
        d = drive.Driver(b, plan=(plan := script([{"done": "x"}])), quick=script({"same": True, "change": {**changes["change"], "4": "?"}}), client=Decider(**yes), memory=mem)
        r = d.run(NEW, url)
        check("a step that needs to see the page ends the repeat there", r.steps == 4 and len(plan.asked) == 1, str(r.log))
        d = drive.Driver(b, plan=(plan := script([{"done": "x"}])), quick=script({"same": True, "change": {**changes["change"], "5": ""}}), client=Decider(**yes), memory=mem)
        r = d.run(NEW, url)
        check("the last button is never left out silently", r.steps == 5 and len(plan.asked) == 1, str(r.log))
        d = drive.Driver(b, plan=script([{"done": "x"}]), quick=(quick := script()), client=Decider(which="none"), memory=mem)
        r = d.run("Something else", url)
        check("no similar task: nobody is asked about it", r.ok and not r.repeated and quick.asked == [])

        print("\n3. a page that changed since")
        (tmp / "trip.html").write_text(TRIP.replace("<p>From <input", "<p>City of departure <input"), encoding="utf-8")
        d = drive.Driver(b, plan=script(), quick=script(changes, [{"done": "ok"}]), client=Decider(**yes), memory=mem)
        r = d.run(NEW, url)
        check("a field with a new name is found by its own mark", r.ok and "Trip from Izmir to Bursa" in page().inner_text("body"), str(r.log))
        (tmp / "trip.html").write_text(TRIP.replace('<p>From <input name="from" id="from"></p>', '<input type="hidden" id="from">'), encoding="utf-8")
        d = drive.Driver(b, plan=(plan := script([{"stop": "no such field"}])), quick=script(changes), client=Decider(**yes), memory=mem)
        r = d.run(NEW, url)
        check("a field that is gone goes to the planner", not r.ok and r.failed == 1 and len(plan.asked) == 1 and "FAILED" in plan.asked[0], str(r.log))
        (tmp / "trip.html").write_text(TRIP, encoding="utf-8")

        print("\n4. names and pages")
        d = drive.Driver(b, plan=script([{"set": "Bicycle", "to": "on"}, {"done": "x"}]))
        r = d.run("x", url)
        names = [e["name"] for e in d.read()]
        check("a label that is only a picture has its tooltip's name", page().evaluate("document.getElementById('bike').checked") and {"Car", "Bicycle"} <= set(names), str(r.log))
        check("a control cut away to nothing is not listed", "modes" not in names, str(names))
        d = drive.Driver(b, plan=(plan := script([{"click": "Cart, empty"}, {"look": ""}], [{"look": ""}], [{"stop": ""}])))
        r = d.run("x", url)
        check("the planner hears that the page is as before", "NOTE" not in plan.asked[0] and "planned 2 times before on exactly this page" in plan.asked[2])
        cart = next(e for e in d.read() if e["name"] == "Cart, empty")
        d._find("Add", "click")
        page().click("text=Add")
        check("'Cart, empty' is found as 'Cart, 1 item'", d.find(cart, "click")["name"] == "Cart, 1 item")
        t0 = time.time()
        d = drive.Driver(b, plan=script([{"set": "From", "to": "a"}, {"set": "To", "to": "b"}, {"done": "x"}]))
        d.run("x", url)
        check("plain fields do not wait for a list", d.r.ok and time.time() - t0 < 4, f"{time.time() - t0:.1f}s")

        print("\n5. may this button be pressed?")
        row = lambda n, **k: {"name": n, "tag": "button", "role": "button", "type": "", "group": "", "context": "", **k}   # noqa: E731
        b._snap = {"elements": []}

        def why(name, effect="shows", wish="never", **k):
            c = Decider(effect=effect, wish=wish)
            d = drive.Driver(b, client=c)
            d.task = "Look at the page"
            return d.why_not(row(name, **k)), c.asked
        check("a lasting effect nobody asked for is stopped", "final" in why("Blurb", "sends")[0])
        check("asked for: pressed", why("Blurb", "sends", "wanted")[0] == "")
        check("the person said to stop before it", "final" in why("Blurb", "shows", "held")[0])
        check("only shows something: pressed", why("Blurb")[0] == "")
        check("paying needs the person, also when the task asks", "money" in why("Zahlungspflichtig", "pays", "wanted")[0])
        check("a small chance of a lasting effect is enough", "final" in why("Blurb", {"shows": 0.7, "sends": 0.3})[0])
        check("plain buttons cost no question", why("Next", "sends")[1] == [] and why("Search")[1] == [])
        check("refusing cookies needs nobody", why("Reject all", "removes", context="We use cookies")[0] == "" and why("Reject offer", "removes")[0] != "")
        check("a link that goes somewhere is free", why("Our story", "sends", tag="a", role="link")[1] == [] and "final" in why("Unsubscribe", "removes", tag="a", role="link")[0])
        silent = type("S", (Decider,), {"ask": lambda *a: (_ for _ in ()).throw(jev.JevError("no answer"))})()
        d = drive.Driver(b, client=silent)
        d.task = "Look at the page"
        check("no answer: the list of words decides", "final" in d.why_not(row("Register")) and d.why_not(row("Blurb")) == "")
        d = drive.Driver(b, plan=script([{"click": "Register"}, {"done": "x"}]), client=Decider(effect="sends", wish="never"))
        r = d.run("Look at the trip page", url)
        check("and on a page it is really not pressed", not r.ok and not page().evaluate("window.sent") and "stopped before" in r.why, r.why)
    finally:
        b.stop()

    print("\n6. the program that is kept open for the next call")
    (tmp / "fake.py").write_text(FAKE, encoding="utf-8")
    exe = tmp / "fake.cmd"
    exe.write_text(f'@"{sys.executable}" -I "{tmp / "fake.py"}"\n', encoding="utf-8")
    log, costs = tmp / "log.txt", []
    log.write_text("")
    starts = lambda: [x for x in log.read_text().splitlines() if x.startswith("start")]                                  # noqa: E731
    plan = drive.claude_planner("x", cli=str(exe), env={"FAKE_LOG": str(log)}, timeout=4, on_cost=lambda s, usd: costs.append((s, usd)))
    plan.ready()
    time.sleep(1.6)
    check("it is open before the first question", len(starts()) == 1)
    said = plan("one", None)
    time.sleep(1.6)
    check("the answer and its price arrive", said == "got one" and costs[0][1] == 0.5, f"{said!r} {costs}")
    check("the next one is opened at once, and only one", len(starts()) == 2, str(len(starts())))
    plan("two", None)
    check("an open program answers without its start", costs[1][0] < 0.55, f"{costs[1][0]:.2f}s")
    check("pages are not kept at the double price", all(x.endswith(" 1") for x in starts()))
    time.sleep(1.0)
    check("a program that dies gives an empty answer, after one more try", plan("die", None) == "")
    t0 = time.time()
    check("one that hangs is given up", plan("hang", None) == "" and time.time() - t0 < 9, f"{time.time() - t0:.1f}s")
    time.sleep(1.2)
    n = len(starts())
    plan.close()
    plan("last", None)
    time.sleep(1.2)
    check("after the end no new one is kept open", len(starts()) == n + 1, f"{n} {len(starts())}")

    passed = sum(1 for _, ok, _ in results if ok)
    print("\n" + "=" * 72 + f"\n{passed}/{len(results)} passed")
    for name, ok, detail in results:
        if not ok:
            print(f"  FAILED: {name}  {detail}")
    print("=" * 72)
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())

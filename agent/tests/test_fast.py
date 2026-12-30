"""What makes the engine quick must not make it wrong. No windows needed.

Run:  python tests/test_fast.py
"""
import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
import tools_sdk                                        # noqa: E402
from core import pages                                  # noqa: E402

results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + ("" if ok else f"  {detail}"))


# -- sorted lists
names = [f"{n} · x" for n in ("Ahmet", "Barış", "Cem", "Çağla", "Deniz", "Ece", "Işık")]
check("a name further on is below", pages.side(names, "Zeynep") == 1)
check("a name before the first is above", pages.side(names, "Abidin") == -1)
check("a name in between is here", pages.side(names, "Çiğdem") == 0)
check("the other way round in a falling list",
      (pages.side(names[::-1], "Zeynep"), pages.side(names[::-1], "Abidin")) == (-1, 1))
check("a list in Windows's own order", pages.side([f"{n} · x" for n in ("Ahmet", "Barış", "Cem", "Deniz", "Ece", "Işık")], "Zuhal") == 1)
check("numbers go by size, not by letters", pages.side([str(n) for n in range(5, 15)], "100") == 1)
check("an unsorted list gives no direction", pages.side(["b", "a", "d", "c", "f", "e"], "z") is None)
check("rows all alike give no direction", pages.side(["a"] * 9, "b") is None)
check("the second column is used when it is the sorted one",
      pages.side([f"{x} · {n}" for x, n in zip("qazwsxe", range(10, 17))], "40") == 1)
check("how far a page moved", pages.moved([("", "a", 10), ("", "b", 50), ("", "c", 90)],
                                          [("", "b", 10), ("", "c", 50), ("", "d", 90)]) == -40)
check("nothing in common: cannot be told", pages.moved([("", "a", 10)], [("", "z", 10)]) == 0)

# -- replies that say only what changed
old = [f"  TextControl t{i}" for i in range(12)] + ["  EditControl Adet  = '1'"]


def changes(new, told=old):
    tools_sdk._told[7] = told
    return tools_sdk._changes(7, new)


check("a window not listed before is listed whole", tools_sdk._changes(8, old) is None)
check("nothing changed", changes(list(old)) == [])
check("a new value is shown, and not also as gone",
      changes(old[:-1] + ["  EditControl Adet  = '5'"]) == ["  EditControl Adet  = '5'"])
check("what is gone is named", changes(old[1:]) == ["  gone: TextControl t0"])
got = changes(old[1:6] + [old[0]] + old[6:])
check("a card dragged elsewhere is a change", got == ["  moved: TextControl t0, now after TextControl t5"], got)
check("a second one of the same is a change", changes([*old, old[0]]) == [old[0]] * 2)
check("when most of it changed the list itself comes", changes([f"  TextControl n{i}" for i in range(12)]) is None)

# -- waits
looks = iter([("w", ("a",)), ("w", ("b",)), ("w", ("b",)), ("w", ("b",)), ("w", ("b",)), ("w", ("b",)), ("w", ("b",))])
real, tools_sdk._look_of_front = tools_sdk._look_of_front, lambda: next(looks)
ok, what = tools_sdk._wait_until_done(1.0, ("w", ("a",)))
check("a wait ends once it has changed and is still", ok and "is still" in what, what)
tools_sdk._look_of_front = lambda: ("w", ("a",))
ok, what = tools_sdk._wait_until_done(0.6, ("w", ("a",)))
check("nothing changed yet: it waits to the end", what == "waited 0.6s", what)
n = iter(range(999))
tools_sdk._look_of_front = lambda: ("w", (next(n),))
ok, what = tools_sdk._wait_until_done(0.6, ("w", ("a",)))
check("still changing: it waits to the end", what == "waited 0.6s", what)
tools_sdk._look_of_front = real

# -- the short protocol a host program uses, against the real library's
ask = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}},
       {"jsonrpc": "2.0", "method": "notifications/initialized"},
       {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
       {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "find_controls", "arguments": {
           "window": "Böyle bir pencere yok ğüş", "only_named": True, "filter": ""}}}]


def talk(owner):
    env = {**os.environ, "AGI_AGENT_OWNER": owner, "PYTHONIOENCODING": "utf-8"}
    p = subprocess.Popen([sys.executable, str(HERE / "mcp_bridge.py")], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, env=env)
    got = {}
    for m in ask:
        p.stdin.write((json.dumps(m, ensure_ascii=False) + "\n").encode())
        p.stdin.flush()
        if "id" in m:
            a = json.loads(p.stdout.readline())
            got[a["id"]] = a["result"]
    p.stdin.close()
    return got, p.wait(20)


(short, left), (full, _) = talk("TesaWorks: test"), talk("")
strip = lambda ts: [(t["name"], t["description"], t["inputSchema"]) for t in ts["tools"]]
check("both offer the same tools", strip(short[2]) == strip(full[2]))
check("and answer a call alike", [c["text"] for c in short[3]["content"]] == [c["text"] for c in full[3]["content"]])
check("Turkish goes through whole", "ğüş" in short[3]["content"][0]["text"], short[3])
check("it ends when the client closes the pipe", left == 0, left)

print(f"\n{sum(results)}/{len(results)} passed")
sys.exit(0 if all(results) else 1)

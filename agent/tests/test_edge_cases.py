"""Edge cases met in real use. No window, mouse or keyboard is touched.

Run:  python agent/tests/test_edge_cases.py
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

os.environ["AGI_AGENT_STICKY_ABORT"] = "1"
os.environ["AGI_AGENT_OWNER"] = "TesaWorks: Türkçe panel"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import mcp_bridge                                          # noqa: E402
import tools_sdk                                           # noqa: E402
from core import act, actuator, grounding, locator         # noqa: E402
from core.locator import Element, ResolveResult            # noqa: E402
from core.schema import Action, Locator, LocatorType, Step # noqa: E402

results: list[tuple[str, bool]] = []


def check(name: str, ok: bool) -> None:
    results.append((name, bool(ok)))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}", flush=True)


clicked: list[str] = []
looks = {"n": 0, "changes": True}
CLASS = {"name": "Chrome_WidgetWin_1"}
locator.window_class = lambda h: CLASS["name"]
locator.window_rect = lambda h: (0, 0, 2880, 1800)
locator.invalidate_cache = lambda h=None: None
real_try_invoke = actuator._try_invoke
actuator.is_foreground = lambda h: True
actuator.click_injected = lambda x, y, button="left": clicked.append(button) or True


def observe(cand, rect, hwnd):
    looks["n"] += 1
    return {"fg": 1, "focus": looks["n"] if looks["changes"] else 0,
            "state": None, "thumb": b""}


grounding._observe = observe


def step(el: Element, action=Action.CLICK, invoke=False):
    clicked.clear()
    looks["n"] = 0
    actuator._try_invoke = lambda e: (invoke, "invoke")
    locator.resolve = lambda locs, scope=None, order=None: ResolveResult(
        element=el, locator_index=0, tried=[(0, "uia:name_type", True, 0.0)])
    s = Step(action=action, intent="t",
             locators=[Locator(LocatorType.UIA_NAME_TYPE, {"name": el.name})])
    return act.do_step(s, 7)


print("\n1. the browser's own close button")
corner = Element(rect=(2790, 0, 2880, 80), name="Kapat", hwnd=7)
tab = Element(rect=(500, 10, 540, 50), name="Close", automation_id="view_4", hwnd=7)
popup = Element(rect=(1900, 500, 1950, 550), name="Kapat", automation_id="modal-close", hwnd=7)
for label, el in (("window corner", corner), ("tab", tab)):
    r = step(el)
    check(f"refuses the {label} button and says what to do",
          not r.ok and not clicked and "escape" in r.error)
check("still closes a popup on the page", step(popup).ok and clicked == ["left"])
check("other names are not affected", step(Element(rect=corner.rect, name="Menu", hwnd=7)).ok)
CLASS["name"] = "Notepad"
check("ordinary programs are not affected", step(corner).ok)
CLASS["name"] = "Chrome_WidgetWin_1"

print("\n2. a click that did nothing")
target = Element(rect=(100, 100, 200, 140), name="Sohbet", hwnd=7)
looks["changes"] = True
check("a click with an effect is not doubted", step(target).visible is True)
looks["changes"] = False
r = step(target)
check("a click without any effect is reported", r.ok and r.visible is False)
check("and it was clicked once, never again", clicked == ["left"])
r = step(target, invoke=True)
check("no time is spent looking when no mouse was needed",
      r.ok and r.visible is None and looks["n"] == 0)
act.click_element = lambda **kw: step(target)
said = asyncio.run(tools_sdk._TOOLS_BY_NAME["click"].handler(
    {"name": "Sohbet", "window": "WhatsApp"})) if hasattr(tools_sdk, "_TOOLS_BY_NAME") else \
    asyncio.run(mcp_bridge._TOOLS["click"].handler({"name": "Sohbet", "window": "WhatsApp"}))
check("the agent is told", "NOTHING visibly changed" in said["content"][0]["text"])

print("\n3. ESC+ESC when several agents share the desktop")


class Aborted:
    aborted = True


mcp_bridge._arbiter, mcp_bridge._started = Aborted(), True
check("control does not come back by itself",
      "ESC+ESC" in (mcp_bridge._ensure_control() or "")
      and "ESC+ESC" in (mcp_bridge._ensure_control() or ""))
check("the overlay names the panel", mcp_bridge._OWNER == "TesaWorks: Türkçe panel")
mcp_bridge._arbiter = None

print("\n4. the first screenshot, when the client sends nothing else")
# Loading numpy used to wait for the client's NEXT message: 60 s of nothing.
import json, subprocess, threading, time                     # noqa: E401,E402
bridge = Path(__file__).resolve().parents[1] / "mcp_bridge.py"
p = subprocess.Popen([sys.executable, str(bridge)], stdin=subprocess.PIPE,
                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                     text=True, encoding="utf-8")
answers: dict = {}


def listen():
    for line in p.stdout:
        m = json.loads(line)
        answers[m.get("id")] = m


threading.Thread(target=listen, daemon=True).start()


def ask(i, method, params, limit):
    p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": i, "method": method, "params": params}) + "\n")
    p.stdin.flush()
    end = time.time() + limit
    while time.time() < end and i not in answers:
        time.sleep(0.05)
    return i in answers


ask(1, "initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                      "clientInfo": {"name": "test", "version": "1"}}, 30)
p.stdin.write('{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
check("it is answered without a nudge",
      ask(2, "tools/call", {"name": "screenshot", "arguments": {"window": ""}}, 15))
p.kill()

print("\n5. a button that opens a dialog")


class Pattern:
    def __init__(self, error):
        self.error = error

    def Invoke(self, waitTime=None):
        pressed.append("invoke")
        raise self.error

    Toggle = Select = Expand = Invoke


class Button:
    ControlTypeName, NativeWindowHandle, ClassName = "ButtonControl", 0, ""

    def __init__(self, error):
        self.GetInvokePattern = self.GetTogglePattern = lambda: Pattern(error)
        self.GetSelectionItemPattern = self.GetExpandCollapsePattern = lambda: Pattern(error)
        self.GetLegacyIAccessiblePattern = lambda: None


pressed: list = []
ok, how = real_try_invoke(Element(rect=(0, 0, 9, 9), control=Button(OSError(actuator.UIA_E_TIMEOUT, ""))))
check("a program that does not reply was pressed once, and the agent is told",
      ok and pressed == ["invoke"] and "dialog" in how)
pressed.clear()
ok, _ = real_try_invoke(Element(rect=(0, 0, 9, 9), control=Button(OSError(5, ""))))
check("any other failure still tries the next way", not ok and len(pressed) == 4)
from core import locator                                      # noqa: E402
client = locator.auto.uiautomation._AutomationClient.instance().IUIAutomation
check("no question to a program waits for ever",
      getattr(client, "TransactionTimeout", 0) == locator.UIA_ANSWER_MS)

bad = [n for n, ok in results if not ok]
print(f"\n{len(results) - len(bad)}/{len(results)} passed")
sys.exit(1 if bad else 0)

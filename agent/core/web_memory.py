"""Web tasks that worked before, so the same kind of job goes faster next time.

What is kept is the list of steps that worked and the words of that task.
Nothing is kept as "the value to use": for a new task a small model compares
the two tasks and says which steps need something else. A saved script with a
city baked into it once opened the wrong trip six times in a row and called
each of them done; here the end of every repeat is looked at by the planner,
which sees the new task and the page, and carries on when it is not right.

Passwords and card numbers are never written down, neither in the steps nor
in the words of the task.
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import re
import threading
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from . import jev
from .page_actions import CARD, fold, words

SECRET = "(secret)"
MOST = 200
#: What has to be known about a control to find it again.
ABOUT = ("tag", "role", "type", "name", "group", "testid", "context", "hint", "x", "y")
#: How sure the decider has to be that it is the same kind of job.
SURE = 0.6

ASK = """A person's task was done on a website before, and the steps that worked were kept. Now there is a new task. Say what has to be different.

EARLIER TASK: {old}

ITS STEPS:
{steps}

NEW TASK: {new}

TODAY: {today}

Answer with ONE JSON object and nothing else: {{"same": true, "change": {{"<step number>": "<new value>"}}}}
- "same" is false only when these steps cannot do the new task: it is another kind of job, it asks for more than they do, or it leaves out a value they need. Then give {{"same": false, "why": "<short>"}}. Other values, more or fewer choices and another language are still the same kind of job, also when every value is different.
- "change" holds only the steps that need something else. For a "set" step write the new value, in the same form as the old one (dates as YYYY-MM-DD). For a "click" step write the name of the other control. For an "open" step write the new address.
- Write "?" for a step that depends on what the page shows then, such as the cheapest result or a name you cannot know.
- Write "" for a step the new task does not need, such as a choice it does not make. Never for the button that sends or ends the form.
- A value marked {secret} has to come from the new task. Never guess a value the new task does not give."""


def host(url: str) -> str:
    return (urlparse(url or "").hostname or "").removeprefix("www.")


def describe(step: dict) -> str:
    """A step as one line, for the model that compares two tasks."""
    for key in ("set", "click", "hover", "drag"):
        if key in step:
            e = step[key]
            name = e if isinstance(e, str) else e.get("name") or e.get("hint") or e.get("testid") or "(no name)"
            where = "" if isinstance(e, str) else " ".join(
                f"in {e[k][:80]!r}" for k in ("group", "context") if e.get(k))
            to = step.get("to")
            to = to.get("name", "") if isinstance(to, dict) else to
            return f"{key} {name[:80]!r} {where}".rstrip() + (f" = {to!r}" if "to" in step else "")
    key = next(iter(step))
    return f"{key} {step[key]!r}"


class Memory:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()

    def rows(self) -> list[dict]:
        try:
            got = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        return [r for r in got if isinstance(r, dict) and r.get("steps") and r.get("task")] if isinstance(got, list) else []

    def _write(self, rows: list[dict]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        part = self.path.with_suffix(f".{os.getpid()}.part")
        part.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(part, self.path)

    # -- keeping ---------------------------------------------------------
    def keep(self, task: str, url: str, steps: list[dict], instead: dict | None = None) -> bool:
        """Remember steps that finished a task. `instead` is the row they replace."""
        out, hidden = [], []
        for s in steps:
            s = dict(s)
            for key in ("set", "click", "hover", "drag", "to"):
                if isinstance(s.get(key), dict):
                    s[key] = {k: s[key].get(k, "") for k in ABOUT}
            e = s.get("set")
            if isinstance(e, dict) and (e["type"] == "password" or CARD.search(fold(f"{e['name']} {e['hint']} {e['testid']}"))):
                hidden.append(str(s.get("to", "")))
                s["to"] = SECRET
            out.append(s)
        said = task
        for h in sorted({h for h in hidden if h}, key=len, reverse=True):
            said = said.replace(h, SECRET)
            out = json.loads(json.dumps(out, ensure_ascii=False).replace(json.dumps(h, ensure_ascii=False)[1:-1], SECRET))
        if not any(k in s for s in out for k in ("set", "click", "open")):
            return False                                 # nothing worth repeating
        row = {"task": said[:3000], "url": url, "steps": out, "when": _dt.date.today().isoformat(), "used": 0}
        with self._lock:
            rows = self.rows()
            rows = [r for r in rows if not (instead and r["task"] == instead["task"] and r["url"] == instead["url"])]
            rows = [r for r in rows if not (r["task"] == row["task"] and r["url"] == row["url"])]
            self._write(([row] + rows)[:MOST])
        return True

    def drop(self, row: dict) -> None:
        with self._lock:
            self._write([r for r in self.rows() if not (r["task"] == row["task"] and r["url"] == row["url"])])

    # -- finding ---------------------------------------------------------
    def near(self, url: str) -> list[dict]:
        """Rows for this site, or all of them when no site was named."""
        at = host(url)
        return [r for r in self.rows() if not at or host(r["url"]) == at][:60]

    def find(self, task: str, url: str, client: jev.Client | None) -> dict | None:
        """The earlier task of the same kind, or None."""
        rows = self.near(url)
        if not rows:
            return None
        if client is None or client.offline:
            # Without the decider only nearly the same words count.
            mine = set(words(task))
            best = max(rows, key=lambda r: len(mine & set(words(r["task"]))))
            both = set(words(best["task"]))
            return best if len(mine & both) >= 0.75 * max(len(mine | both), 1) else None
        names = {str(n): f"{host(r['url'])}: {r['task'][:300]}" for n, r in enumerate(rows)}
        names["none"] = "None of these is the same kind of job"
        try:
            d = client.ask({"task": task[:1500]}, {"which": jev.Choice(
                instructions="Which earlier task is the same kind of job as `task`, on the same kind of page? "
                             "Names, dates, numbers and texts may be different, and so may the language.",
                criteria=names)})
        except jev.JevError:
            return None
        a = d.answers.get("which")
        if not d.real or not isinstance(a, jev.ChoiceAnswer) or a.choice == "none" or a.confidence < SURE:
            return None
        return rows[int(a.choice)]

    # -- using -----------------------------------------------------------
    @staticmethod
    def fill(row: dict, task: str, quick: Callable[[str, Any], str]) -> list[dict] | None:
        """The kept steps with the values of the new task, or None when they do
        not fit. A step that has to see the page first ends the list with a look."""
        if row["task"] == task and SECRET not in json.dumps(row["steps"]):
            return [*row["steps"], {"look": "check the result"}]
        reply = quick(ASK.format(old=row["task"], new=task, secret=SECRET, today=_dt.date.today().strftime("%Y-%m-%d, %A"),
                                 steps="\n".join(f"{n}. {describe(s)}" for n, s in enumerate(row["steps"]))), None)
        m = re.search(r"\{.*\}", reply or "", re.S)
        try:
            got = json.loads(m.group(0)) if m else {}
        except json.JSONDecodeError:
            return None
        change = got.get("change") or {}
        if got.get("same") is not True or not isinstance(change, dict):
            return None
        out: list[dict] = []
        for n, s in enumerate(row["steps"]):
            s, new = dict(s), change.get(str(n))
            if new is None:
                if s.get("to") == SECRET:
                    return None                          # the new task did not say it
            elif str(new) == "?":
                break
            elif str(new) == "":
                if n == len(row["steps"]) - 1 and "click" in s:
                    break                                # the button all of it was for: not without a look
                continue
            elif "set" in s:
                s["to"] = str(new)
            else:
                key = next(iter(s))
                s[key] = str(new)
            if s.get("to") == SECRET or any(v == SECRET for v in s.values()):
                return None
            out.append(s)
        return [*out, {"look": "check the result"}] if out else None

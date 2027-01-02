"""AGI Agent — the standalone application.

One process, one window, no server:

    +-----------------------------------------+
    |  native window (pywebview)              |
    |    task box, live progress, settings    |
    +-----------------------------------------+
                    |  direct python calls
    +-----------------------------------------+
    |  Claude Agent SDK  (the brain)          |
    |    in-process tools (no MCP subprocess) |
    +-----------------------------------------+
    |  engine: desktop control + browser      |
    +-----------------------------------------+

You type a task. Claude decides the steps and drives the machine through the
tested engine. Saved jobs are an accelerator for repeated work, not the point.

Run:  python agent/app.py
"""

from __future__ import annotations

import asyncio
import json
import re
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import webview
from claude_agent_sdk import (AssistantMessage, ClaudeAgentOptions, ResultMessage,
                              TextBlock, ThinkingBlock, ToolResultBlock,
                              ToolUseBlock, UserMessage, query)

# Before anything can spawn a child. A windowed build has no console, so
# Windows gives every console child a NEW visible window — the Claude CLI on
# each task, PowerShell, the browser driver. This silences all of them, and is
# a no-op when a console is present, so running from a terminal is unchanged.
from core import noconsole
noconsole.install()

import tools_sdk
from core import channel as chan
from core import grounding
from core import paths
from core import proxy
from core.arbiter import Arbiter
from core.browser import browser
from core import machine_profile
from core.machine_profile import load_profile
from core.schedule import scheduler
from core.secrets import vault, VaultError
from core.store import Store
from core.watchdog import watchdog

#: The window title — and therefore what the window is found by when a task
#: needs to raise it, what the arbiter names as the owner of the machine, and
#: what a recording filters out as "the user reaching for the app itself".
#: core/induce.py carries the same string in CHROME_TITLES; keep them equal.
APP_TITLE = "AGI Agent"

#: Shipped inside the build (see build_exe.py), next to the UI.
ICON = paths.resource("assets", "icon.ico")

SETTINGS_FILE = paths.data("settings.json")
DEFAULTS = {
    "automation_level": "auto",         # supervised | auto
    "model": "",                        # blank = whatever Claude Code is set to
    #: Reasoning effort for every Claude call the app makes (the agent, the
    #: observe/rescue rounds, the Claude decider): low, medium, high or
    #: xhigh. Blank = each route's own default - measured 2026-10-17 that
    #: was the person's Claude Code setting (xhigh) for Opus CLI calls,
    #: medium for Haiku CLI calls and for the SDK agent.
    "effort": "",
    # Used only if the main model cannot serve the request (overloaded, or the
    # account is out of capacity for it). Blank = no fallback, the task fails.
    "fallback_model": "",
    # "anthropic" (direct), "openrouter", or "custom" — any endpoint that
    # speaks the Anthropic wire format, which is what makes a LOCAL model
    # possible (via a translating proxy). See _provider_env.
    "provider": "anthropic",
    # Only for provider=custom, e.g. http://localhost:4000 for a LiteLLM proxy
    # in front of Ollama. Must serve /v1/messages, not OpenAI's endpoint.
    "base_url": "",
    # Cap on output tokens per reply. 0 = leave the CLI's own default (64000).
    # This matters on pay-as-you-go providers: OpenRouter reserves credit for
    # the FULL max_tokens up front, so a large default is refused outright on
    # a small balance ("requires more credits, or fewer max_tokens").
    "max_output_tokens": 0,
    # What each screenshot costs the model, as a visual-token budget: low
    # ~1000, standard ~1600, high ~4800 (the most a Claude 4.7+ model takes).
    # Never affects where a click lands — see tools_sdk.screenshot.
    "screenshot_detail": "standard",
    "watchdog_minutes": 60,
    "stall_minutes": 10,
    "browser_headless": True,
    "max_turns": 0,                     # 0 = no cap; a long task is not a stuck one
    # -- the script engine: Jev first, Claude second, the person third ----
    # Before any Claude turn, Jev checks the saved scripts for one that does
    # this task (core/engine.py). Off = every task goes straight to Claude.
    "scripts_first": True,
    # Which service answers Jev's decisions. Its key lives in the vault;
    # openrouter shares the key the Claude-via-OpenRouter option uses.
    "jev_backend": "openrouter",
    # Which decision model that service runs. Empty = the service's own Jev.
    # "cloudflare/clef" is the open-source, Jev-compatible model (measured
    # 2026-10-19: every answer right on a 10-case bench, ~100 ms slower);
    # "cloudflare/clef-flash" is cheaper but too unsure for the gates.
    "jev_model": "",
    # How sure Jev must be that a saved script IS the task before running it.
    "jev_min_confidence": 0.6,
    # A stuck script step goes to Claude (with a screenshot) this many times
    # before the full Claude agent takes the rest of the task over.
    "rescue_tries": 2,
    "rescue_model": "opus",
    # A task marked "Repeat task" that no saved script fits gets one, so
    # the same task next time needs no Claude at all. One-off tasks never do.
    "author_scripts": True,
    # When that script is made: "after" - the agent does the task, then
    # saves the steps that worked, every name checked against what its
    # tools reported; "before" - Claude writes it blind before the run
    # (the older way: half of those got stuck on 2026-10-16).
    "author_when": "after",
    # -- stuck vs waiting ---------------------------------------------------
    # A step whose window has not moved at all for this long after an
    # action is stuck (the rescue starts early instead of at its timeout).
    "no_change_seconds": 10,
    # A window that IS still moving (spinner, busy cursor) may overrun a
    # step's timeout by this much before it counts as stuck.
    "busy_grace_seconds": 30,
    # Waiting for YOU (a chat reply, an approval) is not stuck: remind
    # after this long, pause the task after the second.
    "remind_after_minutes": 5,
    "wait_limit_minutes": 60,
    # Who makes the quick decisions - which saved script fits a task, which
    # product to pick: "jev" (~0.4 s, a fraction of a cent) or "claude"
    # (decider_model; seconds, far dearer, no Jev key needed).
    "decider": "jev",
    "decider_model": "claude-opus-5-5",
    # How the engine's own Claude calls (rescues, writing scripts, Claude
    # decisions) are made: "cli" through `claude -p` and the Claude login
    # (the default: no paid key is ever picked up by accident), or "api"
    # straight to the model (an Anthropic key, or the OpenRouter key;
    # seconds, cents), which falls back to the CLI when it has no key or a
    # call fails. The full agent that takes a task over always uses the CLI.
    "claude_transport": "cli",
    "planning_engine": "claude",
    "codex_model": "",
    # Claude writes a new script with this model.
    "author_model": "opus",
    # Pulling a task's details (a song, a text) into a script's parameters:
    # a small model over the OpenRouter key (~1 s); the CLI model if none.
    "param_model": "haiku",
    "quick_model": "anthropic/claude-haiku-4.5",
    # Write EVERYTHING a task does to logs/tasks/<time>_<task>/: every
    # feed line, agent message, tool call and result, model prompt and
    # reply, question and answer, and every screenshot shown to a model.
    "log_everything": False,
    # A click whose target no locator can name may go to a small LOCAL
    # vision model that points at it on a picture of the window
    # (core/grounding.py). Off by default: it is right 20–55% of the time
    # on hard pages. Keys: enabled, url (loopback only), timeout_s,
    # min_confidence (null = no gate), require_inside_window, dry_run.
    "vision_grounding": dict(grounding.DEFAULTS),
    "settings_version": 2,
}

#: What each setting may hold. `update_settings` refuses anything else, so
#: an instant-save control, a stale window or a hand-edited file cannot put a
#: negative timeout or a typo'd provider into the running app.
#:   ("bool",) ("int", lo, hi) ("float", lo, hi) ("choice", [...]) ("str", maxlen)
SETTINGS_SCHEMA: dict[str, tuple] = {
    "automation_level": ("choice", ["supervised", "auto"]),
    "model": ("str", 120), "fallback_model": ("str", 120),
    "effort": ("choice", ["", "low", "medium", "high", "xhigh"]),
    "provider": ("choice", ["anthropic", "openrouter", "gemini", "custom"]),
    "base_url": ("str", 300),
    "max_output_tokens": ("int", 0, 128000),
    "screenshot_detail": ("choice", ["low", "standard", "high"]),
    "watchdog_minutes": ("int", 1, 600), "stall_minutes": ("int", 1, 240),
    "browser_headless": ("bool",), "max_turns": ("int", 0, 2000),
    "scripts_first": ("bool",), "author_scripts": ("bool",),
    "author_when": ("choice", ["after", "before"]),
    "jev_backend": ("choice", ["openrouter", "typesafe", "cloudflare"]),
    "jev_model": ("str", 120),
    "jev_min_confidence": ("float", 0.3, 0.99),
    "rescue_tries": ("int", 0, 5), "rescue_model": ("str", 120),
    "decider": ("choice", ["jev", "claude"]), "decider_model": ("str", 120),
    "claude_transport": ("choice", ["api", "cli"]),
    "planning_engine": ("choice", ["claude", "codex"]),
    "codex_model": ("choice", ["", "gpt-6-luna", "gpt-6-sol", "gpt-6-astra",
                               "gpt-5.6-luna", "gpt-5.6-sol", "gpt-5.6-terra", "gpt-5.5"]),
    "author_model": ("str", 120), "param_model": ("str", 120),
    "quick_model": ("str", 120), "log_everything": ("bool",),
    "no_change_seconds": ("float", 3, 120),
    "busy_grace_seconds": ("float", 0, 300),
    "remind_after_minutes": ("float", 0.5, 1440),
    "wait_limit_minutes": ("float", 1, 1440),
    "vision_grounding": ("block", grounding.clean_settings),
}


def _clean_value(key: str, value):
    """(ok, cleaned value or reason) for one setting."""
    spec = SETTINGS_SCHEMA.get(key)
    if spec is None:
        return False, f"unknown setting {key!r}"
    kind = spec[0]
    try:
        if kind == "bool":
            if isinstance(value, str):
                return True, value.strip().lower() in ("1", "true", "yes", "on")
            return True, bool(value)
        if kind in ("int", "float"):
            v = float(value)
            if v != v:                           # NaN
                raise ValueError
            v = min(max(v, spec[1]), spec[2])    # clamp, never refuse a typo
            return True, int(round(v)) if kind == "int" else round(v, 3)
        if kind == "choice":
            v = str(value)
            return (True, v) if v in spec[1] else (False, f"{key} must be one "
                                                   f"of {spec[1]}")
        if kind == "block":                      # a nested dict, own cleaner
            return True, spec[1](value)
        v = str(value if value is not None else "").strip()
        return True, v[:spec[1]]
    except (TypeError, ValueError):
        return False, f"{key}: {value!r} is not a {kind}"


def _migrate(s: dict) -> dict:
    """Bring an older settings file up to date - once, and in place."""
    # Older versions accepted display names and passed them straight to the CLI.
    model = str(s.get("codex_model") or "").strip()
    aliases = {"luna": "gpt-6-luna", "sol": "gpt-6-sol", "astra": "gpt-6-astra"}
    normalized = aliases.get(model.lower(), model.lower())
    if normalized != s.get("codex_model", ""):
        s["codex_model"] = normalized
        try:
            save_settings(s)
        except Exception:
            pass
    if int(s.get("settings_version") or 1) >= 2:
        return s
    for k in SETTINGS_SCHEMA:
        if k in s:
            ok, v = _clean_value(k, s[k])
            s[k] = v if ok else DEFAULTS.get(k)
    s["settings_version"] = 2
    try:
        save_settings(s)
    except Exception:
        pass
    return s


def load_settings() -> dict:
    s = dict(DEFAULTS)
    saved = {}
    if SETTINGS_FILE.exists():
        try:
            saved = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        except Exception:
            # Keep the broken file for the person to look at, rather than
            # silently overwrite what they had with defaults on next save.
            try:
                SETTINGS_FILE.replace(SETTINGS_FILE.with_suffix(".broken.json"))
            except Exception:
                pass
    s.update(saved)
    if "settings_version" not in saved:
        s["settings_version"] = 1 if saved else 2
    return _migrate(s)


def save_settings(s: dict) -> None:
    SETTINGS_FILE.write_text(json.dumps(s, indent=2), encoding="utf-8")


def model_label(settings: dict) -> str:
    """'Operator: Claude Opus 5.5' - what the screen overlay shows while a
    task runs: the model that is driving, not the name of the harness."""
    if (settings.get("planning_engine") or "claude") == "codex":
        return f"Operator: Codex {settings.get('codex_model') or ''}".rstrip()
    raw = (settings.get("model") or "").strip()
    if not raw:
        return "Operator: Claude (default model)"
    parts = raw.replace("_", "-").split("-")
    words, nums = [], []
    for p in parts:
        (nums if p.isdigit() else words).append(p)
    name = " ".join(w.capitalize() for w in words)      # claude-opus -> Claude Opus
    if not name.lower().startswith("claude"):
        name = "Claude " + name
    return f"Operator: {name}" + (f" {'.'.join(nums)}" if nums else "")


def _can_change(name: str) -> str:
    """' Can change next time: origin (departure city), …' for a script
    just learned - the person should see at once what the saved task
    takes as given and what they may ask differently."""
    try:
        from core import pipeline_bridge as bridge
        from script.schema import describe_params
        sc = bridge.library(fresh=True).local().get(name)
        line = describe_params(sc) if sc is not None else ""
    except Exception:
        return ""
    return (f" Can change next time: {line}." if line
            else " Nothing in it changes between runs.")


def _blank_usage() -> dict:
    return {"input": 0, "output": 0, "cache_read": 0, "cache_creation": 0,
            "turns": 0, "cost": 0.0, "model": "", "models": {}}


#: List price per million tokens, as (input, output). A task is not billed at
#: one rate: output costs 5x input, a cache read a tenth of it, a cache write a
#: quarter above it. This file used to average all four into a single learned
#: number, which priced every task by the shape of the LAST one — and an
#: agent's shape swings hard between a three-turn answer and a sixty-turn
#: browser run that re-reads a cached prefix at every step.
#:
#: Images need no line of their own. The API turns a picture into visual tokens
#: (ceil(w/28) * ceil(h/28)) and bills them as ordinary input, so a screenshot
#: is already inside the input count — dense, but not separately priced.
PRICES = {
    "claude-fable-5-1":  (10.0, 50.0),
    "claude-mythos-5-1": (10.0, 50.0),
    "claude-fable-5":    (10.0, 50.0),
    "claude-opus-5":     (5.0, 25.0),
    "claude-opus-4-8":   (5.0, 25.0),
    "claude-opus-4-7":   (5.0, 25.0),
    "claude-opus-4-6":   (5.0, 25.0),
    "claude-sonnet-5":   (2.0, 10.0),
    "claude-sonnet-4-6": (3.0, 15.0),
    "claude-haiku-4-5":  (1.0, 5.0),
    # Gemini, from ai.google.dev/gemini-api/docs/pricing, read 16 Sept 2026.
    # The 3.6-3.8 Flash figures are the promotional rate to 31 Dec 2026 and
    # double after it; the Pro tiers cost more than shown on prompts over
    # 200k. Their cache-read price is a tenth of input, like Claude's; a cache
    # WRITE on Gemini is billed as storage per hour instead, so the 1.25x
    # below slightly overstates the little of it the proxy ever reports.
    "gemini-3.8-flash":       (0.75, 3.75),
    "gemini-3.7-flash":       (0.75, 3.75),
    "gemini-3.6-flash":       (0.75, 3.75),
    "gemini-3.5-flash":       (1.50, 9.00),
    "gemini-3.5-flash-lite":  (0.30, 2.50),
    "gemini-3.1-flash-lite":  (0.25, 1.50),
    "gemini-3.1-pro-preview": (2.00, 12.00),
    "gemini-3-flash-preview": (0.50, 3.00),
    "gemini-2.5-pro":         (1.25, 10.00),
    "gemini-2.5-flash":       (0.30, 2.50),
    "gemini-2.5-flash-lite":  (0.10, 0.40),
}

#: Multipliers on the input price. Cache writes are quoted at the five-minute
#: TTL; a one-hour write costs 2.0x, and the SDK does not report which it made,
#: so the cheaper and far more common figure is the honest default.
CACHE_WRITE_MULT = 1.25
CACHE_READ_MULT = 0.1
#: ...except on the 5.1 pair, where a cache read is a fortieth of input.
CACHE_READ_MULT_5_1 = 0.025
#: Every Claude row above prices output at exactly 5x input; that ratio is
#: what the unpriced-model fallback below assumes. (Gemini's varies, 4-8x,
#: which is one more reason its rows are in the table rather than learned.)
OUTPUT_MULT = 5.0


def _price_key(model: str) -> str:
    """The table key for whatever the provider called itself.

    A proxy prefixes its vendor ("anthropic/claude-opus-5") and a pinned build
    suffixes a date ("claude-opus-5-20260401"); both are the same price.
    """
    m = (model or "").strip().lower().rsplit("/", 1)[-1]
    return re.sub(r"[-@]\d{6,8}$", "", m)


def unit_prices(model: str):
    """Dollars per token as (input, output, cache read, cache write), or None
    for a model the table does not know — a local one behind a proxy, say."""
    key = _price_key(model)
    row = PRICES.get(key)
    if not row:
        return None
    inp, out = row[0] / 1e6, row[1] / 1e6
    read = CACHE_READ_MULT_5_1 if key.endswith("-5-1") else CACHE_READ_MULT
    return inp, out, inp * read, inp * CACHE_WRITE_MULT


def cost_of(u: dict) -> float | None:
    """What this usage costs at list price, or None for an unpriced model."""
    p = unit_prices(u.get("model") or "")
    if not p:
        return None
    inp, out, read, write = p
    return (u["input"] * inp + u["output"] * out
            + u["cache_read"] * read + u["cache_creation"] * write)


#: For models the table cannot price, keep the old self-calibrating trick — but
#: calibrate the right thing. Weighting each class by its ratio to input
#: collapses a task to "input tokens equivalent", and THAT divides into a
#: reported cost to give a rate which holds whatever the next task's mix is.
RATES_FILE = paths.data("token_rates.json")


def _weighted_tokens(u: dict) -> float:
    return (u["input"] + u["output"] * OUTPUT_MULT
            + u["cache_read"] * CACHE_READ_MULT
            + u["cache_creation"] * CACHE_WRITE_MULT)


def load_rates() -> dict:
    try:
        return json.loads(RATES_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def learn_rate(model: str, weighted: float, cost: float) -> None:
    if not model or weighted <= 0 or cost <= 0:
        return
    rates = load_rates()
    rate = cost / weighted
    # Smooth against the last figure so one odd task cannot skew the estimate.
    key = _price_key(model)
    prev = rates.get(key)
    rates[key] = rate if not prev else (prev * 0.7 + rate * 0.3)
    try:
        RATES_FILE.write_text(json.dumps(rates, indent=2), encoding="utf-8")
    except Exception:
        pass


def _usage_total(u: dict) -> int:
    return int(u["input"] + u["output"] + u["cache_read"] + u["cache_creation"])


def _fmt_tokens(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}k"
    return str(int(n))


#: Where the OpenRouter key lives — in the DPAPI vault with every other
#: credential, never in settings.json, which is plain text on disk.
OPENROUTER_KEY = "openrouter-api-key"
OPENROUTER_URL = "https://openrouter.ai/api"
#: The Gemini key, same vault. It reaches the model by being placed in the
#: environment of the LiteLLM proxy the app starts (core/proxy.py) — the
#: proxy's config reads os.environ/GEMINI_API_KEY.
GEMINI_KEY = "gemini-api-key"
ANTHROPIC_KEY = "anthropic-api-key"       # core/claude_api reads it


def _has_secret(name: str) -> bool:
    try:
        return vault.has(name)
    except Exception:
        return False


#: Where the app's own LiteLLM listens when nothing else is configured.
DEFAULT_PROXY_URL = "http://localhost:4000"


def _endpoint_url(settings: dict) -> str:
    """The custom endpoint in use, or '' when the provider has none.

    Gemini is reached through the local proxy too; the only differences from
    'custom' are that the URL defaults and the picker shows Gemini alone.
    """
    provider = settings.get("provider") or "anthropic"
    url = (settings.get("base_url") or "").strip().rstrip("/")
    if provider == "gemini":
        return url or DEFAULT_PROXY_URL
    if provider == "custom":
        return url
    return ""


def web_quick(settings: dict):
    """The small model for a web task that was done before: it says which
    values are different and looks at the end. Only where Haiku is sure to
    exist; otherwise the planner does both."""
    from core import ledger, tasklog
    from core.drive import claude_planner
    if settings.get("planning_engine") == "codex" or (settings.get("provider") or "anthropic") != "anthropic":
        return None
    return claude_planner(
        "haiku", "low", env=_provider_env(settings),
        on_cost=lambda s, usd: ledger.record("web", s, usd, "web task, again"),
        cwd=str(paths.data("workspace", ".keep").parent),
        on_log=lambda prompt, reply, s, usd: tasklog.model("claude haiku", "web task", prompt, reply, s, usd))


def web_planner(settings: dict):
    """Who writes the steps of a web task: Claude, or Codex when the person
    plans with Codex. Sonnet at low effort finished the same real tasks as
    dearer settings do, in a few seconds per page."""
    from core import ledger, tasklog
    from core.drive import claude_planner, codex_planner
    spent = lambda s, usd: ledger.record("web", s, usd, "web task")      # noqa: E731
    if settings.get("planning_engine") == "codex":
        return codex_planner()
    return claude_planner(
        "sonnet", "low", env=_provider_env(settings), on_cost=spent,
        cwd=str(paths.data("workspace", ".keep").parent),
        on_log=lambda prompt, reply, s, usd: tasklog.model("claude sonnet", "web task", prompt, reply, s, usd))


def _provider_env(settings: dict) -> dict:
    """Environment that points the CLI at whichever provider is configured.

    Claude Code will talk to anything that speaks the Anthropic wire format,
    so OpenRouter needs only a base URL and its own key. ANTHROPIC_API_KEY is
    deliberately blanked: left set, the CLI falls back to authenticating
    against Anthropic directly and the two credentials conflict.

    Nothing is returned for the default provider, so the normal path is
    exactly as it was.
    """
    env = {}
    try:
        cap = int(settings.get("max_output_tokens") or 0)
    except (TypeError, ValueError):
        cap = 0
    if cap > 0:
        env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] = str(cap)
    provider = settings.get("provider") or "anthropic"

    if provider in ("custom", "gemini"):
        url = _endpoint_url(settings)
        if not url:
            return env                  # nothing configured: stay on Anthropic
        # "localhost" is a trap here: the CLI is Node, which resolves it to
        # IPv6 ::1 first, while most local proxies (LiteLLM, Ollama) bind only
        # 0.0.0.0 — IPv4. The result is a flat "Connection refused" against a
        # server that is plainly running. Pin it to IPv4.
        url = url.replace("://localhost:", "://127.0.0.1:")
        # A local proxy usually wants no credential, but send one if saved so
        # the same path works for an authenticated gateway.
        try:
            key = vault.get(OPENROUTER_KEY)
        except Exception:
            key = ""
        env.update({"ANTHROPIC_BASE_URL": url,
                    "ANTHROPIC_AUTH_TOKEN": key or "local",
                    "ANTHROPIC_API_KEY": ""})
        return env

    if provider != "openrouter":
        return env
    try:
        key = vault.get(OPENROUTER_KEY)
    except Exception:
        return env                      # no key saved: stay on Anthropic
    if not key:
        return env
    env.update({"ANTHROPIC_BASE_URL": OPENROUTER_URL,
                "ANTHROPIC_AUTH_TOKEN": key,
                "ANTHROPIC_API_KEY": ""})
    return env


#: Tools that touch the machine — mouse, keyboard, screenshots, the UI tree.
#: The border goes RED while one of these runs.
_TOUCH_TOOLS = {
    "click", "type_text", "press_key", "do_steps", "mouse_path",
    "focus_window", "open_app", "screenshot", "find_controls", "read_labels",
    "list_windows", "sample_colors", "trace_edges", "copy_to_clipboard",
    "use_credential", "record_job", "script",
}
#: Tools that wait on a person. ORANGE.
_WAIT_TOOLS = {"ask_user", "wait_for_reply"}


def explain_provider_error(text: str) -> str:
    """Turn a raw provider error into something the user can act on, or ''.

    The SDK reports these as 'Claude Code returned an error result: success',
    which tells nobody anything. The useful part is in the message body.
    """
    t = (text or "").lower()
    if "402" in t or "requires more credits" in t:
        return ("OpenRouter refused the request on credit, not on anything "
                "wrong with the task. It reserves credit for the WHOLE output "
                "allowance up front, and Claude Code asks for 64000 tokens by "
                "default. Either add credit at "
                "https://openrouter.ai/settings/credits, or set Settings → "
                "'Longest reply' to something small (2000 is plenty for this "
                "app, which sends many short messages rather than a few long "
                "ones). Note a 'free' model still needs a credit balance.")
    if "401" in t and ("auth" in t or "api key" in t or "unauthorized" in t):
        return ("The provider rejected the API key. Re-enter it in Settings → "
                "Save key, and check the key is still valid at the provider.")
    if "429" in t or "rate limit" in t:
        return ("The provider is rate-limiting this key. Wait a moment, or set "
                "a Backup model in Settings so a busy model is not fatal.")
    if "404" in t and "model" in t:
        return ("That model id was not recognised by the provider. Pick one "
                "from the Settings dropdown rather than typing it by hand.")
    return ""


def _usage_line(u: dict) -> str:
    """A short 'tokens · screenshots · $cost' summary for a finished task."""
    total = _usage_total(u)
    if not total:
        return ""
    bit = f"{_fmt_tokens(total)} tokens"
    shots = tools_sdk.shot_stats()
    if shots.get("count"):
        bit += (f" · {shots['count']} screenshot(s), "
                f"~{_fmt_tokens(shots['tokens'])} visual tokens")
        if shots.get("unchanged"):
            bit += f" ({shots['unchanged']} skipped as unchanged)"
    if u.get("cost"):
        bit += f" · ${u['cost']:.2f}"
    return bit


#: The machine profile is built at most once per process, and never on the
#: window's thread. See Agent._machine_profile for why.
_profile_lock = threading.Lock()
_profile_thread: "threading.Thread | None" = None
_profile_built: "dict | None" = None


def _build_profile_in_background() -> None:
    global _profile_built
    try:
        _profile_built = load_profile()     # builds it, and caches it to disk
    except Exception:
        pass


class Agent:
    """The bridge the window calls into. Every method here is a UI action."""

    def __init__(self) -> None:
        self.settings = load_settings()
        from core import claude_api
        claude_api.configure(self.settings)
        # As update_settings does - or a saved vision_grounding block is
        # inert after a restart until some setting is next changed.
        grounding.configure(self.settings.get("vision_grounding"))
        grounding.history_provider = lambda: tools_sdk.journal()[-grounding.HISTORY_N:]
        self.store = Store()
        self.arbiter: Arbiter | None = None
        self.feed: list[dict] = []
        self.running = False
        self.current_task = ""
        self._thread: threading.Thread | None = None
        self._cancel = threading.Event()
        self._task_id = "task"
        #: Ever-increasing line number for the feed. The window is sent only
        #: the last 120 lines, so it cannot use the list's length to tell that
        #: something new arrived — past 120 lines the length never changes
        #: again and the display froze mid-task.
        self._seq = 0
        #: `running` is claimed here, before the worker thread starts, so two
        #: clicks (or a click and a scheduler tick) cannot both get past the
        #: check and open two sessions onto one desktop.
        self._start_lock = threading.Lock()

        self._last_browser: dict = {"running": False}
        self._current: dict | None = None       # tool running right now
        self._missed: list[dict] = []
        self._started_at: float = 0.0

        # A question the task is blocked on, waiting for this window to answer.
        self._question: dict | None = None
        self._answered = threading.Event()
        self._answer: "chan.Reply | None" = None
        chan.channel.app_ask = self._ask_in_app
        # "Keep going when stuck": the watchdog noticed and nothing listened.
        watchdog.on_nudge = self._on_stall
        watchdog.on_escalate = self._on_stall_escalated

        # The loop and task the SDK runs on, so Stop can reach the run from
        # the outside instead of waiting for the next message to notice it.
        # Set by _consume for the life of one run and cleared after.
        self._loop: asyncio.AbstractEventLoop | None = None
        self._main_task: asyncio.Task | None = None
        self._streaming = False
        self._cancel_sent = False

        # Tokens (and cost) spent on the task in progress, shown live. The
        # per-message snapshots feeding it are keyed by API message, because
        # the SDK delivers one AssistantMessage per content block and they all
        # carry the same usage — summed naively, every turn counted twice.
        self._usage = _blank_usage()
        self._usage_msgs: dict[str, dict] = {}
        # The model most recently seen serving. Outlives the per-task usage
        # reset so the header keeps naming it between tasks.
        self._last_model = ""
        # The screen-wide "agent is working" border, and the background
        # question popup. Both created lazily so a headless import is cheap.
        self._border = None
        self._popup = None
        #: What the script engine is doing, for the window (core/engine.py).
        self._engine_status: dict = {"state": "idle"}
        #: Last result of each Settings "Test" button, shown until retested.
        self._key_tests: dict = {}
        #: Set by run_script: route straight to that script, no Jev.
        self._forced: tuple | None = None
        self._engine = None
        self._cancel_watch = None
        #: Time and cost of the task in progress (or the last one).
        self._ledger = None
        #: The final message of the Claude run, for saving a fix back.
        self._last_result: dict = {"text": "", "error": True}

    # -- feed ------------------------------------------------------------
    def _say(self, kind: str, text: str, **extra) -> None:
        try:
            from core import tasklog
            tasklog.event("feed", feed_kind=kind, text=text)
        except Exception:
            pass
        self._seq += 1
        self.feed.append({"t": time.time(), "seq": self._seq, "kind": kind,
                          "text": text, **extra})
        del self.feed[:-500]

    # -- token accounting ------------------------------------------------
    def _usage_view(self) -> dict:
        """Usage as the window should show it.

        Cost in order of authority: what the provider actually charged once the
        task ends, else this model's list price applied to the tokens spent so
        far, else a rate learned from past tasks on a model nothing can price.
        Only the first is exact, and the other two are flagged as estimates so
        the window can say which it is showing.
        """
        u = dict(self._usage)
        u["total"] = _usage_total(u)
        u["estimated"] = False
        shots = tools_sdk.shot_stats()
        u["shots"] = shots.get("count", 0)
        u["shot_tokens"] = shots.get("tokens", 0)
        u["shots_unchanged"] = shots.get("unchanged", 0)
        if not u["cost"] and u["total"]:
            priced = cost_of(u)
            if priced is None:
                rate = load_rates().get(_price_key(u.get("model") or ""))
                priced = _weighted_tokens(u) * rate if rate else 0.0
            if priced:
                u["cost"] = priced
                u["estimated"] = True
        # Everything else this task paid for - Jev, rescues, a script written
        # for it - on top of the agent's own bill. The agent's final bill is
        # added to the ledger only when it ends, so it is never counted twice.
        led = getattr(self, "_ledger", None)
        if led is not None:
            extra = sum(t["cost"] for k, t in led.totals().items()
                        if k != "agent")
            if extra:
                u["cost"] = (u.get("cost") or 0.0) + extra
                u["extra_cost"] = extra
        return u

    @staticmethod
    def _agent_own_cost(u: dict) -> float | None:
        """The agent's own bill for the ledger's "agent" line. _usage_view's
        cost already includes the other parts (rescues, written scripts), so
        booking it whole counted them twice: a 2026-10-16 run showed $11.91
        for $7.45 of calls."""
        own = (u.get("cost") or 0.0) - (u.get("extra_cost") or 0.0)
        return own if own > 0 else None

    def _add_usage(self, usage, message_id: str | None = None) -> None:
        """Fold one message's usage into the running task total — once per
        API message.

        Measured: a turn that answers with text and then a tool call arrives
        as TWO AssistantMessages with identical usage. Summing them doubled
        every input and cache figure (55,975 cache-creation tokens shown for
        a task whose bill said 29,071). Keyed by message_id the latest
        snapshot for a turn wins. Its output count is a count-so-far, not
        the final one; _settle_usage replaces all of this with the bill.
        """
        if not usage:
            return
        def g(k):
            v = usage.get(k) if isinstance(usage, dict) else getattr(usage, k, 0)
            return int(v or 0)
        key = message_id or f"anon-{len(self._usage_msgs)}"
        self._usage_msgs[key] = {"input": g("input_tokens"),
                                 "output": g("output_tokens"),
                                 "cache_read": g("cache_read_input_tokens"),
                                 "cache_creation": g("cache_creation_input_tokens")}
        for k in ("input", "output", "cache_read", "cache_creation"):
            self._usage[k] = sum(r[k] for r in self._usage_msgs.values())
        self._usage["turns"] = len(self._usage_msgs)

    def _settle_usage(self, msg) -> None:
        """The result's figures are the bill; the live sum was an estimate.

        `usage` is cumulative for the whole task, and `model_usage` breaks it
        down per model with the CLI's own cost — which is also how a side
        model shows up (Claude Code uses Haiku for small chores) that no
        AssistantMessage ever named.
        """
        u = getattr(msg, "usage", None) or {}
        def g(k):
            v = u.get(k) if isinstance(u, dict) else getattr(u, k, 0)
            return int(v or 0)
        if u:
            self._usage["input"] = g("input_tokens")
            self._usage["output"] = g("output_tokens")
            self._usage["cache_read"] = g("cache_read_input_tokens")
            self._usage["cache_creation"] = g("cache_creation_input_tokens")
        turns = getattr(msg, "num_turns", None)
        if turns:
            self._usage["turns"] = int(turns)
        models = {}
        for name, m in (getattr(msg, "model_usage", None) or {}).items():
            if not isinstance(m, dict):
                continue
            models[str(name)] = {
                "input": int(m.get("inputTokens") or 0),
                "output": int(m.get("outputTokens") or 0),
                "cache_read": int(m.get("cacheReadInputTokens") or 0),
                "cache_creation": int(m.get("cacheCreationInputTokens") or 0),
                "cost": float(m.get("costUSD") or 0.0),
            }
        if models:
            self._usage["models"] = models

    # -- the state border overlay ----------------------------------------
    def _border_color(self):
        """What the screen frame should say right now, or None for off.

        One colour at a time, by strict precedence:
          RED     the machine is being touched (mouse, keyboard, screen, UI tree)
          ORANGE  a person's answer is being waited on
          BLUE    thinking, or internal work (browser, files, MCP, memory)
        Red overrides orange, orange overrides blue — never a blend.
        """
        from core import overlay
        if not self.running or tools_sdk.is_paused():
            return None
        c = self._current or {}
        tool = c.get("tool", "")
        # replay only drives the machine when it is actually running a session
        touching = (tool in _TOUCH_TOOLS
                    or (tool == "replay" and "action=run" in (c.get("detail") or "")))
        if touching:
            return overlay.RED
        if self._question is not None or tool in _WAIT_TOOLS:
            return overlay.ORANGE
        return overlay.BLUE

    def _operator_label(self) -> str:
        return model_label(self.settings)

    def _refresh_border(self) -> None:
        """Apply the current colour; a no-op unless the state changed."""
        try:
            color = self._border_color()
            if color == getattr(self, "_border_state", "unset"):
                return
            self._border_state = color
            if color is None:
                self._border_off()
                return
            from core import overlay
            if self._border is None:
                self._border = overlay.border()
            self._border.show(color)
            # The drawn cursor follows the same state — red while touching
            # the machine, blue otherwise, green when a person takes over —
            # and goes to wherever each action lands, including UIA invokes
            # and keystrokes that never move the real pointer. It replaces
            # the user's own arrow for as long as the agent has the machine.
            # See core/agent_cursor.py.
            from core import agent_cursor
            agent_cursor.show(color)
        except Exception:
            pass

    def _border_off(self) -> None:
        self._border_state = None
        try:
            from core import agent_cursor
            agent_cursor.hide()
            if self._border is not None:
                self._border.hide()
        except Exception:
            pass

    # -- the background question popup -----------------------------------
    def attach_windows(self, win, popup) -> None:
        """Given the app's own window and the small question popup (both from
        pywebview), so questions can surface without stealing focus."""
        self._win = win
        self._popup = popup
        self._popup_visible = False

    def _hwnd_of(self, win) -> int:
        try:
            native = getattr(win, "native", None)
            return int(native.Handle.ToInt64()) if native is not None else 0
        except Exception:
            return 0

    def _app_is_foreground(self) -> bool:
        """True when the app's OWN window is the active one. A foreground popup
        does NOT count — the user is mid-answer there, so the popup should stay."""
        try:
            import ctypes
            fg = ctypes.windll.user32.GetForegroundWindow()
            win = getattr(self, "_win", None)
            return bool(win is not None and fg and fg == self._hwnd_of(win))
        except Exception:
            return True             # unsure → behave as if attended, no popup

    def _popup_show(self) -> None:
        p = getattr(self, "_popup", None)
        if p is None or self._popup_visible:
            return
        try:
            p.show()
            self._popup_visible = True
            _round_window(self._hwnd_of(p))
        except Exception:
            pass

    def _popup_hide(self) -> None:
        p = getattr(self, "_popup", None)
        if p is None or not getattr(self, "_popup_visible", False):
            return
        try:
            p.hide()
        except Exception:
            pass
        self._popup_visible = False

    def _sync_question_surface(self) -> None:
        """Keep the question where the user can see it: the popup while the app
        is in the background, the in-app panel the instant the app is in front."""
        if self._question is None:
            self._popup_hide()
            return
        if self._app_is_foreground():
            self._popup_hide()
        else:
            self._popup_show()

    # -- exposed to the UI ------------------------------------------------
    def get_state(self) -> dict:
        prof = self._machine_profile()
        return {
            "running": self.running,
            "task": self.current_task,
            "feed": self.feed[-120:],
            "settings": self.settings,
            "machine": {
                "screen": f"{prof['screen']['w']}x{prof['screen']['h']}",
                "dpi": prof["screen"]["dpi_scale"],
                "apps": prof["capabilities"],
            },
            "arbiter": self.arbiter.status() if self.arbiter else None,
            "browser": self._browser_status(),
            "jobs": self.store.list(),
            "watchdog": watchdog.status(),
            "question": self._question,
            "channel": chan.channel.status(),
            "current": self._current,
            "paused": tools_sdk.is_paused(),
            "elapsed": (time.time() - self._started_at) if self.running else 0,
            "schedules": scheduler.status(),
            "missed": self._missed,
            "usage": self._usage_view(),
            "model": self._last_model or self.settings.get("model") or "",
            "keys": {"gemini": _has_secret(GEMINI_KEY),
                     "openrouter": _has_secret(OPENROUTER_KEY),
                     "anthropic": _has_secret(ANTHROPIC_KEY),
                     "jev": self._jev_has_key()},
            "key_tests": self._key_tests,
            "engine": self._engine_status,
            "ledger": (self._ledger.view() if self._ledger else None),
            "unfinished": ([] if self.running else self._unfinished()),
            "proxy": (proxy.status(_endpoint_url(self.settings))
                      if _endpoint_url(self.settings) else None),
        }

    def _browser_status(self) -> dict:
        """Last known browser state, never a wait.

        `browser.status()` is marshalled onto the browser's own thread, so
        while a long web_do or a download is in flight it queues behind that
        work — for up to five minutes. The window polls this every 900ms, so
        the entire UI froze for exactly as long as the browser was busy, which
        is precisely when someone is watching it.
        """
        try:
            if getattr(browser, "busy", False):
                return self._last_browser
            self._last_browser = browser.status()
        except Exception:
            pass
        return self._last_browser

    def _machine_profile(self) -> dict:
        """The machine profile as the window should see it — never a wait.

        A first start has no cached profile, and building one walks Program
        Files and %LOCALAPPDATA% looking for the apps it can open: 30-45
        seconds on a full disk. get_state() is what the window's bridge polls
        every 900 ms, so building it in here froze the window for that long
        on first start — and, since the poll could not return until the scan
        had, a question asked in the meantime timed out unseen (a 30 s ask
        inside a 31 s poll). Build it once, in the background; until it is
        there report what is cheap to know — the screen — and no apps yet.

        The file is parsed here rather than through load_profile() on
        purpose: a read torn by the write in progress must count as "not
        ready yet", not fall through to a synchronous build on this thread.
        """
        global _profile_thread
        try:
            return json.loads(
                machine_profile.PROFILE_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass                        # not built yet, or being written
        if _profile_built is not None:  # built, but could not be saved
            return _profile_built
        with _profile_lock:
            if _profile_thread is None:
                _profile_thread = threading.Thread(
                    target=_build_profile_in_background,
                    name="machine-profile", daemon=True)
                _profile_thread.start()
        return {"screen": machine_profile._screen(), "capabilities": []}

    # -- scheduling --------------------------------------------------------
    def _run_scheduled(self, s) -> bool:
        """Start a scheduled item. False means "not now" — try again shortly.

        Refusing while something else is running is deliberate: two tasks
        driving the same desktop at once is exactly what the arbiter exists to
        prevent, and the scheduler will simply re-offer it on the next tick.
        """
        if self.running:
            return False
        self._say("system", f"Scheduled: {s.task[:70]}")
        if s.job_id:
            return self.run_job(s.job_id).get("ok", False)
        # A scheduled task comes back by definition: always a Repeat task.
        # And nobody is at the window to answer a script's question.
        return self.run_task(s.task, repeat=True,
                             scheduled=True).get("ok", False)

    def list_schedules(self) -> list[dict]:
        return scheduler.status()

    def add_schedule(self, task: str, when: str, job_id: str = "") -> dict:
        task = (task or "").strip()
        if not task and not job_id:
            return {"ok": False, "error": "Say what should be done."}
        from core.schedule import parse
        spec = parse(when)
        if not spec.get("understood"):
            return {"ok": False,
                    "error": f"Could not read {when!r} as a time. Try "
                             f"'every morning at 9', 'weekdays at 8am', "
                             f"'every 3 hours'."}
        s = scheduler.add(task, when, job_id=job_id)
        self._say("system", f"Scheduled '{task[:50]}' — {s.describe()}.")
        return {"ok": True, "id": s.id, "when": s.describe()}

    def remove_schedule(self, sid: str) -> dict:
        return {"ok": scheduler.remove(sid)}

    def toggle_schedule(self, sid: str, on: bool) -> dict:
        return {"ok": scheduler.enable(sid, on)}

    def pause_task(self, on: bool = True) -> dict:
        """Hold the run without losing it.

        Stop throws the work away; this does not. The wait happens inside the
        tools, so a pause takes effect before the next action rather than at
        the next model turn — which could be many keystrokes later.
        """
        tools_sdk.set_paused(bool(on))
        # Paused means nothing happens, so the frame goes dark; resume brings
        # back whichever colour the state calls for.
        self._refresh_border()
        self._say("system", "Paused — nothing will be touched until you resume."
                  if on else "Resumed.")
        return {"ok": True, "paused": tools_sdk.is_paused()}

    # -- questions from a running task -----------------------------------
    def _ask_in_app(self, question: str, approve_deny: bool,
                    timeout_s: float) -> "chan.Reply | None":
        """Put a question in the window and block the task until it is answered.

        Returns None if nobody answers in time, which lets the channel fall
        through to Telegram rather than the task giving up. Raising the window
        here is safe: the arbiter treats only *physical* input as a takeover.
        """
        self._question = {"text": question, "approve_deny": approve_deny,
                          "since": time.time()}
        self._answer = None
        self._answered.clear()
        self._say("ask", question)
        self._refresh_border()          # orange: waiting on a person
        # Do NOT drag the whole app to the front. If it is already in front the
        # in-app panel shows the question; if it is behind (the agent is off
        # working in another window) a small popup carries it instead, without
        # stealing the desktop. Which one is live is kept in step with focus.
        self._sync_question_surface()
        # Poll rather than one long wait: ESC+ESC and Stop have to be able to
        # release this. A single blocking wait meant an aborted task sat here
        # for up to five minutes waiting for an answer nobody was going to
        # give, with the kill switch apparently doing nothing.
        deadline = time.time() + min(timeout_s, 300)
        got = False
        while time.time() < deadline:
            self._sync_question_surface()
            if self._answered.wait(0.35):
                got = True
                break
            if tools_sdk.should_stop():
                self._question = None
                self._popup_hide()
                self._refresh_border()
                self._say("system", "Question abandoned — the task was stopped.")
                return chan.Reply(chan.Answer.DENY, via="app")
        self._question = None
        self._popup_hide()
        self._refresh_border()          # answered: back to whatever runs next
        if not got:
            self._say("system", "No answer here — trying to reach you elsewhere.")
            return None
        return self._answer

    def answer_question(self, answer: str, text: str = "") -> dict:
        """Called by the window when the user clicks Approve / Deny or types."""
        if self._question is None:
            return {"ok": False, "error": "Nothing is waiting on an answer."}
        kind = {"approve": chan.Answer.APPROVE,
                "deny": chan.Answer.DENY}.get(answer, chan.Answer.TEXT)
        self._answer = chan.Reply(kind, text=text or "", via="app")
        self._say("system", f"You answered: {answer}"
                            + (f" — {text}" if text and answer == "text" else ""))
        # Their click was physical input on a window that just took focus —
        # exactly what the arbiter treats as a takeover. It isn't one: they
        # clicked *because* we asked, so the run must not stop here. Done
        # before releasing the task, or it resumes into a YIELDED arbiter.
        if self.arbiter is not None:
            self.arbiter.rebaseline()
        self._popup_hide()
        self._answered.set()
        return {"ok": True}

    # -- credentials and channel setup ------------------------------------
    def list_models(self, provider: str = "") -> list[dict]:
        """The models that can be chosen, for the Settings dropdowns.

        Anthropic's are a short fixed list. OpenRouter publishes its whole
        catalogue (400+) without authentication, so it is fetched live and
        cached for the session — a stale hardcoded list is exactly what makes
        a model picker useless a month later.
        """
        provider = (provider or self.settings.get("provider") or "anthropic")
        if provider in ("custom", "gemini"):
            # Whatever the proxy is configured to serve — asked, not assumed.
            # LiteLLM (and anything OpenAI-shaped) publishes its list at
            # /v1/models, so the dropdown mirrors the proxy's config file: add
            # a model there and it appears here. The wildcard entry is skipped;
            # "Default" already means that.
            #
            # Gemini gets no "Default": the CLI would ask for its Claude model
            # name and the proxy's wildcard would hand that to the LOCAL model.
            # The first Gemini the proxy serves is used instead (see _drive).
            gemini = provider == "gemini"
            out = ([] if gemini else
                   [{"id": "", "name": "Default — whatever the endpoint serves"}])
            url = _endpoint_url({**self.settings, "provider": provider})
            url = url.replace("://localhost:", "://127.0.0.1:")   # see _provider_env
            if not url:
                return out
            cached = getattr(self, "_custom_models", None)
            if cached and cached[0] == (url, gemini):
                return cached[1]
            # Opening Settings is the first time most sessions touch the
            # proxy; bring it up so the list can be read from it.
            proxy.ensure(url, self._proxy_env(), wait_s=30)
            import urllib.request
            try:
                key = vault.get(OPENROUTER_KEY)
            except Exception:
                key = ""
            try:
                req = urllib.request.Request(
                    url + "/v1/models",
                    headers={"User-Agent": "AGIAgent",
                             "Authorization": f"Bearer {key or 'local'}"})
                with urllib.request.urlopen(req, timeout=5) as r:
                    data = json.load(r).get("data", [])
                # Config-file order, not alphabetical: the first Gemini listed
                # there is the one meant to be tried first, and it is what a
                # task runs on when no model is chosen.
                for m in data:
                    mid = m.get("id", "")
                    if not mid or mid == "*":
                        continue
                    if gemini and not mid.lower().startswith("gemini"):
                        continue
                    out.append({"id": mid, "name": mid})
            except Exception as e:
                msg = (f"Endpoint not reachable ({type(e).__name__}); start "
                       f"the proxy, then reopen Settings")
                if out:
                    out[0]["name"] = "Default — " + msg[0].lower() + msg[1:]
                else:
                    out.append({"id": "", "name": msg})
                return out
            if gemini and not out:
                out.append({"id": "", "name": "No Gemini models in "
                                              "litellm-config.yaml"})
            self._custom_models = ((url, gemini), out)
            return out
        if provider != "openrouter":
            return [{"id": "", "name": "Default — whatever Claude Code is set to"},
                    {"id": "claude-opus-5-5", "name": "Opus 5.5 — most capable"},
                    {"id": "claude-opus-5", "name": "Opus 5"},
                    {"id": "claude-fable-5-1", "name": "Fable 5.1"},
                    {"id": "claude-sonnet-5", "name": "Sonnet 5 — faster, cheaper"},
                    {"id": "claude-haiku-4-5-20251001", "name": "Haiku 4.5 — fastest"}]
        cached = getattr(self, "_or_models", None)
        if cached:
            return cached
        import urllib.request
        out = [{"id": "", "name": "Default — provider's own default"}]
        try:
            req = urllib.request.Request(
                OPENROUTER_URL + "/v1/models", headers={"User-Agent": "AGIAgent"})
            with urllib.request.urlopen(req, timeout=20) as r:
                data = json.load(r).get("data", [])
            for m in sorted(data, key=lambda m: m.get("id", "")):
                mid = m.get("id", "")
                if not mid or mid.endswith(":batch"):
                    continue        # batch variants are not for interactive use
                out.append({"id": mid, "name": m.get("name") or mid})
        except Exception as e:
            return [{"id": "", "name": f"Could not reach OpenRouter ({type(e).__name__}) "
                                       f"— type a model id by hand"}]
        self._or_models = out
        return out

    def save_openrouter_key(self, key: str) -> dict:
        """Store the OpenRouter key in the vault (not in settings.json)."""
        key = (key or "").strip()
        if not key:
            try:
                vault.delete(OPENROUTER_KEY)
            except Exception:
                pass
            return {"ok": True, "saved": False}
        try:
            vault.put(OPENROUTER_KEY, key, note="OpenRouter API key")
        except VaultError as e:
            return {"ok": False, "error": str(e)}
        return {"ok": True, "saved": True}

    # -- the local proxy ---------------------------------------------------
    def _proxy_env(self) -> dict:
        """Provider keys the local proxy needs, from the vault."""
        env = {}
        try:
            k = vault.get(GEMINI_KEY)
            if k:
                env["GEMINI_API_KEY"] = k
        except Exception:
            pass
        return env

    def _ensure_proxy(self, wait_s: float = 45.0) -> dict | None:
        """Start the local proxy if the custom endpoint needs one.
        None when the provider is not custom or no endpoint is set."""
        url = _endpoint_url(self.settings)
        if not url:
            return None
        return proxy.ensure(url, self._proxy_env(), wait_s,
                            say=lambda m: self._say("system", m))

    def save_gemini_key(self, key: str) -> dict:
        """Store the Gemini key in the vault, and get it to the proxy."""
        key = (key or "").strip()
        try:
            if key:
                vault.put(GEMINI_KEY, key, note="Gemini API key")
            else:
                vault.delete(GEMINI_KEY)
        except VaultError as e:
            return {"ok": False, "error": str(e)}
        # Whatever the SAVED provider is: the key was typed with Gemini in
        # mind, and the provider dropdown may not have been saved yet.
        url = _endpoint_url(self.settings) or DEFAULT_PROXY_URL
        if proxy.ours():
            r = proxy.restart(url, self._proxy_env())
            detail = ("Proxy restarted with the new key." if r["ok"]
                      else f"Proxy restart failed: {r['detail']}")
        elif proxy.reachable(url):
            detail = ("A LiteLLM you started yourself is running; it will "
                      "not see this key until you restart it with "
                      "GEMINI_API_KEY set — or close it, and the app "
                      "will start one with the key on the next task.")
        else:
            detail = "The app will start the proxy with this key when a task needs it."
        return {"ok": True, "saved": bool(key), "detail": detail}

    # -- the script engine's keys ----------------------------------------
    def _jev_has_key(self) -> bool:
        try:
            from core import keys
            return keys.has_jev_key(self.settings)
        except Exception:
            return False

    def save_jev_key(self, backend: str, key: str, account: str = "") -> dict:
        """Store Jev's key in the vault. Never in settings.json."""
        from core import keys
        backend = backend or self.settings.get("jev_backend") or "openrouter"
        try:
            r = keys.save_jev_key(backend, key, account)
        except VaultError as e:
            return {"ok": False, "error": str(e)}
        if r.get("ok"):
            self.update_settings({"jev_backend": backend})
            self._key_tests.pop("jev", None)
        return r

    def test_jev(self) -> dict:
        from core import keys
        r = keys.test_jev(self.settings)
        self._key_tests["jev"] = r
        return r

    def test_openrouter(self) -> dict:
        from core import keys
        r = keys.test_openrouter()
        self._key_tests["openrouter"] = r
        return r

    def test_gemini(self) -> dict:
        from core import keys
        r = keys.test_gemini()
        self._key_tests["gemini"] = r
        return r

    def engine_login_status(self) -> dict:
        from core.codex_backend import login_status
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(login_status, ("claude", "codex")))
        return dict(zip(("claude", "codex"), results))

    def test_codex(self) -> dict:
        from core import codex_backend
        codex_backend.configure(self.settings)
        started = time.monotonic()
        try:
            reply = codex_backend.call("Reply only OK", timeout=60, kind="decide")
            return {"ok": reply.strip() == "OK", "seconds": round(time.monotonic()-started, 2)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def test_claude(self) -> dict:
        """The agent's model, through the agent's provider - so a pass means
        a task would actually run, not just that some Claude answers."""
        from core import keys
        model = self.settings.get("model") or "opus"
        r = keys.test_claude({"rescue_model": model},
                             env=_provider_env(self.settings))
        self._key_tests["claude"] = r
        return r

    def save_anthropic_key(self, key: str) -> dict:
        """An Anthropic API key for direct calls - vault only. Empty removes
        it (direct calls then go through the OpenRouter key, if any)."""
        key = (key or "").strip()
        try:
            if key:
                vault.put(ANTHROPIC_KEY, key, note="Anthropic API key")
            else:
                vault.delete(ANTHROPIC_KEY)
        except VaultError as e:
            return {"ok": False, "error": str(e)}
        except Exception:
            pass
        self._key_tests.pop("claude_api", None)
        return {"ok": True, "saved": bool(key)}

    def test_claude_api(self) -> dict:
        """One direct call on the rescue model: which key it went through,
        how long, what it cost."""
        from core import keys
        r = keys.test_claude_api(self.settings.get("rescue_model") or "opus")
        self._key_tests["claude_api"] = r
        return r

    def test_decider(self) -> dict:
        """Whichever decider is selected: one real decision, timed."""
        from core import keys, claude_api
        if (self.settings.get("decider") or "jev") == "claude":
            model = self.settings.get("decider_model") or "claude-opus-5-5"
            r = (keys.test_claude_api(model) if claude_api.enabled()
                 else keys.test_claude({"rescue_model": model}))
        else:
            r = keys.test_jev(self.settings)
        r["decider"] = self.settings.get("decider") or "jev"
        self._key_tests["decider"] = r
        return r

    # -- the Scripts tab --------------------------------------------------
    def list_scripts(self) -> dict:
        """Every saved script, grouped by site/app, plus unreadable files."""
        try:
            from core import pipeline_bridge as bridge
            from core.engine import listed_rows
            lib = bridge.library(fresh=True)
        except Exception as e:
            return {"groups": [], "errors": [f"{type(e).__name__}: {e}"]}
        try:
            stats = json.loads(paths.data("script_stats.json").read_text(
                encoding="utf-8"))
        except Exception:
            stats = {}
        jev_names = {r["name"] for r in listed_rows(lib)}
        groups: dict[str, list] = {}
        blocks: list = []
        for name, sc in sorted(lib.local().items()):
            st = stats.get(name, {})
            # What a person asks for comes first, by site. Building blocks
            # other scripts call (browser/goto...) go last, together: they
            # buried the real scripts at the top of the list.
            is_block = (name not in jev_names
                        and not sc.extra.get("authored_by")
                        and sc.extra.get("listed") is not False)
            (blocks if is_block else
             groups.setdefault(name.split("/")[0], [])).append({
                "name": name, "description": sc.description,
                "params": dict(sc.params),
                "param_help": dict(getattr(sc, "param_help", {}) or {}),
                "trust": sc.trust.value,
                "version": sc.version, "steps": len(sc.steps),
                "jev": name in jev_names,
                "authored": sc.extra.get("authored_by") == "claude",
                "patched": bool(sc.extra.get("patched_by")),
                "verified": sc.extra.get("verified"),
                "note": sc.extra.get("note", ""),
                "runs": st.get("runs", 0), "ok_runs": st.get("ok", 0),
                "avg_seconds": (st.get("seconds_total", 0) / st["runs"]
                                if st.get("runs") and st.get("seconds_total")
                                else None),
                "avg_cost": (st.get("cost_total", 0) / st["runs"]
                             if st.get("runs") and "cost_total" in st
                             else None),
                "last_seconds": st.get("last_seconds"),
                "last": st.get("last"), "last_ok": st.get("last_ok")})
        out = [{"site": k, "scripts": v} for k, v in sorted(groups.items())]
        if blocks:
            out.append({"site": "building blocks — used by other scripts",
                        "scripts": blocks})
        return {"groups": out, "errors": list(lib.errors)}

    def get_script(self, name: str) -> dict:
        """The script as JSON, plus one readable line per step."""
        from core import pipeline_bridge as bridge
        from script.library import to_json
        lib = bridge.library()
        sc = lib.local().get(name)
        if sc is None:
            return {"ok": False, "error": f"no script {name!r}"}

        def lines(steps, depth=0):
            out = []
            for st in steps:
                bits = [st.do]
                for sel in (st.target, st.into):
                    if sel is not None:
                        bits.append(sel.describe())
                if st.value:
                    bits.append(repr(st.value))
                if st.keys:
                    bits.append(st.keys)
                if st.app or st.url:
                    bits.append(f"{st.app} {st.url}".strip())
                if st.window:
                    bits.append(f"window {st.window!r}")
                if st.script:
                    bits.append(f"{st.script} {st.with_args or ''}".strip())
                if st.for_each:
                    bits.append(f"for each of {len(st.for_each)}")
                if st.words:
                    bits.append(f"words {list(st.words)}")
                if st.goal:
                    bits.append(st.goal[:80])
                if st.expect is not None:
                    bits.append(f"→ expect {st.expect.describe()}")
                out.append("  " * depth + " · ".join(bits))
                out += lines(st.then, depth + 1)
                out += lines(st.otherwise, depth + 1)
                out += lines(st.steps, depth + 1)
            return out
        path = lib.path_of(name)
        return {"ok": True, "name": name, "json": to_json(sc),
                "lines": lines(sc.steps), "path": str(path) if path else ""}

    # -- resuming a run that was cut short ----------------------------------
    def _unfinished(self) -> list[dict]:
        try:
            from core import checkpoint
            return [{"id": d["id"], "task": d.get("task", ""),
                     "script": d.get("script", ""),
                     "done": len(d.get("done", [])),
                     "failed": len(d.get("failed", [])),
                     "status": d.get("status", ""),
                     "updated": d.get("updated")}
                    for d in checkpoint.unfinished()[:5]]
        except Exception:
            return []

    def resume_run(self, run_id: str) -> dict:
        """Run the same script with the same arguments, skipping the items
        the interrupted run already finished."""
        from core import checkpoint, pipeline_bridge as bridge
        d = checkpoint.load(run_id)
        if d is None:
            return {"ok": False, "error": "that run is no longer on record"}
        if d.get("script") not in bridge.library(fresh=True).local():
            return {"ok": False, "error": f"script {d.get('script')!r} is gone"}
        with self._start_lock:
            if self.running:
                return {"ok": False, "error": "A task is already running."}
        self._forced = (d["script"], d.get("args") or {}, d.get("done") or [],
                        run_id)
        r = self.run_task(f"Resume: {d.get('task') or d['script']}")
        if not r.get("ok"):
            self._forced = None
        return r

    def dismiss_run(self, run_id: str) -> dict:
        from core import checkpoint
        return {"ok": checkpoint.dismiss(run_id)}

    def run_script(self, name: str, args: dict | None = None) -> dict:
        """Run one script now, skipping Jev (the Scripts tab's Run)."""
        from core import pipeline_bridge as bridge
        sc = bridge.library().local().get(name)
        if sc is None:
            return {"ok": False, "error": f"no script {name!r}"}
        vals = {k: str(v) for k, v in (args or {}).items()}
        missing = [k for k, d in sc.params.items() if d == "" and not vals.get(k)]
        if missing:
            return {"ok": False, "error": f"needs: {', '.join(missing)}"}
        with self._start_lock:
            if self.running:
                return {"ok": False, "error": "A task is already running."}
        self._forced = (name, {k: vals.get(k) or d
                               for k, d in sc.params.items()})
        r = self.run_task(f"Run script {name}"
                          + (f" with {vals}" if vals else ""))
        if not r.get("ok"):
            self._forced = None
        return r

    def save_script_params(self, name: str, params: dict) -> dict:
        from core import authoring, pipeline_bridge as bridge
        lib = bridge.library()
        sc = lib.local().get(name)
        if sc is None:
            return {"ok": False, "error": f"no script {name!r}"}
        unknown = set(params or {}) - set(sc.params)
        if unknown:
            return {"ok": False, "error": f"unknown params {sorted(unknown)}"}
        sc.params.update({k: str(v) for k, v in (params or {}).items()})
        authoring._write_back(lib, sc)
        return {"ok": True}

    def set_script_trust(self, name: str, trust: str) -> dict:
        from core import authoring, pipeline_bridge as bridge
        from script.schema import Trust
        lib = bridge.library()
        sc = lib.local().get(name)
        if sc is None or trust not in ("draft", "trusted"):
            return {"ok": False, "error": "unknown script or trust level"}
        sc.trust = Trust(trust)
        authoring._write_back(lib, sc)
        return {"ok": True}

    def set_script_listed(self, name: str, listed: bool) -> dict:
        from core import authoring, pipeline_bridge as bridge
        lib = bridge.library()
        if name not in lib.local():
            return {"ok": False, "error": f"no script {name!r}"}
        authoring.mark(lib, name, listed=bool(listed), note="")
        return {"ok": True}

    def delete_script(self, name: str) -> dict:
        from core import pipeline_bridge as bridge
        try:
            dest = bridge.library().delete(name)
        except Exception as e:
            return {"ok": False, "error": str(e)}
        return {"ok": True, "moved_to": str(dest)}

    def provider_status(self) -> dict:
        have = False
        try:
            have = bool(vault.get(OPENROUTER_KEY))
        except Exception:
            have = False
        return {"provider": self.settings.get("provider") or "anthropic",
                "openrouter_key": have}

    def list_credentials(self) -> list[dict]:
        return [{"name": i.name, "note": i.note, "uses": i.uses,
                 "used_at": i.used_at} for i in vault.list()]

    def save_credential(self, name: str, value: str, note: str = "") -> dict:
        name = (name or "").strip()
        if not name or not value:
            return {"ok": False, "error": "Both a name and a value are needed."}
        try:
            vault.put(name, value, note=note)
        except VaultError as e:
            return {"ok": False, "error": str(e)}
        return {"ok": True, "name": name}

    def delete_credential(self, name: str) -> dict:
        return {"ok": vault.delete(name)}

    def channel_status(self) -> dict:
        return chan.channel.status()

    def save_telegram_token(self, token: str) -> dict:
        return chan.channel.telegram.set_token(token)

    def telegram_pair(self) -> dict:
        """Step one: hand back the link the user must open."""
        return chan.channel.telegram.pairing_link()

    def telegram_pair_finish(self) -> dict:
        """Step two, after they press Start in Telegram."""
        return chan.channel.telegram.complete_pairing(wait_s=45)

    def telegram_test(self) -> dict:
        ok = chan.channel.telegram.send(
            f"Test message from {APP_TITLE}. If you can read this, "
            "I can reach you while a task is running.")
        return {"ok": ok, "error": "" if ok else "not paired yet"}

    def update_settings(self, patch: dict) -> dict:
        """Apply a change - one control at a time is the normal case, since
        Settings saves as you go. Unknown keys and bad values are refused
        (and listed), never stored."""
        clean, refused = {}, []
        for k, v in (patch or {}).items():
            ok, got = _clean_value(k, v)
            if ok:
                clean[k] = got
            else:
                refused.append(got)
        self.settings.update(clean)
        save_settings(self.settings)
        from core import claude_api
        claude_api.configure(self.settings)
        if refused:
            self._say("system", "Settings not saved: " + "; ".join(refused))
        browser.headless = bool(self.settings.get("browser_headless", True))
        watchdog.check_every_s = float(self.settings.get("watchdog_minutes", 60)) * 60
        watchdog.stall_after_s = float(self.settings.get("stall_minutes", 10)) * 60
        grounding.configure(self.settings.get("vision_grounding"))
        grounding.history_provider = lambda: tools_sdk.journal()[-grounding.HISTORY_N:]
        return self.settings

    def run_task(self, text: str, repeat: bool = False,
                 scheduled: bool = False) -> dict:
        """`repeat`: the person ticked "Repeat task" - keep what works as a
        script so the next time runs without Claude (core/authoring.py).
        `scheduled`: started by the scheduler, not a person - a script
        short of a detail must not wait at a question nobody will see."""
        text = (text or "").strip()
        if not text:
            return {"ok": False, "error": "Describe what you want done."}
        with self._start_lock:
            if self.running:
                return {"ok": False, "error": "A task is already running."}
            self.running = True         # claimed before the thread exists
            self.current_task = text
            self._repeat = bool(repeat)
            self._scheduled = bool(scheduled)
            self._cancel.clear()
            tools_sdk.set_cancelled(False)
            self.feed.clear()
            self._thread = threading.Thread(target=self._run, args=(text,),
                                            daemon=True)
            self._thread.start()
        return {"ok": True}

    def stop_task(self) -> dict:
        self._cancel.set()
        # Long waits inside tools poll this. They run on the event loop the
        # SDK reads messages on, so a blocking wait there cannot see the
        # cancel check in the message loop — it has to be told directly.
        tools_sdk.set_cancelled(True)
        # Release a pause first: a paused task is parked inside a tool and
        # would never reach the cancel check.
        tools_sdk.set_paused(False)
        if self._question is not None:          # and unblock a pending question
            self._answer = chan.Reply(chan.Answer.DENY, via="app")
            self._answered.set()
        # Then reach the SDK itself. The flags above only take effect when a
        # message next arrives from the CLI — and with a question just
        # answered "deny" on the user's behalf, that is after the model has
        # finished thinking about it: several seconds of a Stop that looked
        # ignored. Cancelling the task on its own loop ends the wait now.
        loop = self._loop
        if loop is not None:
            try:
                loop.call_soon_threadsafe(self._cancel_in_band)
            except RuntimeError:
                pass                # loop already closed: the run is over
        self._say("system", "Stop requested — finishing the current step.")
        return {"ok": True}

    def _cancel_in_band(self) -> None:
        """Cancel the SDK task from inside its own loop — once, and only once
        the CLI is up.

        Once: the CancelledError is delivered at whatever the task is awaiting,
        and after the first one that is the SDK's own cleanup. A second cancel
        would land inside its shielded close() and skip the terminate-then-kill
        escalation that makes sure the CLI process is gone.

        Only once the CLI is up: before the first message the SDK is still
        spawning and initialising the subprocess, and a cancellation in the
        middle of that is the SDK's least-tested path. A Stop pressed that
        early is not lost — the loop in _consume acts on it at the first
        message, which is the init message a second or two later.
        """
        if self._cancel_sent or self._main_task is None or not self._streaming:
            return
        self._cancel_sent = True
        self._main_task.cancel()

    # -- shutdown ----------------------------------------------------------
    def begin_shutdown(self) -> None:
        """Called by the window's closing handler, on the window's own thread.

        It must not wait. That thread paints the window, and a join here froze
        it for up to ten seconds — the X appeared to do nothing, exactly when
        the user was trying to get away from a question they did not want to
        answer. Signal the stop and let the window go.
        """
        if self.running:
            self.stop_task()

    def finish_shutdown(self, timeout_s: float = 15.0) -> bool:
        """Called once the window is gone: wait for the task to put the machine
        back.

        The task thread is a daemon, so exiting now would kill it outright and
        KeepSessionOpen would never run its exit — leaving the screensaver and
        sleep timer disabled for the rest of the session. Bounded, so a wedged
        CLI cannot keep a closed app alive forever. True if the task ended.
        """
        t = self._thread
        if t is None or not t.is_alive():
            return True
        t.join(timeout=timeout_s)
        return not t.is_alive()

    def run_job(self, job_id: str) -> dict:
        from core.replay import Replayer
        with self._start_lock:
            if self.running:
                return {"ok": False, "error": "busy"}
            self.running = True

        def go():
            try:
                rp = Replayer(self.store,
                              on_event=lambda k, d: self._say("job", f"{k} {d}"))
                res = rp.run(job_id, arbiter=self.arbiter)
                self._say("result" if res.ok else "error", res.report())
            finally:
                self.running = False

        threading.Thread(target=go, daemon=True).start()
        return {"ok": True}

    # -- the actual work --------------------------------------------------
    def _run(self, task: str) -> None:
        self.running = True
        self._started_at = time.time()
        self._current = None
        self._usage = _blank_usage()    # tokens are counted per task
        self._usage_msgs = {}
        tools_sdk.reset_shots()
        tools_sdk.set_screenshot_detail(self.settings.get("screenshot_detail")
                                        or "standard")
        tools_sdk.set_paused(False)     # a new task never starts held
        watchdog.start()
        watchdog.begin(self._task_id, task[:60])

        self.arbiter = Arbiter(owner=self._operator_label())
        if not self.arbiter.start():
            self._say("error", f"Could not take control: {self.arbiter.state.detail}")
            self.running = False
            return
        tools_sdk.set_arbiter(self.arbiter)
        tools_sdk.set_task(task)
        tools_sdk.set_web_planner(web_planner(self.settings), self.settings, web_quick(self.settings))
        browser.headless = bool(self.settings.get("browser_headless", True))

        self._say("system", f"Working on: {task}")
        self._refresh_border()          # blue: running, thinking
        # Every model call and every wait in this task, with its time and
        # cost - not only the Claude agent's bill (core/ledger.py).
        from core import ledger as _ledger
        _ledger.current = _ledger.Ledger(task)
        self._ledger = _ledger.current
        from core import tasklog as _tasklog
        if _tasklog.start(task, bool(self.settings.get("log_everything"))):
            _tasklog.event("settings", **{k: v for k, v in
                                          self.settings.items()})
        # "cancel" from Telegram (or a chat a script names) stops the task
        # at ANY point - not only while a step happens to wait for a reply.
        try:
            from core.cancel_watch import CancelWatch
            self._cancel_watch = CancelWatch(self._remote_cancel).start()
        except Exception:
            self._cancel_watch = None
        self._last_result = {"text": "", "error": True}
        try:
            outcome = self._route(task)
            if outcome is not None and outcome.kind in ("done", "stopped"):
                self._last_result = {"text": outcome.why or outcome.kind,
                                     "error": outcome.kind != "done"}
                return                  # the script engine finished it
            # A custom endpoint on this machine is usually LiteLLM, and it
            # may not be up yet. Started only now - a task a saved script
            # handled never needed it - and with the vault's provider keys,
            # rather than let the CLI die on "connection refused".
            r = (None if self.settings.get("planning_engine") == "codex"
                 else self._ensure_proxy())
            if r is not None and not r["ok"]:
                self._say("error", f"The local endpoint is not answering: "
                                   f"{r['detail']}")
                return
            prompt = outcome.prompt if outcome is not None else ""
            # Repeat task, and no saved script did it: the agent saves what
            # worked. (A stuck script's takeover patches that script instead.)
            learn = (getattr(self, "_repeat", False)
                     and self.settings.get("author_scripts", True)
                     and self.settings.get("author_when", "after") == "after"
                     and self.settings.get("planning_engine") != "codex"
                     and (outcome is None or not outcome.script))
            tools_sdk.set_learning(learn, task,
                                   self.settings.get("planning_engine") or "claude")
            t_agent = time.time()
            try:
                asyncio.run(self._drive(task, prompt=prompt, learn=learn))
            finally:
                saved = tools_sdk.learned()
                tools_sdk.set_learning(False)
                if learn and saved:
                    self._say("system", f"Saved script {saved} from this run — "
                                        f"next time Jev runs it without Claude. "
                                        f"See the Scripts tab."
                                        + _can_change(saved))
                elif learn and not self._cancel.is_set():
                    self._say("system", "Repeat task was ticked, but Claude did "
                                        "not save a script for it.")
                if self.settings.get("planning_engine") != "codex":
                    u = self._usage_view()
                    self._ledger.add("agent", time.time() - t_agent,
                                     self._agent_own_cost(u),
                                     u.get("model") or "")
            if (outcome is not None and self._engine is not None
                    and self._engine.checkpoint is not None
                    and not self._last_result.get("error")
                    and not self._cancel.is_set()):
                self._engine.checkpoint.finish("done")
            if outcome is not None and outcome.script and self._engine:
                # Claude finished what a script could not: keep its fix.
                try:
                    self._engine.save_back(outcome, self._last_result["text"],
                                           not self._last_result["error"]
                                           and not self._cancel.is_set())
                except Exception as e:
                    self._say("system", f"(could not save Claude's fix: "
                                        f"{type(e).__name__}: {e})")
        except asyncio.CancelledError:
            # Not ours (ours is absorbed in _consume). Still end the run in
            # order rather than killing the thread with a traceback.
            self._say("system", "Stopped.")
        except Exception as e:
            # The SDK's own wording for a provider failure is
            # "returned an error result: success", which explains nothing —
            # the actionable part came through in the result message above.
            hint = explain_provider_error(str(e))
            if hint:
                self._say("error", "The model provider refused the request.")
                self._say("system", hint)
            else:
                self._say("error", f"{type(e).__name__}: {e}")
        finally:
            if self._cancel_watch is not None:
                self._cancel_watch.stop()
                self._cancel_watch = None
            self._engine = None
            watchdog.finish(self._task_id, ok=True)
            self._engine_status = {"state": "idle"}
            if self.arbiter:
                self.arbiter.stop()
            tools_sdk.set_arbiter(None)
            tools_sdk.set_task("")
            tools_sdk.set_paused(False)
            self.arbiter = None
            self.running = False
            self._current = None
            self._border_off()
            self._popup_hide()
            mins, secs = divmod(int(time.time() - self._started_at), 60)
            took = f"Finished in {mins}m {secs}s." if mins else f"Finished in {secs}s."
            spent = _usage_line(self._usage)
            self._say("system", took + (f"  {spent}." if spent else ""))
            try:
                from core import ledger as _ledger
                line = self._ledger.summary() if self._ledger else ""
                if line:
                    self._say("system", line)
                _ledger.current = None
            except Exception:
                line = ""
            try:
                from core import tasklog as _tasklog
                log = _tasklog.current
                if log is not None:
                    _tasklog.event("ledger", **(self._ledger.view()
                                                if self._ledger else {}))
                    _tasklog.stop("stopped" if self._cancel.is_set()
                                  else "failed" if self._last_result.get("error", True)
                                  else "finished", took + "\n" + line)
                    self._say("system", f"Full log: {log.dir}")
            except Exception:
                pass
            self._come_to_front()

    def _route(self, task: str):
        """Jev first: run a saved script if one fits. None = go to Claude.

        Never lets the engine take a task down with it - any failure in the
        engine itself hands the task to Claude, which is where it would
        have gone without the engine at all.
        """
        if not self.settings.get("scripts_first", True) and not self._forced:
            return None
        try:
            from core.engine import ScriptEngine
            eng = ScriptEngine(
                self.settings, self._say,
                set_status=self._engine_status_changed,
                set_current=self._set_current_tool,
                cancel_watch=self._cancel_watch)
            self._engine = eng
            forced, self._forced = self._forced, None
            return eng.handle(task, forced=forced,
                              repeat=getattr(self, "_repeat", False),
                              interactive=not getattr(self, "_scheduled", False))
        except Exception as e:
            self._say("system", f"Script engine error ({type(e).__name__}: "
                                f"{e}) — handing the task to Claude.")
            return None

    def _waiting_on_person(self) -> bool:
        cur = (self._current or {}).get("tool", "")
        return (self._question is not None or cur in _WAIT_TOOLS
                or (self._engine_status or {}).get("state") in
                ("waiting", "asking"))

    def _on_stall(self, p) -> None:
        """No progress for stall_minutes. Waiting for YOU is not a stall."""
        if not self.running or self._waiting_on_person() \
                or tools_sdk.is_paused():
            watchdog.beat(self._task_id, "waiting on a person")
            return
        msg = (f"No progress for {p.idle_s / 60:.0f} min on: "
               f"{self.current_task[:80]}. Still working on it — press Stop "
               f"if it looks stuck.")
        self._say("system", msg)
        try:
            chan.channel.notify(msg)
        except Exception:
            pass

    def _on_stall_escalated(self, p) -> None:
        if not self.running or self._waiting_on_person():
            watchdog.beat(self._task_id, "waiting on a person")
            return
        msg = (f"Still no progress after {p.nudges} checks "
               f"({p.idle_s / 60:.0f} min): {self.current_task[:80]}. It needs "
               f"you — stop it, or tell it what to do.")
        self._say("error", msg)
        try:
            chan.channel.notify(msg)
        except Exception:
            pass

    def _log_tool_result(self, block) -> None:
        """A tool's result, with any image in it saved as a file - these
        are the screenshots the agent was actually shown."""
        from core import tasklog as _tl
        log = _tl.current
        if log is None:
            return
        parts = []
        content = getattr(block, "content", None)
        items = content if isinstance(content, list) else [content]
        for it in items:
            if isinstance(it, dict) and it.get("type") == "image":
                src = it.get("source") or {}
                parts.append({"image": log.shot_b64(
                    src.get("data", ""), src.get("media_type", "image/png"),
                    "agent")})
            elif isinstance(it, dict) and it.get("type") == "text":
                parts.append({"text": it.get("text", "")})
            elif it is not None:
                parts.append({"text": str(it)})
        _tl.event("agent", role="tool_result",
                  id=getattr(block, "tool_use_id", ""),
                  error=bool(getattr(block, "is_error", False)), parts=parts)

    def open_logs(self) -> dict:
        """Show the task logs folder in Explorer."""
        import os
        from core import tasklog
        d = tasklog.root()
        try:
            os.startfile(str(d))
        except Exception as e:
            return {"ok": False, "error": str(e), "path": str(d)}
        return {"ok": True, "path": str(d)}

    def _remote_cancel(self, reason: str) -> None:
        """A 'cancel' from outside the machine: same as pressing Stop."""
        if self.running and not self._cancel.is_set():
            self._say("system", f"Cancelled — {reason}.")
            self.stop_task()

    def _engine_status_changed(self, st: dict) -> None:
        self._engine_status = st
        # A script making progress is progress - without this the watchdog
        # saw a silent task during every script run.
        watchdog.beat(self._task_id, st.get("detail") or st.get("state", ""))

    def _set_current_tool(self, cur: dict | None) -> None:
        self._current = cur
        self._refresh_border()

    def _come_to_front(self) -> None:
        """Raise the app window when the work is done.

        A long task means the user has gone elsewhere; the result is useless
        if it lands behind whatever they are looking at. Released AFTER the
        arbiter stops, so raising our own window is never mistaken for the
        user taking control.
        """
        try:
            from core import actuator, locator
            for w in locator.list_windows():
                if w["title"] == APP_TITLE:
                    actuator.focus_window(w["hwnd"])
                    try:
                        import ctypes
                        ctypes.windll.user32.FlashWindow(w["hwnd"], True)
                    except Exception:
                        pass
                    return
        except Exception:
            pass

    def _drive_codex(self, task: str, prompt: str = "") -> None:
        """Bounded replanning through the same validated, guarded runner."""
        from core import authoring, pipeline_bridge, codex_backend
        from core.engine import ScriptEngine
        codex_backend.configure(self.settings)
        engine = self._engine or ScriptEngine(
            self.settings, self._say, set_status=self._engine_status_changed,
            set_current=self._set_current_tool, cancel_watch=self._cancel_watch)
        self._engine = engine
        context = prompt or task
        for attempt in range(2):
            if tools_sdk.should_stop():
                return
            lib = pipeline_bridge.library()
            self._say("system", "Codex is planning the remaining task through the script runner.")
            name, reason = authoring.author(context, lib, self.settings, say=self._say)
            if not name:
                self._say("error", reason)
                self._last_result = {"text": reason, "error": True}
                return
            # A scheduled run has nobody at the window to ask.
            args = engine.fill_params(lib.local()[name], task,
                                      ask_missing=not getattr(self, "_scheduled", False))
            if not isinstance(args, dict):
                reason = "Task incomplete: required script parameters were not provided."
                self._say("error", reason)
                self._last_result = {"text": reason, "error": True}
                return
            runner = engine.execute(name, args, task)
            if runner is None:
                return
            report = runner.report
            text = report.summary()
            self._say("result" if report.ok else "system", text)
            self._last_result = {"text": text, "error": not report.ok}
            if report.ok or report.stopped:
                engine._finish_checkpoint("done" if report.ok else "stopped")
                return
            context = (task + "\nPrevious attempt:\n" + text
                       + "\nDo not repeat successful actions. Write only remaining work.")

    async def _drive(self, task: str, prompt: str = "", learn: bool = False) -> None:
        if self.settings.get("planning_engine") == "codex":
            await asyncio.to_thread(self._drive_codex, task, prompt)
            return
        # Work in a scratch directory, never in the app's own source tree.
        workspace = paths.data("workspace")
        workspace.mkdir(parents=True, exist_ok=True)

        # Desktop tools plus the general-purpose ones. Without Bash and the
        # file tools the agent cannot parse a page it just downloaded, which
        # is most of what real tasks need.
        allowed = ([f"mcp__desktop__{t.name}" for t in tools_sdk.ALL_TOOLS]
                   + ["Bash", "Read", "Write", "Edit", "Glob", "Grep",
                      "WebFetch", "WebSearch", "TodoWrite"])

        opts = ClaudeAgentOptions(
            system_prompt=tools_sdk.SYSTEM_PROMPT,
            # The same effort the CLI routes get; None = the SDK's default.
            effort=(self.settings.get("effort") or None),
            mcp_servers={"desktop": tools_sdk.build_server()},
            allowed_tools=allowed,
            # Use ONLY the tools this app provides. Without this the agent
            # inherits the user's Claude Code MCP config — including the old
            # screenshot-and-guess desktop server — and will happily call an
            # 84-second vision pipeline instead of the 0.5s one right here.
            strict_mcp_config=True,
            setting_sources=[],
            # This IS the automation app — a permission prompt has nowhere to
            # go, so gating tools here means silently denying them mid-task.
            # Safety lives in the arbiter instead: the user's own input pauses
            # the run and a physical ESC+ESC aborts it.
            permission_mode="bypassPermissions",
            cwd=str(workspace),
            # One tool result is one JSON line over the CLI pipe, and the
            # SDK's default line limit is 1 MB. A screenshot read back as an
            # image is ~0.5-1.1 MB of base64, so the default killed a task
            # mid-run ("JSON message exceeded maximum buffer size").
            max_buffer_size=64 * 1024 * 1024,
            env={
                # Tool search hides the tool list behind a lookup the model
                # must call before it can act. That pays off with hundreds of
                # tools; we have ~33, all relevant, so it is pure latency —
                # every task began by searching for the tools it was given.
                # Measured on "call machine_info and report the screen size":
                #   on  — 4 turns, 1 ToolSearch, 22.4s
                #   off — 2 turns, 0 ToolSearch,  5.2s
                # The real run that prompted this spent four of them.
                "ENABLE_TOOL_SEARCH": "false",
                # Empty unless a non-Anthropic provider is configured.
                **_provider_env(self.settings),
            },
        )
        # No turn cap. A long task is not a runaway task — the watchdog is
        # what catches genuinely stuck work, and the user can stop it at any
        # moment. Cutting off at an arbitrary count just loses the work.
        # The SDK ships its own Claude Code CLI, pinned to whatever version
        # the SDK was released with - and a new model needs a new CLI:
        # "Claude Code 2.1.233 does not support this model; version 2.1.280
        # or newer is required". The one on PATH is the one the person
        # keeps updated, so prefer it; the bundled one is the fallback.
        import shutil as _shutil
        system_cli = _shutil.which("claude")
        if system_cli:
            opts.cli_path = system_cli
        limit = int(self.settings.get("max_turns") or 0)
        if limit > 0:
            opts.max_turns = limit
        if self.settings.get("model"):
            opts.model = self.settings["model"]
        elif (self.settings.get("provider") or "") == "gemini":
            # No "Default" for Gemini (see list_models): the first one the
            # proxy serves, or the CLI would ask for a Claude name and the
            # wildcard would hand it to the local model.
            names = [m["id"] for m in self.list_models("gemini") if m["id"]]
            if names:
                opts.model = names[0]
                self._say("system", f"Model: {names[0]}")
        # A second model to fall back on if the first is overloaded, so a long
        # task degrades to a cheaper model instead of dying at step 40.
        if self.settings.get("fallback_model"):
            opts.fallback_model = self.settings["fallback_model"]

        # Put what was learned from past tasks like this one in front of the
        # model before it plans — the "check later easily" half of task memory.
        # Recalled lessons arrive with the task instead of costing a lookup
        # turn. Never let a lessons failure break the task itself.
        if prompt:
            # A takeover from a stuck script: the prompt already says what
            # was done and what is left. Lessons would only dilute it.
            await self._consume(query(prompt=prompt, options=opts))
            return
        prompt = task
        try:
            from core import lessons
            # Before the task, not after: the system prompt tells the model
            # these appear "above the task", and context it should apply while
            # reading the request has to arrive first.
            prompt, recalled = lessons.build_prompt(task, limit=3)
            if recalled:
                titles = ", ".join(f"'{L['title']}'" for L in recalled)
                self._say("system", f"Recalled {len(recalled)} lesson(s): {titles}")
        except Exception as e:
            # Recall is an optimisation; a broken library must not stop work.
            # Silence hid a genuinely broken feature during testing, so say so.
            self._say("system", f"(could not check past lessons: "
                                f"{type(e).__name__})")
        if learn:
            from core import authoring
            prompt = authoring.learn_prompt(prompt)
            self._say("system", "Repeat task: Claude will save what works as a "
                                "script when it is done.")

        await self._consume(query(prompt=prompt, options=opts))

    async def _consume(self, agen) -> None:
        """Read the SDK's message stream, and leave it properly when stopped.

        Leaving is the delicate part. `query()` is three nested async
        generators; the middle one acloses the innermost in a `finally`, and
        the innermost spends seconds in its own `finally` waiting for the CLI
        process to exit. Returning out of the loop abandons all three at their
        `yield`. Their finalizers then start closing the chain on the loop,
        the innermost begins its wait — and asyncio.run() moves on to its
        shutdown sweep, which acloses the same generators a second time while
        the first close is still running: "aclose(): asynchronous generator
        is already running", logged on every Stop and every window close. The
        loop then closed with that first close, and the CLI's termination,
        still pending.

        So a stop is delivered as a cancellation of this task instead. The
        CancelledError is raised at the innermost await — the SDK waiting on
        the CLI — and unwinds the chain from the inside out, as part of this
        task: transport closed, CLI terminated, each `finally` run exactly
        once and run to completion before the loop can shut down. Nothing is
        left for the sweep to find. It also means Stop takes effect now, not
        whenever the model next finishes a thought.
        """
        self._loop = asyncio.get_running_loop()
        self._main_task = asyncio.current_task()
        self._streaming = False
        self._cancel_sent = False
        try:
            async for msg in agen:
                self._streaming = True
                if self._cancel.is_set() or (self.arbiter and self.arbiter.aborted):
                    # Ask for the cancellation and go back to waiting: it is
                    # delivered at that wait, which is where the unwind has
                    # to start. Breaking out here would abandon the chain.
                    self._cancel_in_band()
                    continue
                self._handle(msg)
        except asyncio.CancelledError:
            if not self._cancel_sent:
                raise                       # somebody else's — not ours to eat
            if self.arbiter and self.arbiter.aborted:
                self._say("system", "Aborted — you pressed ESC twice.")
            else:
                self._say("system", "Stopped by user.")
        finally:
            self._streaming = False
            self._main_task = None
            self._loop = None

    def _handle(self, msg) -> None:
        """One message from the SDK onto the feed and the watchdog."""
        if isinstance(msg, AssistantMessage):
            self._add_usage(getattr(msg, "usage", None),
                            getattr(msg, "message_id", None))
            # Which model is running decides the price. Take the LATEST, not
            # the first: a long task can start on the main model and finish on
            # the fallback, and pinning the first name bills every token after
            # the switch at the wrong rate.
            self._usage["model"] = (getattr(msg, "model", "")
                                    or self._usage["model"])
            self._last_model = self._usage["model"] or self._last_model
            from core import tasklog as _tl
            for block in msg.content:
                if isinstance(block, ToolUseBlock):
                    _tl.event("agent", role="tool_call", name=block.name,
                              input=block.input, id=getattr(block, "id", ""))
                elif isinstance(block, ThinkingBlock):
                    _tl.event("agent", role="thinking",
                              text=getattr(block, "thinking", ""))
                elif isinstance(block, TextBlock):
                    _tl.event("agent", role="assistant", text=block.text,
                              model=getattr(msg, "model", ""))
            for block in msg.content:
                if isinstance(block, TextBlock) and block.text.strip():
                    self._say("claude", block.text.strip())
                    watchdog.beat(self._task_id, block.text.strip()[:70])
                elif isinstance(block, ThinkingBlock):
                    watchdog.beat(self._task_id, "thinking")
                elif isinstance(block, ToolUseBlock):
                    name = block.name.replace("mcp__desktop__", "")
                    detail = ", ".join(f"{k}={v}" for k, v in
                                       list((block.input or {}).items())[:3])
                    self._say("action", f"{name}({detail[:80]})")
                    watchdog.beat(self._task_id, name)
                    # What is happening *right now*, so a long step reads
                    # as working rather than as stuck.
                    self._current = {"tool": name, "detail": detail[:80],
                                     "since": time.time()}
                    self._refresh_border()      # red / orange / blue by tool
        elif isinstance(msg, UserMessage):
            # Tool results come back as a UserMessage, not on the assistant
            # turn — clearing it there would never fire, and the UI would
            # show a finished tool as still running.
            for block in getattr(msg, "content", None) or []:
                if isinstance(block, ToolResultBlock):
                    self._log_tool_result(block)
                    self._current = None
                    watchdog.beat(self._task_id, "tool result")
                    self._refresh_border()      # back to blue: thinking
        elif isinstance(msg, ResultMessage):
            self._current = None
            self._refresh_border()
            self._settle_usage(msg)
            cost = getattr(msg, "total_cost_usd", None)
            if cost:
                self._usage["cost"] = float(cost)
                # The one moment a real price is known. A model the table
                # prices needs nothing from it; any other turns it into a rate
                # so the NEXT task can show an estimate instead of nothing.
                if not unit_prices(self._usage.get("model", "")):
                    learn_rate(self._usage.get("model", ""),
                               _weighted_tokens(self._usage), float(cost))
            body = getattr(msg, "result", "") or "Done."
            from core import tasklog as _tl
            _tl.event("agent", role="result", text=body,
                      cost=getattr(msg, "total_cost_usd", None),
                      turns=getattr(msg, "num_turns", None),
                      error=bool(getattr(msg, "is_error", False)))
            self._last_result = {"text": body,
                                 "error": bool(getattr(msg, "is_error", False))}
            self._say("result", body)
            hint = explain_provider_error(body)
            if hint:
                self._say("system", hint)


def _round_window(hwnd: int) -> None:
    """Ask DWM to round a frameless window's corners (Windows 11).

    A frameless popup is a bare rectangle; WINDOW_CORNER_PREFERENCE = ROUND
    clips it to the same soft corners the OS gives normal windows. Harmless
    (a silent no-op) on Windows 10 and earlier."""
    if not hwnd:
        return
    try:
        import ctypes
        DWMWA_WINDOW_CORNER_PREFERENCE = 33
        DWMWCP_ROUND = 2
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            hwnd, DWMWA_WINDOW_CORNER_PREFERENCE,
            ctypes.byref(ctypes.c_int(DWMWCP_ROUND)), ctypes.sizeof(ctypes.c_int))
    except Exception:
        pass


def _popup_geometry() -> tuple[int, int, int, int]:
    """A small window in the lower-right of the work area."""
    w, h = 400, 250
    try:
        import ctypes
        from ctypes import wintypes
        r = wintypes.RECT()
        ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(r), 0)
        scale = (ctypes.windll.user32.GetDpiForSystem() / 96.0) or 1.0
        area_r = int(r.right / scale)
        area_b = int(r.bottom / scale)
        return w, h, area_r - w - 22, area_b - h - 22
    except Exception:
        return w, h, 700, 400


def _window_geometry() -> tuple[int, int, int, int]:
    """Size AND position, both clamped to the usable desktop.

    Sizing alone is not enough: pywebview centres on the whole screen, not the
    work area, so a window that fits perfectly still ends up pushed down behind
    the taskbar — with the Run button underneath it, which makes the app look
    broken before it has done anything.
    """
    want_w, want_h = 1180, 812
    try:
        import ctypes
        from ctypes import wintypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)      # per-monitor
        except Exception:
            pass
        r = wintypes.RECT()
        ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(r), 0)
        scale = (ctypes.windll.user32.GetDpiForSystem() / 96.0) or 1.0
        area_x, area_y = int(r.left / scale), int(r.top / scale)
        area_w = int((r.right - r.left) / scale)
        area_h = int((r.bottom - r.top) / scale)

        # Leave room for the title bar, which sits outside the height we ask for.
        chrome = 34
        w = max(880, min(want_w, area_w - 40))
        h = max(560, min(want_h, area_h - chrome - 20))
        x = area_x + max(0, (area_w - w) // 2)
        y = area_y + max(0, (area_h - h - chrome) // 2)
        return w, h, x, y
    except Exception:
        return want_w, want_h, 80, 60


#: HICONs handed to the window. Kept for the life of the process: destroying
#: an icon a window is still drawing leaves it blank.
_ICON_HANDLES: list[int] = []


def _apply_window_icon(win) -> bool:
    """Hand the window the icon at the sizes Windows actually draws.

    pywebview's `icon=` sets Form.Icon, which loads one frame of the .ico —
    the 64px one, measured — and leaves Windows to scale it down for the
    title bar and the taskbar. That is a smear at 16px, precisely the size
    the file carries a frame drawn by hand for. WM_SETICON with LoadImage at
    the system's small and large icon metrics makes Windows use those frames
    instead. Form.Icon stays as the fallback if any of this is refused.
    """
    if sys.platform != "win32" or not ICON.exists():
        return False
    try:
        import ctypes
        u = ctypes.windll.user32
        native = getattr(win, "native", None)
        hwnd = int(native.Handle.ToInt64()) if native is not None else 0
        if not hwnd:
            hwnd = u.FindWindowW(None, APP_TITLE)
        if not hwnd:
            return False
        IMAGE_ICON, LR_LOADFROMFILE = 1, 0x10
        WM_SETICON, ICON_SMALL, ICON_BIG = 0x0080, 0, 1
        SM_CXICON, SM_CXSMICON = 11, 49
        u.LoadImageW.restype = ctypes.c_void_p
        u.LoadImageW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint,
                                 ctypes.c_int, ctypes.c_int, ctypes.c_uint]
        u.SendMessageW.restype = ctypes.c_void_p
        u.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint,
                                   ctypes.c_void_p, ctypes.c_void_p]
        applied = False
        for which, metric, fallback in ((ICON_SMALL, SM_CXSMICON, 16),
                                        (ICON_BIG, SM_CXICON, 32)):
            n = u.GetSystemMetrics(metric) or fallback
            h = u.LoadImageW(None, str(ICON), IMAGE_ICON, n, n, LR_LOADFROMFILE)
            if h:
                _ICON_HANDLES.append(h)
                u.SendMessageW(hwnd, WM_SETICON, which, h)
                applied = True
        return applied
    except Exception:
        return False


def claude_cli_missing() -> str:
    """The one dependency a packaged build cannot carry.

    The Agent SDK does not embed a model client — it drives `claude.exe` as a
    subprocess. Bundling that is not an option: it is a separate product with
    its own sign-in and update path, and shipping a frozen copy would be worse
    than requiring the real one. Detecting it here turns an unreadable
    subprocess error into a sentence that says what to install.
    """
    import shutil
    if shutil.which("claude") or shutil.which("claude.exe"):
        return ""
    if (Path.home() / ".local" / "bin" / "claude.exe").exists():
        return ""
    return ("Claude Code is not installed on this machine, or is not on PATH. "
            "This app drives it to think. Install it from "
            "https://claude.com/claude-code and sign in, then start this again.")


def selftest() -> int:
    """`AGIAgent.exe --selftest`: can the packaged app actually run a task?

    Checks the parts a build can silently lose - the pipeline modules and
    their data, the script library, the screen watcher, the decision model,
    the Claude CLI - without touching the mouse. The window-less exe has no
    console, so the result is also written to <data>/selftest.json.
    """
    import traceback
    out: dict = {"frozen": paths.FROZEN, "data": str(paths.data_root()),
                 "checks": {}}

    def check(name, fn):
        t0 = time.time()
        try:
            detail = fn()
            out["checks"][name] = {"ok": True, "detail": detail,
                                   "ms": int((time.time() - t0) * 1000)}
        except Exception as e:
            out["checks"][name] = {"ok": False, "error": f"{type(e).__name__}: "
                                   f"{e}", "trace": traceback.format_exc()[-600:]}

    def lib():
        from core import pipeline_bridge as bridge
        lb = bridge.library(fresh=True)
        from core.engine import listed_rows
        names = [r["name"] for r in listed_rows(lb)]
        for n in names:
            lb.resolve(n)                     # every call graph complete
        return {"scripts": len(lb.local()), "listed": len(names),
                "errors": lb.errors, "root": str(bridge.scripts_root())}

    def modules():
        from core import pipeline_bridge as bridge
        if not bridge.ensure_importable():
            raise RuntimeError(f"pipeline/ not found at {bridge.pipeline_dir()}")
        import script.runner, script.helper, script.choose  # noqa: F401
        import vision.elements, vision.ocr, cursor          # noqa: F401
        from core import (engine, authoring, ledger, checkpoint,  # noqa: F401
                          tasklog, quick, progress, waiting, cancel_watch)
        return "all import"

    def pulse():
        from core.progress import ScreenPulse
        p = ScreenPulse(interval=0.3).start()
        time.sleep(1.5)
        p.stop()
        if not p.samples:
            raise RuntimeError("no screen samples taken")
        return {"samples": p.samples}

    def jev_check():
        from core import keys
        s = load_settings()
        if not keys.has_jev_key(s):
            return "no Jev key saved - Claude makes the quick decisions instead"
        r = keys.test_jev(s)
        if not r.get("ok"):
            raise RuntimeError(r.get("error") or "wrong answer")
        return {"latency_ms": r["latency_ms"], "model": r.get("model")}

    def cli():
        problem = claude_cli_missing()
        if problem:
            raise RuntimeError(problem)
        import shutil as _sh
        return _sh.which("claude")

    check("pipeline modules", modules)
    check("script library", lib)
    check("screen watcher", pulse)
    check("Jev", jev_check)
    check("Claude CLI", cli)
    out["ok"] = all(c["ok"] for c in out["checks"].values())
    text = json.dumps(out, indent=2, default=str)
    try:
        paths.data("selftest.json").write_text(text, encoding="utf-8")
    except Exception:
        pass
    try:
        print(text)
    except Exception:
        pass
    return 0 if out["ok"] else 1


def main() -> None:
    if "--selftest" in sys.argv:
        sys.exit(selftest())
    agent = Agent()
    agent.update_settings({})

    problem = claude_cli_missing()
    if problem:
        agent._say("error", problem)

    # Anything whose moment passed while the app was closed is REPORTED, not
    # fired. Silently running six hours of missed work the instant the window
    # opens is not what anyone means by "every morning at nine".
    scheduler.runner = agent._run_scheduled
    missed = scheduler.due_while_away()
    for s in missed:
        scheduler.mark_missed(s.id)
    agent._missed = [{"id": s.id, "task": s.task, "when": s.describe()}
                     for s in missed]
    if missed:
        agent._say("system",
                   f"{len(missed)} scheduled task(s) came due while the app was "
                   f"closed. They were not run — start any of them from the "
                   f"Schedule tab.")
    scheduler.start()

    # Run from source, the taskbar files this window under python.exe and
    # shows Python's icon on it whatever the window itself carries. An
    # explicit application id makes it our own entry. Harmless if refused.
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("AGIAgent")
    except Exception:
        pass

    w, h, x, y = _window_geometry()
    win = webview.create_window(
        APP_TITLE,
        str(paths.resource("ui", "app.html")),
        js_api=agent,
        width=w, height=h, x=x, y=y, min_size=(880, 560),
        background_color="#0d141f",
    )

    # A small, frameless, always-on-top popup for questions the agent raises
    # while the app is in the background. It shares the app's own js_api, so it
    # reads the same state and answers through the same path — and stays hidden
    # until a background question actually needs it.
    pw, ph, px, py = _popup_geometry()
    popup = webview.create_window(
        "AGI Agent — question",
        str(paths.resource("ui", "popup.html")),
        js_api=agent,
        width=pw, height=ph, x=px, y=py,
        frameless=True, on_top=True, easy_drag=False, shadow=True,
        hidden=True, focus=False, background_color="#141d2b",
    )
    agent.attach_windows(win, popup)
    try:
        popup.events.shown += lambda: _round_window(agent._hwnd_of(popup))
    except Exception:
        pass

    def _on_closing():
        # On the window's own thread, so it only signals; the wait for the
        # task to put the machine back happens after start() returns, once
        # the window is already gone. See Agent.begin_shutdown.
        try:
            agent.begin_shutdown()
        except Exception:
            pass
        # Destroy the hidden popup too, or webview.start() waits forever for a
        # window nobody can see and the process never exits.
        try:
            agent._border_off()
            if agent._border is not None:
                agent._border.stop()
            from core import agent_cursor, overlay
            agent_cursor.stop()
            # stop() restores the user's cursor; this does it again from
            # here in case anything went wrong on the way.
            overlay.restore_system_cursor()
        except Exception:
            pass
        try:
            popup.destroy()
        except Exception:
            pass
        return True             # never veto the close

    try:
        win.events.closing += _on_closing
        win.events.shown += lambda: _apply_window_icon(win)
    except Exception:
        pass                    # older pywebview: nothing to hook, carry on
    # pywebview's own docs say `icon` is GTK/QT only; its WinForms backend
    # reads it too (Form.Icon), which covers the title bar, the taskbar and
    # Alt-Tab. The packaged exe additionally carries it in its resources.
    webview.start(debug=False, icon=str(ICON) if ICON.exists() else None)
    agent.finish_shutdown()
    proxy.stop()                # only a proxy this app started


if __name__ == "__main__":
    main()

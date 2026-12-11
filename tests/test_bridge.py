import asyncio
import pytest

from main import (
    TmuxBridge,
    TmuxSessionNotFoundError,
    TmuxTimeoutError,
    clean_response,
    extract_delta,
    load_settings,
    strip_ansi,
)


def test_strip_ansi_removes_csi_osc_and_carriage_returns():
    raw = "\x1b[32mHello\x1b[0m \x1b]0;title\x07world\r\n\x1b[1;34m!\x1b[0m"
    assert strip_ansi(raw) == "Hello world\n!"


def test_extract_delta_simple_append():
    before = "line 1\nline 2\n> "
    after = "line 1\nline 2\n> hi\nHello there!\n> "
    assert extract_delta(before, after) == "hi\nHello there!\n> "


def test_extract_delta_handles_scrollback_buffer_shift():
    before = "\n".join(f"old-{i}" for i in range(1, 6))
    after = "\n".join(f"old-{i}" for i in range(3, 6)) + "\nnew-1\nnew-2"
    assert extract_delta(before, after) == "new-1\nnew-2"


def test_clean_response_strips_echoed_prompt_and_trailing_cli_prompt():
    delta = "what is 2+2?\n\x1b[36m4\x1b[0m\n\n❯ "
    assert clean_response(delta, prompt="what is 2+2?") == "4"


def test_clean_response_strips_prefixed_echoed_prompt_and_agy_prompt():
    delta = "> explain dns\nDNS maps names to IPs.\nagy> "
    assert clean_response(delta, prompt="explain dns") == "DNS maps names to IPs."


def test_load_settings_defaults(monkeypatch):
    monkeypatch.delenv("PROXY_SECRET", raising=False)
    monkeypatch.delenv("TMUX_SESSION", raising=False)
    monkeypatch.delenv("TIMEOUT_SECONDS", raising=False)
    monkeypatch.delenv("STABLE_SECONDS", raising=False)
    monkeypatch.delenv("AGY_MODEL", raising=False)
    s = load_settings(dotenv_path=None)
    assert s.proxy_secret == ""
    assert s.tmux_session == "agy-bot"
    assert s.timeout_seconds == 120
    assert s.stable_seconds == 2
    assert s.agy_model == "gemini-4-hydrogen-medium"


def test_bridge_ask_waits_for_change_then_stability(monkeypatch):
    before = "welcome\n> "
    captures = iter(
        [
            before,  # initial snapshot
            before,  # poll 1: unchanged
            before + "hi\nPart 1",  # poll 2: changed
            before + "hi\nPart 1\nDone\n> ",  # poll 3: changed again
            before + "hi\nPart 1\nDone\n> ",  # poll 4: stable 1
            before + "hi\nPart 1\nDone\n> ",  # poll 5: stable 2 -> done
        ]
    )

    bridge = TmuxBridge(
        session="agy-bot",
        timeout_seconds=5,
        stable_seconds=0.02,
        poll_interval=0.01,
    )

    async def fake_run_tmux(*args: str):
        if args[0] == "has-session":
            return 0, "", ""
        if args[0] == "capture-pane":
            return 0, next(captures), ""
        if args[0] == "send-keys":
            return 0, "", ""
        raise AssertionError(f"Unexpected tmux args: {args}")

    monkeypatch.setattr(bridge, "_run_tmux", fake_run_tmux)
    reply = asyncio.run(bridge.ask("hi"))
    assert reply == "Part 1\nDone"


def test_bridge_send_prompt_uses_literal_and_double_dash_no_newlines(monkeypatch):
    calls: list[tuple[str, ...]] = []
    bridge = TmuxBridge(session="agy-bot")

    async def fake_run_tmux(*args: str):
        calls.append(args)
        return 0, "", ""

    monkeypatch.setattr(bridge, "_run_tmux", fake_run_tmux)
    asyncio.run(bridge.send_prompt("--version\n$(whoami)"))

    assert calls == [
        ("send-keys", "-t", "agy-bot", "-l", "--", "--version $(whoami)"),
        ("send-keys", "-t", "agy-bot", "Enter"),
    ]


def test_bridge_ask_raises_not_found_when_session_missing(monkeypatch):
    bridge = TmuxBridge(session="agy-bot", timeout_seconds=5, poll_interval=0.01)

    async def fake_run_tmux(*args: str):
        if args[0] == "has-session":
            return 1, "", "can't find session: agy-bot"
        raise AssertionError(f"Should not run {args} when session is missing")

    monkeypatch.setattr(bridge, "_run_tmux", fake_run_tmux)
    with pytest.raises(TmuxSessionNotFoundError):
        asyncio.run(bridge.ask("hi"))


def test_bridge_ask_timeout_raises_and_releases_lock(monkeypatch):
    counter = 0
    bridge = TmuxBridge(
        session="agy-bot",
        timeout_seconds=0.05,
        stable_seconds=0.02,
        poll_interval=0.01,
    )

    async def fake_run_tmux(*args: str):
        nonlocal counter
        if args[0] == "has-session":
            return 0, "", ""
        if args[0] == "capture-pane":
            counter += 1
            return 0, f"streaming chunk {counter}", ""
        return 0, "", ""

    monkeypatch.setattr(bridge, "_run_tmux", fake_run_tmux)
    with pytest.raises(TmuxTimeoutError):
        asyncio.run(bridge.ask("hi"))
    assert bridge._lock.locked() is False


def test_bridge_ask_serializes_concurrent_calls_with_lock(monkeypatch):
    trace: list[str] = []
    bridge = TmuxBridge(
        session="agy-bot",
        timeout_seconds=5,
        stable_seconds=0.01,
        poll_interval=0.01,
    )
    active_prompt = ""

    async def fake_run_tmux(*args: str):
        nonlocal active_prompt
        if args[0] == "has-session":
            return 0, "", ""
        if args[0] == "send-keys" and "-l" in args:
            active_prompt = args[-1]
            trace.append(f"start:{active_prompt}")
            return 0, "", ""
        if args[0] == "capture-pane":
            if active_prompt and f"end:{active_prompt}" not in trace:
                await asyncio.sleep(0.01)
                return 0, f"> {active_prompt}\nanswer:{active_prompt}\n> ", ""
            return 0, "> ", ""
        return 0, "", ""

    monkeypatch.setattr(bridge, "_run_tmux", fake_run_tmux)

    async def run_both():
        async def call(label: str):
            res = await bridge.ask(label)
            trace.append(f"end:{label}")
            return res

        return await asyncio.gather(call("one"), call("two"))

    r1, r2 = asyncio.run(run_both())
    assert r1 == "answer:one"
    assert r2 == "answer:two"
    assert trace == ["start:one", "end:one", "start:two", "end:two"]


def test_bridge_reset_recreates_session_in_sandbox(monkeypatch, tmp_path):
    calls: list[tuple[str, ...]] = []
    sandbox = tmp_path / "agy-sandbox"
    bridge = TmuxBridge(
        session="agy-bot",
        sandbox_dir=str(sandbox),
        agy_model="gemini-4-hydrogen-medium",
    )

    async def fake_run_tmux(*args: str):
        calls.append(args)
        if args[0] == "kill-session":
            return 1, "", "no session"
        return 0, "", ""

    monkeypatch.setattr(bridge, "_run_tmux", fake_run_tmux)
    asyncio.run(bridge.reset())

    assert sandbox.is_dir()
    assert calls == [
        ("kill-session", "-t", "agy-bot"),
        (
            "new-session",
            "-d",
            "-s",
            "agy-bot",
            "-c",
            str(sandbox),
            "agy",
            "--model",
            "gemini-4-hydrogen-medium",
        ),
    ]


def test_extract_delta_and_clean_real_agy_tui_capture():
    before = (
        "  Ready.\n\n"
        "──────────────────────────────────────────────────────────────────────────────\n"
        ">\n"
        "──────────────────────────────────────────────────────────────────────────────\n"
        "? for shortcuts                              auto · Gemini 4 Hydrogen · medium\n"
    )
    after = (
        "  Ready.\n\n"
        "────────────────────────────────────────────────────────────\n"
        "> What is the difference between a Public VM and a Private VM in Azure?\n\n"
        "  • Public IP assignment: A Public VM has a Public IP.\n"
        "  • Access method: Private VM needs a Jump Host.\n\n"
        "──────────────────────────────────────────────────────────────────────────────\n"
        ">\n"
        "──────────────────────────────────────────────────────────────────────────────\n"
        "? for shortcuts                              auto · Gemini 4 Hydrogen · medium\n"
    )
    delta = extract_delta(before, after)
    cleaned = clean_response(
        delta,
        prompt="What is the difference between a Public VM and a Private VM in Azure?",
    )
    assert cleaned == (
        "• Public IP assignment: A Public VM has a Public IP.\n"
        "  • Access method: Private VM needs a Jump Host."
    )

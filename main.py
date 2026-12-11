"""FastAPI API Bridge for a persistent, pre-calibrated `agy` CLI tmux session."""

from __future__ import annotations

import asyncio
import hmac
import logging
import os
import re
from dataclasses import dataclass
from urllib.parse import unquote

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("agy-bridge")

# Matches CSI (\x1b[...), OSC (\x1b]...\x07 or ST), and 2-byte ESC sequences.
_ANSI_RE = re.compile(
    r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"
    r"|\x1b\[[0-?]*[ -/]*[@-~]"
    r"|\x1b[@-Z\\-_]"
)
_TRAILING_PROMPT_RE = re.compile(r"^(?:agy\s*>|>>>|>>|>|❯|\$|%)\s*$")
_LEADING_PROMPT_GLYPH_RE = re.compile(r"^(?:agy\s*>|>>>|>>|>|❯|\$|%)\s*")
_RULE_LINE_RE = re.compile(r"^[─━═\-]{4,}\s*$")
_AGY_STATUS_LINE_RE = re.compile(r"^\?\s+for shortcuts\b")


def _strip_tui_footer_lines(lines: list[str]) -> list[str]:
    """Remove trailing blank lines, rule dividers, input prompts, and agy status bar."""
    out = list(lines)
    while out:
        s = out[-1].strip()
        if (
            not s
            or _TRAILING_PROMPT_RE.match(s)
            or _RULE_LINE_RE.match(s)
            or _AGY_STATUS_LINE_RE.match(s)
        ):
            out.pop()
        else:
            break
    return out


@dataclass(frozen=True)
class Settings:
    proxy_secret: str
    tmux_session: str = "agy-bot"
    timeout_seconds: int = 120
    stable_seconds: int = 2
    agy_model: str = "gemini-4-hydrogen-medium"
    poll_interval: float = 1.0
    sandbox_dir: str = "/tmp/agy-sandbox"


def load_settings(dotenv_path: str | None = ".env") -> Settings:
    """Load runtime configuration from `.env` (if given) and environment variables."""
    if dotenv_path is not None:
        load_dotenv(dotenv_path=dotenv_path)

    return Settings(
        proxy_secret=os.getenv("PROXY_SECRET", "").strip(),
        tmux_session=os.getenv("TMUX_SESSION", "agy-bot").strip() or "agy-bot",
        timeout_seconds=int(os.getenv("TIMEOUT_SECONDS", "120")),
        stable_seconds=int(os.getenv("STABLE_SECONDS", "2")),
        agy_model=os.getenv("AGY_MODEL", "gemini-4-hydrogen-medium").strip()
        or "gemini-4-hydrogen-medium",
    )


def strip_ansi(text: str) -> str:
    """Strip ANSI escape sequences and normalize line endings."""
    cleaned = _ANSI_RE.sub("", text)
    cleaned = cleaned.replace("\r\n", "\n").replace("\r", "\n")
    return cleaned


def extract_delta(before: str, after: str) -> str:
    """Extract only the newly appended text between two tmux pane captures.

    Handles simple appends, TUI footer redraws (like `agy` input box dividers),
    and scrollback buffer shifts where early lines of `before` scrolled off.
    """
    if after.startswith(before):
        return after[len(before) :]

    before_lines = _strip_tui_footer_lines(before.splitlines())
    after_lines = _strip_tui_footer_lines(after.splitlines())

    # 1. Exact prefix match after stripping dynamic TUI footer.
    if before_lines and after_lines[: len(before_lines)] == before_lines:
        return "\n".join(after_lines[len(before_lines) :])

    # 2. Scrollback buffer shift: longest suffix of `before_lines` matching prefix of `after_lines`.
    max_overlap = min(len(before_lines), len(after_lines))
    for overlap in range(max_overlap, 0, -1):
        if before_lines[-overlap:] == after_lines[:overlap]:
            return "\n".join(after_lines[overlap:])

    # 3. Common prefix fallback (e.g., divider width changed after previous turn).
    common = 0
    for b_line, a_line in zip(before_lines, after_lines):
        if b_line == a_line:
            common += 1
        else:
            break
    if common > 0:
        return "\n".join(after_lines[common:])

    return after


def clean_response(delta: str, prompt: str) -> str:
    """Strip ANSI codes, TUI dividers, echoed user prompt, and trailing CLI prompts."""
    text = strip_ansi(delta)
    lines = text.splitlines()

    while lines and (not lines[0].strip() or _RULE_LINE_RE.match(lines[0].strip())):
        lines.pop(0)

    normalized_prompt = " ".join(prompt.split())
    if lines and normalized_prompt:
        # Handle single-line or wrapped echoed prompt at the top of the delta.
        accumulated = ""
        consumed = 0
        for idx, line in enumerate(lines):
            piece = line.strip()
            if idx == 0:
                piece = _LEADING_PROMPT_GLYPH_RE.sub("", piece)
            if not piece:
                break
            accumulated = f"{accumulated} {piece}".strip() if accumulated else piece
            consumed = idx + 1
            if accumulated == normalized_prompt:
                del lines[:consumed]
                break
            if not normalized_prompt.startswith(accumulated):
                break

    while lines and not lines[0].strip():
        lines.pop(0)

    lines = _strip_tui_footer_lines(lines)
    return "\n".join(lines).strip()


class TmuxError(Exception):
    """Base error for tmux bridge failures."""


class TmuxSessionNotFoundError(TmuxError):
    """Raised when the configured tmux session is not active."""


class TmuxTimeoutError(TmuxError):
    """Raised when `agy` output does not stabilize before TIMEOUT_SECONDS."""


class TmuxBridge:
    """Serialized async bridge around a persistent `tmux` session running `agy`."""

    def __init__(
        self,
        session: str,
        timeout_seconds: float = 120,
        stable_seconds: float = 2,
        poll_interval: float = 1.0,
        sandbox_dir: str = "/tmp/agy-sandbox",
        agy_model: str = "gemini-4-hydrogen-medium",
    ) -> None:
        self.session = session
        self.timeout_seconds = timeout_seconds
        self.stable_seconds = stable_seconds
        self.poll_interval = poll_interval
        self.sandbox_dir = sandbox_dir
        self.agy_model = agy_model
        self._lock = asyncio.Lock()

    async def _run_tmux(self, *args: str) -> tuple[int, str, str]:
        proc = await asyncio.create_subprocess_exec(
            "tmux",
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout_b, stderr_b = await proc.communicate()
        return (
            proc.returncode or 0,
            stdout_b.decode("utf-8", errors="replace"),
            stderr_b.decode("utf-8", errors="replace"),
        )

    async def is_active(self) -> bool:
        rc, _, _ = await self._run_tmux("has-session", "-t", self.session)
        return rc == 0

    async def capture_pane(self) -> str:
        rc, stdout, stderr = await self._run_tmux(
            "capture-pane", "-t", self.session, "-p", "-S", "-300"
        )
        if rc != 0:
            raise TmuxSessionNotFoundError(
                f"tmux session '{self.session}' is not active: {stderr.strip()}"
            )
        return stdout

    async def send_prompt(self, prompt: str) -> None:
        sanitized = " ".join(prompt.replace("\r", "\n").splitlines()).strip()
        if not sanitized:
            raise ValueError("Prompt must not be empty")

        rc, _, stderr = await self._run_tmux(
            "send-keys", "-t", self.session, "-l", "--", sanitized
        )
        if rc != 0:
            raise TmuxError(f"Failed to send keys to '{self.session}': {stderr.strip()}")

        rc, _, stderr = await self._run_tmux("send-keys", "-t", self.session, "Enter")
        if rc != 0:
            raise TmuxError(f"Failed to send Enter to '{self.session}': {stderr.strip()}")

    async def ask(self, prompt: str) -> str:
        async with self._lock:
            if not await self.is_active():
                raise TmuxSessionNotFoundError(
                    f"tmux session '{self.session}' is not active"
                )

            before = await self.capture_pane()
            await self.send_prompt(prompt)

            loop = asyncio.get_running_loop()
            deadline = loop.time() + self.timeout_seconds
            changed = False
            last_seen = before
            stable_elapsed = 0.0

            while True:
                if loop.time() >= deadline:
                    raise TmuxTimeoutError(
                        f"Timed out after {self.timeout_seconds}s waiting for '{self.session}'"
                    )

                await asyncio.sleep(self.poll_interval)
                current = await self.capture_pane()

                if not changed:
                    if current != before:
                        changed = True
                        last_seen = current
                        stable_elapsed = 0.0
                    continue

                if current == last_seen:
                    stable_elapsed += self.poll_interval
                    if stable_elapsed >= self.stable_seconds:
                        delta = extract_delta(before, current)
                        return clean_response(delta, prompt)
                else:
                    last_seen = current
                    stable_elapsed = 0.0

    async def reset(self) -> None:
        async with self._lock:
            os.makedirs(self.sandbox_dir, exist_ok=True)
            await self._run_tmux("kill-session", "-t", self.session)
            rc, _, stderr = await self._run_tmux(
                "new-session",
                "-d",
                "-s",
                self.session,
                "-c",
                self.sandbox_dir,
                "agy",
                "--model",
                self.agy_model,
            )
            if rc != 0:
                raise TmuxError(
                    f"Failed to recreate tmux session '{self.session}': {stderr.strip()}"
                )
            logger.info(
                "Recreated tmux session '%s' in %s with model %s",
                self.session,
                self.sandbox_dir,
                self.agy_model,
            )


class AskRequest(BaseModel):
    prompt: str


def create_app(
    settings: Settings | None = None,
    bridge: TmuxBridge | None = None,
) -> FastAPI:
    """Build and configure the FastAPI application."""
    cfg = settings if settings is not None else load_settings()
    tmux_bridge = (
        bridge
        if bridge is not None
        else TmuxBridge(
            session=cfg.tmux_session,
            timeout_seconds=cfg.timeout_seconds,
            stable_seconds=cfg.stable_seconds,
            poll_interval=cfg.poll_interval,
            sandbox_dir=cfg.sandbox_dir,
            agy_model=cfg.agy_model,
        )
    )

    api = FastAPI(title="agy-bridge", version="1.0.0")
    api.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["*"],
    )

    def verify_api_key(x_api_key: str | None = Header(default=None)) -> None:
        if not cfg.proxy_secret:
            raise HTTPException(
                status_code=503,
                detail="Server misconfigured: PROXY_SECRET is not set",
            )
        if not x_api_key or not hmac.compare_digest(x_api_key, cfg.proxy_secret):
            raise HTTPException(
                status_code=401,
                detail="Invalid or missing x-api-key header",
            )

    async def _execute_prompt(raw_prompt: str) -> str:
        prompt = raw_prompt.strip()
        if not prompt:
            raise HTTPException(status_code=400, detail="Prompt must not be empty")
        try:
            return await tmux_bridge.ask(prompt)
        except TmuxSessionNotFoundError as exc:
            logger.warning("Session unavailable: %s", exc)
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except TmuxTimeoutError as exc:
            logger.warning("Generation timed out: %s", exc)
            raise HTTPException(status_code=504, detail=str(exc)) from exc
        except TmuxError as exc:
            logger.error("tmux bridge error: %s", exc)
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @api.get("/health")
    async def health() -> dict[str, object]:
        active = await tmux_bridge.is_active()
        return {
            "status": "ok",
            "session": cfg.tmux_session,
            "tmux_active": active,
        }

    @api.get(
        "/ask",
        response_class=PlainTextResponse,
        dependencies=[Depends(verify_api_key)],
    )
    async def ask_query(q: str = Query(..., min_length=1)) -> PlainTextResponse:
        reply = await _execute_prompt(q)
        return PlainTextResponse(content=reply)

    @api.get(
        "/ask:{prompt_path:path}",
        response_class=PlainTextResponse,
        dependencies=[Depends(verify_api_key)],
    )
    async def ask_colon_path(prompt_path: str) -> PlainTextResponse:
        decoded = unquote(prompt_path)
        reply = await _execute_prompt(decoded)
        return PlainTextResponse(content=reply)

    @api.post("/api/ask", dependencies=[Depends(verify_api_key)])
    async def ask_json(payload: AskRequest) -> dict[str, str]:
        reply = await _execute_prompt(payload.prompt)
        return {"reply": reply}

    @api.post("/reset", dependencies=[Depends(verify_api_key)])
    async def reset_session() -> dict[str, str]:
        try:
            await tmux_bridge.reset()
        except TmuxError as exc:
            logger.error("Failed to reset session: %s", exc)
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        return {"status": "reset", "session": cfg.tmux_session}

    return api


app = create_app()

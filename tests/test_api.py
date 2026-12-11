from fastapi.testclient import TestClient

from main import (
    Settings,
    TmuxSessionNotFoundError,
    TmuxTimeoutError,
    create_app,
)


class FakeBridge:
    def __init__(self, active: bool = True, error: Exception | None = None):
        self.active = active
        self.error = error
        self.reset_called = False
        self.last_prompt: str | None = None

    async def is_active(self) -> bool:
        return self.active

    async def ask(self, prompt: str) -> str:
        self.last_prompt = prompt
        if self.error is not None:
            raise self.error
        return f"reply: {prompt}"

    async def reset(self) -> None:
        self.reset_called = True


def _make_client(
    secret: str = "top-secret",
    active: bool = True,
    error: Exception | None = None,
) -> tuple[TestClient, FakeBridge]:
    bridge = FakeBridge(active=active, error=error)
    settings = Settings(proxy_secret=secret, tmux_session="agy-bot")
    app = create_app(settings=settings, bridge=bridge)
    return TestClient(app), bridge


def test_health_is_public_and_reports_tmux_status():
    client, _ = _make_client(active=True)
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "session": "agy-bot", "tmux_active": True}

    client_down, _ = _make_client(active=False)
    resp_down = client_down.get("/health")
    assert resp_down.status_code == 200
    assert resp_down.json() == {
        "status": "ok",
        "session": "agy-bot",
        "tmux_active": False,
    }


def test_protected_endpoints_reject_missing_or_wrong_api_key():
    client, _ = _make_client(secret="top-secret")
    for method, url, kwargs in [
        ("GET", "/ask?q=hi", {}),
        ("GET", "/ask:hi", {}),
        ("POST", "/api/ask", {"json": {"prompt": "hi"}}),
        ("POST", "/reset", {}),
    ]:
        assert client.request(method, url, **kwargs).status_code == 401
        assert (
            client.request(
                method, url, headers={"x-api-key": "wrong"}, **kwargs
            ).status_code
            == 401
        )


def test_empty_proxy_secret_fails_closed():
    client, _ = _make_client(secret="")
    resp = client.get("/ask?q=hi", headers={"x-api-key": ""})
    assert resp.status_code == 503


def test_get_ask_query_returns_plain_text():
    client, _ = _make_client()
    resp = client.get("/ask?q=hello+world", headers={"x-api-key": "top-secret"})
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/plain")
    assert resp.text == "reply: hello world"


def test_get_ask_colon_path_url_decodes_and_returns_plain_text():
    client, _ = _make_client()
    resp = client.get(
        "/ask:what%20is%202%2B2%3F", headers={"x-api-key": "top-secret"}
    )
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/plain")
    assert resp.text == "reply: what is 2+2?"


def test_post_api_ask_returns_json_reply():
    client, _ = _make_client()
    resp = client.post(
        "/api/ask",
        headers={"x-api-key": "top-secret"},
        json={"prompt": "hello"},
    )
    assert resp.status_code == 200
    assert resp.json() == {"reply": "reply: hello"}


def test_post_reset_calls_bridge_reset():
    client, bridge = _make_client()
    resp = client.post("/reset", headers={"x-api-key": "top-secret"})
    assert resp.status_code == 200
    assert resp.json() == {"status": "reset", "session": "agy-bot"}
    assert bridge.reset_called is True


def test_error_mapping_503_on_missing_session_and_504_on_timeout():
    client_503, _ = _make_client(error=TmuxSessionNotFoundError("no session"))
    resp_503 = client_503.get("/ask?q=hi", headers={"x-api-key": "top-secret"})
    assert resp_503.status_code == 503

    client_504, _ = _make_client(error=TmuxTimeoutError("timed out"))
    resp_504 = client_504.post(
        "/api/ask",
        headers={"x-api-key": "top-secret"},
        json={"prompt": "hi"},
    )
    assert resp_504.status_code == 504


def test_cors_headers_present():
    client, _ = _make_client()
    resp = client.options(
        "/api/ask",
        headers={
            "Origin": "https://teams.microsoft.com",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert resp.status_code == 200
    assert "access-control-allow-origin" in resp.headers


def test_all_deliverables_exist_and_script_is_valid():
    import os
    import subprocess
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    expected_files = [
        "main.py",
        "requirements.txt",
        ".env.example",
        "start-session.sh",
        "Caddyfile",
        "agy-bridge.service",
        "README.md",
    ]
    for name in expected_files:
        assert (root / name).is_file(), f"Missing deliverable: {name}"

    script = root / "start-session.sh"
    assert os.access(script, os.X_OK), "start-session.sh must be executable"
    res = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr

    caddyfile = (root / "Caddyfile").read_text()
    assert "your-domain.example.com" in caddyfile
    assert "127.0.0.1:8000" in caddyfile
    assert "flush_interval -1" in caddyfile

    reqs = {
        line.strip()
        for line in (root / "requirements.txt").read_text().splitlines()
        if line.strip()
    }
    assert reqs == {"fastapi", "uvicorn", "python-dotenv"}

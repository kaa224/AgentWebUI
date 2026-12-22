import json
from dataclasses import replace
from uuid import uuid4

import pytest

from agentwebui.acp import AgentError, AgentProcess, RpcError
from agentwebui.config import Settings
from agentwebui.history import History
from agentwebui.server import AGENTS
from .conftest import events


def fixture(home, cwd):
    sid = str(uuid4())
    path = home / "sessions" / f"rollout-2026-01-01T10-00-00-{sid}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [
        ("session_meta", dict(id=sid, cwd=str(cwd))),
        ("response_item", dict(type="message", role="developer", content=[dict(type="input_text", text="private")])),
        ("response_item", dict(type="function_call", name="read", arguments="private")),
        ("response_item", dict(type="message", role="user", content=[dict(type="input_text", text="Привет мир")])),
        ("response_item", dict(type="message", role="assistant", content=[dict(type="output_text", text="Hello!")])),
    ]
    path.write_text("".join(json.dumps(dict(type=k, payload=p)) + "\n" for k, p in rows) + "{")
    return sid, path


def test_history_scope_cache_and_search(tmp_path):
    sid, path = fixture(tmp_path, tmp_path)
    fixture(tmp_path, tmp_path.parent)
    missing, _ = fixture(tmp_path, tmp_path / "gone")
    h = History(tmp_path, Settings(workspace=str(tmp_path)))
    assert {r["id"] for r in h.search("ПРИВЕТ")} == {sid, missing}
    assert not h.search("private")
    assert h.detail(missing)["available"] is False
    assert h.detail(sid)["count"] == 2
    assert h.detail(sid)["log"] == [["", "→ read"]]
    path.write_text(path.read_text().replace("Hello!", "Updated"))
    assert [r["id"] for r in h.search("updated")] == [sid]
    path.rename(tmp_path / "other")
    path.symlink_to(tmp_path / "other")
    assert h.detail(sid) is None


@pytest.fixture
def codex(settings_for, monkeypatch, tmp_path):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setenv("FAKE_MODE", "echo")
    settings = settings_for(codex_history=True)
    return replace(settings, agents=(replace(settings.agents[0], id="codex"),))


async def test_resume_and_reuse(codex, client_for, tmp_path, monkeypatch):
    log = tmp_path / "methods"
    monkeypatch.setenv("FAKE_LOG", str(log))
    sid, _ = fixture(tmp_path, tmp_path)
    missing, _ = fixture(tmp_path, tmp_path / "missing")
    client = await client_for(codex)
    response = await client.post("/api/codex/search", json={"query": sid})
    assert (await response.json())[0]["id"] == sid
    assert response.headers["Cache-Control"] == "no-store"
    assert (await client.post("/api/codex/resume", json={"id": missing})).status == 409
    assert (await client.post("/api/codex/resume", json={"id": "../"})).status == 422
    assert (await client.post("/api/codex/preview", json={"id": sid})).status == 200
    assert not log.exists()
    first = await (await client.post("/api/codex/resume", json={"id": sid})).json()
    assert first["session_id"] == sid and first["replayed"]
    assert first == await (await client.post("/api/codex/resume", json={"id": sid})).json()
    assert "session/new" not in log.read_text() and "session/prompt" not in log.read_text()
    await client.app[AGENTS].get("codex").stop()
    await events(await client.post(f"/api/chats/{first['id']}/messages", json={"text": "next"}))
    assert log.read_text().count("session/load") == 2
    assert log.read_text().count("session/prompt") == 1


async def test_disabled_and_login(codex, client_for):
    client = await client_for(replace(codex, password="test"))
    assert (await client.post("/api/codex/search", json={})).status == 401
    client = await client_for(replace(codex, codex_history=False))
    assert (await client.post("/api/codex/search", json={})).status == 404


@pytest.mark.parametrize("failure", ["wrong-id", "failed", "unsupported"])
async def test_no_new_session_when_context_lost(codex, monkeypatch, failure):
    p = AgentProcess(codex.agents[0])
    await p.start()
    try:
        calls = []

        async def rpc(method, params):
            calls.append(method)
            if failure == "failed":
                raise RpcError(-1, "failed")
            return {"sessionId": "different"}

        p.capabilities["loadSession"] = failure != "unsupported"
        monkeypatch.setattr(p.rpc, "request", rpc)
        with pytest.raises(AgentError):
            await p.open(codex.workspace, "existing")
        assert "session/new" not in calls and not p.sessions
    finally:
        await p.stop()


async def test_checkpoint(codex, client_for, monkeypatch):
    client = await client_for(codex)
    chat = await (await client.post("/api/chats", json={"target": "agent:codex"})).json()

    async def limited(*args):
        raise AgentError("You've hit your usage limit")

    monkeypatch.setattr(AgentProcess, "prompt", limited)
    path = f"/api/chats/{chat['id']}"
    await events(await client.post(path + "/messages", json={"text": "continue"}))
    chat = await (await client.get(path)).json()
    saved = chat["messages"][-1]["meta"]["checkpoint"]
    assert saved["session"] == chat["session_id"] and saved["user_message"] == chat["messages"][0]["id"]

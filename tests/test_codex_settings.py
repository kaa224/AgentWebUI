"""Authenticated UI, local TOML and a scripted ACP session. No account or network required."""
from __future__ import annotations

import asyncio
import sys
import tomllib
from dataclasses import replace
from types import SimpleNamespace

import pytest

from agentwebui import codex_settings
from agentwebui.server import AGENTS, CODEX, TURNS

from .conftest import events

PICKER = "/api/agents/codex/provider"
MEDIUM = {"provider": "openai", "id": "reasoning_effort", "model": "opus", "value": "medium"}


@pytest.fixture
async def setup(tmp_path, settings_for, client_for, monkeypatch):
    cfg = tmp_path / "config.toml"
    cfg.write_text('model_provider="openai"\nmodel="opus"\nmodel_reasoning_effort="high"\n[other]\nkeep=true\n')
    providers = {"openai": {"model": "opus", "catalog": None},
                 "deepseek": {"model": "sonnet", "catalog": "deep.json"}}

    def render(text, provider, model, catalog, tier):
        prefix = f'model_provider="{provider}"\nmodel="{model}"\n'
        if catalog:
            prefix += f'model_catalog_json="{catalog}"\n'
        return prefix + text[text.index("model_reasoning_effort="):]

    def catalog(path):
        levels = ["low", "high"] if path.name == "deep.json" else ["medium", "high"]
        return [{"slug": slug, "default_reasoning_level": levels[0],
                 "supported_reasoning_levels": [{"effort": e} for e in levels]} for slug in ("opus", "sonnet")]

    cli = SimpleNamespace(config_path=lambda: cfg, read_config=lambda p: tomllib.loads(p.read_text()),
                          PROVIDERS=providers, catalog_models=catalog, render=render, service_tier_for=lambda p: None)
    monkeypatch.setattr(codex_settings, "runpy", SimpleNamespace(
        run_path=lambda p: {"load_cli": lambda: cli}))
    helper = tmp_path / "provider"
    helper.write_text(f"""#!{sys.executable}
import json, tomllib
with open({str(cfg)!r}, 'rb') as f:
    print(json.dumps({{"current": tomllib.load(f)["model_provider"], "providers": {list(providers)!r}}}))
""")
    helper.chmod(0o700)
    monkeypatch.setenv("FAKE_CODEX", "1")
    monkeypatch.setenv("FAKE_MODE", "echo")
    monkeypatch.setenv("FAKE_CONFIG", "options")
    monkeypatch.setenv("FAKE_LOG", str(tmp_path / "log"))
    base = settings_for(password="test")
    agent = replace(base.agents[0], id="codex", provider_command=(str(helper),))
    settings = replace(base, agents=(agent,), codex_settings_sync=True)
    client = await client_for(settings)
    assert (await client.post(PICKER, json=MEDIUM)).status == 401
    assert (await client.post("/api/login", json={"password": "test"})).status == 200
    assert (await client.get("/api/agents/codex/options")).status == 200
    return client, cfg


async def test_draft_switch_restore_and_stale_tab(setup):
    client, cfg = setup
    original = cfg.read_text()
    assert (await client.post(PICKER, json=MEDIUM)).status == 200
    assert cfg.read_text() == original.replace("high", "medium")
    reload = await (await client.get("/api/config")).json()
    assert next(o for o in reload["agents"][0]["options"] if o["id"] == "reasoning_effort")["currentValue"] == "medium"
    switch, concurrent = await asyncio.gather(client.post(PICKER, json={"provider": "deepseek"}),
                                                client.post(PICKER, json=MEDIUM))
    assert switch.status == 200 and concurrent.status in (200, 409)
    assert tomllib.loads(cfg.read_text())["model_reasoning_effort"] == "high"
    await client.get("/api/agents/codex/options")
    deep = dict(MEDIUM, provider="deepseek", model="sonnet")
    before = cfg.read_text()
    assert (await client.post(PICKER, json=MEDIUM)).status == 409
    assert (await client.post(PICKER, json=deep)).status == 409
    assert cfg.read_text() == before
    assert (await client.post(PICKER, json=dict(deep, value="low"))).status == 200
    sync = client.app[CODEX]
    sync.select("deepseek", "openai")
    assert sync.current()["reasoning_effort"] == "medium"
    sync.select("openai", "openai", "sonnet", "high")
    assert sync.select("openai", "openai", "opus")["reasoning_effort"] == "medium"
    assert sync.select("openai", "deepseek")["reasoning_effort"] == "low"
    assert tomllib.loads(cfg.read_text())["other"]["keep"]


async def test_selection_during_reply_waits_for_next_prompt(setup, tmp_path):
    client, cfg = setup
    chat = await (await client.post("/api/chats", json={"target": "agent:codex"})).json()
    url = "/api/chats/" + chat["id"]
    await events(await client.post(url + "/messages", json={"text": "first"}))
    session = (await (await client.get(url)).json())["session_id"]
    process = client.app[AGENTS].get("codex")
    client.app[TURNS][chat["id"]] = object()
    try:
        assert (await client.post(url + "/config", json=MEDIUM)).status == 200
        assert process.sessions[session].option("reasoning_effort")["currentValue"] == "high"
        assert (await client.post(PICKER, json={"provider": "deepseek"})).status == 409
    finally:
        client.app[TURNS].pop(chat["id"])
    assert tomllib.loads(cfg.read_text())["model_reasoning_effort"] == "medium"
    await events(await client.post(url + "/messages", json={"text": "second"}))
    saved = await (await client.get(url)).json()
    assert saved["session_id"] == session
    assert saved["messages"][-1]["meta"]["agent_model"] == "Opus · Medium"
    methods = [m for m in (tmp_path / "log").read_text().split() if m.startswith("session/")]
    assert methods[-3:] == ["session/prompt", "session/set_config_option", "session/prompt"]
    assert (await client.post(url + "/config", json=dict(MEDIUM, value="high"))).status == 200
    assert tomllib.loads(cfg.read_text())["model_reasoning_effort"] == "high"

async def test_model_picker_writes_cli_defaults_with_legacy_helper(setup, monkeypatch):
    client, cfg = setup
    cfg.chmod(0o600)
    cli = client.app[CODEX].cli
    render = cli.render
    del cli.service_tier_for
    cli.render = lambda *args: render(*args, None)
    catalog = cli.catalog_models
    cli.catalog_models = lambda path: []
    monkeypatch.setattr(codex_settings, "bundled_models", lambda: catalog(cfg))
    result = await client.post(PICKER, json=dict(MEDIUM, id="model", value="sonnet"))
    assert result.status == 200
    assert tomllib.loads(cfg.read_text()) == {
        "model_provider": "openai", "model": "sonnet", "model_reasoning_effort": "medium",
        "other": {"keep": True}}
    assert cfg.stat().st_mode & 0o777 == 0o600

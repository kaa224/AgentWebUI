import asyncio
from dataclasses import replace

import pytest

from agentwebui import balances
from .test_provider_switch import provider_settings


def test_wallets():
    assert balances.wallet("polza", {"amount": 500, "available": "0"}) == {
        "amounts": [{"value": 0, "currency": "RUB"}]}
    assert balances.wallet("deepseek", {"is_available": False, "balance_infos": [
        {"currency": "USD", "total_balance": "1.25", "granted_balance": "1"}]}) == {
        "amounts": [{"value": 1.25, "currency": "USD"}], "blocked": True}
    for bad in (True, "nan", "inf", "secret"):
        with pytest.raises(ValueError):
            balances.wallet("polza", {"available": bad})


async def test_balances_require_sign_in_and_switcher(settings_for, client_for):
    client = await client_for(settings_for(password="password"))
    assert (await client.get("/api/agents/codex/balances")).status == 401
    client = await client_for(settings_for())
    assert (await client.get("/api/agents/codex/balances")).status == 404


async def test_balances_filter_and_cache(tmp_path, settings_for, client_for, monkeypatch):
    providers = [{"id": name, "name": name} for name in ("polza", "deepseek", "other")]
    settings, _ = provider_settings(tmp_path, settings_for, providers=providers)
    client = await client_for(replace(settings, agents=(replace(settings.agents[0], id="codex"),)))
    calls = []

    async def read(http, provider):
        calls.append(provider)
        return {"status": "denied"} if provider == "deepseek" else balances.wallet(provider, {"available": 3})

    monkeypatch.setattr(balances, "read_account", read)
    url = "/api/agents/codex/balances"
    responses = await asyncio.gather(client.get(url), client.get(url + "?refresh=1"))
    for response in responses:
        assert response.headers["Cache-Control"] == "no-store"
        rows = await response.json()
        assert rows["polza"]["amounts"][0]["value"] == 3
        assert rows["deepseek"]["status"] == "denied"
        assert set(rows) == {"polza", "deepseek"}
    assert sorted(calls) == ["deepseek", "polza"]


async def test_limits_only_return_quota(monkeypatch, tmp_path):
    cli = tmp_path / "codex"
    cli.write_text("""#!/usr/bin/env python3
import sys, json
for line in sys.stdin:
    msg = json.loads(line)
    if 'id' in msg:
        limits = {'primary': {'usedPercent': 87, 'windowDurationMins': 300, 'resetsAt': 123}}
        print(json.dumps({'id': msg['id'], 'result': {'accountId': 'private', 'rateLimits': limits}}), flush=True)
""")
    cli.chmod(0o700)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=":")
    assert await balances.openai_limits() == {"windows": [{"minutes": 300, "left": 13, "reset": 123}]}


async def test_wallet_failure_is_private(monkeypatch):
    class Http:
        def get(self, url, **kwargs):
            assert url == "https://polza.ai/api/v2/balance"
            assert kwargs["allow_redirects"] is False
            raise OSError("private")

    monkeypatch.setenv("POLZA_API_KEY", "private")
    assert await balances.read_account(Http(), "polza") == {"status": "unavailable"}
    monkeypatch.delenv("POLZA_API_KEY")
    assert await balances.read_account(Http(), "polza") == {"status": "no_key"}

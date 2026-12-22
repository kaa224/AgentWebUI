"""Read-only account summaries for the Codex provider picker."""
from __future__ import annotations

import asyncio
import math
import os
import time

import aiohttp

from .acp import Rpc, RpcError

# Never send credentials to a URL supplied by a client or a provider switcher.
WALLETS = {
    "polza": ("POLZA_API_KEY", "https://polza.ai/api/v2/balance"),
    "deepseek": ("DEEPSEEK_API_KEY", "https://api.deepseek.com/user/balance"),
}


def amount(raw, currency):
    if isinstance(raw, bool) or currency not in ("USD", "CNY", "RUB"):
        raise ValueError
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError
    return {"value": value, "currency": currency}


def wallet(provider, data):
    if provider == "polza":
        return {"amounts": [amount(data["available"], "RUB")]}
    amounts = [amount(item["total_balance"], item["currency"]) for item in data["balance_infos"]]
    if not amounts:
        raise ValueError
    return {"amounts": amounts, "blocked": data.get("is_available") is False}


async def openai_limits():
    # Use the signed-in Codex account independently of the current model, without starting a chat.
    proc = await asyncio.create_subprocess_exec(
        "codex", "app-server", "-c", 'model_provider="openai"', stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, start_new_session=True)
    rpc = Rpc(proc.stdout, proc.stdin)
    try:
        await rpc.request("initialize", {"clientInfo": {"name": "agentwebui", "version": "1"}}, timeout=4)
        rpc.notify("initialized", {})
        result = await rpc.request("account/rateLimits/read", {}, timeout=6)
        windows = []
        for key in ("primary", "secondary"):
            limit = result["rateLimits"].get(key)
            if limit:
                windows.append({"minutes": int(limit["windowDurationMins"]),
                                "left": max(0, min(100, 100 - int(limit["usedPercent"]))),
                                "reset": int(limit.get("resetsAt") or 0)})
        return {"windows": windows} if windows else {"status": "unavailable"}
    except RpcError as exc:
        return {"status": "login" if "authentication required" in str(exc) else "unavailable"}
    finally:
        rpc.close()
        proc.stdin.close()
        try:
            await asyncio.wait_for(proc.wait(), 1)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
        rpc.pump.cancel()


async def read_account(http, provider):
    try:
        if provider == "openai":
            return await openai_limits()
        env, url = WALLETS[provider]
        key = os.environ.get(env)
        if not key:
            return {"status": "no_key"}
        async with http.get(url, headers={"Authorization": "Bearer " + key}, allow_redirects=False,
                            timeout=aiohttp.ClientTimeout(total=7)) as response:
            if response.status in (401, 403):
                return {"status": "denied"}
            if response.status == 200:
                return wallet(provider, await response.json())
    except (aiohttp.ClientError, OSError, TimeoutError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
        pass
    return {"status": "unavailable"}


class Balances:
    def __init__(self):
        self.lock = asyncio.Lock()
        self.rows = {}

    async def read(self, http, providers, refresh):
        async with self.lock:
            now = time.time()
            due = [p for p in set(providers) if (p in WALLETS or p == "openai")
                   and now - self.rows.get(p, {}).get("checked", 0) >= (15 if refresh else 120)]
            results = await asyncio.gather(*(read_account(http, p) for p in due))
            for p, result in zip(due, results):
                self.rows[p] = {**result, "checked": int(time.time())}
            return {p: self.rows[p] for p in providers if p in self.rows}

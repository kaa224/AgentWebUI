"""Opt-in integration with the installed Codex provider helper."""
from __future__ import annotations

import json
import os
import re
import runpy
import subprocess
import tempfile
import tomllib
from pathlib import Path
from functools import lru_cache

from .acp import choices_of
from .store import Store


class SelectionError(Exception):
    pass


def render_reasoning(text: str, value: str) -> str:
    """Return config text with `model_reasoning_effort` set to `value`.

    Only the first top-level line is touched; the key is inserted right before
    the first TOML table when it is missing. Everything else stays byte-identical.
    """
    lines = text.splitlines()
    head_end = next((i for i, line in enumerate(lines) if line.lstrip().startswith("[")), len(lines))
    for index in range(head_end):
        match = re.match(r"^(\s*model_reasoning_effort\s*=\s*)", lines[index])
        if match:
            lines[index] = f'{match.group(1)}"{value}"'
            break
    else:
        lines.insert(head_end, f'model_reasoning_effort = "{value}"')
        if head_end < len(lines) - 1:
            lines.insert(head_end + 1, "")
    return "\n".join(lines) + "\n"


def write_config_atomic(path: Path, text: str) -> None:
    """Write `text` to `path` keeping the mode; the caller validates the TOML."""
    descriptor, tmp_name = tempfile.mkstemp(prefix=".config.toml.", dir=str(path.parent))
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_name, path.stat().st_mode & 0o777)
        os.replace(tmp_name, path)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise
    dir_fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


@lru_cache(maxsize=1)
def bundled_models() -> list[dict]:
    """The native catalog may not be cached yet when using a custom provider."""
    try:
        raw = subprocess.check_output(["codex", "debug", "models", "--bundled"],
                                      stderr=subprocess.DEVNULL, timeout=5)
        return json.loads(raw)["models"]
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return []


class CodexSettings:
    def __init__(self, helper: str, store: Store):
        self.cli = runpy.run_path(helper)["load_cli"]()
        self.path = self.cli.config_path()
        self.store = store

    def current(self) -> dict:
        cfg = self.cli.read_config(self.path)
        return {"provider": cfg["model_provider"], "model": cfg["model"],
                "reasoning_effort": cfg.get("model_reasoning_effort")}

    def levels(self, provider: str, model: str) -> tuple[list[str], str | None]:
        catalog = self.cli.PROVIDERS[provider]["catalog"] or "models_cache.json"
        models = self.cli.catalog_models(self.path.parent / catalog)
        if not models and provider == "openai":
            models = bundled_models()
        entry = next((m for m in models if m["slug"] == model), {})
        return [v["effort"] for v in entry.get("supported_reasoning_levels") or []], entry.get("default_reasoning_level")

    def options(self, options: list | None, selection: dict) -> list | None:
        if not options:
            return options
        levels, _ = self.levels(selection["provider"], selection["model"])
        result = []
        for option in options:
            if option["id"] == "model":
                option = {**option, "currentValue": selection["model"]}
            elif option["id"] == "reasoning_effort":
                if not levels:
                    continue
                labels = {c["value"]: c for c in choices_of(option)}
                option = {**option, "currentValue": selection["reasoning_effort"],
                          "options": [labels.get(v, {"value": v, "name": v.title()}) for v in levels]}
            result.append(option)
        return result

    def select(self, expected: str, provider: str, model: str | None = None, effort: str | None = None) -> dict:
        """Called under the agent lock. Commit provider, model and effort in a single rename."""
        original = self.path.read_text(encoding="utf-8")
        cfg = tomllib.loads(original)
        old = cfg["model_provider"], cfg["model"]
        if expected != old[0] or provider not in self.cli.PROVIDERS:
            raise SelectionError("Provider changed. Reload before choosing an effort.")
        spec = self.cli.PROVIDERS[provider]
        model = model or self.store.last_codex_model(provider) or spec["model"]
        levels, default = self.levels(provider, model)
        if not levels:
            raise SelectionError("No verified effort levels for this model. Refresh the model catalog.")
        pair = provider, model
        saved = cfg.get("model_reasoning_effort") if old == pair else self.store.codex_effort(*pair)
        initial = ("medium" if pair == ("openai", "gpt-6.3-astra") else
                   "high" if provider == "deepseek" else default)
        if effort is None:
            effort = next(e for e in (saved, initial, default, levels[0]) if e in levels)
        if effort not in levels:
            raise SelectionError(f"{model} does not support this effort. Choose from {', '.join(levels)}.")
        if pair == old and saved == effort:
            return {"provider": provider, "model": model, "reasoning_effort": effort}
        text = original
        if pair != old:
            # Save the departing pair before replacing the authoritative current selection.
            self.store.remember_codex(*old, cfg.get("model_reasoning_effort"))
            catalog = str(self.path.parent / spec["catalog"]) if spec["catalog"] else None
            tier = cfg.get("service_tier")
            if hasattr(self.cli, "service_tier_for"):
                if provider != old[0]:
                    tier = self.cli.service_tier_for(provider)
                text = self.cli.render(text, provider, model, catalog, tier)
            else:
                # The original helper leaves service_tier untouched.
                text = self.cli.render(text, provider, model, catalog)
            cfg.update(model_provider=provider, model=model)
            for key, value in (("model_catalog_json", catalog), ("service_tier", tier)):
                if value is None:
                    cfg.pop(key, None)
                else:
                    cfg[key] = value
        cfg["model_reasoning_effort"] = effort
        text = render_reasoning(text, effort)
        if tomllib.loads(text) != cfg or self.path.read_text(encoding="utf-8") != original:
            raise SelectionError("Codex settings changed. Reload and try again.")
        if original != text:
            write_config_atomic(self.path, text)
        return {"provider": provider, "model": model, "reasoning_effort": effort}

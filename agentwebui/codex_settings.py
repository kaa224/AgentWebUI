"""Opt-in integration with the installed Codex provider helper and its atomic settings writer."""
from __future__ import annotations

import runpy
import tomllib
from pathlib import Path
from types import SimpleNamespace

from .acp import choices_of
from .store import Store


class SelectionError(Exception):
    pass


class CodexSettings:
    def __init__(self, api: str, helper: str, store: Store):
        # Both modules are trusted server configuration, never request parameters.
        self.writer = SimpleNamespace(**runpy.run_path(api))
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
            tier = self.cli.service_tier_for(provider) if provider != old[0] else cfg.get("service_tier")
            text = self.cli.render(text, provider, model, catalog, tier)
            cfg.update(model_provider=provider, model=model)
            for key, value in (("model_catalog_json", catalog), ("service_tier", tier)):
                if value is None:
                    cfg.pop(key, None)
                else:
                    cfg[key] = value
        cfg["model_reasoning_effort"] = effort
        text = self.writer.render_reasoning(text, effort)
        if tomllib.loads(text) != cfg or self.path.read_text(encoding="utf-8") != original:
            raise SelectionError("Codex settings changed. Reload and try again.")
        if original != text:
            self.writer.write_config_atomic(self.path, text)
        return {"provider": provider, "model": model, "reasoning_effort": effort}

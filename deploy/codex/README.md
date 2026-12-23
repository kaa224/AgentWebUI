# Shared CLI selection

Install both executables in /usr/local/sbin, owned by root. The included
codex-provider is the four-provider variant. Keep the existing three-provider
helper on installations without Token Plan. The web service and CLI must use
the same CODEX_HOME, provider credentials and model catalogs.

Set AGENT_CODEX_PROVIDER=/usr/local/sbin/agentwebui-codex-provider and
CODEX_SETTINGS_SYNC=yes in the authenticated service's .env. Remove the old
CODEX_SETTINGS_API setting and restart AgentWebUI when idle.

The picker saves model_provider, model and model_reasoning_effort together.
New CLI processes read those defaults unless invoked with explicit overrides.
A provider switch opens a new chat. Existing conversations keep their own
model and effort. Selecting a model again makes it the CLI default.

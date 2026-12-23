"""Where common services expect their key, so a person picks a name instead of filling in a form.

Only facts about the service belong here: its host and the header it reads. What an agent may DO
with a key is the owner's decision and is never preset.
"""
from __future__ import annotations

_BEARER = {"kind": "header", "header": "Authorization", "prefix": "Bearer "}

PRESETS: dict[str, dict] = {
    "openai": {"label": "OpenAI", "hosts": ["api.openai.com"], "slot": _BEARER},
    "anthropic": {
        "label": "Anthropic", "hosts": ["api.anthropic.com"],
        "slot": {"kind": "header", "header": "x-api-key", "prefix": ""},
    },
    "deepseek": {"label": "DeepSeek", "hosts": ["api.deepseek.com"], "slot": _BEARER},
    "github": {"label": "GitHub API", "hosts": ["api.github.com"], "slot": _BEARER},
    "elevenlabs": {
        "label": "ElevenLabs", "hosts": ["api.elevenlabs.io"],
        "slot": {"kind": "header", "header": "xi-api-key", "prefix": ""},
    },
    "replicate": {"label": "Replicate", "hosts": ["api.replicate.com"], "slot": _BEARER},
    "fal": {
        "label": "fal.ai", "hosts": ["fal.run", "queue.fal.run", "rest.fal.ai"],
        "slot": {"kind": "header", "header": "Authorization", "prefix": "Key "},
    },
}

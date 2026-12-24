#!/usr/bin/env python3
"""Register the stable OpenRouter preset without copying its model policy."""
import json
import sys


def configure(config):
    # Conservative common limits. Keep preset members compatible with this
    # text/tool contract; changing the preset does not change client metadata.
    model = {
        "name": "Central OpenRouter preset",
        "capabilities": {"tools": True, "input": ["text"], "output": ["text"]},
        "limit": {"context": 65536, "output": 8192},
        "variants": [{"id": "high", "body": {"reasoning": {"effort": "high"}}}],
    }
    config.setdefault("providers", {}).setdefault("openrouter", {}).setdefault(
        "models", {})["@preset/central"] = model
    config["model"] = "openrouter/@preset/central"
    # OpenCode otherwise selects its own cheap catalog model for titles and
    # other auxiliary tasks, bypassing the owner's preset and spending policy.
    for name in ("title", "summary", "compaction"):
        config.setdefault("agents", {}).setdefault(name, {})["model"] = (
            "openrouter/@preset/central#high")
    return config


if __name__ == "__main__":
    print(json.dumps(configure(json.load(sys.stdin))))

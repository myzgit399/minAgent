"""CLI entry point for the Refresh-LLMs skill.

Usage: python -m hermes_cli.refresh_llms_cli [--no-grok-sync]
Prints a JSON report to stdout.  Never prints credentials.
"""

from __future__ import annotations

import argparse
import json
import sys


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Refresh the static model catalog (config.yaml + grok config.toml)")
    parser.add_argument("--no-grok-sync", action="store_true", help="do not touch ~/.grok/config.toml")
    args = parser.parse_args(argv)

    try:
        from hermes_cli.model_catalog_refresh_static import refresh_static_catalog

        report = refresh_static_catalog(sync_grok=not args.no_grok_sync)
    except Exception as exc:  # pragma: no cover - last-resort guard
        report = {"ok": False, "reason": f"{type(exc).__name__}: {exc}"}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())

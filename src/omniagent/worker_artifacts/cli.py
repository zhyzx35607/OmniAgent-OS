"""Deterministic versioned JSONL commands for worker artifact exchange."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from omniagent.artifact_store import FileArtifactStore

from .exchange import ArtifactManifest, WorkerArtifactExchange

CLI_VERSION = 1


def _emit(record: dict[str, Any]) -> None:
    print(json.dumps(record, sort_keys=True, separators=(",", ":"), allow_nan=False))


def _manifest(path: str) -> ArtifactManifest:
    value = json.loads(Path(path).read_text(encoding="utf-8"))
    return ArtifactManifest.from_dict(value)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="omniagent-worker-artifacts")
    parser.add_argument("--store", required=True)
    parser.add_argument("--max-artifact-bytes", type=int, default=1 << 30)
    commands = parser.add_subparsers(dest="command", required=True)
    ingest = commands.add_parser("ingest")
    ingest.add_argument("--media-type", required=True)
    ingest.add_argument("--producer-run", required=True)
    ingest.add_argument("--run-scope")
    ingest.add_argument("--provenance", default="{}")
    ingest.add_argument("--provenance-link", action="append", default=[])
    verify = commands.add_parser("verify")
    verify.add_argument("--manifest", required=True)
    inspect = commands.add_parser("inspect")
    inspect.add_argument("--manifest", required=True)
    args = parser.parse_args(argv)
    if args.max_artifact_bytes < 0:
        parser.error("--max-artifact-bytes must be non-negative")
    try:
        store = FileArtifactStore(args.store, max_artifact_bytes=args.max_artifact_bytes)
        exchange = WorkerArtifactExchange(store, max_transfer_bytes=args.max_artifact_bytes)

        if args.command == "ingest":
            provenance = json.loads(args.provenance)
            if not isinstance(provenance, dict):
                raise ValueError("--provenance must be a JSON object")
            manifest = exchange.publish(
                sys.stdin.buffer,
                media_type=args.media_type,
                producer_run=args.producer_run,
                provenance=provenance,
                provenance_links=args.provenance_link,
                run_scope=args.run_scope,
            )
            _emit(
                {"cli_version": CLI_VERSION, "operation": "ingest", "manifest": manifest.to_dict()}
            )
        else:
            manifest = _manifest(args.manifest)
            if args.command == "verify":
                byte_length = exchange.verify(manifest)
                _emit(
                    {
                        "cli_version": CLI_VERSION,
                        "operation": "verify",
                        "status": "ok",
                        "digest": manifest.digest,
                        "byte_length": byte_length,
                    }
                )
            else:
                _emit(
                    {
                        "cli_version": CLI_VERSION,
                        "operation": "inspect",
                        "manifest": manifest.to_dict(),
                    }
                )
        return 0
    except (OSError, ValueError, json.JSONDecodeError) as error:
        _emit(
            {
                "cli_version": CLI_VERSION,
                "operation": args.command,
                "status": "error",
                "error": str(error),
            }
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

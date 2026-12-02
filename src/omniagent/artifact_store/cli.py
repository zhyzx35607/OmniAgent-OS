"""Deterministic JSONL interface for local artifact exchange."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

from .store import ArtifactRef, FileArtifactStore


def _json_line(value: Any) -> None:
    print(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="omniagent-artifacts")
    parser.add_argument("--store", required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    put = commands.add_parser("put")
    put.add_argument("--media-type", required=True)
    put.add_argument("--producer-run", required=True)
    put.add_argument("--run-scope")
    put.add_argument("--task-id", default="default")
    put.add_argument("--parent-digest", action="append", default=[])
    put.add_argument("--provenance", default="{}")
    ingest = commands.add_parser("ingest")
    ingest.add_argument("--media-type", required=True)
    ingest.add_argument("--producer-run", required=True)
    ingest.add_argument("--run-scope")
    ingest.add_argument("--task-id", default="default")
    ingest.add_argument("--parent-digest", action="append", default=[])
    ingest.add_argument("--provenance", default="{}")
    get = commands.add_parser("get")
    get.add_argument("--reference", required=True)
    get.add_argument("--output", required=True)
    get.add_argument("--authorize-run", action="append")
    fetch = commands.add_parser("fetch")
    fetch.add_argument("--reference", required=True)
    fetch.add_argument("--output", required=True)
    fetch.add_argument("--authorize-run", action="append")
    resolve = commands.add_parser("resolve")
    resolve.add_argument("--reference", required=True)
    commands.add_parser("audit")
    inspect = commands.add_parser("inspect")
    inspect.add_argument("--digest", required=True)
    verify = commands.add_parser("verify")
    verify.add_argument("--digest")
    commands.add_parser("list")
    commands.add_parser("gc")
    commands.add_parser("collection-plan")
    args = parser.parse_args(argv)
    store = FileArtifactStore(args.store)

    if args.command in {"put", "ingest"}:
        provenance = json.loads(args.provenance)
        reference = store.publish(
            sys.stdin.buffer, media_type=args.media_type, producer_run=args.producer_run,
            provenance=provenance, run_scope=args.run_scope, task_id=args.task_id,
            parent_digests=args.parent_digest,
        )
        _json_line({"ok": True, "reference": reference.to_dict()})
    elif args.command == "resolve":
        reference = ArtifactRef.from_dict(json.loads(Path(args.reference).read_text()))
        _json_line({"ok": True, "reference": reference.to_dict()})
    elif args.command in {"get", "fetch"}:
        reference = ArtifactRef.from_dict(json.loads(Path(args.reference).read_text()))
        destination = Path(args.output)
        destination.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(
            dir=destination.parent, prefix=f".{destination.name}."
        )
        try:
            with os.fdopen(descriptor, "wb") as output:
                for chunk in store.open(reference, authorized_runs=args.authorize_run):
                    output.write(chunk)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, destination)
        finally:
            Path(temporary).unlink(missing_ok=True)
        _json_line({"ok": True, "digest": reference.digest, "size": reference.size,
                    "output": args.output})
    elif args.command == "verify":
        _json_line({"ok": True, "artifacts": store.verify(args.digest)})
    elif args.command == "inspect":
        _json_line({"ok": True, **store.inspect(args.digest)})
    elif args.command == "collection-plan":
        _json_line({"ok": True, **store.collection_plan()})
    elif args.command == "list":
        _json_line({"ok": True, "artifacts": store.list_artifacts()})
    elif args.command == "gc":
        _json_line({"ok": True, **store.garbage_collect()})
    else:
        _json_line({"ok": True, "artifacts": store.audit()})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

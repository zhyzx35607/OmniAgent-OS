import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from omniagent.cli import main
from omniagent.trace import (
    OTLPExporter,
    Span,
    SpanContext,
    retry_context,
    retry_span,
    span_context,
)


def test_context_is_deterministic_and_retry_links_prior_attempt():
    root = span_context("run", "agent", "root")
    child = span_context("run", "tool", "search", root)
    retry = retry_context("run", 2, child, root)
    assert span_context("run", "agent", "root") == root
    assert child.parent_span_id == root.span_id
    assert retry.parent_span_id == root.span_id
    assert retry.span_id != child.span_id
    assert retry_span("run", 2, child, 1, 2, root).links == (child,)


def test_export_flushes_and_redacts_to_local_receiver():
    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            received.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *_):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        root = SpanContext("a" * 32, "b" * 16)
        child = SpanContext(root.trace_id, "c" * 16, root.span_id)
        exporter = OTLPExporter(f"http://127.0.0.1:{server.server_port}/v1/traces", batch_size=1)
        exporter.export([
            Span(
                root, "agent", 1, 2,
                attributes={"agent.name": "worker", "prompt": "SECRET PROMPT"},
            ),
            Span(child, "tool", 2, 3, status="ERROR", attributes={"credential": "SENTINEL"}),
        ])
        report = exporter.shutdown()
        serialized = json.dumps(received)
        assert len(received) == 2
        records = [item["resourceSpans"][0]["scopeSpans"][0]["spans"][0] for item in received]
        assert records[1]["parentSpanId"] == records[0]["spanId"]
        assert records[1]["status"]["code"] == 2
        assert "SECRET PROMPT" not in serialized and "SENTINEL" not in serialized
        assert report["redactions"] == 2
        assert report["export_failures"] == report["dropped_spans"] == 0
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def test_export_queue_is_bounded():
    exporter = OTLPExporter("http://127.0.0.1:1", batch_size=1, queue_size=1)
    exporter._send = lambda spans: None
    exporter.export([Span(SpanContext("a" * 32, f"{i:016x}"), "x", 0, 0) for i in range(4)])
    report = exporter.shutdown()
    assert report["dropped_spans"] == 3


def test_export_cli_reports_counts_drops_redactions_and_failures(tmp_path, monkeypatch, capsys):
    from omniagent.trace import EventLedger

    ledger = EventLedger(tmp_path / "events.sqlite")
    for index in range(3):
        ledger.append("run", "agent", index, {"prompt": "SECRET", "agent.name": "worker"})
    monkeypatch.setattr(sys, "argv", ["omniagent", "export", "run", "--store",
                                      str(tmp_path / "events.sqlite"), "--endpoint",
                                      "http://127.0.0.1:1", "--queue-size", "1"])
    main()
    report = json.loads(capsys.readouterr().out)
    assert report == {"attempted_spans": 3, "dropped_spans": 2, "export_failures": 1,
                      "exported_spans": 0, "redactions": 1, "run_id": "run", "span_count": 3}

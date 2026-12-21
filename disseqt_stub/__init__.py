"""Local stand-in for the Disseqt SDK.

Mirrors the interface described in the engagement brief so the real SDK can be
dropped in by changing one import:

    from disseqt_stub import DisseqtAgenticClient, SpanType      # PoC
    # from disseqt import DisseqtAgenticClient, SpanType         # production

Spans are written as JSON lines to runs/traces.jsonl; the dashboard reads them.
"""
import json
import time
import uuid
from contextlib import contextmanager
from enum import Enum
from pathlib import Path
from threading import Lock


class SpanType(str, Enum):
    AGENT_EXEC = "AGENT_EXEC"
    MODEL_EXEC = "MODEL_EXEC"
    TOOL_EXEC = "TOOL_EXEC"
    HUMAN_REVIEW = "HUMAN_REVIEW"     # oversight evidence (feeds Art 14 in Use Case 2)
    VALIDATION = "VALIDATION"


class Span:
    def __init__(self, client, span_type, name, trace_id, parent_id, attributes):
        self.client = client
        self.span_id = uuid.uuid4().hex[:16]
        self.type = span_type
        self.name = name
        self.trace_id = trace_id
        self.parent_id = parent_id
        self.attributes = dict(attributes or {})
        self.start = time.time()
        self.status = "OK"

    def set(self, **kw):
        self.attributes.update(kw)

    def to_dict(self):
        return {
            "span_id": self.span_id,
            "trace_id": self.trace_id,
            "parent_id": self.parent_id,
            "type": self.type.value,
            "name": self.name,
            "start": self.start,
            "duration_ms": round((self.end - self.start) * 1000, 2),
            "status": self.status,
            "project_id": self.client.project_id,
            "service_name": self.client.service_name,
            "application_id": self.client.application_id,
            "attributes": self.attributes,
        }


class DisseqtAgenticClient:
    def __init__(self, project_id: str, service_name: str, application_id: str,
                 sink: str = "runs/traces.jsonl"):
        self.project_id = project_id
        self.service_name = service_name
        self.application_id = application_id
        self.sink = Path(sink)
        self.sink.parent.mkdir(parents=True, exist_ok=True)
        self._lock = Lock()
        self._stack: dict[str, list[str]] = {}

    @contextmanager
    def span(self, span_type: SpanType, name: str, trace_id: str, **attributes):
        stack = self._stack.setdefault(trace_id, [])
        s = Span(self, span_type, name, trace_id, stack[-1] if stack else None, attributes)
        stack.append(s.span_id)
        try:
            yield s
        except Exception as e:
            s.status = "ERROR"
            s.set(error=repr(e))
            raise
        finally:
            s.end = time.time()
            stack.pop()
            self._emit(s.to_dict())

    def _emit(self, record: dict):
        with self._lock, self.sink.open("a") as f:
            f.write(json.dumps(record, default=str) + "\n")

    def read_trace(self, trace_id: str) -> list[dict]:
        if not self.sink.exists():
            return []
        out = []
        for line in self.sink.read_text().splitlines():
            r = json.loads(line)
            if r["trace_id"] == trace_id:
                out.append(r)
        return sorted(out, key=lambda r: r["start"])

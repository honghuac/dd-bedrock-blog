"""Run the triage agent and print the resulting span tree locally.

Stands in for looking at the trace in the Datadog UI, so the blog can show
real captured output rather than a screenshot description.
"""

import os

os.environ.setdefault("DD_API_KEY", "placeholder-not-a-real-key")
os.environ.setdefault("DD_SITE", "datadoghq.com")

from ddtrace.llmobs import LLMObs  # noqa: E402

LLMObs.enable(ml_app="bedrock-triage-agent", agentless_enabled=True)

SPANS = []
from ddtrace.trace import tracer  # noqa: E402


def collect(span):
    if span.name in ("urllib3.request",):
        return
    SPANS.append(span)


_orig = tracer._on_span_finish


def _hook(span):
    collect(span)
    return _orig(span)


tracer._on_span_finish = _hook

import triage_agent  # noqa: E402

result = triage_agent.triage(
    "PagerDuty: checkout-api 5xx rate spiking since 09:20 UTC. "
    "Investigate and summarise for the on-call engineer."
)

LLMObs.flush()

print("\n" + "=" * 78)
print("SUMMARY:", result["summary"])
print("EVIDENCE:")
for e in result["evidence"]:
    print("  -", e)

print("\n" + "=" * 78)
print("CAPTURED SPANS")
print("=" * 78)
by_id = {s.span_id: s for s in SPANS}


def depth(s):
    d, cur = 0, s
    while cur.parent_id in by_id:
        cur = by_id[cur.parent_id]
        d += 1
    return d


for s in sorted(SPANS, key=lambda s: s.start_ns):
    kind = s.get_tag("_dd.llmobs.span_kind") or "-"
    model = s.get_tag("_dd.llmobs.model_name") or ""
    provider = s.get_tag("bedrock.request.model_provider") or ""
    toks = ""
    if s.get_metric("_dd.llmobs.input_tokens") is not None:
        toks = (
            f" in={int(s.get_metric('_dd.llmobs.input_tokens'))}"
            f" out={int(s.get_metric('_dd.llmobs.output_tokens'))}"
        )
    extra = f" model={model} provider={provider}{toks}" if model else ""
    print(
        f"{'  ' * depth(s)}{s.name:<26} kind={kind:<9} "
        f"{s.duration * 1000:7.0f}ms{extra}"
    )

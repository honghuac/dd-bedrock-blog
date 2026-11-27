# Datadog Agent Observability for Kimi K3 and Grok on Amazon Bedrock

A blog post and the runnable lab behind it: instrumenting a two-model agent on
Amazon Bedrock with Datadog Agent Observability, and putting it behind the
Datadog AI Gateway.

**[Read the post → `blog.md`](blog.md)**

Every code sample and every trace in the post is real output captured against a
live Bedrock account, not illustrative pseudocode. That includes the findings
that are less flattering — a ddtrace model-ID parsing bug, unrendered reasoning
content, and a 30× latency gap between two Grok versions in the same region.

## The lab

| File | What it does |
|---|---|
| `lab/triage_agent.py` | The agent itself. Kimi K3 plans and calls tools, Grok 4.7 summarises, both through the Bedrock Converse API. Annotated with the `@workflow` / `@agent` / `@tool` decorators. |
| `lab/run_traced.py` | Runs the agent and prints the resulting span tree locally, standing in for the Datadog UI. |
| `lab/span_dump.py` | Registers an LLMObs processor to show exactly what the Bedrock auto-instrumentation emits per span. |
| `lab/fake_intake.py` | A stand-in Datadog Agent that prints the LLM Observability payload, used to inspect fields the processor-facing object hides. |

## Running it

```bash
python -m venv .venv && .venv/bin/pip install ddtrace boto3
.venv/bin/python lab/run_traced.py
```

Requires AWS credentials with `bedrock:InvokeModel` on the Kimi and Grok
inference profiles — see the IAM policy in the post. No Datadog account is
needed for the lab: the scripts print spans locally rather than shipping them.

## Verified against

- Region `ap-southeast-1`, models `global.moonshotai.kimi-k3` and `global.xai.grok-4.7`
- `ddtrace` 4.17.2, `boto3` 1.44.12, Python 3.10
- Datadog Agent Observability (GA); Datadog AI Gateway (Preview)

Measured late November 2026. Model availability, latency and the ddtrace
parsing behaviour described may change — re-run the checks before relying on
them.

"""Capture exactly what ddtrace's Bedrock auto-instrumentation emits.

Registers an LLMObs processor so every span is printed locally instead of
being inspected in the Datadog UI. Nothing usable is sent anywhere: the API
key is a placeholder and the export simply fails in the background.

Run:  .venv/bin/python lab/span_dump.py
"""

import json
import os

os.environ.setdefault("DD_API_KEY", "placeholder-not-a-real-key")
os.environ.setdefault("DD_SITE", "datadoghq.com")

from ddtrace.llmobs import LLMObs  # noqa: E402

CAPTURED = []


def processor(span):
    CAPTURED.append(span)
    return span


LLMObs.enable(
    ml_app="bedrock-span-probe",
    agentless_enabled=True,
    integrations_enabled=True,
)
LLMObs.register_processor(processor)

import boto3  # noqa: E402  -- imported after enable() so patching applies

MODELS = {
    "kimi": "global.moonshotai.kimi-k3",
    "grok": "global.xai.grok-4.7",
}

from botocore.config import Config  # noqa: E402

# Bedrock returns transient ServiceUnavailableException on these newer model
# endpoints; adaptive retries absorb it.
client = boto3.client(
    "bedrock-runtime",
    region_name="ap-southeast-1",
    config=Config(retries={"max_attempts": 6, "mode": "adaptive"}),
)

for label, model_id in MODELS.items():
    try:
        resp = client.converse(
            modelId=model_id,
            messages=[
                {"role": "user", "content": [{"text": "Name one AWS region. Two words max."}]}
            ],
            inferenceConfig={"maxTokens": 64},
        )
    except Exception as exc:
        print(f"[{label}] {model_id} -> FAILED {type(exc).__name__}: {exc}")
        continue
    text = "".join(c.get("text", "") for c in resp["output"]["message"]["content"])
    print(f"[{label}] {model_id} -> {text.strip()!r} usage={resp['usage']}")

LLMObs.flush()

print("\n" + "=" * 72)
print(f"CAPTURED {len(CAPTURED)} LLMObs span(s)")
print("=" * 72)
for span in CAPTURED:
    print("type:", type(span))
    print("public attrs:", [a for a in dir(span) if not a.startswith("__")])
    for attr in [a for a in dir(span) if not a.startswith("__")]:
        try:
            val = getattr(span, attr)
        except Exception as exc:
            val = f"<error {exc}>"
        if callable(val):
            continue
        print(f"  {attr} = {json.dumps(val, default=str)[:400]}")
    print("-" * 72)

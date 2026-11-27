"""Two-model incident triage agent on Amazon Bedrock, traced by Datadog.

Kimi K3 plans and decides which tools to call; Grok 4.7 writes the final
summary. Both run on Bedrock through the Converse API, so one boto3 client
and one ddtrace integration cover both.

Span shape produced:

    triage_incident            workflow
      kimi_planner             agent
        bedrock-runtime.command  llm    (Kimi K3, auto-instrumented)
        get_error_rate         tool
        recent_deploys         tool
      grok_summarizer          agent
        bedrock-runtime.command  llm    (Grok 4.7, auto-instrumented)
"""

import json
import os

import boto3
from botocore.config import Config

REGION = os.environ.get("AWS_REGION", "ap-southeast-1")
PLANNER_MODEL = "global.moonshotai.kimi-k3"
SUMMARY_MODEL = "global.xai.grok-4.7"

# Bedrock returns transient ServiceUnavailableException on these endpoints.
bedrock = boto3.client(
    "bedrock-runtime",
    region_name=REGION,
    config=Config(retries={"max_attempts": 6, "mode": "adaptive"}),
)

from ddtrace.llmobs.decorators import agent, tool, workflow  # noqa: E402

# --------------------------------------------------------------------------
# Tools. @tool makes each call its own span, so a slow or failing tool is
# visible as a child of the agent rather than hidden inside its latency.
# --------------------------------------------------------------------------

FAKE_METRICS = {
    "checkout-api": {"error_rate": 11.4, "baseline": 0.3},
    "payments-worker": {"error_rate": 0.2, "baseline": 0.2},
}


@tool
def get_error_rate(service: str) -> str:
    row = FAKE_METRICS.get(service)
    if not row:
        return f"No metrics for {service}."
    return (
        f"{service}: error rate {row['error_rate']}% "
        f"(baseline {row['baseline']}%)"
    )


@tool
def recent_deploys(service: str) -> str:
    return f"{service}: 2 deploys in the last hour, latest v4.12.0 at 09:14 UTC."


TOOL_IMPLS = {"get_error_rate": get_error_rate, "recent_deploys": recent_deploys}

TOOL_CONFIG = {
    "tools": [
        {
            "toolSpec": {
                "name": "get_error_rate",
                "description": "Current error rate for a service versus its baseline.",
                "inputSchema": {
                    "json": {
                        "type": "object",
                        "properties": {"service": {"type": "string"}},
                        "required": ["service"],
                    }
                },
            }
        },
        {
            "toolSpec": {
                "name": "recent_deploys",
                "description": "Deployments for a service in the last hour.",
                "inputSchema": {
                    "json": {
                        "type": "object",
                        "properties": {"service": {"type": "string"}},
                        "required": ["service"],
                    }
                },
            }
        },
    ]
}


def _text_of(message: dict) -> str:
    return "".join(b.get("text", "") for b in message.get("content", []) if "text" in b)


# --------------------------------------------------------------------------
# Agents
# --------------------------------------------------------------------------


@agent(name="kimi_planner")
def plan(alert: str, max_turns: int = 4) -> list[str]:
    """Kimi K3 decides which tools to call and returns the evidence gathered."""
    messages = [{"role": "user", "content": [{"text": alert}]}]
    evidence: list[str] = []

    for _ in range(max_turns):
        resp = bedrock.converse(
            modelId=PLANNER_MODEL,
            messages=messages,
            toolConfig=TOOL_CONFIG,
            inferenceConfig={"maxTokens": 2048},
            system=[
                {
                    "text": "You are an SRE triage planner. Gather evidence with the "
                    "tools, then stop. Do not write the final report."
                }
            ],
        )
        out = resp["output"]["message"]
        messages.append(out)

        if resp.get("stopReason") != "tool_use":
            break

        results = []
        for block in out.get("content", []):
            if "toolUse" not in block:
                continue
            call = block["toolUse"]
            impl = TOOL_IMPLS.get(call["name"])
            result = impl(**call["input"]) if impl else f"No such tool {call['name']}"
            evidence.append(f"{call['name']}({call['input']}) -> {result}")
            results.append(
                {
                    "toolResult": {
                        "toolUseId": call["toolUseId"],
                        "content": [{"text": result}],
                    }
                }
            )
        messages.append({"role": "user", "content": results})

    return evidence


@agent(name="grok_summarizer")
def summarize(alert: str, evidence: list[str]) -> str:
    """Grok 4.7 turns the planner's evidence into an on-call summary."""
    body = "\n".join(evidence) if evidence else "No evidence gathered."
    resp = bedrock.converse(
        modelId=SUMMARY_MODEL,
        messages=[
            {
                "role": "user",
                "content": [
                    {"text": f"Alert:\n{alert}\n\nEvidence:\n{body}\n\n"
                             f"Write a 2-sentence on-call summary with a likely cause."}
                ],
            }
        ],
        inferenceConfig={"maxTokens": 2048},
    )
    return _text_of(resp["output"]["message"]).strip()


@workflow(name="triage_incident")
def triage(alert: str) -> dict:
    evidence = plan(alert)
    return {"evidence": evidence, "summary": summarize(alert, evidence)}


if __name__ == "__main__":
    alert_text = (
        "PagerDuty: checkout-api 5xx rate spiking since 09:20 UTC. "
        "Investigate and summarise for the on-call engineer."
    )
    print(json.dumps(triage(alert_text), indent=2))

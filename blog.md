# Watching the Machines Think: Datadog Agent Observability for Kimi K3 and Grok on Amazon Bedrock

*A hands-on guide to instrumenting multi-model agents on Amazon Bedrock with Datadog Agent Observability and the Datadog AI Gateway.*

---

## The problem with agents is that you can't see them

A traditional web service is easy to reason about. A request comes in, some code runs, a response goes out. When it breaks, you look at the stack trace.

An agent is not like that. You hand it a goal, and it decides — at runtime, differently each time — how many model calls to make, which tools to invoke, in what order, and when to stop. Two identical inputs can produce a three-step run and a eleven-step run. The cost of a single user request is not a constant; it is an emergent property of a decision loop you did not write.

This breaks the usual instincts in specific ways:

**Latency is a tree, not a number.** A 40-second agent run might be one slow model call, or eight fast ones, or a tool that silently retried six times. The aggregate tells you nothing about which.

**Cost is unbounded by default.** Every planning turn resends the accumulated conversation. Token spend grows superlinearly with the number of steps, and a loop that takes two extra turns on 5% of requests can quietly double your bill.

**Failure is often silent.** An agent that calls the wrong tool, gets a useless result, and confidently summarises it has produced a 200 OK and a wrong answer. Nothing in your HTTP metrics will ever go red.

**Multi-model makes all of this worse.** The moment you route planning to one model and summarisation to another — a genuinely good architecture — you need per-model latency, per-model token spend, and per-model error rates, or you cannot tell which half of your system is the problem.

Amazon Bedrock now makes multi-model trivially easy. Its catalogue is no longer just Anthropic and Amazon; as of this writing it serves Moonshot AI's Kimi, xAI's Grok, Z.AI, OpenAI, Cohere and TwelveLabs behind a single API. You can switch models by changing a string.

That is exactly why you need observability. When the cost of trying a different model drops to one string, the number of models in your production path goes up, and the question "which model is making this slow and expensive" becomes a daily one.

This post builds a working two-model agent on Bedrock — **Kimi K3** as the planner, **Grok 4.7** as the summariser — instruments it with **Datadog Agent Observability**, and puts it behind the **Datadog AI Gateway**. Every code sample and every trace in this post was run against a live Bedrock account. Where something did not work as the documentation suggests, I have said so.

---

## Part 1: What Agent Observability actually gives you

Datadog's docs now title this product **Agent Observability** (the URL paths and SDK namespaces still read `llm_observability`, and older material calls it LLM Observability — they are the same product). Its core idea is simple:

> Each request fulfilled by your application is represented as a trace.

A trace is the whole agent run. Inside it, spans represent each decision the agent made. Datadog defines seven span kinds:

| Span kind | Represents | Valid as trace root |
|---|---|---|
| `llm` | A single model inference | Yes |
| `workflow` | A fixed, predetermined sequence | Yes |
| `agent` | A dynamic, model-driven loop | Yes |
| `tool` | A call out to a function or API | No |
| `task` | A unit of work inside a workflow | No |
| `embedding` | An embedding call | No |
| `retrieval` | A vector/document lookup | No |

The distinction between `workflow` and `agent` is the one that matters conceptually. A workflow is a sequence *you* decided. An agent is a sequence *the model* decided. Tagging them differently is what lets you later ask "how many steps did the model choose this time, and how much did that cost" — a question that is meaningless for ordinary code.

What you get on top of the trace tree:

- **Per-span inputs and outputs** — the actual prompts and completions, not just timings. This is the difference between knowing a request was slow and knowing what the model was asked.
- **Token usage and cost**, per span and aggregated. Notably, Datadog states that sampling does not affect token and cost metrics — those "remain based on 100% of your application's instrumented traffic", so you can sample traces aggressively without corrupting your cost reporting.
- **An out-of-the-box Operational Insights dashboard** for cost, latency and usage trends.
- **Patterns** — automated topic clustering over production traffic, so you can see what users are actually asking for rather than what you assumed.
- **Insights** — automatic detection of recurring cost and reliability problems with a suggested root cause, requiring no configuration.
- **Evaluations** — managed evaluators, custom evaluations submitted through the SDK, and a NeMo integration.
- **Sensitive Data Scanner integration**, natively wired in, so prompts and completions are scanned and redacted before they are stored. Datadog also advertises prompt-injection identification as an evaluation.

Pricing is metered on **LLM spans ingested**, which is worth internalising early: one agent run with eight model calls is eight billable spans, not one. Architectures that loop more cost more to observe as well as to run.

### How this differs from the Bedrock metrics integration

Datadog also has an Amazon Bedrock integration that pulls `aws.bedrock.*` metrics through AWS metric collection — `aws.bedrock.invocations`, `aws.bedrock.invocation_latency`, `aws.bedrock.input_token_count.sum`, `aws.bedrock.output_token_count.sum`, `aws.bedrock.invocation_throttles`, `aws.bedrock.invocation_client_errors`, `aws.bedrock.invocation_server_errors`, `aws.bedrock.time_to_first_token` and others.

These are not competing products; they answer different questions.

| | Bedrock metrics integration | Agent Observability |
|---|---|---|
| Data shape | Aggregate metrics per model | Per-request traces and spans |
| Content | No prompts or completions | Full inputs, outputs, tool calls |
| Granularity | Per minute, per model | Per request |
| Setup | AWS integration tile | `ddtrace` in your app |
| Answers | "Is Bedrock throttling us?" | "Why did *this* run cost $0.40?" |

Use the integration for capacity and quota — throttles, regional health, account-level token burn. Use Agent Observability for behaviour. Datadog's own Bedrock integration page says as much: "If you are building LLM applications, use LLM Observability to investigate the root cause of issues."

Run both. The integration is the only thing that will tell you that your errors are throttles rather than bugs.

---

## Part 2: Why you also want a gateway

Instrumentation tells you what happened. A gateway lets you *do something* about it, and it solves a set of problems that tracing cannot touch.

Consider what happens as a multi-model agent platform grows inside an organisation. Every team that wants to call a model needs provider credentials. Those credentials get copied into environment variables, CI secrets and notebooks. Nobody can answer which team is spending what, because spend is attributed to one AWS account and one API key. When a provider degrades — and as we will see later in this post, they do — each application has to implement its own fallback. When finance asks for a per-team budget, there is nowhere to put one.

The **Datadog AI Gateway** addresses this by making every model call pass through one control point.

> **Note:** The AI Gateway is in **Preview** at the time of writing. The docs state: "AI Gateway is in Preview. Request access or contact your Customer Success Manager." It is not supported on `app.ddog-gov.com` or `us2.ddog-gov.com`. Check current availability before planning around it.

From the overview: "Datadog's AI Gateway lets you govern how your organization uses large language models (LLMs) by routing agent and application traffic through a single endpoint."

Concretely, it gives you:

**One endpoint, many providers.** Applications send requests to `https://ai-gateway.<YOUR_DATADOG_SITE>/ai/v1`, using the familiar paths `/responses` (OpenAI Responses), `/chat/completions` (OpenAI Chat Completions) and `/messages` (Anthropic Messages). Supported providers include **Amazon Bedrock**, OpenAI, Anthropic, Azure OpenAI, Vertex AI, Azure AI Foundry, Baseten, Fireworks AI, Together AI, TypeSafe, and custom endpoints.

**Credential separation.** Upstream provider keys live in Datadog integration accounts and are never handed to applications. Applications authenticate with a Datadog personal access token or service access token. As the docs put it: "Integration credentials remain separate from the Datadog credential the application uses to call AI Gateway." Your Bedrock IAM role stops being something every service needs.

**Routing and failover.** Routing rules give you a stable `router/<RULE_SLUG>` identifier that applications target instead of a concrete model. Behind it you can configure weighted traffic splits by session, a "Smart" step where a decision model picks the destination, and ordered fallbacks. Fallback triggers on HTTP `401`, `402`, `403`, `408`, `429` or `5xx` — and applies only before a streamed response has started.

This is the direct answer to the Grok availability problem documented in Part 4 of this post: a fallback rule from Grok 4.7 to Grok 4.6 would have absorbed it with no application change.

**Rate limits.** Per-minute ceilings on requests, input tokens or output tokens, with optional longer windows up to 24 hours. Two modes: Alert, and Enforce (which returns HTTP `429` with `gateway_rate_limit`). Longer windows and spend limits are themselves Preview-gated.

**Budgets.** Spend tracked over a UTC day, week or month, in Block mode (HTTP `402`) or Alert-only. This is the control that stops a runaway agent loop becoming a finance incident.

**It feeds Agent Observability.** Requests through the gateway appear as spans, under the `datadog-ai-gateway` application. The gateway and the tracer are two views of the same traffic.

The honest framing: tracing is necessary but passive. The gateway is where governance lives — who may call which model, how much they may spend, and what happens when a provider fails. In a single-team project you can defer it. In an organisation with more than a handful of teams calling models, the credential sprawl alone justifies it.

---

## Part 3: The tutorial

Everything below was executed against a live AWS account in `ap-southeast-1` with `ddtrace` 4.17.2 and `boto3` 1.44.12.

### 3.1 Confirm your Bedrock models and get the right model ID

First, see what your account can actually reach. This is worth doing even if you think you know — the catalogue moves fast:

```bash
aws bedrock list-foundation-models --region ap-southeast-1 \
  --query 'modelSummaries[].providerName' --output text | tr '\t' '\n' | sort -u
```

```
Amazon
Anthropic
Cohere
Moonshot AI
OpenAI
TwelveLabs
Z.AI
xAI
```

Now find our two models:

```bash
aws bedrock list-foundation-models --region ap-southeast-1 \
  --query 'modelSummaries[].modelId' --output text | tr '\t' '\n' \
  | grep -iE 'kimi|grok'
```

```
moonshotai.kimi-k3.1
moonshotai.kimi-k3
xai.grok-4.7
xai.grok-4.6
```

**The first real trap.** Those bare model IDs will not work. Try one and Bedrock rejects it:

```
ValidationException: Invocation of model ID moonshotai.kimi-k3 with
on-demand throughput isn't supported. Retry your request with the ID or
ARN of an inference profile that contains this model.
```

Newer models are on-demand only through an **inference profile**. Ask for the profile ID:

```bash
aws bedrock list-inference-profiles --region ap-southeast-1 \
  --query "inferenceProfileSummaries[?contains(inferenceProfileId,'kimi')
           || contains(inferenceProfileId,'grok')].inferenceProfileId" \
  --output text | tr '\t' '\n'
```

```
global.moonshotai.kimi-k3
global.moonshotai.kimi-k3.1
global.xai.grok-4.7
```

The `global.` prefix is a cross-region profile that routes to wherever capacity exists. Use these IDs everywhere.

**This has an IAM consequence that is easy to get wrong.** Because a global profile may route your request to another region, a policy scoped to one region will fail intermittently and confusingly. You need both the profile ARN in your region and the foundation model ARN in *any* region:

```json
{
  "Version": "2012-10-17",
  "Statement": [{
    "Sid": "InvokeThroughGlobalProfile",
    "Effect": "Allow",
    "Action": ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"],
    "Resource": [
      "arn:aws:bedrock:ap-southeast-1:<ACCOUNT_ID>:inference-profile/global.moonshotai.kimi-k3",
      "arn:aws:bedrock:ap-southeast-1:<ACCOUNT_ID>:inference-profile/global.xai.grok-4.7",
      "arn:aws:bedrock:*::foundation-model/moonshotai.kimi-k3",
      "arn:aws:bedrock:*::foundation-model/xai.grok-4.7"
    ]
  }]
}
```

### 3.2 Call both models through one API

The **Converse** API is the reason multi-model on Bedrock is pleasant: one request shape for every provider. No per-vendor body format, no per-vendor SDK.

```python
import boto3
from botocore.config import Config

bedrock = boto3.client(
    "bedrock-runtime",
    region_name="ap-southeast-1",
    # These newer endpoints return transient ServiceUnavailableException.
    config=Config(retries={"max_attempts": 6, "mode": "adaptive"}),
)

for model_id in ["global.moonshotai.kimi-k3", "global.xai.grok-4.7"]:
    resp = bedrock.converse(
        modelId=model_id,
        messages=[{"role": "user", "content": [{"text": "Name one AWS region."}]}],
        inferenceConfig={"maxTokens": 512},
    )
    print(model_id, resp["usage"])
```

Real output:

```
global.moonshotai.kimi-k3 {'inputTokens': 94, 'outputTokens': 64, 'totalTokens': 158,
                           'cacheReadInputTokens': 0, 'cacheWriteInputTokens': 0}
global.xai.grok-4.7       {'inputTokens': 40, 'outputTokens': 408, 'totalTokens': 448,
                           'cacheReadInputTokens': 0, 'cacheWriteInputTokens': 0}
```

Two models, two vendors, one client, identical call shape.

### 3.3 Turn on Agent Observability

Install the tracer:

```bash
pip install ddtrace
```

There are two ways to enable it. The CLI wrapper, which Datadog notes "automatically turns on all Agent Observability integrations":

```bash
DD_SITE=<YOUR_DATADOG_SITE> DD_API_KEY=<YOUR_API_KEY> DD_LLMOBS_ENABLED=1 \
DD_LLMOBS_ML_APP=<YOUR_ML_APP_NAME> ddtrace-run <YOUR_APP_STARTUP_COMMAND>
```

Or in code — which is what you want inside a Lambda or any entrypoint you control:

```python
from ddtrace.llmobs import LLMObs

LLMObs.enable(
    ml_app="bedrock-triage-agent",
    api_key="<YOUR_DATADOG_API_KEY>",
    site="<YOUR_DATADOG_SITE>",
    agentless_enabled=True,
)
```

> Do not combine the two. Datadog's docs are explicit: "Do not use this setup method with the `ddtrace-run` command."

The environment variables worth knowing:

| Variable | Required | Notes |
|---|---|---|
| `DD_LLMOBS_ENABLED` | Yes | `1` or `true` |
| `DD_SITE` | Yes | Your Datadog site |
| `DD_LLMOBS_ML_APP` | Optional | Required before `ddtrace==3.14.0`; now defaults to `DD_SERVICE` |
| `DD_LLMOBS_AGENTLESS_ENABLED` | Optional, default `false` | Set to `1` when there is no Datadog Agent — e.g. Lambda |
| `DD_API_KEY` | Optional | Needed only in agentless mode |
| `DD_LLMOBS_SAMPLE_RATE` | Optional, default `1.0` | Does not affect token/cost metrics |
| `DD_LLMOBS_SAMPLING_RULES` | Optional | JSON array; needs `ddtrace` 4.16.0+ |

**Agentless or not?** If you are on EC2, ECS or EKS with the Datadog Agent already running, leave agentless off and spans go through the Agent. On Lambda, or anywhere there is no Agent, set `DD_LLMOBS_AGENTLESS_ENABLED=1` and supply `DD_API_KEY`.

#### What gets instrumented automatically

This is the part that surprises people: **you do not have to write any model-specific code**. The `botocore` integration traces Bedrock calls automatically:

- `InvokeModel`
- `InvokeModelWithResponseStream`
- `Converse` — requires `ddtrace>=3.4.0`
- `ConverseStream` — requires `ddtrace>=3.5.0`
- `InvokeAgent` for Bedrock Agents — requires `ddtrace>=3.10.0`, and only traces the outer call unless you set `enableTrace=True`

Note that Datadog's Bedrock integration page lists only `InvokeModel` and `InvokeModelWithResponseStream`; the auto-instrumentation page lists `Converse` too. The auto-instrumentation page is correct — I verified `Converse` tracing end to end below. Embedding calls are explicitly not supported.

#### Verifying it captures non-Anthropic models

Datadog's docs describe token capture as happening "when available", which is vague enough to be worth testing — especially for models like Kimi and Grok that arrived on Bedrock recently. So I captured the raw span.

For a single `Converse` call to `global.moonshotai.kimi-k3`, the emitted span carried:

```
name      bedrock-runtime.command
resource  Converse
service   aws.bedrock-runtime
type      llm

tags:
  _dd.llmobs.span_kind            llm
  _dd.llmobs.model_name           global.moonshotai.kimi-k3
  _dd.llmobs.model_provider       bedrock
  bedrock.request.model_provider  moonshotai
  bedrock.request.model           kimi-k3
  gen_ai.provider.name            amazon_bedrock
  gen_ai.operation.name           llm

metrics:
  _dd.llmobs.input_tokens          86
  _dd.llmobs.output_tokens         118
  _dd.llmobs.total_tokens          204
  _dd.llmobs.cache_read_input_tokens   0
  _dd.llmobs.cache_write_input_tokens  0
```

**Confirmed: model name, provider and full token accounting are captured for non-Anthropic Bedrock models with no extra code.** Prompt and completion content is captured too. Cache token counts come through, which matters for cost attribution once you start using prompt caching.

### 3.4 Build the agent

Auto-instrumentation gives you `llm` spans. It cannot know that two of those calls were a planning loop and a third was a summarisation step — that structure is in your head, and you express it with decorators:

```python
from ddtrace.llmobs.decorators import agent, tool, workflow
```

Here is the triage agent. Kimi K3 plans and calls tools; Grok 4.7 writes the summary.

```python
PLANNER_MODEL = "global.moonshotai.kimi-k3"
SUMMARY_MODEL = "global.xai.grok-4.7"

FAKE_METRICS = {
    "checkout-api": {"error_rate": 11.4, "baseline": 0.3},
    "payments-worker": {"error_rate": 0.2, "baseline": 0.2},
}


@tool
def get_error_rate(service: str) -> str:
    row = FAKE_METRICS.get(service)
    if not row:
        return f"No metrics for {service}."
    return f"{service}: error rate {row['error_rate']}% (baseline {row['baseline']}%)"


@tool
def recent_deploys(service: str) -> str:
    return f"{service}: 2 deploys in the last hour, latest v4.12.0 at 09:14 UTC."
```

Declaring the tools to Bedrock uses the Converse `toolConfig` shape, which is provider-neutral:

```python
TOOL_CONFIG = {
    "tools": [{
        "toolSpec": {
            "name": "get_error_rate",
            "description": "Current error rate for a service versus its baseline.",
            "inputSchema": {"json": {
                "type": "object",
                "properties": {"service": {"type": "string"}},
                "required": ["service"],
            }},
        }
    }]  # ... plus recent_deploys
}
```

The planner loop. `@agent` marks it as a model-driven sequence:

```python
@agent(name="kimi_planner")
def plan(alert: str, max_turns: int = 4) -> list[str]:
    messages = [{"role": "user", "content": [{"text": alert}]}]
    evidence = []

    for _ in range(max_turns):
        resp = bedrock.converse(
            modelId=PLANNER_MODEL,
            messages=messages,
            toolConfig=TOOL_CONFIG,
            inferenceConfig={"maxTokens": 2048},
            system=[{"text": "You are an SRE triage planner. Gather evidence with "
                             "the tools, then stop. Do not write the final report."}],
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
            result = TOOL_IMPLS[call["name"]](**call["input"])
            evidence.append(f"{call['name']}({call['input']}) -> {result}")
            results.append({"toolResult": {
                "toolUseId": call["toolUseId"],
                "content": [{"text": result}],
            }})
        messages.append({"role": "user", "content": results})

    return evidence
```

The summariser, on the other model:

```python
@agent(name="grok_summarizer")
def summarize(alert: str, evidence: list[str]) -> str:
    body = "\n".join(evidence) if evidence else "No evidence gathered."
    resp = bedrock.converse(
        modelId=SUMMARY_MODEL,
        messages=[{"role": "user", "content": [{"text":
            f"Alert:\n{alert}\n\nEvidence:\n{body}\n\n"
            f"Write a 2-sentence on-call summary with a likely cause."}]}],
        inferenceConfig={"maxTokens": 2048},
    )
    return "".join(b.get("text", "") for b in resp["output"]["message"]["content"]).strip()
```

And the outer `@workflow`, because *this* sequence is fixed — we always plan, then summarise:

```python
@workflow(name="triage_incident")
def triage(alert: str) -> dict:
    evidence = plan(alert)
    return {"evidence": evidence, "summary": summarize(alert, evidence)}
```

### 3.5 What the trace actually looks like

Running it against the live account:

```
SUMMARY: checkout-api 5xx error rate is 11.4% (baseline 0.3%) since 09:20 UTC.
Likely cause is the v4.12.0 deploy at 09:14 UTC — recommend rollback.

EVIDENCE:
  - get_error_rate({'service': 'checkout-api'}) -> checkout-api: error rate 11.4% (baseline 0.3%)
  - recent_deploys({'service': 'checkout-api'}) -> checkout-api: 2 deploys in the last hour...
```

And the captured span tree:

```
triage_incident           kind=workflow   212181ms
  kimi_planner            kind=agent        6988ms
    bedrock-runtime.command kind=llm        1711ms  model=global.moonshotai.kimi-k3  in=275 out=259
    get_error_rate          kind=tool          0ms
    recent_deploys          kind=tool          0ms
    bedrock-runtime.command kind=llm        5276ms  model=global.moonshotai.kimi-k3  in=627 out=333
  grok_summarizer         kind=agent      205191ms
    bedrock-runtime.command kind=llm      205191ms  model=global.xai.grok-4.7        in=154 out=227
```

Read that tree for a moment, because it is the entire argument for this post.

The agent took **212 seconds**. Without the trace, that is all you would know. With it, the answer is immediate and unambiguous: **the planner did its entire job — two model calls and two tool calls — in 7 seconds, and 205 of the 212 seconds were a single Grok call.** 96.7% of the user-visible latency was one model, in one span.

You can also see the token economics of the loop directly. The planner's first call used 275 input tokens; its second used 627, because the first response and both tool results were appended. That growth is the thing that makes agent costs non-linear, and here it is as a number rather than a theory.

### 3.6 Putting it behind the Datadog AI Gateway

With the agent traced, the gateway adds governance. Per the Get Started docs, the prerequisites are Preview access, a role with `ai_gateway_config_read` and `ai_gateway_config_write`, a provider integration account, and a credential scoped for `ai_gateway_usage`.

**Add Bedrock as a provider.** In **AI Gateway > Models > Provider accounts**, click **New provider account**, choose your AWS integration account, and give it a display name and a unique slug such as `production-bedrock`. For Bedrock specifically the docs note you must "Select the **Region** used for inference." The slug becomes part of every request.

One gotcha: the access default is "Decide later", which returns HTTP `403` with `no_permitted_target` until you explicitly grant access. If your first call 403s, that is why.

**Send a request:**

```bash
curl -X POST "https://ai-gateway.<YOUR_DATADOG_SITE>/ai/v1/responses" \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <DATADOG_ACCESS_TOKEN>" \
  -d '{"model": "<PROVIDER_SLUG>/<MODEL_ID>", "input": "Woof!"}'
```

The `model` field is either `<PROVIDER_SLUG>/<MODEL_ID>` for a specific target or `router/<RULE_SLUG>` to hit a routing rule.

> A caveat worth flagging: the Get Started page uses `Authorization: Bearer`, while the subscription-provider section uses a `dd-application-key` header with a personal access token. Confirm which applies to your credential type on the Authenticate requests page before rolling this out.

**Add the fallback this post's own results argue for.** Under **AI Gateway > Routing**, create a rule whose primary target is Grok 4.7 with Grok 4.6 as an ordered fallback. Fallback fires on `401`, `402`, `403`, `408`, `429` and `5xx` — which covers the `ServiceUnavailableException` documented below — and applies only before a stream has begun. Applications then target `router/<RULE_SLUG>` and never need to know a failover happened.

**Add spend controls.** Under **AI Gateway > Policies**, set Budgets (daily, weekly or monthly UTC, in Block mode returning HTTP `402`, or Alert-only) and Rate limits (per-minute requests, input tokens or output tokens, in Alert or Enforce mode; Enforce returns `429` with `gateway_rate_limit`). Both are also manageable through the API at `/api/v2/budgets` and `/api/v2/rate-limits`.

Verify under **AI Gateway > Overview**, and inspect the resulting traces under the `datadog-ai-gateway` application.

### 3.7 Add the infrastructure layer

Finally, turn on the Bedrock metrics integration so you can distinguish *your* bugs from *Bedrock's* capacity. Enable `Bedrock` under the **Metric Collection** tab of the AWS integration and install the Amazon Bedrock integration tile.

The metric to alert on first is `aws.bedrock.invocation_throttles`. Throttles look exactly like application latency from inside a trace, and only this metric disambiguates them.

If you front your agent with AWS API Gateway, enable that integration too (`apigateway:GET` and `tag:GetResources` IAM permissions required) for `aws.apigateway.latency` percentiles, `aws.apigateway.5xxerror` and `aws.apigateway.integration_latency`. The gap between `aws.apigateway.latency` and `aws.apigateway.integration_latency` is where your own overhead lives.

---

## Part 4: Five things that bit us

Everything here was reproduced against a live account. These are the kinds of problem that only instrumentation surfaces.

### 1. Bare model IDs do not work

Covered above, but it is the single most likely thing to stop you in the first ten minutes. The error message talks about "on-demand throughput", which does not obviously translate to "you need the `global.` inference profile ID". Always resolve the profile ID with `list-inference-profiles`.

### 2. ddtrace mis-parses the provider for model IDs with a dotted version

This one is subtle and will quietly corrupt your dashboards. ddtrace derives `bedrock.request.model_provider` and `bedrock.request.model` by splitting the model ID on `.` and taking the **last two** segments. Measured across four model IDs:

| modelId | `bedrock.request.model_provider` | `bedrock.request.model` | Correct? |
|---|---|---|---|
| `global.moonshotai.kimi-k3` | `moonshotai` | `kimi-k3` | ✅ |
| `global.moonshotai.kimi-k3.1` | `kimi-k3` | `1` | ❌ |
| `global.xai.grok-4.7` | `grok-4` | `7` | ❌ |
| `global.xai.grok-4.6` | `grok-4` | `6` | ❌ |

Three-segment IDs happen to parse correctly. **Any model ID with a dot in the version number does not** — and that includes both Grok models and Kimi K3.1. Group by Grok's provider tag and you will see a provider called `grok-4` and models called `6` and `7`.

**Mitigation:** `_dd.llmobs.model_name` always holds the complete, correct model ID. Build dashboards, monitors and cost attribution on the model name, not on the parsed provider tag.

### 3. Reasoning content is not rendered

Both Kimi K3 and Grok 4.7 return `reasoningContent` blocks in Converse responses. In `ddtrace` 4.17.2 these arrive in the span output as a literal placeholder:

```json
"output": [
  {"content": "us-east-1", "role": "assistant"},
  {"content": "[Unsupported content type: reasoningContent]", "role": "assistant"}
]
```

The call is traced correctly and tokens are counted correctly — but you cannot read the model's reasoning in the Datadog UI. If reasoning traces matter to your debugging, capture them yourself with `LLMObs.annotate()`.

### 4. Reasoning models will eat your token budget before they answer

Our first test runs used `maxTokens: 64`. Both models spent the entire budget on reasoning and returned `stopReason: max_tokens` — Grok returned **no visible text at all**, just an empty string, with 64 output tokens billed.

This is a nasty failure mode because it is not an error. Your code gets a 200, a valid response object, and an empty answer. Budget generously for reasoning models (we settled on 2048) and alert on `stopReason == "max_tokens"` as a first-class signal.

### 5. Grok 4.7 was 30× slower than Grok 4.6 — and the trace is what told us

This is the finding that justifies the whole exercise. Isolated, with retries disabled:

```
global.xai.grok-4.7  attempt0   63.7s  FAIL ServiceUnavailableException
global.xai.grok-4.7  attempt1   54.0s  ok  (129 tokens)
global.xai.grok-4.6  attempt0    1.6s  ok  (151 tokens)
global.xai.grok-4.6  attempt1    1.7s  ok  (192 tokens)
```

In `ap-southeast-1`, `global.xai.grok-4.7` took **54–64 seconds per call and intermittently threw `ServiceUnavailableException`**, while `global.xai.grok-4.6` answered the same prompt in **1.6 seconds**. Token counts were comparable, so this is not the model thinking harder — it is capacity.

Note how this presented before we looked at the trace: a vaguely slow agent. The aggregate said 212 seconds. Only the span tree pointed at one model, in one region, as the cause. And the fix is a configuration change, not a code change — pin to 4.6, or put a gateway fallback rule in front of it.

Model availability varies by region and changes over time. Measure it in *your* region rather than trusting a benchmark.

---

## What to alert on

Having instrumented all this, these are the monitors worth creating on day one:

| Signal | Why |
|---|---|
| p95 latency per `_dd.llmobs.model_name` | Catches exactly the Grok 4.7 situation. Per-model, not aggregate. |
| Tokens per trace, p95 | A loop that starts taking extra turns shows up here before it shows up in the bill. |
| Agent step count per trace | A rising step count means the model is struggling with your prompt. |
| `stopReason == "max_tokens"` rate | Silent truncation. Not an error, still a broken answer. |
| `aws.bedrock.invocation_throttles` | Distinguishes Bedrock capacity from your bugs. |
| Tool error rate per tool span | A failing tool degrades answers without failing the request. |
| AI Gateway budget consumption | Catch cost before the invoice does. |

The theme: **alert on the shape of the agent's behaviour, not just on errors.** A healthy agent and a broken one both return HTTP 200.

---

## Closing

Agentic systems invert the usual relationship between code and behaviour. You no longer write the sequence of operations; you write the tools and the goal, and the model writes the sequence — at runtime, differently each time. Everything that used to be visible in source is now only visible in telemetry.

That is the real argument for Agent Observability. It is not a nicer dashboard; it is the only place the actual control flow of your application exists. The 212-second trace in Part 3.5 contained a fact — one model, one span, 96.7% of the latency — that was not knowable from the code, the logs, or the aggregate metrics.

And once you can see it, you need somewhere to act on it. That is the gateway: fallbacks for the provider that degrades, budgets for the loop that runs away, and credentials that live in one place instead of in every team's environment.

Instrument first, because you cannot govern what you cannot see. Then put a control point in front of it.

---

### Reproducing this

- **Region:** `ap-southeast-1`
- **Models:** `global.moonshotai.kimi-k3`, `global.xai.grok-4.7`
- **Versions:** `ddtrace` 4.17.2, `boto3` 1.44.12, Python 3.10
- **Datadog:** Agent Observability (GA), AI Gateway (Preview — verify availability)

Model availability, latency and the ddtrace parsing behaviour described here were all measured in late November 2026 and may change. Re-run the checks in Part 3.1 and Part 4.2 against your own account before relying on them.

"""One full tool-call round trip against the configured LLM.

Prints each step: the question, the tool the model asked for, what the tool
returned, and the model's final answer.

Usage:
    python -m scripts.try_tool_call
    python -m scripts.try_tool_call "Is the delivery queue backing up?"

Needs LLM_BASE_URL, LLM_API_KEY and LLM_MODEL in .env, and the webhook-lab
stack running so Prometheus answers on localhost:9090. Makes a real API call.
"""

from __future__ import annotations

import json
import os
import sys

from dotenv import load_dotenv
from openai import OpenAI

from investigator.tools import GET_METRIC_TOOL, get_metric

DEFAULT_QUESTION = (
    "Is the webhook delivery queue backing up? Look at the last 10 minutes "
    "and tell me what the numbers show."
)

SYSTEM = (
    "You are an incident investigator for a webhook delivery service. Use the "
    "get_metric tool to read real measurements before you answer — do not "
    "guess at numbers. When you answer, quote the figures you were given."
)

RULE = "-" * 70


def banner(step: str) -> None:
    print(f"\n{RULE}\n{step}\n{RULE}")


def run_tool_call(call) -> str:
    """Run one tool call the model asked for, and return its text result."""
    name = call.function.name
    if name != "get_metric":
        return f"There is no tool called {name!r}. The only tool is get_metric."

    try:
        args = json.loads(call.function.arguments or "{}")
    except json.JSONDecodeError as exc:
        return f"Your tool arguments were not valid JSON: {exc}"

    if not isinstance(args, dict):
        return "Your tool arguments must be a JSON object."

    # Read the two parameters by name rather than splatting, so an extra or
    # misspelled key becomes a readable message instead of a TypeError.
    return get_metric(args.get("metric"), args.get("window_minutes"))


def main() -> int:
    load_dotenv()

    missing = [k for k in ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL") if not os.getenv(k)]
    if missing:
        print(f"missing in .env: {', '.join(missing)}", file=sys.stderr)
        return 1

    client = OpenAI(
        base_url=os.environ["LLM_BASE_URL"],
        api_key=os.environ["LLM_API_KEY"],
    )
    model = os.environ["LLM_MODEL"]
    question = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_QUESTION

    messages: list[dict] = [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": question},
    ]

    banner("STEP 1 — question")
    print(question)

    first = client.chat.completions.create(
        model=model, messages=messages, tools=[GET_METRIC_TOOL]
    )
    message = first.choices[0].message

    banner("STEP 2 — what the model asked for")
    if not message.tool_calls:
        print("The model answered without calling the tool:\n")
        print(message.content or "(empty reply)")
        return 0

    for call in message.tool_calls:
        print(f"  {call.function.name}({call.function.arguments})  id={call.id}")

    # Echo the assistant turn back as the provider sent it. exclude_unset keeps
    # every field the provider actually set, extras included, and drops only
    # defaults it never sent — so Gemini-style backends get their own fields
    # back verbatim without us inventing nulls they did not send.
    messages.append(message.model_dump(exclude_unset=True))

    banner("STEP 3 — what the tool returned")
    for call in message.tool_calls:
        result = run_tool_call(call)
        print(result)
        print()
        messages.append(
            {"role": "tool", "tool_call_id": call.id, "content": result}
        )

    second = client.chat.completions.create(
        model=model, messages=messages, tools=[GET_METRIC_TOOL]
    )

    banner("STEP 4 — final answer")
    print(second.choices[0].message.content or "(empty reply)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

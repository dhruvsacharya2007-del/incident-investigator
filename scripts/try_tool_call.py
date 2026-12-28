"""A short tool-calling loop against the configured LLM.

Asks the model, runs whatever tools it requests, and asks again, until it
replies with text and no tool calls or the call limit is reached. Prints every
step, each finish_reason, and token usage per call and in total.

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

#: Most LLM calls one question may cost. Each round is one call, so a model
#: that keeps asking for tools is stopped rather than left to spin.
MAX_LLM_CALLS = 5

RULE = "-" * 70


def banner(step: str) -> None:
    print(f"\n{RULE}\n{step}\n{RULE}")


def run_tool_call(call, *, source=None) -> str:
    """Run one tool call the model asked for, and return its text result.

    ``source`` is passed straight to get_metric: None reads live Prometheus, a
    Recording replays one.
    """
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
    return get_metric(args.get("metric"), args.get("window_minutes"), source=source)


def describe_usage(usage) -> str:
    """One line of token accounting, tolerant of providers that omit fields."""
    if usage is None:
        return "tokens: not reported"
    prompt = getattr(usage, "prompt_tokens", None)
    completion = getattr(usage, "completion_tokens", None)
    total = getattr(usage, "total_tokens", None)
    return f"tokens: prompt {prompt}, completion {completion}, total {total}"


def run_loop(client, model, messages, *, source=None, max_calls: int = MAX_LLM_CALLS) -> int:
    """Ask, run whatever tools come back, ask again, until there is an answer.

    Shared by the live script and the replay script so both behave identically;
    only ``source`` differs.
    """
    spent = 0

    for round_number in range(1, max_calls + 1):
        completion = client.chat.completions.create(
            model=model, messages=messages, tools=[GET_METRIC_TOOL]
        )
        choice = completion.choices[0]
        message = choice.message

        total = getattr(completion.usage, "total_tokens", None)
        if isinstance(total, int):
            spent += total

        banner(f"LLM CALL {round_number} of {max_calls}")
        print(f"finish_reason: {choice.finish_reason}")
        print(describe_usage(completion.usage))

        text = (message.content or "").strip()
        tool_calls = list(message.tool_calls or [])

        if text:
            print(f"\ntext:\n{text}")
        if tool_calls:
            print("\ntools requested:")
            for call in tool_calls:
                print(f"  {call.function.name}({call.function.arguments})  id={call.id}")

        if not text and not tool_calls:
            banner("STOPPED — empty reply")
            print(
                "The model returned neither text nor a tool call "
                f"(finish_reason={choice.finish_reason!r}). There is nothing to "
                "act on and nothing to report, so the loop stops here."
            )
            print(f"\ntotal tokens across {round_number} call(s): {spent}")
            return 2

        if not tool_calls:
            banner("FINAL ANSWER")
            print(text)
            print(f"\ntotal tokens across {round_number} call(s): {spent}")
            return 0

        # Echo the assistant turn back as the provider sent it. exclude_unset
        # keeps every field the provider actually set, extras included, and
        # drops only defaults it never sent — so Gemini-style backends get
        # their own fields back verbatim without us inventing nulls.
        messages.append(message.model_dump(exclude_unset=True))

        print("\ntool results:")
        for call in tool_calls:
            result = run_tool_call(call, source=source)
            print(f"  --- {call.function.name} id={call.id} ---")
            for line in result.splitlines():
                print(f"  {line}")
            messages.append(
                {"role": "tool", "tool_call_id": call.id, "content": result}
            )

    banner(f"STOPPED — reached the limit of {max_calls} LLM calls")
    print(
        f"The model was still asking for tools after {max_calls} calls and "
        "never produced a final answer. Either the question needs more signals "
        "than this one tool provides, or the model is looping."
    )
    print(f"\ntotal tokens across {max_calls} call(s): {spent}")
    return 3


def build_client() -> tuple:
    """An OpenAI client and model name from .env, or (None, None) if unset."""
    load_dotenv()
    missing = [k for k in ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL") if not os.getenv(k)]
    if missing:
        print(f"missing in .env: {', '.join(missing)}", file=sys.stderr)
        return None, None
    client = OpenAI(
        base_url=os.environ["LLM_BASE_URL"],
        api_key=os.environ["LLM_API_KEY"],
    )
    return client, os.environ["LLM_MODEL"]


def main() -> int:
    client, model = build_client()
    if client is None:
        return 1

    question = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_QUESTION

    messages: list[dict] = [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": question},
    ]

    banner("QUESTION")
    print(question)

    return run_loop(client, model, messages)


if __name__ == "__main__":
    raise SystemExit(main())

"""Call the local Agent API and optionally print its persisted trace."""

from __future__ import annotations

import argparse
import json
import sys

import httpx


DEFAULT_QUESTION = (
    "Compare the context_k=3 and context_k=5 evaluation results "
    "and summarize the default strategy."
)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run one Agent v0 request.")
    parser.add_argument(
        "question",
        nargs="?",
        default=DEFAULT_QUESTION,
        help="Research question sent to the Agent.",
    )
    parser.add_argument(
        "--agent-url",
        default="http://127.0.0.1:8001",
        help="Agent service base URL.",
    )
    parser.add_argument(
        "--collection",
        default="default",
        help="EvidenceLab collection injected into tool calls.",
    )
    parser.add_argument(
        "--max-steps",
        type=int,
        default=6,
        choices=range(1, 7),
        metavar="1..6",
    )
    parser.add_argument(
        "--show-trace",
        action="store_true",
        help="Fetch and print the persisted AgentRunTrace.",
    )
    return parser


def main() -> int:
    args = _parser().parse_args()
    base_url = args.agent_url.rstrip("/")
    request = {
        "question": args.question,
        "collection": args.collection,
        "max_steps": args.max_steps,
    }

    try:
        with httpx.Client(timeout=180.0) as client:
            response = client.post(
                f"{base_url}/api/v1/agent/run",
                json=request,
            )
            response.raise_for_status()
            result = response.json()
            print(json.dumps(result, ensure_ascii=False, indent=2))

            if args.show_trace:
                trace_response = client.get(
                    f"{base_url}/api/v1/agent/runs/{result['run_id']}"
                )
                trace_response.raise_for_status()
                print(
                    json.dumps(
                        trace_response.json(),
                        ensure_ascii=False,
                        indent=2,
                    )
                )
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        print(f"Agent demo failed: {exc}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

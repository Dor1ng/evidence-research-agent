"""Request-local accounting across planner repair, replanning and reporting."""

from contextvars import ContextVar

current = ContextVar("agent_audit", default=None)


def record(component, response):
    context = current.get()
    if context is not None:
        usage = getattr(response, "usage", None)
        context["tokens"][component].append(getattr(usage, "total_tokens", None))
        price_in, price_out = context["prices"]
        tokens_in = getattr(usage, "prompt_tokens", None)
        tokens_out = getattr(usage, "completion_tokens", None)
        cost = None
        if None not in (price_in, price_out, tokens_in, tokens_out):
            cost = (price_in * tokens_in + price_out * tokens_out) / 1_000_000
        context["costs"][component].append(cost)


def totals(steps):
    context = current.get()
    values = context["tokens"]
    values["rag"] = [
        (
            s.tool_call.result.data.get("token_usage", {}).get("total_tokens")
            if s.tool_call.result and s.tool_call.attempt == 1
            else None
        )
        for s in steps
        if s.tool_call.tool == "rag_answer"
    ]
    context["costs"]["rag"] = [
        (
            s.tool_call.result.data.get("token_usage", {}).get("estimated_cost")
            if s.tool_call.result and s.tool_call.attempt == 1
            else None
        )
        for s in steps
        if s.tool_call.tool == "rag_answer"
    ]
    return {
        key: {
            name: sum(nums) if nums and None not in nums else None
            for name, nums in context[group].items()
        }
        for key, group in [("usage", "tokens"), ("costs", "costs")]
    }

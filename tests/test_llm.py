from types import SimpleNamespace
from unittest.mock import AsyncMock

from pydantic import BaseModel

from roaring_kittens.ai.llm import LLM
from roaring_kittens.ai.models import model_options
from roaring_kittens.ai.pricing import estimate_cost


class Echo(BaseModel):
    answer: str


def _fake_response(parsed):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(parsed=parsed))],
        usage=SimpleNamespace(prompt_tokens=100, completion_tokens=50),
    )


async def test_parse_returns_schema_and_logs_usage():
    fake_client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(
            parse=AsyncMock(return_value=_fake_response(Echo(answer="да")))
        ))
    )
    logged = []

    async def fake_log(operation, model, input_tokens, output_tokens, cost_usd,
                       user_id=None):
        logged.append((operation, model, input_tokens, output_tokens, cost_usd))

    llm = LLM(client=fake_client, usage_logger=fake_log)
    result = await llm.parse(model="gpt-6-luna", operation="test_op",
                             messages=[{"role": "user", "content": "hi"}], schema=Echo)
    assert result.answer == "да"
    assert logged == [("test_op", "gpt-6-luna", 100, 50, estimate_cost("gpt-6-luna", 100, 50))]


def test_estimate_cost():
    assert estimate_cost("gpt-6-luna", 100_000, 0) == 0.01
    assert estimate_cost("gpt-6-luna", 0, 1_000_000) == 0.50
    assert estimate_cost("gpt-6-luna", 100_000, 0, cached_tokens=100_000) == 0.001
    assert estimate_cost("gpt-6-luna", 300_000, 100_000) == 0.135
    assert estimate_cost("gpt-5.6-terra", 0, 500_000) == 6.00


def test_fast_classifiers_and_independent_debate_and_risk():
    for op in ("scanner_screen", "impact_check", "thesis_check"):
        assert model_options("gpt-6-luna", op, "ok") == {"reasoning_effort": "none"}
    for mode in ("ok", "econom"):
        assert model_options("gpt-5.6-terra", "council_risk", mode) == {}
        assert model_options("gpt-5.6-terra", "council_debate_bull", mode) == {}

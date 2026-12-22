from typing import Any, Awaitable, Callable, TypeVar

import structlog
from pydantic import BaseModel

from roaring_kittens import health
from roaring_kittens.ai.models import model_options
from roaring_kittens.ai.pricing import estimate_cost
from roaring_kittens.ai.usage_context import budget_mode, current_user_id
from roaring_kittens.utils.retry import retry_async

log = structlog.get_logger()
T = TypeVar("T", bound=BaseModel)

UsageLogger = Callable[..., Awaitable[None]]  # (operation, model, input_tokens, output_tokens, cost_usd, user_id=None)


class LLM:
    def __init__(self, client: Any, usage_logger: UsageLogger):
        self._client = client
        self._log_usage = usage_logger

    def _parse_fn(self):
        """Structured-output helper. SDK переносил его между chat.completions и beta.*;
        пробуем стабильный путь, иначе beta."""
        completions = self._client.chat.completions
        fn = getattr(completions, "parse", None)
        if fn is not None:
            return fn
        return self._client.beta.chat.completions.parse

    @retry_async(attempts=3, base_delay=2.0)
    async def parse(self, *, model: str, operation: str,
                    messages: list[dict], schema: type[T],
                    temperature: float | None = None) -> T:
        kwargs: dict[str, Any] = dict(model=model, messages=messages, response_format=schema)
        kwargs.update(model_options(model, operation, budget_mode.get()))
        if temperature is not None:
            kwargs["temperature"] = temperature  # reasoning-модели (o-серия) не принимают — не передаём
        try:
            resp = await self._parse_fn()(**kwargs)
        except Exception as exc:
            if health.is_model_gone(exc):  # навсегда, не сбой сети — 🩺 владельцу
                health.note_dead_model(model, str(exc))
            raise
        u = resp.usage
        details = getattr(u, "prompt_tokens_details", None)
        cost = estimate_cost(model, u.prompt_tokens, u.completion_tokens,
                             cached_tokens=getattr(details, "cached_tokens", 0) or 0)
        await self._log_usage(operation, model, u.prompt_tokens, u.completion_tokens,
                              cost, user_id=current_user_id.get())
        log.info("llm_call", operation=operation, model=model,
                 input=u.prompt_tokens, output=u.completion_tokens, cost=round(cost, 5))
        parsed = resp.choices[0].message.parsed
        if parsed is None:
            raise ValueError(f"No structured response for {operation}")
        return parsed


def make_db_usage_logger(session_factory) -> UsageLogger:
    from roaring_kittens.db.tables import usage_log

    async def _log(operation, model, input_tokens, output_tokens, cost_usd,
                   user_id=None):
        async with session_factory() as session:
            await session.execute(usage_log.insert().values(
                operation=operation, model=model, input_tokens=input_tokens,
                output_tokens=output_tokens, cost_usd=cost_usd, user_id=user_id,
            ))
            await session.commit()

    return _log

"""USD за 1M токенов (input, output), стандартный тариф на 22.12.2026."""
from roaring_kittens.ai.models import ANALYSIS_MODEL, REVIEW_MODEL

MODEL_PRICES: dict[str, tuple[float, float]] = {
    ANALYSIS_MODEL: (0.10, 0.50),
    REVIEW_MODEL: (2.00, 12.00),
}


def estimate_cost(model: str, input_tokens: int, output_tokens: int, *,
                  cached_tokens: int = 0) -> float:
    inp, out = MODEL_PRICES.get(model, (5.0, 15.0))  # консервативный дефолт для неизвестных моделей
    if model == ANALYSIS_MODEL and input_tokens > 272_000:
        inp, out = inp * 2, out * 1.5
    # Cached input is billed at 10% of the standard input rate.
    cached = min(max(cached_tokens, 0), input_tokens)
    return ((input_tokens - cached + cached * 0.1) * inp + output_tokens * out) / 1_000_000

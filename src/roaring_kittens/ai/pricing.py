"""USD за 1M токенов (input, output). Сверено с прайсом OpenAI 10.11.2026."""
MODEL_PRICES: dict[str, tuple[float, float]] = {
    "gpt-4o": (2.50, 10.00),
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-5.6-terra": (2.00, 12.00),
}


def estimate_cost(model: str, input_tokens: int, output_tokens: int) -> float:
    inp, out = MODEL_PRICES.get(model, (5.0, 15.0))  # консервативный дефолт для неизвестных моделей
    return input_tokens / 1_000_000 * inp + output_tokens / 1_000_000 * out

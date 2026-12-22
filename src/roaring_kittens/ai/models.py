"""Model IDs and Chat Completions settings used by the bot."""

ANALYSIS_MODEL = "gpt-6-luna"
REVIEW_MODEL = "gpt-5.6-terra"
FAST_OPERATIONS = {"scanner_screen", "impact_check", "thesis_check"}


def model_options(model: str, operation: str, budget_mode: str) -> dict[str, str]:
    if model != ANALYSIS_MODEL:
        return {}
    fast = budget_mode == "econom" or operation in FAST_OPERATIONS
    return {"reasoning_effort": "none" if fast else "low"}

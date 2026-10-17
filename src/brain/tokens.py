"""Token estimate: characters divided by 4 (PRD section 6). Swap in a real tokenizer here."""


def count_tokens(text: str) -> int:
    return -(-len(text) // 4)


def truncate_to_tokens(text: str, cap: int) -> tuple[str, bool]:
    """Cut text so count_tokens(result) <= cap. Returns (text, was_truncated)."""
    if count_tokens(text) <= cap:
        return text, False
    return text[: cap * 4], True

"""Measuring text the way the forms do."""


def form_length(text: str) -> int:
    """Count a text as `maxlength` does, where most emoji count as two or more."""
    return len(text.encode("utf-16-le", "surrogatepass")) // 2

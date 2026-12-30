"""Checks shared by the requests that carry document text."""


def check_text(text: str) -> str:
    if not text.strip():
        raise ValueError("text must not be empty")
    if "\x00" in text:
        raise ValueError("text must not contain NUL characters")
    try:
        text.encode()
    except UnicodeEncodeError:  # JSON allows half of a character, like "\ud800". UTF-8 does not.
        raise ValueError("text must be valid Unicode") from None
    return text

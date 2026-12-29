"""Letter widths of the email's font, so photos and rows are sized before sending.

Percentages of the font size, measured in Roboto, the font Gmail shows on Android.
A phone's own text setting draws it wider than that, so every width allows for it.
"""

from __future__ import annotations

_REGULAR = {
    letter: width
    for letters, width in (
        ("'", 17.4),
        (",", 19.6),
        ("’", 20),
        (";", 21.1),
        ("j", 23.9),
        (":", 24.2),
        ("il", 24.3),
        ("|", 24.4),
        (" ", 24.8),
        ("!", 25.7),
        ("·", 26.1),
        (".", 26.3),
        ("[]", 26.5),
        ("I", 27.2),
        ("-", 27.6),
        ("`", 30.9),
        ('"', 32),
        ("t", 32.7),
        ("r{}", 33.8),
        ("(", 34.2),
        ("f", 34.7),
        (")", 34.8),
        ("“", 35.4),
        ("”", 35.7),
        ("\\", 41),
        ("/", 41.2),
        ("^", 41.8),
        ("*", 43.1),
        ("_", 45.1),
        ("?", 47.2),
        ("y", 47.3),
        ("v", 48.4),
        ("xz", 49.6),
        ("k", 50.7),
        ("<", 50.8),
        ("s", 51.6),
        (">", 52.2),
        ("c", 52.3),
        ("e", 53),
        ("L", 53.8),
        ("a", 54.4),
        ("=", 54.9),
        ("hu", 55.1),
        ("Jn", 55.2),
        ("F", 55.3),
        ("bgp", 56.1),
        ("0123456789$", 56.2),
        ("d", 56.4),
        ("+", 56.7),
        ("Eq", 56.8),
        ("o", 57),
        ("S", 59.3),
        ("T", 59.7),
        ("Z", 59.9),
        ("Y", 60.1),
        ("#R", 61.6),
        ("&", 62.2),
        ("B", 62.3),
        ("KX", 62.7),
        ("P", 63.1),
        ("V", 63.6),
        ("U", 64.8),
        ("C", 65.1),
        ("A", 65.2),
        ("D–", 65.6),
        ("~", 68),
        ("G", 68.1),
        ("OQ", 68.8),
        ("HN", 71.3),
        ("%", 73.2),
        ("w", 75.1),
        ("M", 87.3),
        ("m", 87.6),
        ("W", 88.7),
        ("@", 89.8),
        ("🚶", 91.7),
        ("🚗💗", 137.3),
    )
    for letter in letters
}
_BOLD = {
    letter: width
    for letters, width in (
        ("'", 16.2),
        ("’", 22.9),
        (",", 24.4),
        (" ", 24.9),
        ("|", 25.3),
        ("j", 26),
        (";", 26.2),
        ("il", 26.5),
        ("!", 27.2),
        ("[]", 27.8),
        (":", 28.2),
        (".", 29.1),
        ("I", 29.2),
        ("·", 30.1),
        ('"', 32.1),
        ("{}", 33),
        ("`", 33.1),
        ("t", 33.8),
        ("(", 35.1),
        (")", 35.3),
        ("f", 35.8),
        ("r", 36.5),
        ("/", 37.4),
        ("-", 38.8),
        ("“", 40.6),
        ("”", 40.9),
        ("\\", 42.2),
        ("^", 43.7),
        ("_", 44.6),
        ("*", 45.3),
        ("?", 49.8),
        ("y", 50.2),
        ("v", 50.5),
        ("<xz", 50.9),
        ("s", 51.4),
        (">", 51.7),
        ("c", 52.1),
        ("k", 53.4),
        ("a", 53.6),
        ("e", 54.1),
        ("L", 54.2),
        ("+", 54.6),
        ("F", 54.8),
        ("J", 55.9),
        ("hnu", 56),
        ("Ebdp", 56.3),
        ("oq", 56.5),
        ("g", 57.1),
        ("=", 57.2),
        ("0123456789$", 57.4),
        ("#", 59.6),
        ("Z", 60.6),
        ("S", 61.5),
        ("Y", 61.8),
        ("T", 61.9),
        ("–", 63.2),
        ("KX", 63.5),
        ("BR", 63.8),
        ("P", 64.5),
        ("~", 64.8),
        ("D", 65),
        ("CV", 65.4),
        ("&", 65.6),
        ("U", 65.8),
        ("A", 67.3),
        ("G", 68.1),
        ("OQ", 69),
        ("N", 70.6),
        ("H", 70.7),
        ("w", 73.5),
        ("%", 73.8),
        ("m", 86.6),
        ("W", 87.5),
        ("M", 87.6),
        ("@", 89.5),
        ("🚶", 91.7),
        ("🚗💗", 137.3),
    )
    for letter in letters
}
_EMOJI = 137.0
_OTHER = 56.0
_PHONE_TEXT = 1.12

# Emoji whose code points sit among ordinary symbols.
_SMALL_EMOJI = "⏰⚠☀☁⛅⛈❄"


def text_width(text: str, size: float, *, bold: bool = False) -> float:
    """Return the pixels one line of text takes."""

    widths = _BOLD if bold else _REGULAR
    return (
        sum(
            widths.get(
                " " if letter == "\N{NO-BREAK SPACE}" else letter,
                _EMOJI if letter > "\u2fff" or letter in _SMALL_EMOJI else _OTHER,
            )
            for letter in text
        )
        * size
        * _PHONE_TEXT
        / 100
    )


def line_count(text: str, width: float, size: float) -> int:
    """Return the lines a column needs; only an ordinary space or newline can break."""

    space = text_width(" ", size)
    count = 0
    for line in text.split("\n"):
        count += 1
        used = 0.0
        for word in line.split(" "):
            needed = text_width(word, size)
            if used and used + space + needed > width:
                count += 1
                used = needed
            else:
                used += (space if used else 0) + needed
    return count

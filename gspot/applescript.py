"""AppleScript string quoting, shared by every osascript call G-Spot makes."""

import re

# Pass as `newline` when the text is shown by `display dialog`: it closes the
# literal, splices in AppleScript's `return` constant and reopens the literal,
# so "a\nb" becomes "a" & return & "b" - a real paragraph break in a dialog.
DIALOG_NEWLINE = '" & return & "'

_LINE_BREAK = re.compile(r"\r\n|\r|\n")


def applescript_string(value: str, newline: str = "\\n") -> str:
    """
    Escapes value for use inside an AppleScript double-quoted string literal.

    Backslashes are escaped first, so the backslashes added in front of quotes
    are not doubled again; then double quotes. Line breaks (\\r\\n, \\r or \\n)
    become `newline`: by default AppleScript's two-character \\n escape, which
    keeps the generated source on one line and suits `display notification`;
    DIALOG_NEWLINE for `display dialog`.

    The result goes between double quotes, e.g.
    f'display notification "{applescript_string(message)}"'.
    """
    escaped = str(value).replace("\\", "\\\\").replace('"', '\\"')
    # A function replacement, so the backslash in "\\n" is not read as an
    # re escape.
    return _LINE_BREAK.sub(lambda _match: newline, escaped)

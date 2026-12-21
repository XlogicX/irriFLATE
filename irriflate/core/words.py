"""Counts said in number: "1 byte", "2 bytes", never "1 bytes" (nor an "s" in
brackets that leaves it to the reader)."""


def nof(n: int, noun: str, plural: str = "") -> str:
    """`n` and its noun: nof(1, "byte") is "1 byte", nof(3, "byte") "3 bytes"."""
    return f"{n} {noun if n == 1 else plural or noun + 's'}"


def os_reason(e: OSError) -> str:
    """Why a file couldn't be read or written, in words: "permission
    denied", not "[Errno 13] Permission denied: '/the/path/again'"."""
    import errno
    if e.errno == errno.ENOENT:
        return "no such file or folder"
    if e.errno == errno.EISDIR:
        return "that's a folder"
    if e.errno == errno.ENOTDIR:
        return "part of the path isn't a folder"
    return (e.strerror or str(e)).lower()


def why(e: Exception) -> str:
    """An exception as a message: a file error in words, with its path."""
    if isinstance(e, OSError):
        return f"{e.filename}: {os_reason(e)}" if e.filename else os_reason(e)
    return str(e)


def char_word(v: int) -> str:
    r"""A byte as a quoted character, plainly: a backslash is '\' (not
    Python's '\\'), a quote "'", and what isn't printable 0x0a. T4.8 fixed
    the table editor; T7.11 found the right pane, the divergence and the
    CLI still showing Python's way."""
    if 0x20 <= v < 0x7F:
        return f"'{chr(v)}'" if v != 0x27 else '"\'"'
    return f"0x{v:02x}"

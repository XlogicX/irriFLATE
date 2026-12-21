"""The decoder matrix: the same bytes through every decoder on this machine.

Decoders disagree exactly where crafted streams get interesting: a distance
reaching before the start (busybox gunzip copies zeros, GNU gzip refuses),
incomplete tables, trailing bytes, checksums some check and some don't. Each
row says whether that decoder accepted the bytes, what it made, and whether
that's what irriflate's own read-back made.

Every outside decoder runs as its own process, with a time limit and a cap
on how much output is read (a crafted stream can be a decompression bomb),
and gets the bytes on stdin, never through a shell. libdeflate is called
from a child Python for the same reason: a crash there mustn't take
irriflate with it. Each runs in a session of its own, without the
terminal: funzip takes a reserved gzip FLG bit for a password-protected
file and opens /dev/tty to ask for the password, which under the TUI is the
user's screen.

P5 (2026-12-08): every reader this machine has, not 8 of them (experiment
2a's map found the other five made half its news: bsdcat printing a file it
can't read, checking no CRC; funzip asking for a password; Perl, Tcl and
funzip reading member 0 only), and each row says how it ended: a command's
exit code (what a script sees), or for a library call whether it raised.
"""
from __future__ import annotations

import contextlib
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import zlib as _zlib
from dataclasses import dataclass, field
from .core.words import char_word, nof

CAP = 64 << 20          # bytes of output read from any decoder
TIMEOUT = 10.0          # seconds


@dataclass
class Result:
    name: str
    kind: str                     # 'stream': compare bytes; 'image': compare RGBA pixels
    ok: bool
    output: bytes | None
    error: str = ""
    note: str = ""
    same: bool | None = None      # output equal to the reference
    differs_at: int | None = None
    size: tuple | None = None     # an image decoder's picture: (width, height)
    diff: str = ""                # T10.11: how an image differs, in pixels and colours
    rounded: bool = False         # same within 1 a channel: 16-bit samples rounded
    # P5: how it ended. A command's exit code is what a script sees (gzip's 2
    # and 7-Zip's 1 are warnings); a library call returns or raises: no code.
    command: bool = False         # a command-line program (else a library call)
    exit: int | None = None       # a command's exit code (None: a library call, or killed)
    killed: str = ""              # "timed out", "cut off" (the output cap), or a signal

    def as_dict(self) -> dict:
        return {"decoder": self.name, "kind": self.kind, "ok": self.ok,
                "exit": self.exit, "killed": self.killed or None,
                "output_size": None if self.output is None else len(self.output),
                "error": self.error or None, "note": self.note or None,
                "same_as_readback": self.same, "differs_at": self.differs_at,
                "size": list(self.size) if self.size else None,
                "difference": self.diff or None}

    def ended(self) -> str:
        """The exit column: `exit 2` for a command, `error` for a library call
        that raised (nothing when it returned), or why it was killed."""
        if self.killed:
            return self.killed
        if self.command:
            return "" if self.exit is None else f"exit {self.exit}"
        return "" if self.ok else "error"

    def words(self) -> str:
        """What happened, as the matrix (CLI and TUI) says it."""
        if not self.ok:
            return f"stops: {self.error}"
        seen = "irriflate's pixels" if self.kind == "image" else "the read-back"
        if self.same:
            return f"same as {seen}" + (
                ", within 1 (it rounds 16-bit samples to 8 bits, irriflate takes the "
                "high byte)" if self.rounded else "")
        if self.same is False:
            return self.diff or f"differs from {seen} at byte {self.differs_at}"
        return ""


# ---- running things -------------------------------------------------------------------

def _run(args: list[str], data: bytes) -> tuple[int, bytes, str, bool]:
    """(exit code, stdout up to CAP, stderr, cut off at CAP). -1: timed out."""
    try:
        # A session of its own: no controlling terminal, so nothing can
        # prompt on it (funzip asks /dev/tty for a password), and the
        # terminal's signals don't reach it (so -1 below is only a time-out).
        p = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, start_new_session=True)
    except OSError as e:
        return 127, b"", str(e), False
    err = bytearray()

    def feed():
        try:
            p.stdin.write(data)
            p.stdin.close()
        except OSError:
            pass                    # it stopped reading: its business

    def drain():
        err.extend(p.stderr.read())
    threads = [threading.Thread(target=feed, daemon=True),
               threading.Thread(target=drain, daemon=True)]
    for t in threads:
        t.start()
    out = bytearray()
    capped = False
    timed_out = []

    def too_slow():
        timed_out.append(True)
        p.kill()
    timer = threading.Timer(TIMEOUT, too_slow)
    timer.start()
    try:
        while True:
            chunk = p.stdout.read(1 << 16)
            if not chunk:
                break
            out += chunk
            if len(out) >= CAP:
                capped = True
                p.kill()
                break
        code = p.wait()
    finally:
        timer.cancel()
    for t in threads:
        t.join(1)
    if timed_out:
        return -1, bytes(out), f"no answer within {TIMEOUT:.0f} s", capped
    return code, bytes(out[:CAP]), err.decode("utf-8", "replace").strip(), capped


def _first_line(s: str) -> str:
    lines = [l for l in s.splitlines() if l.strip()]
    return lines[0][:160] if lines else ""


def _ended(name: str, code: int, out: bytes, err: str, capped: bool, warn_codes=(),
           last_line=False, library=False, drop_output=None, failed_said=None) -> Result:
    """A Result from what `_run` gave. A command: exit 0 is ok, `warn_codes`
    ok with a note, its code kept for the exit column, unless it said it
    failed (`failed_said`, a pattern its error matches: E3.2, `openssl zlib
    -d` exits 0 after "zlib inflate error"). A library call (a small program
    around one call): ok when it returned; when it raised, a program gets
    the error and no bytes, so no output (`drop_output`)."""
    msg = (err.splitlines()[-1] if last_line and err.strip() else _first_line(err))
    r = Result(name, "stream", False, out, command=not library)
    if capped:
        # irriflate stopped reading at CAP (a bomb): it was still going.
        r.ok, r.killed = True, "cut off"
        r.note = f"output cut at {CAP >> 20} MB, where irriflate stops reading" + \
            (f"; {msg}" if msg else "")
        return r
    if code == -1:
        r.killed, r.error = "timed out", msg
        return r
    if code < 0:                                    # died of a signal: a crash
        try:
            r.killed = signal.Signals(-code).name
        except ValueError:
            r.killed = f"signal {-code}"
        r.error = msg or f"killed by {r.killed}"
        return r
    if not library:
        r.exit = code
    if code == 0 or code in warn_codes:
        said = failed_said.search(err) if failed_said else None
        if said:
            r.error = f"{said.group(0)} (it exits {code} all the same)"
            return r
        r.ok, r.note = True, msg
        return r
    r.error = msg or f"exit {code}"
    if library if drop_output is None else drop_output:
        r.output = None
    return r


def _cli(name: str, args: list[str], warn_codes=(), last_line=False, library=False,
         failed_said=None):
    """A command-line decoder (or with `library`, a library call run as a
    small program): see `_ended`."""
    def run(data: bytes) -> Result:
        code, out, err, capped = _run(args, data)
        return _ended(name, code, out, err, capped, warn_codes, last_line, library,
                      failed_said=failed_said)
    return run


# ---- the decoders ---------------------------------------------------------------------

def _python_zlib(container: str):
    from .verdict import _WBITS, zlib_verdict

    def run(data: bytes, zdict: bytes | None = None) -> Result:
        if container == "gzip":
            return _zlib_one_call(data)
        z = zlib_verdict(_WBITS["zlib" if container == "png" else container], data, zdict)
        note = f"{nof(z['unused_bytes'], 'byte')} after the stream" if z.get("unused_bytes") else ""
        return Result(f"python zlib {_zlib.ZLIB_RUNTIME_VERSION}" +
                      (" + dictionary" if zdict is not None else ""), "stream", z["ok"],
                      z["output"], error=z["error"] or "", note=note)
    run.takes_dictionary = container != "gzip"
    run.says_members = container == "gzip"          # its note says what it left unread
    return run


def _zlib_one_call(data: bytes) -> Result:
    """zlib as a program calls it on a .gz: one inflate with gzip framing,
    `zlib.decompress(data, 31)`. It reads one member and stops; what follows
    is never read, and nothing says so. The user's call (T9.5): the row shows
    that, where irriflate's verdict reads every member as gzip -d does (a
    two-member poem: 539 bytes here, 666 in gzip)."""
    from .verdict import zlib_verdict
    name = f"python zlib {_zlib.ZLIB_RUNTIME_VERSION}"
    d = _zlib.decompressobj(31)
    try:
        out = d.decompress(data) + d.flush()
    except _zlib.error:
        out = None
    if out is None or not d.eof:
        # It stopped in member 0 (an error in a later member is never
        # reached): the verdict says where and what it made by then.
        z = zlib_verdict(31, data)
        return Result(name, "stream", False, z["output"], error=z["error"] or "")
    return Result(name, "stream", True, out, note=_unread_words(d.unused_data))


def _unread_words(rest: bytes, lead: str = "zlib reads one gzip member and stops",
                  them: bool = False) -> str:
    """What one inflate left unread after member 0, in words. Only members
    zlib reads whole are counted as members (E2.2: 1f 8b and text, a member
    with reserved FLG bits, one cut short were each "1 more member ... gzip
    -d reads them all", and gzip -d stops at every one of them). `lead`: who
    stopped (P5: Perl, Tcl, funzip made member 0's output too); `them`: it
    stopped after more than one member (E2.7)."""
    after = "after them" if them else "after it"
    zeros = len(rest) - len(rest.lstrip(b"\0"))
    if zeros and rest[zeros:zeros + 2] == b"\x1f\x8b":
        # P7: zero padding, then a member (python's gzip module reads on).
        return f"{lead}; {after}, never read: {tail_words(rest)[0]}"
    tail, more, why = rest, 0, ""
    while tail[:2] == b"\x1f\x8b":
        d2 = _zlib.decompressobj(31)
        try:
            d2.decompress(tail)
        except _zlib.error as e:
            why = str(e).split(": ", 1)[-1]          # "unknown header flags set"
            break
        if not d2.eof:
            why = "it's cut short"
            break
        more += 1
        tail = d2.unused_data
    if not rest:
        return ""
    if more and not tail:
        return (f"{lead}: {nof(more, 'more member')}, "
                f"{nof(len(rest), 'byte')}, {'is' if more == 1 else 'are'} never read; gzip -d "
                "reads them all")
    if not more and not why:
        return f"{nof(len(rest), 'byte')} after the stream"
    left = (f"{len(tail)} bytes that start like a gzip member (1f 8b), one zlib can't read "
            f"({why})" if why else
            f"{nof(len(tail), 'byte')} that {'is' if len(tail) == 1 else 'are'}n't a gzip member")
    if not more:
        return f"{lead}; {after}, never read: {left}"
    return (f"{lead}; {after}, never read: "
            f"{nof(more, 'more member')}, then {left}")


def tail_parts(tail: bytes) -> tuple[int, int, bytes, bytes]:
    """A gzip file.tail as a reader that reads on would take it (E2.8): the
    zero bytes it skips (python's gzip module skips them after a member:
    "Gzip files can be padded with zeroes"), the gzip members after them
    that zlib reads whole, their
    output, and what's left. (zeros, members, output, rest)"""
    zeros = len(tail) - len(tail.lstrip(b"\0"))
    rest, out, more = tail[zeros:], b"", 0
    while rest[:2] == b"\x1f\x8b":
        d = _zlib.decompressobj(31)
        try:
            got = d.decompress(rest) + d.flush()
        except _zlib.error:
            break
        if not d.eof:
            break
        more, out, rest = more + 1, out + got, d.unused_data
    return zeros, more, out, rest


def tail_words(tail: bytes) -> tuple[str, bytes]:
    """tail_parts in words: (words, the output of the members)."""
    zeros, more, out, rest = tail_parts(tail)
    words = []
    if zeros:
        words.append(nof(zeros, "zero byte"))
    if more:
        words.append(f"{nof(more, 'gzip member')} ({nof(len(out), 'byte')} out)")
    if rest:
        words.append(f"{nof(len(rest), 'byte')} that "
                     + ("start like a gzip member (1f 8b), one zlib can't read"
                        if rest[:2] == b"\x1f\x8b" else
                        f"{'is' if len(rest) == 1 else 'are'}n't a gzip member"))
    return ", then ".join(words), out


def _python_gzip(data: bytes) -> Result:
    import gzip
    try:
        return Result("python gzip module", "stream", True, gzip.decompress(data))
    except Exception as e:                       # BadGzipFile, EOFError, zlib.error
        return Result("python gzip module", "stream", False, None, error=str(e))


_NODE = r"""
const z = require("zlib"), fs = require("fs");
const how = {raw: "inflateRawSync", zlib: "inflateSync", gzip: "gunzipSync"}[process.argv[1]];
const opts = {maxOutputLength: %d};
if (process.argv[2]) opts.dictionary = fs.readFileSync(process.argv[2]);
try {
  process.stdout.write(z[how](fs.readFileSync(0), opts));
} catch (e) { process.stderr.write(e.message + "\n"); process.exit(1); }
"""


def _node(container: str):
    args = ["node", "-e", _NODE % CAP, "zlib" if container == "png" else container]

    def run(data: bytes, zdict: bytes | None = None) -> Result:
        if zdict is None:
            return _cli("node zlib", args, library=True)(data)
        # A file, not an argument: a dictionary over about 64 KB of hex is
        # more than one argument can hold (P9 makes big ones easy).
        with _dictionary_file(zdict) as path:
            return _cli("node zlib + dictionary", args + [path], library=True)(data)
    run.takes_dictionary = container != "gzip"
    return run


@contextlib.contextmanager
def _dictionary_file(zdict: bytes):
    """The dictionary in a temporary file, for a reader to read, gone after."""
    fd, path = tempfile.mkstemp(prefix="irriflate-dict-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(zdict)
        yield path
    finally:
        os.unlink(path)


_LIBDEFLATE = r"""
import ctypes, sys
lib = ctypes.CDLL("libdeflate.so.0")
lib.libdeflate_alloc_decompressor.restype = ctypes.c_void_p
d = ctypes.c_void_p(lib.libdeflate_alloc_decompressor())
kind, cap = sys.argv[1], int(sys.argv[2])
fn = {"raw": lib.libdeflate_deflate_decompress_ex, "zlib": lib.libdeflate_zlib_decompress_ex,
      "gzip": lib.libdeflate_gzip_decompress_ex}[kind]
data = sys.stdin.buffer.read()
out = b""
at = 0
while True:
    size = 1 << 16
    while True:
        buf = ctypes.create_string_buffer(size)
        used, made = ctypes.c_size_t(), ctypes.c_size_t()
        r = fn(d, data[at:], ctypes.c_size_t(len(data) - at), buf, ctypes.c_size_t(size),
               ctypes.byref(used), ctypes.byref(made))
        if r == 3 and size < cap:
            size *= 4
            continue
        break
    if r != 0:
        sys.stdout.buffer.write(out)
        sys.stderr.write({1: "bad data", 2: "short output", 3: "output too big"}.get(r, str(r)))
        sys.exit(1)
    out += buf.raw[:made.value]
    at += used.value
    # gzip: another member follows, the way gzip -d reads them
    if kind != "gzip" or data[at:at + 2] != b"\x1f\x8b":
        break
sys.stdout.buffer.write(out)
if at < len(data):
    n = len(data) - at
    sys.stderr.write(f"{n} byte{'s' if n != 1 else ''} after the stream")
"""


def _libdeflate(container: str):
    def run(data: bytes) -> Result:
        kind = "zlib" if container == "png" else container
        code, out, err, capped = _run([sys.executable, "-I", "-c", _LIBDEFLATE, kind,
                                       str(CAP)], data)
        # One call a member, as gzip -d reads them: what the members before a
        # failing one made is kept (a program looping over them has it).
        return _ended("libdeflate", code, out, err, capped, library=True, drop_output=False)
    return run


def _has_libdeflate() -> bool:
    import ctypes.util
    if ctypes.util.find_library("deflate"):
        return True
    try:
        import ctypes
        ctypes.CDLL("libdeflate.so.0")
        return True
    except OSError:
        return False


# Image decoders: RGBA bytes out, compared with irriflate's own decode.
_PILLOW = r"""
import sys, io
from PIL import Image
try:
    im = Image.open(io.BytesIO(sys.stdin.buffer.read()))
    im.load()
    rgba = im.convert("RGBA")
    sys.stdout.buffer.write(f"{rgba.width} {rgba.height}\n".encode() + rgba.tobytes())
except Exception as e:
    sys.stderr.write(f"{type(e).__name__}: {e}")
    sys.exit(1)
"""


def _pillow_python() -> str | None:
    for py in (sys.executable, "/usr/bin/python3", shutil.which("python3")):
        if not py or not os.path.exists(py):
            continue
        try:
            if subprocess.run([py, "-I", "-c", "import PIL"], capture_output=True,
                              timeout=10).returncode == 0:
                return py
        except (OSError, subprocess.TimeoutExpired):
            continue
    return None


def _sized(out: bytes) -> tuple[tuple | None, bytes]:
    """'W H\\n' then RGBA, as the image decoders here are asked to write it."""
    head, _, body = out.partition(b"\n")
    try:
        w, h = map(int, head.split())
    except ValueError:
        return None, out
    return (w, h), body


def _killed(r: Result, code: int) -> None:
    """An image decoder's way of ending, as `_ended` says a stream decoder's."""
    if code == -1:
        r.killed = "timed out"
    elif code < 0:
        try:
            r.killed = signal.Signals(-code).name
        except ValueError:
            r.killed = f"signal {-code}"
    elif r.command:
        r.exit = code


def _pillow(py: str):
    def run(data: bytes) -> Result:
        code, out, err, _c = _run([py, "-I", "-c", _PILLOW], data)
        size, rgba = _sized(out) if code == 0 else (None, b"")
        r = Result("Pillow", "image", code == 0, rgba if code == 0 else None, size=size)
        _killed(r, code)
        if code != 0:
            r.error = err or f"exit {code}"
        return r
    return run


def _magick_words(err: str) -> str:
    """ImageMagick's first line without its temp file and source position:
    "magick: IHDR: out of place `/tmp/magick-...' @ error/png.c/MagickPNGError/1305."
    is "IHDR: out of place" (T10.11)."""
    line = _first_line(err)
    line = re.sub(r"^\S*magick\S*: ", "", line)
    return re.sub(r"\s*`[^']*'\s*@\s*\S+$", "", line).strip()


def _magick(exe: str):
    args = [exe, "png:-", "-depth", "8", "-format", "%w %h\n", "-write", "info:-", "rgba:-"]

    def run(data: bytes) -> Result:
        code, out, err, _c = _run(args, data)
        size, rgba = _sized(out) if code == 0 else (None, b"")
        r = Result("ImageMagick", "image", code == 0 and bool(rgba),
                   rgba if code == 0 else None, size=size, command=True)
        _killed(r, code)
        if not r.ok:
            r.error = _magick_words(err) or f"exit {code}"
        elif err:
            r.note = _magick_words(err)
        return r
    return run


# ---- P5: the other readers (experiment 2a's map ran them all) ---------------------------

# Perl's IO::Uncompress as a program calls it: one function with its defaults
# (MultiStream off, so a .gz's member 0 only; Transparent on, so bytes it
# doesn't take for compressed are copied through), what it returns or its error.
_PERL = r"""
use IO::Uncompress::%(mod)s qw(%(fn)s $%(mod)sError);
binmode STDIN; binmode STDOUT;
my $in = do { local $/; <STDIN> };
my $out;
if (%(fn)s(\$in => \$out)) { print $out; exit 0 }
print STDERR "$%(mod)sError\n";
exit 1;
"""

# Tcl 8.6's zlib command: one call on the whole input.
_TCL = """fconfigure stdin -translation binary
fconfigure stdout -translation binary
set d [read stdin]
if {[catch {zlib %s $d} r]} { puts stderr $r; exit 1 }
puts -nonewline $r
"""


def _perl(mod: str, fn: str):
    return _cli("Perl IO::Uncompress", ["perl", "-e", _PERL % {"mod": mod, "fn": fn}],
                library=True)


# P10: the two more readers here that take a preset dictionary. IO::Uncompress
# and `zlib decompress` can't be handed one; Compress::Raw::Zlib (under
# IO::Uncompress) and Tcl's `zlib stream` can. Each reads it from a file.
_PERL_DICT = r"""
use strict; use Compress::Raw::Zlib;
my ($kind, $dictfile) = @ARGV;
binmode STDIN; binmode STDOUT;
my $in = do { local $/; <STDIN> };
open(my $f, '<:raw', $dictfile) or die "$dictfile: $!\n";
my $d = do { local $/; <$f> }; $d = '' unless defined $d;
my ($i, $st) = Compress::Raw::Zlib::Inflate->new(-Dictionary => $d, -ConsumeInput => 1,
    -WindowBits => ($kind eq 'raw' ? -MAX_WBITS : MAX_WBITS));
die "init: $st\n" unless $st == Z_OK;
my $out = '';
$st = $i->inflate($in, $out);
print $out;
exit 0 if $st == Z_STREAM_END;
print STDERR ($st == Z_OK || $st == Z_BUF_ERROR ? "the stream doesn't end" : "$st"), "\n";
exit 1;
"""

_TCL_DICT = """fconfigure stdin -translation binary
fconfigure stdout -translation binary
set f [open [lindex $argv 1] rb]; set dict [read $f]; close $f
set d [read stdin]
set s [zlib stream [expr {[lindex $argv 0] eq "raw" ? "inflate" : "decompress"}] -dictionary $dict]
if {[catch {$s put -finalize $d; set out [$s get]} r]} { puts stderr $r; exit 1 }
puts -nonewline $out
if {![$s eof]} { puts stderr "the stream doesn't end"; exit 1 }
"""


def _dictionary_too(plain, reader: str, kind: str):
    """A reader that, handed a dictionary, runs its dictionary-taking twin
    (P10): Perl's Compress::Raw::Zlib, Tcl's `zlib stream ... -dictionary`;
    with none, the reader it was."""
    def run(data: bytes, zdict: bytes | None = None) -> Result:
        if zdict is None:
            return plain(data)
        with _dictionary_file(zdict) as path:
            if reader == "perl":
                return _cli("Perl Compress::Raw::Zlib + dictionary",
                            ["perl", "-e", _PERL_DICT, kind, path], library=True)(data)
            fd, script = tempfile.mkstemp(prefix="irriflate-", suffix=".tcl")
            try:
                with os.fdopen(fd, "w") as f:
                    f.write(_TCL_DICT)
                code, out, err, capped = _run(["tclsh", script, kind, path], data)
            finally:
                os.unlink(script)
            return _ended("Tcl zlib stream + dictionary", code, out, err, capped, library=True)
    run.takes_dictionary = kind in ("raw", "zlib")
    return run


def _tcl(cmd: str):
    """tclsh reads its script from a file (stdin is the data): a temporary one
    a call, gone after it."""
    def run(data: bytes) -> Result:
        fd, path = tempfile.mkstemp(prefix="irriflate-", suffix=".tcl")
        try:
            with os.fdopen(fd, "w") as f:
                f.write(_TCL % cmd)
            code, out, err, capped = _run(["tclsh", path], data)
        finally:
            os.unlink(path)
        return _ended("Tcl zlib", code, out, err, capped, library=True)
    return run


# Command-line readers of .gz only, beyond gzip, pigz, busybox and 7-Zip:
# (program, args, name). bsdcat is libarchive's (bsdtar's library, in file
# managers and package tools); funzip is UnZip's, with UnZip's own inflate.
_GZIP_ONLY_MORE = (("bsdcat", ["bsdcat"], "bsdcat (libarchive)"),
                   ("zstd", ["zstd", "-dc", "--format=gzip"], "zstd"),
                   ("funzip", ["funzip"], "funzip"))

_PROBE = b"irriflate asks: can this reader read?\n"
_PROBED: dict[tuple, bool] = {}


def _probe_sample(kind: str) -> bytes:
    if kind == "gzip":
        import gzip
        return gzip.compress(_PROBE, mtime=0)
    if kind == "zlib":
        return _zlib.compress(_PROBE)
    c = _zlib.compressobj(wbits=-15)
    return c.compress(_PROBE) + c.flush()


def _reads(key: tuple, fn, kind: str) -> bool:
    """Whether a reader reads a plain stream of its kind right here, asked
    once: a program can be there without the reader (zstd built without zlib,
    an OpenSSL without zlib, a Tcl older than 8.6, Perl without IO::Compress)."""
    if key not in _PROBED:
        r = fn(_probe_sample(kind))
        _PROBED[key] = r.ok and r.output == _PROBE
    return _PROBED[key]


def _more_stream(kind: str) -> list:
    """The readers of this kind beyond the first eight, those that work here."""
    out = []
    if kind == "gzip":
        for exe, args, name in _GZIP_ONLY_MORE:
            fn = _cli(name, args)
            if shutil.which(exe) and _reads((exe, "gzip"), fn, "gzip"):
                out.append(fn)
    perl = {"gzip": ("Gunzip", "gunzip"), "zlib": ("Inflate", "inflate"),
            "raw": ("RawInflate", "rawinflate")}[kind]
    fn = _perl(*perl)
    if shutil.which("perl") and _reads(("perl", kind), fn, kind):
        out.append(_dictionary_too(fn, "perl", kind) if kind != "gzip" else fn)
    fn = _tcl({"gzip": "gunzip", "zlib": "decompress", "raw": "inflate"}[kind])
    if shutil.which("tclsh") and _reads(("tclsh", kind), fn, kind):
        out.append(_dictionary_too(fn, "tcl", kind) if kind != "gzip" else fn)
    if kind == "zlib":
        # It exits 0 whatever happens; its error is the verdict (E3.2):
        # "...:bio_zlib_read:zlib inflate error:...c_zlib.c:477:zlib error:
        # need dictionary".
        fn = _cli("openssl zlib", ["openssl", "zlib", "-d"],
                  failed_said=re.compile(r"zlib error: [^\n]*"))
        if shutil.which("openssl") and _reads(("openssl", kind), fn, kind):
            out.append(fn)
    return out


def _as_gz(name: str) -> str:
    """A gzip-only tool's row for a raw or zlib stream: "gzip (as .gz)",
    "bsdcat (libarchive, as .gz)"."""
    return name[:-1] + ", as .gz)" if name.endswith(")") else f"{name} (as .gz)"


# ---- the matrix ---------------------------------------------------------------------

@dataclass
class Plan:
    stream: list = field(default_factory=list)    # (decoder fn) for the stream bytes
    wrapped: list = field(default_factory=list)   # gzip-only tools, for a raw/zlib stream
    image: list = field(default_factory=list)     # (decoder fn) for the PNG file


_CACHE: dict[str, Plan] = {}


def plan(container: str) -> Plan:
    """The decoders this machine has for this container (looked up once)."""
    container = "raw" if container == "session" else container   # a session is raw DEFLATE (P11)
    if container in _CACHE:
        return _CACHE[container]
    p = Plan()
    kind = "zlib" if container == "png" else container
    p.stream.append(_python_zlib(container))
    if kind == "gzip":
        p.stream.append(_python_gzip)
        for exe, args, name, warn in (
                ("gzip", ["gzip", "-dc"], "gzip", (2,)),
                ("pigz", ["pigz", "-dc"], "pigz", (2,)),
                ("busybox", ["busybox", "gunzip", "-c"], "busybox gunzip", ()),
                ("7z", ["7z", "x", "-si", "-so", "-tgzip"], "7-Zip", (1,))):
            if shutil.which(exe):
                p.stream.append(_cli(name, args, warn, last_line=exe == "7z"))
    elif kind == "zlib" and shutil.which("pigz"):
        p.stream.append(_cli("pigz", ["pigz", "-dzc"], (2,)))
    if shutil.which("node"):
        p.stream.append(_node(container))
    if _has_libdeflate():
        p.stream.append(_libdeflate(container))
    p.stream.extend(_more_stream(kind))
    if kind in ("raw", "zlib"):
        # gzip, busybox, 7-Zip, bsdcat, zstd and funzip only read .gz; they
        # get the same DEFLATE wrapped in a plain gzip member, so a bare
        # stream has every vote.
        have = {"pigz"} if kind == "zlib" else set()
        for exe, args, name, warn in (
                ("gzip", ["gzip", "-dc"], "gzip", (2,)),
                ("pigz", ["pigz", "-dc"], "pigz", (2,)),
                ("busybox", ["busybox", "gunzip", "-c"], "busybox gunzip", ()),
                ("7z", ["7z", "x", "-si", "-so", "-tgzip"], "7-Zip", (1,))):
            if exe not in have and shutil.which(exe):
                p.wrapped.append(_cli(_as_gz(name), args, warn,
                                      last_line=exe == "7z"))
        for exe, args, name in _GZIP_ONLY_MORE:
            if shutil.which(exe) and _reads((exe, "gzip"), _cli(name, args), "gzip"):
                p.wrapped.append(_cli(_as_gz(name), args))
    if container == "png":
        py = _pillow_python()
        if py:
            p.image.append(_pillow(py))
        exe = shutil.which("magick") or shutil.which("convert")
        if exe:
            p.image.append(_magick(exe))
    _CACHE[container] = p
    return p


def _compare(r: Result, ref: bytes | None) -> None:
    if ref is None or r.output is None:
        return
    if not r.ok and not r.output:
        return
    r.same = r.output == ref
    if not r.same:
        n = min(len(r.output), len(ref))
        r.differs_at = next((i for i in range(n) if r.output[i] != ref[i]), n)
    if not r.ok and not r.same:
        # T9.5: what a rejecting decoder salvaged, against the read-back (7-Zip
        # made one 'a' more out of a cut file's last bits, and nothing said so).
        if r.differs_at == len(ref) and len(r.output) > len(ref):
            extra = r.output[len(ref):]
            show = " ".join(char_word(c) for c in extra[:6]) + (" ..." if len(extra) > 6 else "")
            r.note = (f"{nof(len(extra), 'byte')} more than the read-back: {show}")
        elif r.differs_at < len(r.output):
            r.note = f"what it made differs from the read-back at byte {r.differs_at}"


def _python_member(buf: bytes) -> tuple[bytes, bytes] | None:
    """One gzip member as python's gzip module reads it (reserved FLG bits
    ignored, a header CRC not checked): (its output, the bytes after its
    trailer), or None where it can't."""
    if buf[:3] != b"\x1f\x8b\x08" or len(buf) < 10:
        return None
    flg, p = buf[3], 10
    try:
        if flg & 4:
            p += 2 + int.from_bytes(buf[p:p + 2], "little")
        for bit in (8, 16):
            if flg & bit:
                p = buf.index(b"\0", p) + 1
    except ValueError:
        return None
    if flg & 2:
        p += 2
    d = _zlib.decompressobj(-15)
    try:
        out = d.decompress(buf[p:]) + d.flush()
    except _zlib.error:
        return None
    if not d.eof or len(d.unused_data) < 8:
        return None
    return out, d.unused_data[8:]


def _member_chain(data: bytes) -> list[tuple[bytes, bytes]]:
    """(the output so far, the bytes after it) after each gzip member, from
    the start, read as python's gzip module reads them (reserved FLG bits
    ignored; zero bytes between members skipped: P7), while something
    follows; [] if member 0 isn't one."""
    chain, out, rest = [], b"", data
    while True:
        m = _python_member(rest)
        if m is None:
            break
        out, rest = out + m[0], m[1]
        if not rest:
            break
        chain.append((out, rest))
        if rest.lstrip(b"\0")[:2] == b"\x1f\x8b":
            rest = rest.lstrip(b"\0")
    return chain


def _member_stop(r: Result, chain: list[tuple[bytes, bytes]], reference: bytes) -> None:
    """P5: a reader that made exactly member 0's output, where the read-back
    reads on, stopped after member 0 (Perl, Tcl, funzip always; pigz and
    bsdcat at a member with a reserved FLG bit): say so, as the python zlib
    row does, instead of only "differs at byte 22". E2.7: or after member 1,
    2, ... (2b: pigz and bsdcat made members 0 and 1, and their rows said
    only "differs from the read-back at byte 146")."""
    if r.kind != "stream" or not r.ok:
        return
    for k, (out, rest) in enumerate(chain, 1):
        if r.output == out and out != reference:
            lead = ("it stopped after one gzip member" if k == 1 else
                    f"it stopped after {k} gzip members")
            more = _unread_words(rest, lead, them=k > 1)
            r.note = f"{r.note}; {more}" if r.note else more
            return


def _read_into_tail(r: Result, tail: bytes, reference: bytes) -> None:
    """E2.8: a reader that made the read-back's output and more, out of
    file.tail (which the read-back doesn't read): say what it read there
    (2b: python's gzip module read a member after 8 zero bytes, and its row
    said only "differs from the read-back at byte 179")."""
    if r.kind != "stream" or not r.ok or not tail or r.output is None \
            or len(r.output) <= len(reference) or not r.output.startswith(reference):
        return
    words, out = tail_words(tail)
    if out and reference + out == r.output:
        why = (f"it read on into file.tail ({nof(len(tail), 'byte')}, which the read-back "
               f"doesn't read): {words}")
        r.note = f"{r.note}; {why}" if r.note else why


def tail_at(b) -> int | None:
    """Where file.tail starts in a build's file, if it has one."""
    return next((p.start for p in b.parts if p.label == "file.tail" and p.end > p.start), None)


_KIND_WORDS = {"gzip": "gzip", "zlib": "zlib", "raw": "DEFLATE"}


def _copied_through(r: Result, given: bytes, reference: bytes, kind: str) -> None:
    """P5: a reader whose output is its input, unchanged, didn't take it for
    compressed data and copied it (bsdcat on a reserved FLG bit: libarchive's
    raw format; Perl's Transparent option)."""
    if r.kind == "stream" and r.ok and given and r.output == given and given != reference:
        r.diff = (f"the {nof(len(given), 'byte')} it was given, unchanged: it didn't take them "
                  f"for {_KIND_WORDS[kind]} and copied them through")


def gzip_wrap(deflate: bytes, output: bytes) -> bytes:
    """A plain gzip member around a DEFLATE stream: no name, mtime 0, OS
    unknown. Its trailer is the CRC-32 and size of `output` (irriflate's
    read-back), so a decoder that inflates what irriflate does passes it."""
    import struct
    return (b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x00\xff" + deflate +
            struct.pack("<II", _zlib.crc32(output) & 0xFFFFFFFF, len(output) & 0xFFFFFFFF))


def run(container: str, data: bytes, zlib_input: bytes, reference: bytes,
        image_reference: bytes | None = None, deflate: bytes | None = None,
        dictionary: bytes | None = None, stream_end: int | None = None,
        tail_at: int | None = None) -> list[Result]:
    """Every decoder here on these bytes. `data` is the whole file;
    `zlib_input` what a stream decoder gets (for a PNG, its IDATs joined);
    `reference` irriflate's read-back output; `image_reference` the RGBA a
    PNG should decode to (None when the data doesn't cover the image);
    `deflate` the bare DEFLATE stream, which the gzip-only tools get wrapped
    in a gzip member when the file is raw or zlib; `dictionary` a preset
    dictionary (None: none; b"" an empty one), for the decoders that can be
    given one (python's zlib, node's, Perl's and Tcl's: P10);
    `stream_end` the bytes of `deflate` the read-back used, when its final
    block ended cleanly: only those go in the gzip member (the rest would be
    read as its trailer: T6.3, four CRC errors that weren't the decoders'
    doing); `tail_at` where file.tail starts in `data`, which the read-back
    doesn't read (a reader that reads on into it is said: E2.8)."""
    container = "raw" if container == "session" else container   # a session is raw DEFLATE (P11)
    p = plan(container)
    out = []
    kind = "zlib" if container == "png" else container
    chain = _member_chain(zlib_input) if kind == "gzip" else []
    # The tail, when decoders get the whole file (with a file.head they get
    # the stream alone, the tail left out).
    tail = data[tail_at:] if tail_at is not None and kind == "gzip" \
        and zlib_input == data else b""
    for fn in p.stream:
        # A PNG's IDATs joined; a stream in another file (file.head) without
        # that file around it; else the file.
        given = zlib_input
        r = fn(given, dictionary) if dictionary is not None and \
            getattr(fn, "takes_dictionary", False) else fn(given)
        _compare(r, reference)
        _copied_through(r, given, reference, kind)
        if chain and not getattr(fn, "says_members", False):
            _member_stop(r, chain, reference)
        _read_into_tail(r, tail, reference)
        out.append(r)
    if deflate is not None and p.wrapped:
        left = 0
        if stream_end is not None and stream_end < len(deflate):
            left = len(deflate) - stream_end
            deflate = deflate[:stream_end]
        wrapped = gzip_wrap(deflate, reference)
        for fn in p.wrapped:
            r = fn(wrapped)
            _compare(r, reference)
            _copied_through(r, wrapped, reference, "gzip")
            if left:
                why = f"{nof(left, 'byte')} after the stream not wrapped"
                r.note = f"{r.note}; {why}" if r.note else why
            out.append(r)
    for fn in p.image:
        r = fn(data)
        _compare_image(r, image_reference, data, reference)
        out.append(r)
    return out


def _hexes(px: bytes) -> str:
    return "#" + px.hex()


def _compare_image(r: Result, ref: bytes | None, data: bytes, output: bytes) -> None:
    """An image decoder's RGBA against irriflate's, in pixels (T10.11: "differs
    at byte 4" was a byte of an RGBA buffer, and a picture of another size)."""
    if ref is None or r.output is None or not r.ok:
        return
    from .project.image import grey16_clipped, layout
    lay = layout(data)
    if lay is None:
        return
    if r.size is not None and r.size != (lay.width, lay.height):
        r.same = False
        r.differs_at = 0
        r.diff = (f"draws {r.size[0]}x{r.size[1]}, irriflate {lay.width}x{lay.height}"
                  " (another IHDR?)")
        return
    if len(r.output) != len(ref):
        _compare(r, ref)
        return
    if r.output == ref:
        r.same = True
        return
    n_px = len(ref) // 4
    off = [i for i in range(n_px) if r.output[4 * i:4 * i + 4] != ref[4 * i:4 * i + 4]]
    if lay.depth == 16 and all(abs(a - b) <= 1 for a, b in zip(r.output, ref)):
        r.same, r.rounded = True, True
        return
    r.same = False
    r.differs_at = 4 * off[0]
    x, y = off[0] % lay.width, off[0] // lay.width
    mine, theirs = ref[4 * off[0]:4 * off[0] + 4], r.output[4 * off[0]:4 * off[0] + 4]
    r.diff = (f"differs in {len(off)} of {nof(n_px, 'pixel')}; the first at {x},{y}: "
              f"{r.name} {_hexes(theirs)}, irriflate {_hexes(mine)}")
    if r.name == "Pillow":
        r.diff += _pillow_frame(lay, data, r.output)
    if r.name == "Pillow" and lay.color == 0 and lay.depth == 16 \
            and r.output == grey16_clipped(lay, output):
        r.diff += ("; Pillow clips each 16-bit grey sample to 0..255, where libpng and "
                   "irriflate scale it (Pillow's I;16)")


def _pillow_frame(lay, data: bytes, drawn: bytes) -> str:
    """Pillow's picture from an fdAT before the IDATs (E2.11): its zlib stream
    drawn as irriflate draws one, said when it's what Pillow drew."""
    import zlib as _z
    from .project.image import decode, pillow_source
    src = pillow_source(data)
    if src is None:
        return ""
    where, stream = src
    try:
        raw = _z.decompressobj().decompress(stream)
    except _z.error:
        raw = b""
    pic = decode(lay, raw, data) if raw else None
    if pic is not None and pic.width and not any(p is None for row in pic.pixels for p in row) \
            and b"".join(bytes(p) for row in pic.pixels for p in row) == drawn:
        return (f"; it's the picture in {where}: an fdAT before the IDATs, which Pillow "
                "reads as the image (APNG frame data) and libpng skips")
    return f"; Pillow's image data starts in {where}, an fdAT before the IDATs, not the IDATs"


def image_reference(data: bytes, output: bytes) -> bytes | None:
    """irriflate's own decode of a PNG as RGBA, if the data covers the image."""
    from .project.image import decode, layout
    lay = layout(data)
    if lay is None:
        return None
    pic = decode(lay, output, data)
    if not pic.width or any(p is None for row in pic.pixels for p in row):
        return None
    return b"".join(bytes(p) for row in pic.pixels for p in row)


def stream_end(trace) -> int | None:
    """The bytes of the DEFLATE stream a decoder reads, when the read-back's
    final block ended cleanly (None otherwise: then all of it goes)."""
    if trace.status != "end":
        return None
    return (trace.bit_end + 7) // 8

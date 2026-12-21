"""Experiment 1 (bit-shift polyglot) findings, E1.n: experiments/TRACKER.md."""
import pytest
from textual.fuzzy import Matcher
from textual.widgets import Input

from irriflate.tui.app import IrriflateApp
from irriflate.tui.modals import PromptModal
from irriflate.tui.session import Session
from irriflate.tui.tables import TableEditor


def _menu_title(action: str) -> str:
    """The title ctrl+k searches, as get_system_commands builds it."""
    for group, title, act, key in IrriflateApp.COMMANDS_MENU:
        if act == action:
            shown = f"  ({key.replace('ctrl+', '^').replace('left', '←')})" if key else ""
            return f"{group}: {title}{shown}"
    raise KeyError(action)


# ---- E1.1: ctrl+k "delete bits", "shift", "skip" found no bit patch ------------------------

def test_e1_1_the_menu_finds_the_bit_patch_by_what_it_does():
    # 1a asked the TUI what a decoder reads if it starts 5 bits late: a bit
    # patch deleting 5 bits at the first token. The menu's entry said only
    # "add a raw bit patch", so the words of that goal found nothing.
    title = _menu_title("patch")
    for query in ("raw bit patch", "delete bits", "insert bits", "overwrite bits",
                  "shift", "skip bits", "bit offset"):
        assert Matcher(query).match(title) > 0, query


# ---- E1.2: f7 on pins that can't be met said "nothing here is derived" ---------------------


@pytest.mark.asyncio
async def test_e1_2_f7_says_why_pins_arent_met_and_how_to_fill_the_rest():
    # 1b's member 0 with every symbol its text uses pinned and nothing else:
    # no symbol is left to fill the rest of the code space. f7 said "nothing
    # here is derived: every length a token uses is hand-set" and showed no
    # reason; the solver's reason and the fix (P2: the rest as ? spares) are
    # what the user needs there.
    from test_pin_spares import HELLO
    app = IrriflateApp(Session(HELLO))
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.press("f7")
        await pilot.pause()
        ed = app.screen
        assert isinstance(ed, TableEditor)
        said = str(ed.query_one("#tables-budget").render())
        assert "pinned codes, not met" in said and "`0..285 ?`" in said, said
        assert "hand-set" not in said
        await pilot.press("plus")
        await pilot.pause()
        assert isinstance(app.screen, PromptModal)
        app.screen.query_one(Input).value = "0..285 ?"
        await pilot.press("enter")
        await pilot.pause()
        said = str(ed.query_one("#tables-budget").render())
        assert "spares: 78 of 274 got codes" in said, said
        assert app.session.build.readback.blocks[0].litlen.complete


# ---- E1.3: a bit patch in one gzip member shifted the members after it ---------------------

TWO = ('irriflate 3\ncontainer gzip\nblock fixed final\n  literal "first member"\n  end\n'
       '\nmember\n\nblock fixed final\n  literal "second member"\n  end\n')


def _member1(data: bytes) -> bytes:
    return data[data.find(b"\x1f\x8b", 1):]


@pytest.mark.parametrize("patch", ["b0.tok@0 delete 4", "b0.tok@2 insert 0b101",
                                   "b0.tok@0 delete 1000", "b0.tok@12 overwrite 0b1111111111"])
def test_e1_3_a_patch_stays_in_its_member(patch):
    # 1c's walk: `b0.tok@0 delete 4` in member 0 of a two-member gzip shifted
    # member 1's bits by 4, so member 1 read "code-length sequence, entry 79:
    # these bits are not a code". A member is its own stream: the patched
    # one is padded to a byte again and the ones after it keep their bytes.
    from irriflate.project import build, parse, quick_build
    plain = build(parse(TWO))
    b = build(parse(TWO + f"\npatch {patch}\n"))
    assert _member1(b.data) == _member1(plain.data)
    assert b.readback.output.endswith(b"second member")
    assert not [p for p in b.problems if p.message.startswith("member 1")]
    assert quick_build(parse(TWO + f"\npatch {patch}\n")).data == b.data


def test_e1_3_past_a_members_end_is_said_per_member():
    from irriflate.project import build, parse
    b = build(parse(TWO + "\npatch b0.tok@0+500 overwrite 0b1\n"))
    msg = next(p.message for p in b.problems if p.where == "p0")
    assert "past the end of member 0's stream" in msg, msg


def test_e1_3_the_1c_file_reads_b_in_member_a_with_member_b_intact():
    from pathlib import Path
    from irriflate.project import build, parse
    t = (Path(__file__).parent.parent / "examples" / "x86-trick.irr").read_text()
    b = build(parse(t + "\npatch b0.tok@0 delete 4\n"))
    assert b.readback.output == b"in DEFLATE\nin DEFLATE\n"
    # The tape labels member 1 where a decoder's output has it (byte 11), not
    # where the tokens put it (byte 10): it read "m1 \u25d9" (member 0's newline).
    assert Session(t + "\npatch b0.tok@0 delete 4\n").member_starts() == [11]
    assert Session(t).member_starts() == [10]


# ---- E1.4: quick_build's trailers followed the tokens where build's follow the read ---------

@pytest.mark.parametrize("container", ["gzip", "zlib"])
def test_e1_4_quick_build_makes_builds_bytes_with_a_patch(container):
    from irriflate.project import build, parse, quick_build
    t = (f'irriflate 3\ncontainer {container}\nblock fixed final\n  literal "hello there"\n'
         '  end\n\npatch b0.tok@0 delete 4\n')
    assert quick_build(parse(t)).data == build(parse(t)).data

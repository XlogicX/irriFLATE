"""Phase 3: the code-space budget, the table editor, the length-op editor, walk mode."""
import pytest
from textual.widgets import DataTable, Input

from irriflate.derive.budget import analyze, bar
from irriflate.project import build, parse
from irriflate.project.edit import EditError, apply
from irriflate.tui.app import IrriflateApp
from irriflate.tui.modals import PromptModal
from irriflate.tui.session import Session
from irriflate.tui.tables import TableEditor
from irriflate.tui.walk import WalkScreen

DRAGONS = ('irriflate 3\ncontainer raw\n\nblock dynamic final\n  litlen 0x65 9\n'
           '  text "here be dragons, here be dragons, everywhere"\n')


# ---- budget ----------------------------------------------------------------------

def test_budget_states_and_words():
    assert analyze([1, 2, 3, 3]).state == "complete"
    b = analyze([1, 2])
    assert b.state == "incomplete" and b.fraction == "3/4" and b.free_slots == [2]
    assert "free: one 2-bit slot" in b.lines()[0]
    lone = analyze([1, 0, 0])
    assert lone.lone and "zlib accepts it" in " ".join(lone.lines())
    over = analyze([1, 1, 1])
    assert over.state == "oversubscribed" and over.over_at == 1 and over.wrapped == [2]
    assert "up to 1 bit already" in " ".join(over.lines())
    assert analyze([0, 0]).state == "empty"


def test_free_slots_add_up_to_whats_left():
    import random
    rng = random.Random(1)
    for _ in range(300):
        lengths = [rng.choice([0, 0, 2, 3, 4, 5, 6, 7, 9, 15]) for _ in range(rng.randint(1, 12))]
        b = analyze(lengths)
        if b.state == "incomplete":
            assert b.used + sum(b.full >> l for l in b.free_slots) == b.full


def test_bar_is_the_code_space_in_canonical_order():
    cells = bar([2, 1, 2], 8, 15, label=lambda s: "abc"[s])
    # Canonical order: the 1-bit code (b) first, then the 2-bit ones (a, c).
    assert "".join(c.char for c in cells) == "bbbbaacc"
    cells = bar([1, 2], 8, 15, label=lambda s: "ab"[s])
    assert "".join(c.char for c in cells) == "aaaabb░░"
    over = bar([1, 1, 1], 8, 15, label=lambda s: "abc"[s])
    assert len(over) == 12 and all(c.kind == "over" for c in over[8:])


# ---- op editing (engine) ------------------------------------------------------------

def test_editing_a_derived_op_anchors_it():
    # Was: editing one op froze them all. Now that op is anchored at its
    # length entry and the rest stay derived.
    t = 'irriflate 3\nblock dynamic\n  text "abcabc"\n'
    t2, changes = apply(t, "", "op", ["b0", "set", "0", "zeros", "96"])
    assert "anchored at length entry 0" in changes[0]
    p = parse(t2)
    assert not p.blocks[0].ops_set and [(o.at, o.n) for o in p.blocks[0].ops] == [(0, 96)]
    t3, _ = apply(t2, "", "op", ["b0", "insert", "0", "lens", "0"])
    assert [o.at for o in parse(t3).blocks[0].ops] == [0, 96]
    t4, _ = apply(t3, "", "op", ["b0", "delete", "1"])          # an anchored op: released
    assert [(o.at, o.n) for o in parse(t4).blocks[0].ops] == [(0, 96)]
    t5, changes = apply(t4, "", "op", ["b0", "delete", "2"])    # a derived one: all frozen
    assert "froze b0.ops" in changes[0] and parse(t5).blocks[0].ops_set
    with pytest.raises(EditError, match="no op 999"):
        apply(t2, "", "op", ["b0", "set", "999", "lens", "1"])


# ---- the table editor -------------------------------------------------------------------

async def _open_tables(pilot, app):
    await pilot.press("f7")
    await pilot.pause()
    assert isinstance(app.screen, TableEditor)
    return app.screen


@pytest.mark.asyncio
async def test_type_a_length_then_fill():
    app = IrriflateApp(Session(DRAGONS))
    async with app.run_test(size=(140, 36)) as pilot:
        ed = await _open_tables(pilot, app)
        assert ed.budget.state == "incomplete"
        row = ed.rows.index(ord("h"))
        ed.query_one(DataTable).move_cursor(row=row)
        await pilot.press("1", "1", "enter")
        await pilot.pause()
        assert app.session.build.blocks[0].litlen[ord("h")] == 11
        await pilot.press("f")
        await pilot.pause()
        assert ed.budget.state == "complete"
        assert app.session.state.zlib["ok"]


@pytest.mark.asyncio
async def test_release_a_length():
    app = IrriflateApp(Session(DRAGONS))
    async with app.run_test(size=(140, 36)) as pilot:
        ed = await _open_tables(pilot, app)
        ed.query_one(DataTable).move_cursor(row=ed.rows.index(ord("e")))
        await pilot.press("r")
        await pilot.pause()
        assert "litlen 0x65" not in app.session.text and ed.budget.state == "complete"


@pytest.mark.asyncio
async def test_ops_tab_delete_freezes_and_reports_problems():
    app = IrriflateApp(Session(DRAGONS))
    async with app.run_test(size=(140, 36)) as pilot:
        ed = await _open_tables(pilot, app)
        for _ in range(3):
            await pilot.press("tab")
        assert ed.tab == "ops"
        n = len(ed.rows)
        await pilot.press("d")
        await pilot.pause()
        assert app.session.project.blocks[0].ops_set
        assert len(ed.rows) == n - 1
        assert app.session.problems                 # a deleted op breaks the table
        await pilot.press("r")                       # release the ops: derived again
        await pilot.pause()
        assert not app.session.project.blocks[0].ops_set


@pytest.mark.asyncio
async def test_tables_need_a_dynamic_block():
    app = IrriflateApp(Session('irriflate 3\nblock fixed\n  text "a"\n'))
    async with app.run_test(size=(140, 36)) as pilot:
        await pilot.press("f7")
        await pilot.pause()
        assert not isinstance(app.screen, TableEditor)
        assert "f6 makes it dynamic" in str(app.query_one("#status").render())


# ---- walk mode ----------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_walk_steps_in_wire_order_and_edits():
    app = IrriflateApp(Session(DRAGONS))
    async with app.run_test(size=(140, 36)) as pilot:
        await pilot.press("f8")
        await pilot.pause()
        walk = app.screen
        assert isinstance(walk, WalkScreen)
        order = [r["address"] for r in walk.fields()]
        assert order[:5] == ["b0.bfinal", "b0.btype", "b0.hlit", "b0.hdist", "b0.hclen"]
        assert order[5] == "b0.clc[16]"            # the shuffled order starts with 16
        await pilot.press("right", "right")
        assert walk._current()["address"] == "b0.hlit"
        await pilot.press("e")
        await pilot.pause()
        assert isinstance(app.screen, PromptModal)
        app.screen.query_one(Input).value = "280"
        await pilot.press("enter")
        await pilot.pause()
        assert app.session.build.readback.blocks[0].hlit == 280
        assert walk._current()["address"] == "b0.hlit"
        await pilot.press("r")
        await pilot.pause()
        assert app.session.build.readback.blocks[0].hlit != 280
        await pilot.press("left")
        assert walk._current()["address"] == "b0.btype"


@pytest.mark.asyncio
async def test_walking_with_enter_changes_nothing():
    app = IrriflateApp(Session(DRAGONS))
    async with app.run_test(size=(140, 36)) as pilot:
        before = app.session.text
        await pilot.press("f8")
        await pilot.pause()
        for _ in range(40):
            await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, WalkScreen)
        assert app.screen.at == 40
        assert app.session.text == before


@pytest.mark.asyncio
async def test_walk_submitting_the_same_value_hand_sets_nothing():
    app = IrriflateApp(Session(DRAGONS))
    async with app.run_test(size=(140, 36)) as pilot:
        before = app.session.text
        await pilot.press("f8")
        await pilot.pause()
        await pilot.press("right", "right", "e")      # hlit, then accept as is
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        assert app.session.text == before


@pytest.mark.asyncio
async def test_walk_typing_a_digit_starts_an_edit():
    app = IrriflateApp(Session(DRAGONS))
    async with app.run_test(size=(140, 36)) as pilot:
        await pilot.press("f8")
        await pilot.pause()
        await pilot.press("right", "right", "2")
        await pilot.pause()
        assert isinstance(app.screen, PromptModal)
        assert app.screen.query_one(Input).value == "2"


@pytest.mark.asyncio
async def test_r_on_a_length_from_hand_set_ops_releases_the_ops():
    app = IrriflateApp(Session(DRAGONS))
    async with app.run_test(size=(140, 36)) as pilot:
        before = app.session.build.data
        app._edit("freeze", ["b0.ops"])
        assert app.session.project.blocks[0].ops_set
        assert "  hlit " in app.session.text
        ed = await _open_tables(pilot, app)
        assert "from ops" in str(ed.query_one(DataTable).get_row_at(0)[-1])
        await pilot.press("r")
        await pilot.pause()
        assert not app.session.project.blocks[0].ops_set
        assert "  hlit " not in app.session.text        # released with the ops
        assert app.session.build.data == before


def test_releasing_ops_keeps_a_deliberate_hlit_lie():
    t = 'irriflate 3\nblock dynamic\n  text "abcabc"\n'
    t, _ = apply(t, "", "freeze", ["b0.ops"])
    t, _ = apply(t, "", "set", ["b0.hlit=270"])
    t, changes = apply(t, "", "release", ["b0.ops"])
    assert "  hlit 270" in t and not any("hlit" in c for c in changes)


@pytest.mark.asyncio
async def test_capital_r_releases_a_whole_table():
    app = IrriflateApp(Session(DRAGONS))
    async with app.run_test(size=(140, 36)) as pilot:
        app._edit("freeze", ["b0.clc"])
        assert "  clc " in app.session.text
        ed = await _open_tables(pilot, app)
        await pilot.press("tab", "tab")
        assert ed.tab == "clc"
        await pilot.press("R")
        await pilot.pause()
        assert "  clc " not in app.session.text


# ---- fill as a mode ----------------------------------------------------------------------

FILLED = ('irriflate 3\nblock dynamic\n  fill litlen\n  litlen 0x65 9\n'
          '  text "here be dragons, here be dragons"\n')


def test_filled_lengths_stay_derived():
    from irriflate.project.edit import fields
    p = parse(FILLED)
    b = build(p)
    rows = {r["address"]: r["state"] for r in fields(p, b)}
    assert rows["b0.litlen[101]"] == "set"
    assert rows["b0.litlen[104]"] == "derived (fill)"
    assert b.readback.blocks[0].litlen.complete


def test_fill_mode_follows_the_tokens():
    import zlib
    t, _ = apply(FILLED, "", "set", ["b0.litlen['a']=2"])
    b = build(parse(t))
    assert b.readback.blocks[0].litlen.complete
    t, _ = apply(t, "", "type", ["0", str(ord("Z")), "insert"])    # a new symbol appears
    b = build(parse(t))
    assert b.readback.blocks[0].litlen.complete
    assert zlib.decompress(b.data, -15).startswith(b"Zhere")


def test_fill_that_stops_fitting_falls_back_to_keep_and_says_so():
    t, _ = apply(FILLED, "", "set", ["b0.litlen[32]=1", "b0.litlen[104]=1"])
    b = build(parse(t))
    assert any("can't fill litlen" in p.message for p in b.problems)


def test_fill_off_and_freeze_drop_the_mode():
    t, _ = apply(FILLED, "", "fill", ["b0.litlen", "off"])
    assert "fill" not in t
    t2, _ = apply(FILLED, "", "freeze", ["b0.litlen"])
    assert "  fill" not in t2 and build(parse(t2)).data == build(parse(FILLED)).data


@pytest.mark.asyncio
async def test_f_toggles_fill_and_keep_in_the_editor():
    app = IrriflateApp(Session(DRAGONS))
    async with app.run_test(size=(140, 36)) as pilot:
        ed = await _open_tables(pilot, app)
        await pilot.press("f")
        await pilot.pause()
        assert "  fill litlen" in app.session.text and ed.budget.state == "complete"
        states = {str(ed.query_one(DataTable).get_row_at(i)[-1]) for i in range(len(ed.rows))}
        assert "derived (fill)" in states and "set" in states
        await pilot.press("f")
        await pilot.pause()
        assert "fill" not in app.session.text and ed.budget.state == "incomplete"


# ---- pinned codes ---------------------------------------------------------------------------

def test_pin_solver_matches_brute_force():
    import itertools
    import random
    from irriflate.core.huffman import HuffmanTable
    from irriflate.derive.pin import PinError, solve
    rng = random.Random(4)
    M, full = 5, 32
    for _ in range(400):
        n = rng.randint(2, 6)
        freqs = {s: rng.randint(1, 20) for s in range(n)}
        pins = {}
        for p in rng.sample(range(n), rng.choice([1, 1, 2])):
            L = rng.randint(1, M)
            pins[p] = format(rng.randrange(1 << L), f"0{L}b")
        free = {s: f for s, f in freqs.items() if s not in pins}
        best = None
        for ls in itertools.product(range(1, M + 1), repeat=len(free)):
            table = [0] * n
            for s, c in pins.items():
                table[s] = len(c)
            for s, l in zip(free, ls):
                table[s] = l
            if sum(full >> l for l in table if l) != full:
                continue
            codes = HuffmanTable(tuple(table)).codes
            if all(format(codes[p][0], f"0{len(c)}b") == c for p, c in pins.items()):
                cost = sum(free[s] * l for s, l in zip(free, ls))
                best = cost if best is None else min(best, cost)
        try:
            got = solve(n, free, {}, pins, M)
        except PinError:
            assert best is None, (freqs, pins)
        else:
            assert sum(free[s] * l for s, l in got.items()) == best, (freqs, pins)


def test_pin_a_code_and_the_rest_is_solved():
    import zlib
    t = ("irriflate 3\nblock dynamic\n  litlen 'e' 0b111010\n"
         '  text "here be dragons, here be dragons, everywhere"\n')
    b = build(parse(t))
    table = b.readback.blocks[0].litlen
    assert table.code_str(ord("e")) == "111010" and table.complete
    assert zlib.decompress(b.data, -15).startswith(b"here be dragons")
    assert not b.problems


def test_an_impossible_pin_says_so_and_offers_codes():
    t = ("irriflate 3\nblock dynamic\n  litlen 'e' 0b000000\n"
         '  text "here be dragons, here be dragons, everywhere"\n')
    msg = next(p.message for p in build(parse(t)).problems if "can't pin" in p.message)
    assert "6-bit codes that work:" in msg
    works = msg.split("work: ")[1].split(", ")
    t2 = t.replace("0b000000", "0b" + works[0])
    assert build(parse(t2)).readback.blocks[0].litlen.code_str(ord("e")) == works[0]


def test_pins_through_set_release_and_the_code_length_code():
    t = 'irriflate 3\nblock dynamic\n  text "here be dragons, here be dragons"\n'
    t, _ = apply(t, "", "set", ["b0.litlen['e']=0b111010", "b0.clc[18]=0b01"])
    b = build(parse(t))
    assert b.readback.blocks[0].litlen.code_str(101) == "111010"
    assert b.readback.blocks[0].codelen.code_str(18) == "01"
    t, _ = apply(t, "", "release", ["b0.litlen['e']"])
    assert "0b111010" not in t


@pytest.mark.asyncio
async def test_c_pins_a_code_in_the_table_editor():
    app = IrriflateApp(Session(DRAGONS.replace("  litlen 0x65 9\n", "")))
    async with app.run_test(size=(140, 36)) as pilot:
        ed = await _open_tables(pilot, app)
        ed.query_one(DataTable).move_cursor(row=ed.rows.index(ord("e")))
        await pilot.press("c")
        await pilot.pause()
        assert isinstance(app.screen, PromptModal)
        app.screen.query_one(Input).value = "111010"
        await pilot.press("enter")
        await pilot.pause()
        row = ed.rows.index(ord("e"))
        assert str(ed.query_one(DataTable).get_row_at(row)[-1]) == "pinned"
        assert app.session.build.readback.blocks[0].litlen.code_str(101) == "111010"
        assert app.session.state.zlib["ok"]


@pytest.mark.asyncio
async def test_the_reported_pin_then_fill_session():
    """A user's session: find matches, type, make it dynamic, pin 's' to an
    impossible code, then press f. It must explain, not crash."""
    app = IrriflateApp(Session.open(None))
    async with app.run_test(size=(140, 36)) as pilot:
        await pilot.press("ctrl+l")
        for ch in "this is just a test":
            await pilot.press("space" if ch == " " else ch)
        await pilot.press("f6")
        await pilot.pause()
        app.screen.query_one(Input).value = "dynamic"
        await pilot.press("enter")
        await pilot.pause()
        ed = await _open_tables(pilot, app)
        ed.query_one(DataTable).move_cursor(row=ed.rows.index(ord("s")))
        await pilot.press("c")
        await pilot.pause()
        app.screen.query_one(Input).value = "01001000"
        await pilot.press("enter")
        await pilot.pause()
        hint = str(ed.query_one("#tables-hint").render())
        assert "183 more symbols" in hint and "this table has" in hint
        row = ed.query_one(DataTable).get_row_at(ed.rows.index(ord("s")))
        assert "wanted 01001000" in str(row[3])
        await pilot.press("f")
        await pilot.pause()
        assert app.is_running
        assert "already solve" in str(ed.query_one("#tables-hint").render())


@pytest.mark.asyncio
async def test_an_internal_error_is_reported_not_a_crash(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    app = IrriflateApp(Session(DRAGONS))
    async with app.run_test(size=(140, 36)) as pilot:
        def boom(*a, **k):
            raise ZeroDivisionError("simulated")
        monkeypatch.setattr(app.session, "edit", boom)
        assert app._edit("set", ["b0.hlit=260"]) is False
        assert "internal error (ZeroDivisionError" in app.last_error
        assert app.is_running


# ---- present symbols (?) and adding symbols -----------------------------------------------

SHORT = 'irriflate 3\nblock dynamic\n  text "this is just a test"\n'


def test_question_mark_symbols_get_codes_and_the_table_is_filled():
    import zlib
    t = SHORT.replace("  text", "  litlen 'A'..'Z' ?\n  text")
    b = build(parse(t))
    table = b.readback.blocks[0].litlen
    assert table.complete and all(table.lengths[s] for s in range(65, 91))
    # Unused, so frequency 0: never shorter than a symbol the text uses.
    assert min(table.lengths[s] for s in range(65, 91)) >= max(
        table.lengths[c] for c in b"this jueta")
    assert zlib.decompress(b.data, -15) == b"this is just a test"


def test_question_mark_symbols_make_room_for_a_pin():
    t, _ = apply(SHORT, "", "set", ["b0.litlen['s']=0b0100"])
    assert any("can't pin" in p.message for p in build(parse(t)).problems)
    t, _ = apply(t, "", "set", ["b0.litlen['A'..'Z']=?"])
    b = build(parse(t))
    assert b.readback.blocks[0].litlen.code_str(115) == "0100"
    assert not b.problems


def test_question_mark_round_trips_through_edits():
    from irriflate.project.edit import fields
    t, _ = apply(SHORT, "", "set", ["b0.litlen['A'..'C']=?"])
    assert "  litlen 65..67 ?" in t
    p = parse(t)
    rows = {r["address"]: r["state"] for r in fields(p, build(p))}
    assert rows["b0.litlen[65]"] == "derived (fill)"
    t, _ = apply(t, "", "release", ["b0.litlen['B']"])
    assert "  litlen 65 ?" in t and "  litlen 67 ?" in t


@pytest.mark.asyncio
async def test_plus_adds_a_range_of_symbols_in_the_editor():
    app = IrriflateApp(Session(SHORT))
    async with app.run_test(size=(140, 36)) as pilot:
        ed = await _open_tables(pilot, app)
        n = len(ed.rows)
        await pilot.press("plus")
        await pilot.pause()
        assert isinstance(app.screen, PromptModal)
        app.screen.query_one(Input).value = "'A'..'Z' ?"
        await pilot.press("enter")
        await pilot.pause()
        assert len(ed.rows) == n + 26
        assert ed.budget.state == "complete"
        await pilot.press("plus")
        await pilot.pause()
        app.screen.query_one(Input).value = "200..203 9"
        await pilot.press("enter")
        await pilot.pause()
        assert "  litlen 200..203 9" in app.session.text


@pytest.mark.asyncio
async def test_question_mark_on_one_row():
    app = IrriflateApp(Session(SHORT))
    async with app.run_test(size=(140, 36)) as pilot:
        ed = await _open_tables(pilot, app)
        await pilot.press("a")                          # show unused symbols too
        await pilot.pause()
        ed.query_one(DataTable).move_cursor(row=ed.rows.index(ord("Q")))
        await pilot.press("question_mark", "enter")
        await pilot.pause()
        assert "  litlen 81 ?" in app.session.text
        assert app.session.build.readback.blocks[0].litlen.lengths[ord("Q")]
        assert ed.budget.state == "complete"

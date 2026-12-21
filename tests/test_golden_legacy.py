"""Legacy irriflate's recipes, rewritten as projects, must rebuild what legacy
built, byte for byte. See tests/golden/legacy/README.md."""
from pathlib import Path

import pytest

from irriflate.project import build, load

GOLDEN = Path(__file__).parent / "golden" / "legacy"
NAMES = ["stored", "fixed", "dynamic", "gzip", "png", "printablehuff_1", "bloatedhuff"]


@pytest.mark.parametrize("name", NAMES)
def test_rebuilds_legacy_bytes(name):
    b = build(load(str(GOLDEN / f"{name}.irr")))
    assert b.data == (GOLDEN / f"{name}.bin").read_bytes()


def test_known_oddities_are_reported_not_hidden():
    gz = build(load(str(GOLDEN / "gzip.irr")))
    assert [p.where for p in gz.problems] == ["trailer.crc"]

    ph = build(load(str(GOLDEN / "printablehuff_1.irr")))
    assert all(32 <= c < 127 for c in ph.data)
    assert any("distance table is incomplete" in p.message for p in ph.problems)
    assert ph.readback.output == b"0HX"

    for clean in ("stored", "fixed", "dynamic", "png", "bloatedhuff"):
        assert not build(load(str(GOLDEN / f"{clean}.irr"))).problems, clean

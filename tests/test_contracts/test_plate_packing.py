import itertools
import random
from collections import Counter

import pytest

from modules.models_library.plate_packing import pack


def test_rotation_overflow_and_limits():
    plates = pack(30, 60, [("Bracket", 50, 20, 2)])
    assert len(plates) == 2
    assert plates[0] == [dict(key="Bracket", copy=1, x=5, y=5, w=20, d=50, rotated=True)]
    with pytest.raises(ValueError, match="Bracket"):
        pack(30, 60, [("Bracket", 50, 20, 1)], rotate=False)
    with pytest.raises(ValueError, match="Gear"):
        pack(30, 60, [("Gear", 51, 20, 1)])
    assert len(pack(30, 60, [("A", 20, 50, 50)])) == 50
    with pytest.raises(ValueError, match="50 plates"):
        pack(30, 60, [("A", 20, 50, 51)])
    assert len(pack(200, 200, [("A", 1, 1, 500)])[0]) == 500
    with pytest.raises(ValueError, match="500"):
        pack(200, 200, [("A", 1, 1, 500), ("B", 1, 1, 1)])


def test_seeded_boxes():
    rng = random.Random(271828)
    for _ in range(100):
        w, d = rng.randint(120, 300), rng.randint(120, 300)
        gap, edge = rng.uniform(0, 10), rng.uniform(0, 10)
        items = [(i, rng.uniform(1, 95), rng.uniform(1, 95), rng.randint(1, 4)) for i in range(10)]
        plates = pack(w, d, items, spacing=gap, margin=edge)
        assert plates == pack(w, d, items, spacing=gap, margin=edge)
        assert Counter((p["key"], p["copy"]) for plate in plates for p in plate) == Counter(
            (i, n) for i, _, _, count in items for n in range(1, count + 1))
        for plate in plates:
            for p in plate:
                assert edge <= p["x"] <= w - edge - p["w"] + 1e-9
                assert edge <= p["y"] <= d - edge - p["d"] + 1e-9
                _, a, b, _ = items[p["key"]]
                assert (p["w"], p["d"]) == ((b, a) if p["rotated"] else (a, b))
            for a, b in itertools.combinations(plate, 2):
                assert any(left[axis] + left[size] + gap <= right[axis] + 1e-9
                           for axis, size in (("x", "w"), ("y", "d")) for left, right in ((a, b), (b, a)))

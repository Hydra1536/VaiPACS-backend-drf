"""validateGeometry and computeRulerMm: pure functions, no database."""

from decimal import Decimal
from types import SimpleNamespace

import pytest

from app_imaging.utils import computeRulerMm, validateGeometry

ROWS, COLS = 8, 10  # not square, so x is checked against columns and y against rows

VALID = {
    "arrow": {"from": [0, 0], "to": [10, 8]},  # corners are inside (<=)
    "line": {"from": [1.5, 2.5], "to": [9, 7]},
    "circle": {"center": [5, 4], "radius": 2},
    "rect": {"x": 0, "y": 0, "w": 10, "h": 8},
    "polygon": {"points": [[1, 1], [6, 1], [3, 6]]},
    "freehand": {"points": [[1, 1], [2, 2]]},
}


def points(count):
    return {"points": [[1, 1]] * count}


@pytest.mark.parametrize("kind", sorted(VALID))
def test_valid_geometry_per_kind_is_accepted(kind):
    assert validateGeometry(kind, VALID[kind], ROWS, COLS) is None


@pytest.mark.parametrize(
    "kind,geometry",
    [
        ("arrow", {"from": [11, 1], "to": [1, 1]}),  # x > columns
        ("arrow", {"from": [1, 9], "to": [1, 1]}),  # y > rows
        ("arrow", {"from": [-0.001, 1], "to": [1, 1]}),
        ("arrow", {"from": [1, 1], "to": [10.0001, 1]}),
        ("arrow", {"from": [1, 1]}),  # missing key
        ("arrow", {"from": [1, 1], "to": [2, 2], "extra": 1}),  # extra key
        ("arrow", {"from": [1, 1, 1], "to": [2, 2]}),  # 3 coordinates
        ("arrow", {"from": [1], "to": [2, 2]}),
        ("arrow", {"from": "1,1", "to": [2, 2]}),
        ("arrow", {"from": [True, False], "to": [2, 2]}),  # bools are not numbers
        ("arrow", {"from": ["1", "1"], "to": [2, 2]}),  # numbers as strings
        ("arrow", {"from": [None, 1], "to": [2, 2]}),
        ("arrow", {"from": [float("nan"), 1], "to": [2, 2]}),
        ("arrow", {"from": [float("inf"), 1], "to": [2, 2]}),
        ("arrow", {"from": [1, float("-inf")], "to": [2, 2]}),
        ("line", {"from": [1, 1], "to": [1, 99]}),
        ("line", {"x": 1}),
        ("circle", {"center": [5, 4], "radius": 0}),
        ("circle", {"center": [5, 4], "radius": -1}),
        ("circle", {"center": [5, 4], "radius": True}),
        ("circle", {"center": [5, 4], "radius": "2"}),
        ("circle", {"center": [5, 4], "radius": float("nan")}),
        ("circle", {"center": [5, 4], "radius": float("inf")}),
        ("circle", {"center": [11, 4], "radius": 2}),  # centre outside
        ("circle", {"center": [5, 4]}),
        ("circle", {"center": [5, 4], "radius": 2, "r": 1}),
        ("rect", {"x": 0, "y": 0, "w": 0, "h": 5}),
        ("rect", {"x": 0, "y": 0, "w": 5, "h": 0}),
        ("rect", {"x": 0, "y": 0, "w": -5, "h": 5}),
        ("rect", {"x": 0, "y": 0, "w": 5, "h": -5}),
        ("rect", {"x": 6, "y": 0, "w": 5, "h": 5}),  # x + w = 11 > 10
        ("rect", {"x": 0, "y": 5, "w": 5, "h": 4}),  # y + h = 9 > 8
        ("rect", {"x": -1, "y": 0, "w": 5, "h": 5}),
        ("rect", {"x": 0, "y": 0, "w": "5", "h": 5}),
        ("rect", {"x": True, "y": 0, "w": 5, "h": 5}),
        ("rect", {"x": 0, "y": 0, "w": float("nan"), "h": 5}),
        ("rect", {"x": 0, "y": 0, "w": 5}),
        ("polygon", points(2)),  # min is 3
        ("polygon", points(0)),
        ("polygon", points(201)),  # max is 200
        ("polygon", {"points": "abc"}),
        ("polygon", {"points": [[1, 1], [2, 2], [99, 3]]}),
        ("polygon", {"points": [[1, 1], [2, 2], [3]]}),
        ("polygon", {"points": [[1, 1], [2, 2], None]}),
        ("polygon", {"pts": [[1, 1], [2, 2], [3, 3]]}),
        ("polygon", {"points": [[1, 1], [2, 2], [3, 3]], "extra": 1}),
        ("freehand", points(1)),  # min is 2
        ("freehand", points(2001)),  # max is 2000
        ("freehand", {"points": [[1, 1], [float("nan"), 2]]}),
        ("freehand", {"points": {"0": [1, 1]}}),
    ],
)
def test_invalid_geometry_is_rejected_with_a_message(kind, geometry):
    error = validateGeometry(kind, geometry, ROWS, COLS)

    assert isinstance(error, str) and error


@pytest.mark.parametrize("count", [3, 200])
def test_polygon_point_count_boundaries_accepted(count):
    assert validateGeometry("polygon", points(count), ROWS, COLS) is None


@pytest.mark.parametrize("count", [2, 2000])
def test_freehand_point_count_boundaries_accepted(count):
    assert validateGeometry("freehand", points(count), ROWS, COLS) is None


@pytest.mark.parametrize("geometry", [None, [], "abc", 5, True, [[1, 1], [2, 2]]])
def test_geometry_that_is_not_an_object_is_rejected(geometry):
    assert validateGeometry("arrow", geometry, ROWS, COLS) == "Must be an object."


def test_geometry_over_64_kb_is_rejected_before_anything_else():
    geometry = {"from": [0, 0], "to": [1, 1], "pad": "x" * 70_000}

    assert "64 KB" in validateGeometry("arrow", geometry, ROWS, COLS)


def test_geometry_just_under_64_kb_reaches_the_key_check():
    geometry = {"from": [0, 0], "to": [1, 1], "pad": "x" * 60_000}

    # too big is not the reason: it is the extra key
    assert "64 KB" not in validateGeometry("arrow", geometry, ROWS, COLS)


@pytest.mark.parametrize("rows,columns", [(None, 10), (8, None), (None, None), (0, 0)])
def test_unknown_image_size_is_rejected(rows, columns):
    error = validateGeometry("arrow", VALID["arrow"], rows, columns)

    assert error == "The image size is unknown."


def test_unknown_kind_is_rejected():
    assert validateGeometry("star", {"x": 1}, ROWS, COLS) == "Unknown kind."


def test_points_inside_the_image_edge_are_accepted_and_just_outside_are_not():
    edge = {"from": [COLS, ROWS], "to": [0, 0]}
    outside = {"from": [COLS + 0.001, ROWS], "to": [0, 0]}

    assert validateGeometry("arrow", edge, ROWS, COLS) is None
    assert validateGeometry("arrow", outside, ROWS, COLS) is not None


def instanceWith(row_mm, col_mm):
    return SimpleNamespace(
        pixel_spacing_row_mm=None if row_mm is None else Decimal(row_mm),
        pixel_spacing_col_mm=None if col_mm is None else Decimal(col_mm),
    )


class TestComputeRulerMm:
    def test_three_four_five_triangle_at_half_mm(self):
        geometry = {"from": [0, 0], "to": [3, 4]}

        assert computeRulerMm(geometry, instanceWith("0.5", "0.5")) == Decimal("2.50")

    def test_row_and_column_spacing_differ(self):
        # dx=4 px * 0.25 mm = 1.0 ; dy=3 px * 0.5 mm = 1.5 ; hypot = 1.8028
        geometry = {"from": [0, 0], "to": [4, 3]}

        assert computeRulerMm(geometry, instanceWith("0.5", "0.25")) == Decimal("1.80")

    def test_direction_does_not_matter(self):
        forward = {"from": [0, 0], "to": [3, 4]}
        backward = {"from": [3, 4], "to": [0, 0]}
        instance = instanceWith("1", "1")

        assert computeRulerMm(forward, instance) == computeRulerMm(backward, instance)

    def test_zero_length_line_is_zero_mm(self):
        geometry = {"from": [2, 2], "to": [2, 2]}

        assert computeRulerMm(geometry, instanceWith("1", "1")) == Decimal("0.00")

    def test_rounds_half_up_to_two_places(self):
        # 0.125 mm exactly: half-up gives 0.13 (banker's rounding would give 0.12)
        geometry = {"from": [0, 0], "to": [1, 0]}

        assert computeRulerMm(geometry, instanceWith("1", "0.125")) == Decimal("0.13")

    @pytest.mark.parametrize("row,col", [(None, "0.5"), ("0.5", None), (None, None)])
    def test_no_pixel_spacing_gives_none(self, row, col):
        geometry = {"from": [0, 0], "to": [3, 4]}

        assert computeRulerMm(geometry, instanceWith(row, col)) is None

    def test_implausible_spacing_gives_none_not_an_overflow(self):
        geometry = {"from": [0, 0], "to": [10_000, 0]}

        assert computeRulerMm(geometry, instanceWith("1000", "1000")) is None

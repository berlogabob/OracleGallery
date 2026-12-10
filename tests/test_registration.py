import math

import pytest

from nejedraw_common.registration import register_two_points


def test_marks_land_exactly_and_the_rest_follows_rigidly() -> None:
    """A sheet re-mounted 3 degrees off and 5 mm over: both marks hit, the corner follows."""
    angle = math.radians(3.0)

    def moved(x: float, y: float) -> tuple[float, float]:
        return (x * math.cos(angle) - y * math.sin(angle) + 5.0, x * math.sin(angle) + y * math.cos(angle) - 2.0)

    reg = register_two_points((0, 0), (100, 0), moved(0, 0), moved(100, 0))

    assert reg.apply((100, 0)) == pytest.approx(moved(100, 0))
    assert reg.apply((40, 70)) == pytest.approx(moved(40, 70))
    assert reg.rotation_deg == pytest.approx(3.0)
    assert reg.scale == pytest.approx(1.0)


def test_scale_is_reported_so_a_wrong_mark_shows() -> None:
    reg = register_two_points((0, 0), (100, 0), (0, 0), (0, 110))
    assert reg.scale == pytest.approx(1.1)
    assert reg.rotation_deg == pytest.approx(90.0)
    assert reg.apply_all([[(50, 0)]]) == [[pytest.approx((0.0, 55.0))]]


def test_marks_too_close_are_refused() -> None:
    with pytest.raises(ValueError, match="measured marks are 2.0 mm apart"):
        register_two_points((0, 0), (100, 0), (10, 10), (12, 10))

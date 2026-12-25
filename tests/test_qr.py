"""QR mode: the drawn ink must reproduce the module grid, or no phone will read it."""

from __future__ import annotations

import pytest
import zxingcpp
from PIL import Image, ImageDraw, ImageFilter

from neje_oracle.blocks.imaging.qr import FRAMES, ROW_BLEED, STYLES, qr_grid, qr_matrix, qr_polylines

URL = "https://berlogabob.github.io/OracleGallery/"
PX_PER_MM = 20


def _ink(polylines: list[list[tuple[float, float]]], side_mm: float, pen_mm: float) -> Image.Image:
    """Rasterize as a round nib would draw: a capsule per segment."""
    size = int(side_mm * PX_PER_MM) + 1
    image = Image.new("L", (size, size), 255)
    draw = ImageDraw.Draw(image)
    radius = pen_mm * PX_PER_MM / 2
    for polyline in polylines:
        points = [(x * PX_PER_MM, y * PX_PER_MM) for x, y in polyline]
        if len(points) > 1:
            draw.line(points, fill=0, width=round(pen_mm * PX_PER_MM))
        for x, y in points:
            draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=0)
    return image


def _scans(image: Image.Image) -> bool:
    """A phone-sized, slightly soft look at the drawing decodes back to the URL."""
    soft = image.filter(ImageFilter.GaussianBlur(2)).resize((360, 360), Image.Resampling.LANCZOS)
    return any(result.text == URL for result in zxingcpp.read_barcodes(soft))


def _diagonal_picture() -> list[list[tuple[float, float]]]:
    """Stand-in for a picture drawn as line art: dense diagonal strokes over the whole code."""
    side = 60.0
    return [[(t, 0.0), (0.0, t)] for t in [i * 0.8 for i in range(1, 150)]] + [
        [(side, t), (t, side)] for t in [i * 0.8 for i in range(1, 75)]
    ]


@pytest.mark.parametrize("style", STYLES)
@pytest.mark.parametrize("frame", FRAMES)
def test_every_style_and_frame_scans(style: str, frame: str) -> None:
    pen = 0.5
    polylines, side = qr_polylines(URL, size_mm=40.0, pen_width_mm=pen, style=style, frame=frame)
    assert _scans(_ink(polylines, side, pen)), (style, frame)


@pytest.mark.parametrize("style", ["fill", "dots"])
def test_double_exposure_scans_and_keeps_light_centres_bare(style: str) -> None:
    pen = 0.5
    grid = qr_grid(URL)
    size = 50.0
    side = size * grid.n / (grid.n - 2 * grid.border)
    picture = _diagonal_picture()
    polylines, drawn = qr_polylines(URL, size_mm=size, pen_width_mm=pen, style=style, overlay=picture, core=0.6)
    assert drawn == pytest.approx(side)
    image = _ink(polylines, side, pen)
    assert _scans(image)
    module = side / grid.n
    picture_ink = 0
    for row in range(grid.n):
        for col in range(grid.n):
            centre = (int((col + 0.5) * module * PX_PER_MM), int((row + 0.5) * module * PX_PER_MM))
            dark = image.getpixel(centre) == 0
            assert dark == grid.matrix[row][col], (row, col)
            if not grid.matrix[row][col] and not grid.function[row][col]:
                # The picture still shows in a light module, just not at its centre.
                corner = (int((col + 0.1) * module * PX_PER_MM), int((row + 0.1) * module * PX_PER_MM))
                picture_ink += image.getpixel(corner) == 0
    assert picture_ink > 20


def test_double_exposure_needs_a_bigger_module_for_the_core() -> None:
    with pytest.raises(ValueError, match="Make it at least"):
        qr_polylines(URL, size_mm=20.0, pen_width_mm=0.5, overlay=_diagonal_picture(), core=0.5)


def test_frame_sits_outside_the_quiet_zone() -> None:
    pen = 0.5
    plain, side = qr_polylines(URL, size_mm=40.0, pen_width_mm=pen)
    framed, framed_side = qr_polylines(URL, size_mm=40.0, pen_width_mm=pen, frame="lines")
    margin = (framed_side - side) / 2
    assert margin > 0
    # The code itself is the same strokes, shifted by the frame margin.
    assert framed[-len(plain) :][0][0] == pytest.approx((plain[0][0][0] + margin, plain[0][0][1] + margin))


@pytest.mark.parametrize("style", STYLES)
@pytest.mark.parametrize(("size_mm", "pen_mm"), [(40.0, 0.5), (25.0, 0.7)])
def test_every_module_centre_matches_the_matrix(style: str, size_mm: float, pen_mm: float) -> None:
    polylines, side = qr_polylines(URL, size_mm=size_mm, pen_width_mm=pen_mm, style=style)
    matrix = qr_matrix(URL)
    module = side / len(matrix)
    image = _ink(polylines, side, pen_mm)
    for row, cells in enumerate(matrix):
        for col, dark in enumerate(cells):
            centre = (int((col + 0.5) * module * PX_PER_MM), int((row + 0.5) * module * PX_PER_MM))
            assert (image.getpixel(centre) == 0) == dark, (row, col)


def test_fill_keeps_ink_inside_its_modules() -> None:
    """Spill past the module edge is what closes the light gaps; the nib inset prevents it.

    Vertically the inset gives back ROW_BLEED of a nib, so two dark rows leave no seam.
    """
    pen = 0.5
    polylines, side = qr_polylines(URL, size_mm=40.0, pen_width_mm=pen, style="fill", border=4)
    matrix = qr_matrix(URL, border=4)
    module = side / len(matrix)
    for polyline in polylines:
        for x, y in polyline:
            col, row = int(x / module), int(y / module)
            assert matrix[row][col]
            assert x - col * module >= pen / 2 - 1e-9 or matrix[row][col - 1]
            assert y - row * module >= pen / 2 - pen * ROW_BLEED - 1e-9 or matrix[row - 1][col]


def test_one_stroke_per_horizontal_run() -> None:
    polylines, _ = qr_polylines(URL, size_mm=40.0, pen_width_mm=0.5, style="fill")
    runs = sum(
        1
        for cells in qr_matrix(URL)
        for index, dark in enumerate(cells)
        if dark and (index == 0 or not cells[index - 1])
    )
    assert len(polylines) == runs


def test_quiet_zone_is_blank_paper_around_the_code() -> None:
    polylines, side = qr_polylines(URL, size_mm=33.0, pen_width_mm=0.5, border=4)
    modules = len(qr_matrix(URL, border=0))
    module = 33.0 / modules
    assert side == pytest.approx(33.0 + 8 * module)
    xs = [x for polyline in polylines for x, _ in polyline]
    assert min(xs) >= 4 * module and max(xs) <= side - 4 * module


def test_too_small_for_the_pen_is_refused_with_a_size_to_try() -> None:
    with pytest.raises(ValueError, match="Make it at least"):
        qr_polylines(URL, size_mm=10.0, pen_width_mm=0.7)


def test_empty_text_and_bad_options_are_refused() -> None:
    with pytest.raises(ValueError, match="Type"):
        qr_polylines("", size_mm=40.0, pen_width_mm=0.5)
    with pytest.raises(ValueError, match="error correction"):
        qr_polylines(URL, size_mm=40.0, pen_width_mm=0.5, error_correction="X")
    with pytest.raises(ValueError, match="style"):
        qr_polylines(URL, size_mm=40.0, pen_width_mm=0.5, style="hex")
    with pytest.raises(ValueError, match="frame"):
        qr_polylines(URL, size_mm=40.0, pen_width_mm=0.5, frame="lace")
    with pytest.raises(ValueError, match="Too much text"):
        qr_polylines("x" * 5000, size_mm=400.0, pen_width_mm=0.5)


def test_higher_error_correction_needs_more_modules() -> None:
    assert len(qr_matrix(URL, error_correction="H")) > len(qr_matrix(URL, error_correction="L"))

"""What is kept of the regions a layout detector returns: ``layout.postprocess``.

Boxes are ``(x0, y0, x1, y1)`` in the pixels of a page of 1,000 by 1,000.
"""

from collections.abc import Sequence

import pytest

from slm_ocr.pipeline.layout import LayoutConfig, Region, postprocess

PAGE = (1000, 1000)
PORTRAIT = (500, 1000)
LANDSCAPE = (1000, 500)

Box = tuple[float, float, float, float]


def region(label: str, box: Box, score: float = 0.9, order: int = 0) -> Region:
    return Region(label=label, box=box, score=score, order=order)


def kept(
    regions: Sequence[Region],
    page: tuple[int, int] = PAGE,
    config: LayoutConfig | None = None,
) -> list[tuple[str | None, Box]]:
    """The labels and boxes that are kept, for regions given in reading order."""
    placed = [
        Region(label=one.label, box=one.box, score=one.score, order=place)
        for place, one in enumerate(regions)
    ]
    return [
        (one.label, one.box)
        for one in postprocess(placed, page, config or LayoutConfig())
    ]


# 1. The score threshold.


def test_a_region_scoring_less_than_the_threshold_is_dropped() -> None:
    at = region("text", (0, 0, 100, 100), 0.3)
    under = region("text", (200, 0, 300, 100), 0.29)

    assert kept([at, under]) == [("text", at.box)]


def test_the_threshold_can_be_set_and_set_apart_for_a_label() -> None:
    config = LayoutConfig(score_threshold=0.5, label_score_thresholds={"table": 0.2})
    text = region("text", (0, 0, 100, 100), 0.4)
    table = region("table", (200, 0, 300, 100), 0.4)

    assert kept([text, table], config=config) == [("table", table.box)]


def test_a_region_without_a_score_is_not_dropped_for_it() -> None:
    whole = Region(label="text", box=(0, 0, 100, 100), score=None, order=0)

    assert kept([whole]) == [("text", whole.box)]


# 2. Clamping and degenerate boxes.


def test_a_box_is_clamped_to_the_page() -> None:
    over = region("text", (-10, -0.5, 1200, 1000.5))

    assert kept([over]) == [("text", (0, 0, 1000, 1000))]


@pytest.mark.parametrize(
    "box",
    [
        (100, 100, 100, 200),
        (100, 100, 200, 100),
        (200, 100, 100, 200),
        (1100, 100, 1200, 200),
        (-200, 100, -100, 200),
        (float("nan"), 0, 100, 100),
        (0, 0, float("inf"), 100),
    ],
    ids=[
        "no width",
        "no height",
        "inverted",
        "right of the page",
        "left of the page",
        "not a number",
        "infinite",
    ],
)
def test_a_box_with_no_area_on_the_page_is_dropped(box: Box) -> None:
    assert kept([region("text", box)]) == []


# 3. Duplicates.


def _shifted(by: float) -> Box:
    """A box of 100 by 100 shifted right: at 25 it overlaps the first by 0.6."""
    return (by, 0, 100 + by, 100)


def test_two_boxes_of_one_label_that_overlap_at_the_threshold_leave_one() -> None:
    assert kept(
        [region("text", _shifted(0), 0.8), region("text", _shifted(25), 0.9)]
    ) == [("text", _shifted(25))]


def test_two_boxes_of_one_label_that_overlap_less_are_both_kept() -> None:
    first = region("text", _shifted(0))
    second = region("text", _shifted(26))

    assert kept([first, second]) == [("text", first.box), ("text", second.box)]


def test_two_labels_on_one_area_keep_the_higher_score() -> None:
    header = region("header", (0, 0, 100, 100), 0.5)
    header_image = region("header_image", (0, 0, 100, 99), 0.51)

    # The smaller box, which containment alone would have dropped.
    assert kept([header, header_image]) == [("header_image", header_image.box)]


def test_the_duplicate_thresholds_can_be_set() -> None:
    strict = LayoutConfig(duplicate_iou_same_label=0.61)
    loose = LayoutConfig(duplicate_iou_other_label=0.6)
    pair = [region("text", _shifted(0), 0.8), region("text", _shifted(25))]
    labels = [region("text", _shifted(0), 0.9), region("table", _shifted(25), 0.8)]

    assert len(kept(pair, config=strict)) == 2
    assert kept(labels, config=loose) == [("text", _shifted(0))]
    assert len(kept(labels)) == 2


# 4. A reference list and its entries.


def test_a_reference_box_holding_its_entries_is_dropped_and_they_are_kept() -> None:
    reference = region("reference", (0, 0, 400, 400))
    first = region("reference_content", (10, 10, 390, 100))
    second = region("reference_content", (10, 110, 390, 200))

    assert kept([reference, first, second]) == [
        ("reference_content", first.box),
        ("reference_content", second.box),
    ]


def test_a_reference_box_that_holds_no_entry_is_kept() -> None:
    reference = region("reference", (0, 0, 400, 400))
    outside = region("reference_content", (500, 0, 900, 100))

    assert kept([reference, outside]) == [
        ("reference", reference.box),
        ("reference_content", outside.box),
    ]


def test_how_much_of_an_entry_must_be_inside_can_be_set() -> None:
    reference = region("reference", (0, 0, 400, 400))
    # 80 % of it is inside the reference box.
    entry = region("reference_content", (320, 0, 420, 100))
    stricter = LayoutConfig(reference_containment=0.81, containment=1)

    assert kept([reference, entry]) == [("reference_content", entry.box)]
    assert kept([reference, entry], config=stricter) == [
        ("reference", reference.box),
        ("reference_content", entry.box),
    ]


# 5. A picture as large as the page.


@pytest.mark.parametrize(
    ("page", "box"),
    [
        (PORTRAIT, (0, 0, 500, 940)),
        (LANDSCAPE, (0, 0, 850, 500)),
        (PAGE, (0, 0, 1000, 940)),
    ],
    ids=["portrait", "landscape", "square, as portrait"],
)
def test_a_page_sized_image_is_dropped_when_there_are_other_regions(
    page: tuple[int, int], box: Box
) -> None:
    image = region("image", box)
    text = region("text", (10, 10, 100, 100))

    assert kept([image, text], page) == [("text", text.box)]


def test_a_page_sized_image_is_kept_when_it_is_all_there_is() -> None:
    image = region("image", (0, 0, 1000, 1000))

    assert kept([image]) == [("image", image.box)]


@pytest.mark.parametrize(
    ("page", "box"),
    [(PORTRAIT, (0, 0, 500, 930)), (LANDSCAPE, (0, 0, 820, 500))],
    ids=["portrait", "landscape"],
)
def test_an_image_at_the_limit_is_kept(page: tuple[int, int], box: Box) -> None:
    image = region("image", box)
    text = region("text", (10, 10, 100, 100))

    assert kept([image, text], page)[0] == ("image", box)


def test_the_image_limits_can_be_set() -> None:
    config = LayoutConfig(max_image_area_landscape=0.5, max_image_area_portrait=0.6)

    for page, box, beside in (
        (PORTRAIT, (0, 0, 500, 700), (10, 800, 100, 900)),
        (LANDSCAPE, (0, 0, 600, 500), (700, 10, 800, 100)),
    ):
        image = region("image", box)
        text = region("text", beside)

        assert len(kept([image, text], page)) == 2
        assert kept([image, text], page, config) == [("text", text.box)]


def test_only_an_image_is_dropped_for_its_size() -> None:
    table = region("table", (0, 0, 1000, 1000))
    seal = region("seal", (10, 10, 100, 100))

    assert kept([table, seal]) == [("table", table.box), ("seal", seal.box)]


# 6. Containment.


def test_a_box_80_percent_inside_a_larger_one_is_dropped() -> None:
    large = region("text", (0, 0, 200, 200))
    # 80 % of it is inside the larger one, and then 79 %.
    inside = region("text", (120, 0, 220, 100))
    outside = region("text", (121, 0, 221, 100))

    assert kept([large, inside]) == [("text", large.box)]
    assert kept([large, outside]) == [("text", large.box), ("text", outside.box)]


def test_the_containment_threshold_can_be_set() -> None:
    large = region("text", (0, 0, 200, 200))
    small = region("text", (120, 0, 220, 100))

    assert len(kept([large, small], config=LayoutConfig(containment=0.81))) == 2


def test_the_smaller_box_is_dropped_whatever_it_scores() -> None:
    small = region("text", (10, 10, 50, 50), 0.99)
    large = region("table", (0, 0, 200, 200), 0.4)

    assert kept([small, large]) == [("table", large.box)]


@pytest.mark.parametrize("label", ["image", "chart", "seal"])
def test_a_figure_inside_a_box_is_kept(label: str) -> None:
    text = region("text", (0, 0, 400, 400))
    figure = region(label, (10, 10, 100, 100))

    assert kept([text, figure]) == [("text", text.box), (label, figure.box)]


def test_what_lies_inside_a_figure_is_dropped() -> None:
    chart = region("chart", (0, 0, 400, 400))
    text = region("text", (10, 10, 100, 100))

    assert kept([chart, text]) == [("chart", chart.box)]


def test_two_nearly_equal_boxes_leave_exactly_one() -> None:
    first = region("text", (0, 0, 100, 100), 0.6)
    second = region("paragraph_title", (0, 0, 100, 95), 0.9)

    assert kept([first, second]) == [("text", first.box)]
    assert len(kept([first, region("text", first.box, 0.6)])) == 1


def test_a_box_inside_only_a_dropped_box_is_kept() -> None:
    # The middle one lies in the first; the last lies in the middle one, but
    # nowhere in the first, so nothing else reads it.
    first = region("table", (0, 0, 100, 125))
    middle = region("text", (0, 40, 100, 140))
    last = region("text", (0, 125, 100, 140))

    assert kept([first, middle, last]) == [("table", first.box), ("text", last.box)]


# Inline formulas.


@pytest.mark.parametrize("label", ["text", "table", "image"])
def test_an_inline_formula_inside_a_region_is_dropped(label: str) -> None:
    around = region(label, (0, 0, 400, 100))
    formula = region("inline_formula", (50, 20, 90, 40))

    assert kept([around, formula]) == [(label, around.box)]


def test_an_inline_formula_outside_every_region_is_kept() -> None:
    text = region("text", (0, 0, 400, 100))
    formula = region("inline_formula", (50, 200, 90, 220))

    assert kept([text, formula]) == [
        ("text", text.box),
        ("inline_formula", formula.box),
    ]


def test_an_inline_formula_gives_way_even_to_a_smaller_region() -> None:
    text = region("text", (0, 0, 100, 90))
    formula = region("inline_formula", (0, 0, 100, 100))

    assert kept([formula, text]) == [("text", text.box)]


def test_a_box_inside_an_inline_formula_that_stands_alone_is_dropped() -> None:
    formula = region("inline_formula", (0, 0, 200, 100))
    number = region("formula_number", (150, 30, 190, 60))
    smaller = region("inline_formula", (10, 10, 60, 40))

    assert kept([formula, number, smaller]) == [("inline_formula", formula.box)]


def test_an_inline_formula_that_gives_way_takes_nothing_with_it() -> None:
    # The formula and the text each hold the other, so the formula gives way.
    # The number lies in the formula, but only half in the text.
    formula = region("inline_formula", (0, 0, 100, 100))
    text = region("text", (0, 0, 100, 90))
    number = region("formula_number", (0, 80, 100, 100))

    assert kept([formula, text, number]) == [
        ("text", text.box),
        ("formula_number", number.box),
    ]


def test_an_inline_formula_inside_only_a_dropped_box_is_kept() -> None:
    # The text is read with the table, and takes the formula nowhere with it:
    # the formula lies in the text but not in the table.
    table = region("table", (0, 0, 100, 125))
    text = region("text", (0, 40, 100, 140))
    formula = region("inline_formula", (0, 125, 100, 140))

    assert kept([table, text, formula]) == [
        ("table", table.box),
        ("inline_formula", formula.box),
    ]


# What comes out.


def test_the_reading_order_is_kept() -> None:
    regions = [
        region("text", (0, 500, 100, 600), 0.5, order=7),
        region("doc_title", (0, 0, 100, 50), 0.9, order=2),
        region("table", (0, 100, 100, 400), 0.7, order=4),
    ]

    result = postprocess(regions, PAGE, LayoutConfig())

    assert [(one.label, one.order) for one in result] == [
        ("doc_title", 2),
        ("table", 4),
        ("text", 7),
    ]


def test_dropped_boxes_drop_nothing() -> None:
    # Under the threshold, so it takes nothing away.
    weak = region("table", (0, 0, 500, 500), 0.1)
    text = region("text", (10, 10, 100, 100))

    assert kept([weak, text]) == [("text", text.box)]


def test_no_regions_give_no_regions() -> None:
    assert kept([]) == []

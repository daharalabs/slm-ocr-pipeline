"""The label table and the regions of ``slm_ocr.pipeline.layout``."""

import json
from pathlib import Path

import pytest
from PIL import Image
from pydantic import ValidationError

from slm_ocr.pipeline.documents import DocumentPage, PageImage, SourceKind
from slm_ocr.pipeline.layout import LABEL_TABLE, LabelMapping, LayoutConfig, Region
from slm_ocr.pipeline.recognition import RecognitionKind
from slm_ocr.result import ElementType, PageUnit

SCHEMA = Path(__file__).resolve().parents[2] / "contracts" / "result.v1.schema.json"

# The table of section 3.1 of the milestone 3 breakdown: the 25 labels of
# PP-DocLayoutV3, each with its element type and recognition kind.
EXPECTED = {
    "abstract": ("paragraph", "text"),
    "algorithm": ("code", "text"),
    "aside_text": ("other", "text"),
    "chart": ("figure", "text"),
    "content": ("other", "text"),
    "display_formula": ("formula", "formula"),
    "doc_title": ("title", "text"),
    "figure_title": ("caption", "text"),
    "footer": ("page_footer", "text"),
    "footer_image": ("page_footer", "text"),
    "footnote": ("footnote", "text"),
    "formula_number": ("other", "text"),
    "header": ("page_header", "text"),
    "header_image": ("page_header", "text"),
    "image": ("figure", "text"),
    "inline_formula": ("formula", "formula"),
    "number": ("page_number", "text"),
    "paragraph_title": ("section_heading", "text"),
    "reference": ("paragraph", "text"),
    "reference_content": ("paragraph", "text"),
    "seal": ("figure", "text"),
    "table": ("table", "table"),
    "text": ("paragraph", "text"),
    "vertical_text": ("paragraph", "text"),
    "vision_footnote": ("footnote", "text"),
}


def test_the_label_table_holds_the_25_labels() -> None:
    assert len(LABEL_TABLE) == 25
    assert {
        label: (mapping.element_type.value, str(mapping.kind))
        for label, mapping in LABEL_TABLE.items()
    } == EXPECTED


def test_every_element_type_in_the_table_is_in_result_v1() -> None:
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    types = set(schema["$defs"]["element_type"]["enum"])

    assert {mapping.element_type for mapping in LABEL_TABLE.values()} <= types


def test_every_kind_in_the_table_is_a_recognition_kind() -> None:
    kinds = {mapping.kind for mapping in LABEL_TABLE.values()}

    assert kinds <= set(RecognitionKind)
    # A whole page is read by a single-stage recogniser, never as a region.
    assert RecognitionKind.PAGE not in kinds


def test_the_recognition_kinds() -> None:
    assert [kind.value for kind in RecognitionKind] == [
        "text",
        "table",
        "formula",
        "page",
    ]


def test_a_region_has_one_of_the_tables_labels_or_none() -> None:
    with pytest.raises(ValueError, match="'paragraph' is not a layout label"):
        Region(label="paragraph", box=(0, 0, 1, 1), score=0.5, order=0)


def test_the_whole_page_is_a_region_without_a_label() -> None:
    page = DocumentPage(
        number=1, width=30, height=20, unit=PageUnit.PIXEL, source=SourceKind.IMAGE
    )

    region = Region.whole_page(PageImage(page, Image.new("RGB", (30, 20))))

    assert region == Region(label=None, box=(0, 0, 30, 20), score=None, order=0)


def test_the_layout_thresholds_have_the_values_of_the_breakdown() -> None:
    assert LayoutConfig().model_dump() == {
        "score_threshold": 0.3,
        "label_score_thresholds": {},
        "label_mappings": {
            label: {"element_type": element_type, "kind": kind}
            for label, (element_type, kind) in EXPECTED.items()
        },
        "duplicate_iou_same_label": 0.6,
        "duplicate_iou_other_label": 0.98,
        "reference_containment": 0.8,
        "containment": 0.8,
        "max_image_area_landscape": 0.82,
        "max_image_area_portrait": 0.93,
        "threads": None,
    }


def test_a_threshold_for_a_label_that_does_not_exist_is_refused() -> None:
    assert LayoutConfig(label_score_thresholds={"table": 0.5})

    with pytest.raises(ValidationError, match="'tabel' is not a layout label"):
        LayoutConfig(label_score_thresholds={"tabel": 0.5})


def test_a_threshold_of_a_label_outside_0_to_1_is_refused() -> None:
    with pytest.raises(ValidationError, match="'table' is not in"):
        LayoutConfig(label_score_thresholds={"table": 1.5})


def test_a_mapping_given_for_a_label_takes_the_place_of_the_tables() -> None:
    config = LayoutConfig.model_validate(
        {"label_mappings": {"image": {"element_type": "other", "kind": "table"}}}
    )

    assert config.label_mappings["image"] == LabelMapping(
        element_type=ElementType.OTHER, kind=RecognitionKind.TABLE
    )
    assert config.label_mappings == {
        **LABEL_TABLE,
        "image": config.label_mappings["image"],
    }


def test_a_label_can_be_mapped_to_no_recognition() -> None:
    figure = LabelMapping(element_type=ElementType.FIGURE, kind=None)

    config = LayoutConfig(label_mappings={"image": figure})

    assert config.label_mappings["image"].kind is None


def test_a_mapping_for_a_label_that_does_not_exist_is_refused() -> None:
    mapping = LabelMapping(element_type=ElementType.TABLE, kind=None)

    with pytest.raises(ValidationError, match="'tabel' is not a layout label"):
        LayoutConfig(label_mappings={"tabel": mapping})


@pytest.mark.parametrize(
    "mapping",
    [
        pytest.param({"element_type": "figure"}, id="no-kind-named"),
        pytest.param({"element_type": "picture", "kind": None}, id="no-such-type"),
        pytest.param({"element_type": "figure", "kind": "skip"}, id="no-such-kind"),
        pytest.param(
            {"element_type": "figure", "kind": None, "recognise": False},
            id="unknown-key",
        ),
    ],
)
def test_a_mapping_that_is_not_one_is_refused(mapping: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        LayoutConfig.model_validate({"label_mappings": {"image": mapping}})


@pytest.mark.parametrize("label", ["image", "text"])
def test_a_region_cannot_be_read_as_a_whole_page(label: str) -> None:
    # `page` is for a single-stage recogniser, which no layout detection feeds.
    mapping = {"element_type": "other", "kind": "page"}

    with pytest.raises(ValidationError, match="a region cannot be read as a page"):
        LayoutConfig.model_validate({"label_mappings": {label: mapping}})
    with pytest.raises(ValidationError, match="a region cannot be read as a page"):
        LabelMapping(element_type=ElementType.OTHER, kind=RecognitionKind.PAGE)

from __future__ import annotations

from docscan_swift.adapters.base import Block, OCRResult
from docscan_swift.outputs import (
    build_page_output,
    combine_page_markdown,
    parse_lighton_result,
    parse_table,
)


def test_lighton_grounding_blocks_and_markdown_are_separated():
    text = (
        "![title](0,0,1000,100) Invoice\n"
        "![table](0,100,1000,600)<table><tr><td>A</td></tr></table>\n"
        "![text](0,600,1000,1000) Total: 10"
    )
    result = parse_lighton_result(text)
    assert result.coordinate_space == "normalized_1000"
    assert [block.label for block in result.blocks] == ["title", "table", "text"]
    assert result.blocks[1].bbox == [0.0, 100.0, 1000.0, 600.0]
    assert "![" not in result.markdown
    assert "Invoice" in result.markdown and "<table>" in result.markdown


def test_html_table_rowspan_and_colspan_are_preserved():
    table = parse_table(
        "<table><tr><th rowspan='2'>A</th><th colspan='2'>B</th></tr>"
        "<tr><td>C</td><td>D</td></tr></table>"
    )
    assert table["parse_status"] == "parsed"
    assert table["grid"] == [[0, 1, 1], [0, 2, 3]]
    assert table["rows"][0][0]["rowspan"] == 2
    assert table["rows"][0][1]["colspan"] == 2


def test_markdown_table_is_structured():
    table = parse_table("| Name | Value |\n| --- | ---: |\n| A | 10 |\n| B | 20 |")
    assert table["format"] == "markdown"
    assert table["parse_status"] == "parsed"
    assert [row["text"] for row in table["rows"][0]] == ["Name", "Value"]
    assert table["grid"] == [[0, 1], [2, 3], [4, 5]]


def test_unparseable_table_is_not_flattened_or_claimed_parsed():
    table = parse_table("A table that has no cell markup")
    assert table["parse_status"] == "unparsed"
    assert table["rows"] == [] and table["grid"] == []
    assert table["raw"] == "A table that has no cell markup"


def test_bbox_is_converted_from_segment_to_page_coordinates():
    result = OCRResult(
        markdown="table",
        blocks=[Block(label="table", content="<table><tr><td>A</td></tr></table>", bbox=[0, 250, 1000, 1000])],
        coordinate_space="normalized_1000",
    )
    page = build_page_output(0, 200, 500, [{
        "segment_index": 0,
        "y0": 100,
        "y1": 500,
        "width": 200,
        "height": 400,
        "result": result,
    }])
    assert page["blocks"][0]["bbox"] == [0.0, 0.4, 1.0, 1.0]
    assert page["tables"][0]["rows"][0][0]["text"] == "A"
    assert page["status"] == "SUCCEEDED"


def test_empty_model_output_remains_empty():
    page = build_page_output(0, 100, 100, [{
        "segment_index": 0,
        "y0": 0,
        "y1": 100,
        "width": 100,
        "height": 100,
        "result": OCRResult(),
    }])
    assert page["status"] == "EMPTY"
    assert page["markdown"] == "" and page["blocks"] == []


def test_combined_markdown_keeps_page_boundaries():
    markdown = combine_page_markdown([
        {"page_index": 0, "markdown": "First"},
        {"page_index": 1, "markdown": "Second"},
        {"page_index": 2, "markdown": ""},
    ])
    assert markdown == "<!-- Page 1 -->\n\nFirst\n\n<!-- Page 2 -->\n\nSecond"

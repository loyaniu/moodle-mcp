import asyncio

import pytest

from moodle_mcp import api
from moodle_mcp.server import mcp


@pytest.fixture
def outline(monkeypatch):
    sections = [
        {
            "id": 11, "name": "Workshop", "section": 1,
            "summary": "<p>Bring a notebook.</p>", "summaryformat": 1,
            "component": None, "itemid": None,
            "modules": [
                {"id": 41, "modname": "label", "name": "Preparation",
                 "description": "<h3>Before the lab</h3><p>Read the worksheet.</p>"},
                {"id": 42, "modname": "subsection", "name": "Lab", "instance": 7},
            ],
        },
        {
            "id": 19, "name": "Lab", "section": 2, "component": "mod_subsection", "itemid": 7,
            "summary": "", "summaryformat": 1,
            "modules": [{"id": 43, "modname": "page", "name": "Worksheet"}],
        },
    ]
    monkeypatch.setattr(api, "get_moodle_api_data", lambda *args, **kwargs: sections)
    result = asyncio.run(mcp.call_tool("get_course_content", {"courseid": 1}))
    return result.structured_content["result"]


def test_outline_includes_section_intro_and_inline_heading(outline):
    parent, child = outline
    assert parent["summary"] == "<p>Bring a notebook.</p>"
    assert parent["summaryformat"] == 1
    assert parent["modules"][0]["description"] == "<h3>Before the lab</h3><p>Read the worksheet.</p>"
    assert "description" not in child["modules"][0]


def test_delegated_section_matches_its_module_instance(outline):
    parent, child = outline
    marker = parent["modules"][1]
    assert child["component"] == f"mod_{marker['modname']}"
    assert child["itemid"] == marker["instance"] == 7

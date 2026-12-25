import pytest
from pydantic import ValidationError

from tomato_common.projection import PromptConfig, TeamConfig
from tomato_common.prompts import placeholders, render


def test_placeholders_tolerate_spaces_and_ignore_other_braces() -> None:
    found = placeholders(["Hi {{ name }}, order {{order_id}}", "{single} {{ 9bad }} {{name}}"])

    assert found == {"name", "order_id"}


def test_render_fills_every_placeholder_and_encodes_non_text_as_json() -> None:
    rendered = render(
        "{{name}} has {{count}} items: {{items}} ({{ok}})",
        {"name": "Asha", "count": 3, "items": ["dal", "चाय"], "ok": True},
    )

    assert rendered == 'Asha has 3 items: ["dal", "चाय"] (true)'


def test_render_never_expands_placeholders_inside_values() -> None:
    assert render("{{a}} / {{b}}", {"a": "{{b}}", "b": "x"}) == "{{b}} / x"


def test_team_config_without_prompts_still_parses() -> None:
    old = '{"version": 3, "team_id": "t", "org_id": "o", "is_active": true}'

    assert TeamConfig.model_validate_json(old).prompts == {}


def test_labels_must_point_at_existing_versions() -> None:
    version = {"messages": [{"role": "system", "content": "Hi"}], "variables_schema": {}}

    with pytest.raises(ValidationError, match=r"unknown versions: \[2\]"):
        PromptConfig.model_validate({"versions": {1: version}, "labels": {"production": 2}})

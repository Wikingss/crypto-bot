"""The schema from which the dashboard's types are generated."""

import json
from pathlib import Path
from typing import Any

import pytest

from desk.api import export
from desk.lab.report import LabReport


@pytest.fixture(scope="module")
def schema(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    folder = tmp_path_factory.mktemp("schema") / "new"
    assert export.main([str(folder)]) == 0
    text = (folder / "openapi.json").read_bytes().decode()
    assert text.endswith("}\n")
    assert "\r" not in text
    return json.loads(text)


def test_the_file_is_the_same_every_time(schema: dict[str, Any], tmp_path: Path):
    # otherwise a check for forgotten updates would always complain
    assert export.main([str(tmp_path)]) == 0
    assert json.loads((tmp_path / "openapi.json").read_text("utf-8")) == schema


@pytest.mark.parametrize("arguments", [[], ["a", "b"], ["--help"]])
def test_wrong_usage_is_explained(
    arguments: list[str], capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.chdir(tmp_path)
    assert export.main(arguments) == 2
    assert "python -m desk.api.export" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []


def test_every_answer_has_a_model_and_a_short_name(schema: dict[str, Any]):
    operations = [o for path in schema["paths"].values() for o in path.values()]
    assert len(operations) == 15
    for operation in operations:
        answer = operation["responses"]["200"]["content"]["application/json"]["schema"]
        assert answer["$ref"].startswith("#/components/schemas/")
        failure = operation["responses"]["default"]["content"]["application/json"]["schema"]
        assert failure == {"$ref": "#/components/schemas/Problem"}
        assert operation["operationId"].isidentifier()
    # two models of the same name would get long names that begin with their modules
    assert not [name for name in schema["components"]["schemas"] if "__" in name]


def test_no_field_is_optional(schema: dict[str, Any]):
    # unknown values are sent as null, so the dashboard never has to tell "missing" from "null"
    for name, model in schema["components"]["schemas"].items():
        assert set(model.get("required", [])) == set(model.get("properties", {})), name


def test_the_fields_of_the_lab_are_explained_in_polish(schema: dict[str, Any]):
    known = {name: set(fields) for name, fields in export.LAB.items()}
    lab = {
        name: model for name, model in LabReport.model_json_schema()["$defs"].items() if "properties" in model
    }
    assert known == {name: set(m["properties"]) for name, m in lab.items()} | {
        "LabReport": set(LabReport.model_fields)
    }
    for name, fields in export.LAB.items():
        for field, text in fields.items():
            assert schema["components"]["schemas"][name]["properties"][field]["description"] == text

"""Data quality of a dataset (sheetir.dataset_report): the analysis view's data and the report in the exports."""

import pytest
from fastapi.testclient import TestClient

from sheetir import dataset, dataset_report as R
from sheetir.web.app import app


def _layer(layer: int) -> str:
    """Columns: time; a size that is 0 on the first row (nothing measured); a power that is -3 once in layer 2 and
    otherwise 95..105, commanded at 100 or 195; a value with one far outlier in layer 3."""
    out = []
    for i in range(40):
        size = 0 if i == 0 else round(0.2 + 0.001 * i + 0.01 * layer, 4)
        power = -3 if (layer == 2 and i == 5) else 95 + (i % 11)
        command = 100 if i < 20 else 195
        value = 5000 if (layer == 3 and i == 7) else 50 + (i % 13)
        out.append(f"{1000 * layer + i},{size},{power},{command},{value}")
    return "\n".join(out) + "\n"


@pytest.fixture
def folder(tmp_path):
    src = tmp_path / "src" / "part01"
    src.mkdir(parents=True)
    for layer in (1, 2, 3, 5):  # layer 4 is missing
        (src / f"L{layer:04d}.csv").write_text(_layer(layer))
    (src / "L0006.csv").write_text("".join(_layer(6).splitlines(keepends=True)[:8]))  # a short layer
    return tmp_path / "data" / dataset.import_folder(tmp_path / "data", src)["id"]


def test_the_analysis_finds_what_to_look_at(folder):
    a = R.analyze(folder)
    kinds = {(f["kind"], f.get("columns") or f.get("part")) for f in a["findings"]}
    assert ("zeros", "c02") in kinds and ("negative", "c03") in kinds and ("outliers", "c05") in kinds
    assert ("missing_layers", 1) in kinds and ("short_layers", 1) in kinds
    neg = next(f for f in a["findings"] if f["kind"] == "negative")
    assert neg["rows"] == 1 and neg["examples"] == [{"file": "part01/L0002.csv", "line": 6, "layer": 2}]
    far = next(f for f in a["findings"] if f["kind"] == "outliers" and f["columns"] == "c05")
    assert far["examples"][0] == {"file": "part01/L0003.csv", "line": 8, "layer": 3}
    assert [g["column"] for g in a["groups"]] == ["c04"] and a["key_column"] == "c02"
    c02 = next(c for c in a["columns"] if c["name"] == "c02")
    assert c02["mean"] > 0.2  # zeros, meaning nothing measured, are left out of its average
    assert R.analyze(folder) == a  # read back from quality.json


def test_trend_compare_and_coverage(folder):
    t = R.trend(folder, "c02", exclude_zeros=True)
    assert [p["layer"] for p in t["points"]] == [1, 2, 3, 5, 6] and t["points"][0]["rows"] == 39
    c = R.compare(folder, "c04", "c03")
    assert [g["value"] for g in c["groups"]] == [100.0, 195.0]
    with pytest.raises(Exception):
        R.compare(folder, "c01", "c03")  # time holds too many values to compare by
    cov = R.coverage(folder)
    assert cov["layers"][0]["share"] == [1.0]


def test_the_report_says_it_in_both_languages(folder):
    zh = R.to_markdown(R.report(folder, "zh", [{"version": 1, "id": folder.name, "made": None}], []))
    assert "# 資料品質報告" in zh and "c03 有 1 列是負值" in zh and "part01/L0002.csv 第 6 行" in zh
    assert "零件 1 缺少第 4 層" in zh and "沒有經過語言模型" in zh
    en = R.to_html(R.report(folder, "en"))
    assert "Data quality report" in en and "Part 1 has no layer 4" in en and "<table>" in en


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("SHEETIR_DATA", str(tmp_path / "data"))
    return TestClient(app)


def test_the_api_serves_the_analysis_and_the_report_in_the_exports(client, folder):
    wid = folder.name
    assert client.get(f"/api/workbooks/{wid}/quality").json()["rows"] == 168
    assert client.get(f"/api/workbooks/{wid}/trend", params={"column": "c02"}).status_code == 200
    assert client.get(f"/api/workbooks/{wid}/trend", params={"column": "nope"}).status_code == 400
    assert client.get(f"/api/workbooks/{wid}/compare", params={"by": "c04", "column": "c05"}).status_code == 200
    files = client.get(f"/api/workbooks/{wid}/exports").json()
    assert [f["name"] for f in files] == ["data_quality_report.html", "data_quality_report.md"]
    md = client.get(f"/api/workbooks/{wid}/exports/data_quality_report.md", params={"lang": "en"})
    assert md.status_code == 200 and "Data quality report" in md.text and ".en.md" in md.headers["content-disposition"]
    assert client.get(f"/api/workbooks/{wid}/exports/ir.db").status_code == 404

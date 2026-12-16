"""Column dictionaries for datasets (sheetir.dictionary): read from a document's table, confirmed, applied."""

import io
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from sheetir import dataset, dictionary
from sheetir.catalog.store import CatalogHandle
from sheetir.web.app import app

# Pages 12-14 of NIST AMS 100-69 (a US government work), as PDFium reads them: Tables 1-3 list the X4 dataset's
# 40 columns, wrapped over several lines, with body text after each table.
FIXTURE = Path(__file__).parent / "fixtures" / "nist_ams_100_69_feature_tables.json"


def _nist_pages() -> list[str]:
    pages = {int(k): v for k, v in json.loads(FIXTURE.read_text(encoding="utf-8")).items()}
    return [pages.get(i, "") for i in range(1, max(pages) + 1)]


def test_the_nist_tables_give_all_40_columns():
    entries = dictionary.from_pages(_nist_pages())
    assert [e["index"] for e in entries] == list(range(1, 41))
    assert dictionary.check(entries, 40) == {"missing": [], "out_of_range": [], "no_unit": []}
    by = {e["index"]: e for e in entries}
    assert (by[3]["label"], by[3]["unit"], by[3]["definition"]) == \
        ("Command laser position in X axis", "mm", "Extracted from XYPT command")  # wrapped over three lines
    assert by[14]["definition"] == "Major axis of fitted ellipse, threshold 100"  # the number at the end kept
    assert (by[23]["label"], by[23]["unit"]) == ("LWI pixel value", "N/A")
    assert by[23]["definition"].endswith("with LED B, original value")  # "orig-" + "inal value"
    assert by[19]["definition"] == "Melt pool area, threshold 120"  # not followed by the text after the table
    assert (by[32]["page"], by[35]["page"]) == (13, 14)  # rows 32-34 repeat on page 14: the first kept


def test_column_names_keep_the_number():
    entries = dictionary.from_pages(_nist_pages())
    names = dictionary.column_names(entries, 40)
    assert names[:2] == ["c01_part_number", "c02_build_time"] and names[13] == "c14_melt_pool_length_t100"
    assert len(set(names)) == 40
    assert dictionary.column_names([], 3) == ["c01", "c02", "c03"]


def test_columns_with_the_same_name_get_what_tells_them_apart():
    """Three thresholds of the melt pool length, 18 LWI pixel values (view, light, filter) and three XCT values: the
    definitions say which is which, and the name says it too, so a query cannot take one for another."""
    names = dictionary.column_names(dictionary.from_pages(_nist_pages()), 40)
    assert names[10:19] == [f"c{i}_melt_pool_{q}_t{t}" for t, base in ((80, 11), (100, 14), (120, 17))
                            for i, q in zip(range(base, base + 3), ("length", "width", "area"))]
    assert names[19:22] == ["c20_lwi_pixel_value_powder_leda_original", "c21_lwi_pixel_value_powder_leda_3x3",
                            "c22_lwi_pixel_value_powder_leda_5x5"]  # the same word for both orders of the words
    assert names[28] == "c29_lwi_pixel_value_exposure_leda_original" and names[33] == "c34_lwi_pixel_value_exposure_ledb_5x5"
    assert names[37:] == ["c38_xct_voxel_value_original", "c39_xct_voxel_value_3x3x3", "c40_xct_voxel_value_5x5x5"]
    assert names[2] == "c03_command_laser_position_in_x_axis"  # a name of its own is left as it is
    same = [{"index": 1, "label": "Size", "definition": "as measured"}, {"index": 2, "label": "Size", "definition": "as measured"}]
    assert dictionary.column_names(same, 2) == ["c01_size", "c02_size"]  # nothing tells them apart: the number does


def _dataset(tmp_path) -> Path:
    src = tmp_path / "src" / "X4" / "part01"
    src.mkdir(parents=True)
    for layer in (1, 2):
        (src / f"L{layer:04d}.csv").write_text("".join(f"1,{100 * i},{0.1 * i:g},NaN\n" for i in range(5)))
    res = dataset.import_folder(tmp_path / "data", src.parent)
    return tmp_path / "data" / res["id"]


def test_apply_renames_the_columns_and_gives_the_card_units(tmp_path):
    folder = _dataset(tmp_path)
    entries = [{"index": 1, "label": "Part number", "unit": "N/A", "definition": "Same as scanning order", "page": 5},
               {"index": 3, "label": "Melt pool length", "unit": "mm", "definition": "threshold 80", "page": 5}]
    dictionary.apply(folder, entries, "spec.pdf")
    h = CatalogHandle.open(folder)
    cols = {c.name: c for c in h.cards[0].columns}
    assert list(cols)[3:] == ["c01_part_number", "c02", "c03_melt_pool_length", "c04"]
    assert cols["c03_melt_pool_length"].unit == "mm" and "threshold 80" in cols["c03_melt_pool_length"].description
    assert "spec.pdf p.5" in cols["c03_melt_pool_length"].description
    assert cols["c03_melt_pool_length"].definition == "threshold 80"
    assert h.connect().execute("SELECT MAX(c03_melt_pool_length) FROM measurements").fetchone()[0] == pytest.approx(0.4)
    dictionary.clear(folder)
    assert [c.name for c in CatalogHandle.open(folder).cards[0].columns][3:] == ["c01", "c02", "c03", "c04"]


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("SHEETIR_DATA", str(tmp_path / "data"))
    return TestClient(app)


DOC = """Table 1. Features of the dataset.
Name Unit Definition
1 Part number N/A Same as scanning order
2 Build time µs Synchronized with machine time
3 Melt pool length mm Major axis of fitted ellipse,
threshold 80
4 XCT voxel value N/A Original value
The values above were registered to the laser position using the method of Section 5, which explains why.
"""


def test_suggest_then_apply_from_a_project_document(client):
    pid = client.post("/api/projects", json={"name": "x4"}).json()["id"]
    up = client.post("/api/datasets").json()["upload"]
    rows = "".join(f"1,{100 * i},{0.1 * i:g},NaN\n" for i in range(5))
    client.post(f"/api/datasets/{up}/files", data={"paths": ["X4/part01/L0001.csv", "X4/part01/L0002.csv"]},
                files=[("files", ("L0001.csv", io.BytesIO(rows.encode()), "text/csv")),
                       ("files", ("L0002.csv", io.BytesIO(rows.encode()), "text/csv"))])
    wid = client.post(f"/api/datasets/{up}/finish", json={"name": "X4", "project": pid}).json()["id"]
    client.post(f"/api/projects/{pid}/docs", files={"file": ("x4.md", DOC.encode(), "text/markdown")})
    s = client.post(f"/api/workbooks/{wid}/dictionary/suggest", json={"project": pid}).json()
    assert s["method"] == "rules" and s["doc"]["name"] == "x4.md" and s["problems"]["missing"] == []
    assert s["entries"][2]["definition"] == "Major axis of fitted ellipse, threshold 80"
    r = client.put(f"/api/workbooks/{wid}/dictionary", json={"entries": s["entries"], "source": "x4.md"})
    assert r.status_code == 200, r.text
    cols = {c["name"]: c for c in r.json()["columns"]}
    assert cols["c02_build_time"]["unit"] == "µs" and cols["c03_melt_pool_length"]["label"] == "Melt pool length"
    assert client.get(f"/api/workbooks/{wid}/dictionary").json()["columns"][0]["column"] == "c01_part_number"
    assert client.delete(f"/api/workbooks/{wid}/dictionary").json()["columns"][0]["name"] == "c01"


def test_a_workbook_has_no_dictionary(client):
    wid = client.post("/api/workbooks/sample").json()["id"]
    assert client.get(f"/api/workbooks/{wid}/dictionary").status_code == 409

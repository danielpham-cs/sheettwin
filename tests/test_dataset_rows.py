"""The data browser of a dataset (sheetir.dataset_rows): files, column groups, pages of rows with the line each came
from, rows that miss the filters kept and marked, CSV of the rows that meet them."""

import csv
import io

import pytest
from fastapi.testclient import TestClient

from sheetir import dataset, dataset_rows as R, dictionary
from sheetir.web.app import app


def _layer(layer: int) -> str:
    """Four columns: time, a size that is 0 on the first line, a value missing in layer 1, a power."""
    out = []
    for i in range(6):
        size = 0 if i == 0 else round(0.1 * i + 0.01 * layer, 3)
        late = "NaN" if layer == 1 else f"{200 + i}"
        out.append(f"{1000 * layer + i},{size:g},{late},{195 - i}")
    return "\n".join(out) + "\n"


@pytest.fixture
def folder(tmp_path):
    src = tmp_path / "src" / "X4" / "part01"
    src.mkdir(parents=True)
    for layer in (1, 2, 3):
        (src / f"L{layer:04d}.csv").write_text(_layer(layer))
    res = dataset.import_folder(tmp_path / "data", src.parent)
    f = tmp_path / "data" / res["id"]
    dictionary.apply(f, [{"index": 1, "label": "Build time", "unit": "us", "definition": "time"},
                         {"index": 2, "label": "Melt pool length", "unit": "mm", "definition": "threshold 80"},
                         {"index": 3, "label": "Melt pool length", "unit": "mm", "definition": "threshold 100"}])
    return f


def test_a_page_gives_each_row_its_line_and_keeps_rows_that_miss_the_filters(folder):
    q = R.Query(layers=[2], filters=[R.Filter.parse("c02_melt_pool_length_t80:gt:0")])
    page = R.browse(folder, q, ["c01_build_time", "c02_melt_pool_length_t80"])
    assert (page["total"], page["kept"]) == (6, 5)
    first = page["rows"][0]
    assert (first["file"], first["line"], first["layer"], first["kept"]) == ("X4/part01/L0002.csv", 1, 2, False)
    assert first["values"] == [2000.0, 0.0]  # the file's first line: struck through, not left out
    assert [r["line"] for r in page["rows"]] == [1, 2, 3, 4, 5, 6] and all(r["kept"] for r in page["rows"][1:])


def test_a_missing_value_does_not_meet_a_filter_and_paging_works(folder):
    q = R.Query(filters=[R.Filter("c03_melt_pool_length_t100", "ge", 0)])
    page = R.browse(folder, q, [], offset=4, limit=4)
    assert (page["total"], page["kept"], len(page["rows"])) == (18, 12, 4)  # layer 1 is NaN: 6 rows miss it
    assert [r["line"] for r in page["rows"]] == [5, 6, 1, 2] and page["columns"][0] == "c01_build_time"


def test_filters_and_columns_are_checked_never_run_as_sql(folder):
    for bad in (R.Filter("c01_build_time; DROP TABLE measurements", "gt", 0), R.Filter("c01_build_time", "like", 1)):
        with pytest.raises(R.RowsError):
            R.browse(folder, R.Query(filters=[bad]))
    with pytest.raises(R.RowsError):
        R.browse(folder, R.Query(), ['c01_build_time" FROM x --'])
    with pytest.raises(R.RowsError):
        R.Filter.parse("c01_build_time:gt:abc")


def test_export_gives_the_rows_that_meet_the_filters(folder):
    q = R.Query(layer_min=2, layer_max=3, filters=[R.Filter.parse("c02_melt_pool_length_t80:gt:0")])
    rows = list(csv.reader(io.StringIO("".join(R.export(folder, q, ["c02_melt_pool_length_t80"])))))
    assert rows[0] == ["file", "line", "layer", "c02_melt_pool_length_t80"]
    assert len(rows) == 1 + 10 and rows[1][:3] == ["X4/part01/L0002.csv", "2", "2"]


def test_files_name_the_share_of_zeros(folder):
    res = R.files(folder)
    assert res["zero_column"] == "c02_melt_pool_length_t80"
    assert [(f["layer"], f["rows"], f["zeros"]) for f in res["files"]] == [(1, 6, 16.7), (2, 6, 16.7), (3, 6, 16.7)]


def test_column_groups_follow_what_tells_the_columns_apart():
    """The NIST X4 names (sheetir.dictionary): length, width and area together per threshold; the LWI values by view;
    the three XCT values one group, since by filter they would be groups of one."""
    labels, cols = {}, []
    for n, label in [(1, "Part number"), (2, "Build time")]:
        cols.append(f"c{n:02d}_{label.lower().replace(' ', '_')}")
        labels[cols[-1]] = label
    for t, base in ((80, 11), (100, 14), (120, 17)):
        for k, q in enumerate(("length", "width", "area")):
            cols.append(f"c{base + k}_melt_pool_{q}_t{t}")
            labels[cols[-1]] = f"Melt pool {q}"
    for view in ("powder", "exposure"):
        for light in "abc":
            cols.append(f"c{len(cols) + 1}_lwi_pixel_value_{view}_led{light}_original")
            labels[cols[-1]] = "LWI pixel value"
            cols.append(f"c{len(cols) + 1}_lwi_pixel_value_{view}_led{light}_3x3")
            labels[cols[-1]] = "LWI pixel value"
    for f in ("original", "3x3x3", "5x5x5"):
        cols.append(f"c{len(cols) + 1}_xct_voxel_value_{f}")
        labels[cols[-1]] = "XCT voxel value"
    cols.append("c99")
    groups = R.column_groups(cols, labels)
    assert [(g["label"], len(g["columns"])) for g in groups] == [
        (None, 3), ("Melt pool · t80", 3), ("Melt pool · t100", 3), ("Melt pool · t120", 3),
        ("LWI pixel value · powder", 6), ("LWI pixel value · exposure", 6), ("XCT voxel value", 3)]
    assert groups[0]["columns"] == ["c01_part_number", "c02_build_time", "c99"]


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("SHEETIR_DATA", str(tmp_path / "data"))
    return TestClient(app)


def test_the_api_pages_rows_downloads_csv_and_refuses_bad_filters(client, folder):
    wid = folder.name
    r = client.get(f"/api/workbooks/{wid}/rows", params={"layers": "2,3", "f": "c02_melt_pool_length_t80:gt:0",
                                                         "cols": "c02_melt_pool_length_t80", "limit": 3})
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["total"], body["kept"], len(body["rows"])) == (12, 10, 3) and body["rows"][0]["kept"] is False
    csv_text = client.get(f"/api/workbooks/{wid}/rows.csv", params={"file": "X4/part01/L0003.csv"}).text
    assert csv_text.splitlines()[0].startswith("file,line,layer,c01_build_time") and len(csv_text.splitlines()) == 7
    assert client.get(f"/api/workbooks/{wid}/rows", params={"f": "nope:gt:0"}).status_code == 400
    assert client.get(f"/api/workbooks/{wid}/rows", params={"f": "c01_build_time:gt"}).status_code == 400
    assert client.get(f"/api/workbooks/{wid}/rows.csv", params={"cols": "nope"}).status_code == 400
    assert client.get(f"/api/workbooks/{wid}/files").json()["files"][0]["layer"] == 1
    summary = client.get(f"/api/workbooks/{wid}/summary").json()
    assert [g["columns"] for g in summary["groups"]] == [["c01_build_time", "c04"],
                                                        ["c02_melt_pool_length_t80", "c03_melt_pool_length_t100"]]

from app.modules.kpi.upload_preview import classify_rows, preview_hash


def test_identical_already_filled():
    r = classify_rows({"a@x": {"Absent": 1}}, {"a@x": {"Absent": 1}})
    assert r["identical"][0]["email"] == "a@x" and not r["changed"]


def test_changed_diff_exact():
    r = classify_rows({"a@x": {"Absent": 2}}, {"a@x": {"Absent": 1}})
    assert r["changed"] == [{"email": "a@x", "field": "Absent", "old": 1, "new": 2}]


def test_new_and_stale_hash():
    r = classify_rows({"b@x": {"Absent": 0}}, {})
    assert r["new"][0]["email"] == "b@x"
    h1 = preview_hash("p1", {"a@x": {"Absent": 2}}, {"a@x": {"Absent": 1}})
    h2 = preview_hash("p1", {"a@x": {"Absent": 2}}, {"a@x": {"Absent": 9}})
    assert h1 != h2

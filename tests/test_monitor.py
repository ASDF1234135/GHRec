import io, json
from datetime import date, datetime, timedelta, timezone

import polars as pl
import pytest

from ghrec import monitor
from ghrec.monitor import metric_data, model_age, psi, report

DAY = date(2026, 12, 20)


def write(root, back, rows):
    d = root / f"raw_events/date={DAY - timedelta(days=back)}"
    d.mkdir(parents=True)
    pl.DataFrame(rows, schema=["repo", "type"], orient="row").write_parquet(d / "events.parquet")


def test_psi():
    a = pl.Series(["x"] * 5000 + ["y"] * 5000)
    assert psi(a, a) == 0
    # p = .5/.5, q = .9/.1: .4*ln(9) = 0.879
    assert psi(a, pl.Series(["x"] * 9000 + ["y"] * 1000)) == pytest.approx(0.879, abs=0.001)
    assert psi(a, pl.Series(["z"] * 100)) > 1  # disjoint categories stay finite
    assert psi(a, pl.Series([None], dtype=pl.String)) is None


def test_report_full_history(tmp_path):
    for n in range(1, 14):
        write(tmp_path, n, [("a/1", "WatchEvent")] * 10)
    write(tmp_path, 0, [("a/1", "WatchEvent")] * 10 + [("n/ew", "ForkEvent")] * 10)
    (tmp_path / "repo_meta").mkdir()
    # append-only history: the latest fetch wins and must not duplicate events
    pl.DataFrame({"repo": ["a/1", "a/1"], "language": ["C", "Go"], "fetched_at": [datetime(2026, 1, 1), datetime(2026, 2, 1)]}
                 ).write_parquet(tmp_path / "repo_meta/repo_meta.parquet")
    r = report(tmp_path)
    assert (r["date"], r["events"], r["events_prior_7d_mean"], r["events_ratio"]) == ("2026-12-20", 20, 10, 2)
    assert r["new_repo_share"] == 0.5 and r["history_days"] == 13
    assert r["type_mix"] == {"WatchEvent": 0.5, "ForkEvent": 0.5}
    assert r["language_mix"] == {"Go": 1.0} and r["language_coverage"] == 0.5
    assert r["drift"]["language"] == 0 and r["drift_score"] == r["drift"]["type"] > 0.1


def test_missing_history_skips_metrics(tmp_path):
    assert report(tmp_path) is None
    write(tmp_path, 0, [("a/1", "WatchEvent"), (None, "WatchEvent")])
    r = report(tmp_path)  # one day, no metadata
    assert r["events"] == 2 and r["events_ratio"] is r["new_repo_share"] is r["drift_score"] is None and r["language_mix"] == {}
    assert [m["MetricName"] for m in metric_data(r, "prod")] == ["EventCount"]
    for n in (1, 2, 7, 8, 9, 10):  # 3 of 7 days this week: too few to compare with last week
        write(tmp_path, n, [("a/1", "ForkEvent")])
    assert report(tmp_path)["drift_days"] == [3, 4] and report(tmp_path)["drift_score"] is None


def test_model_age_is_that_of_the_served_model(monkeypatch):
    now, calls = datetime(2026, 12, 20, tzinfo=timezone.utc), []

    def cold_start(url, timeout):
        calls.append(url)
        if len(calls) == 1:
            raise OSError("503")
        return io.StringIO(json.dumps({"artifact_time": "2026-12-17T00:00:00+00:00"}))

    monkeypatch.setattr(monitor, "urlopen", cold_start)
    assert model_age("https://s", now, wait=0) == 3 and calls == ["https://s/api/health"] * 2

    def down(url, timeout):
        raise OSError("down")

    monkeypatch.setattr(monitor, "urlopen", down)
    with pytest.raises(OSError):  # unknown must not look like a fresh model
        model_age("https://s", now, wait=0)

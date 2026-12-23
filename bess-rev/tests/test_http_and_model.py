import json
from datetime import datetime, timedelta, timezone

import pytest

from bess_rev import cli, elexon, model, neso, report
from bess_rev.calc import month_window
from bess_rev.http import Client, HttpError, full_url

UTC = timezone.utc


class FakeResponse:
    def __init__(self, status, payload, headers=None):
        self.status_code, self.text, self.headers = status, json.dumps(payload), headers or {}


class FakeSession:
    """Routes URLs to canned payloads; records calls."""

    def __init__(self, route):
        self.route, self.calls, self.headers = route, [], {}

    def get(self, url, timeout=None):
        self.calls.append(url)
        r = self.route(url)
        return r if isinstance(r, FakeResponse) else FakeResponse(200, r)


def test_cache_makes_reruns_free(tmp_path):
    s = FakeSession(lambda url: {"data": [1]})
    c = Client(tmp_path, session=s, sleep=0)
    assert c.get_json("https://x/y", {"b": 2, "a": 1}) == {"data": [1]}
    assert c.get_json("https://x/y", {"a": 1, "b": 2}) == {"data": [1]}  # same URL whatever the param order
    assert len(s.calls) == 1
    assert [e["from_cache"] for e in c.log] == [False, True]
    assert Client(tmp_path, offline=True, session=s).get_json("https://x/y", {"a": 1, "b": 2}) == {"data": [1]}
    with pytest.raises(HttpError):
        Client(tmp_path, offline=True, session=s).get_json("https://x/other")


def test_retry_on_429_and_5xx_then_success(tmp_path, monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)
    seq = iter([FakeResponse(429, {}), FakeResponse(503, {}), FakeResponse(200, {"ok": True})])
    s = FakeSession(lambda url: next(seq))
    assert Client(tmp_path, session=s).get_json("https://x/y") == {"ok": True}
    assert len(s.calls) == 3


def test_400_is_not_retried(tmp_path):
    s = FakeSession(lambda url: FakeResponse(400, {"title": "range too long"}))
    with pytest.raises(HttpError, match="400"):
        Client(tmp_path, session=s, sleep=0).get_json("https://x/y")
    assert len(s.calls) == 1


def test_incomplete_entries_go_stale(tmp_path):
    s = FakeSession(lambda url: {"n": len(s.calls)})
    future = datetime.now(UTC) + timedelta(days=3)
    past = datetime.now(UTC) - timedelta(days=3)
    c = Client(tmp_path, session=s, sleep=0, stale_hours=0)
    c.get_json("https://x/open", incomplete_until=future)
    c.get_json("https://x/open", incomplete_until=future)  # window still open -> fetched again
    c.get_json("https://x/closed", incomplete_until=past)
    c.get_json("https://x/closed", incomplete_until=past)  # complete when fetched -> cached for good
    assert s.calls.count("https://x/open") == 2
    assert s.calls.count("https://x/closed") == 1


# --- end to end on canned data ---------------------------------------------------------------

def _route(url):
    from urllib.parse import parse_qs, urlparse

    u = urlparse(url)
    q = {k: v[0] for k, v in parse_qs(u.query).items()}
    if u.path.endswith("/reference/bmunits/all"):
        return [{"elexonBmUnit": u_, "nationalGridBmUnit": "AG-TEST1", "leadPartyName": "Test Co", "bmUnitName": u_,
                 "bmUnitType": t_, "fuelType": None, "gspGroupName": "Southern"}
                for u_, t_ in (("V__TEST001", "V"), ("V__METER01", "V"), ("T_PRIM-1", "T"))]
    if u.path.endswith("/datastore_search_sql"):
        if "MAX(" in q["sql"]:
            return {"success": True, "result": {"records": [{"serviceType": "Response", "m": "2026-12-02T23:00:00"}]}}
        return {"success": True, "result": {"records": [
            {"auctionUnit": "AG-TEST1", "serviceType": "Response", "auctionProduct": "DRL", "executedQuantity": "10.0",
             "clearingPrice": "5.0", "deliveryStart": "2026-11-30T23:00:00", "deliveryEnd": "2026-12-01T03:00:00", "unitResultID": "a"},
            {"auctionUnit": "AG-TEST1", "serviceType": "Response", "auctionProduct": "DRH", "executedQuantity": "10.0",
             "clearingPrice": "-1.0", "deliveryStart": "2026-12-01T03:00:00", "deliveryEnd": "2026-12-01T07:00:00", "unitResultID": "b"},
        ]}}
    if "/system-prices/" in u.path:
        d = u.path.rsplit("/", 1)[1]
        if d > "2026-12-02":
            return {"data": []}
        return {"data": [{"settlementDate": d, "settlementPeriod": p, "startTime": f"{d}T{(p - 1) // 2:02d}:{30 * ((p - 1) % 2):02d}:00Z",
                          "systemSellPrice": 100.0} for p in range(1, 49)]}
    if u.path.endswith("/balancing/physical"):
        if not q["from"].startswith("2026-12-01"):
            return {"data": []}
        return {"data": [
            {"settlementDate": "2026-12-01", "settlementPeriod": 2, "timeFrom": "2026-12-01T00:30:00Z", "timeTo": "2026-12-01T01:00:00Z",
             "levelFrom": 20, "levelTo": 20},
            {"settlementDate": "2026-12-01", "settlementPeriod": 1, "timeFrom": "2026-12-01T00:00:00Z", "timeTo": "2026-12-01T00:30:00Z",
             "levelFrom": -10, "levelTo": -10},
        ]}
    if u.path.endswith("/datasets/B1610/stream"):
        if q["bmUnit"] != "V__METER01":
            return []
        return [{"settlementDate": "2026-12-01", "settlementPeriod": p, "settlementRunType": "II", "publishTime": "2026-12-08T12:00:00Z",
                 "quantity": q_} for p, q_ in ((1, -5.0), (2, 12.0), (3, 1.0))]
    if u.path.endswith("/balancing/acceptances"):
        return {"data": []}
    if u.path.endswith("/market-index"):
        return {"data": [
            {"startTime": "2026-12-01T00:00:00Z", "dataProvider": "APXMIDP", "settlementDate": "2026-12-01", "settlementPeriod": 1, "price": 40.0, "volume": 10.0},
            {"startTime": "2026-12-01T00:00:00Z", "dataProvider": "N2EXMIDP", "settlementDate": "2026-12-01", "settlementPeriod": 1, "price": 0.0, "volume": 0.0},
            {"startTime": "2026-12-01T00:30:00Z", "dataProvider": "APXMIDP", "settlementDate": "2026-12-01", "settlementPeriod": 2, "price": 90.0, "volume": 10.0},
        ]}
    raise AssertionError(f"unexpected URL {url}")


@pytest.fixture
def client(tmp_path):
    return Client(tmp_path / "cache", session=FakeSession(_route), sleep=0)


def _stream(res, key):
    return next(s for s in res.streams if s.key == key)


def test_estimate_end_to_end(client, tmp_path):
    asset = model.Asset("V__TEST001", "AG-TEST1", mw=10, mwh=20, cm_gbp_per_mw_year=36500)
    res = model.estimate(asset, month_window("2026-12"), client, model.Options(price_ref="mid"))

    drl, drh = _stream(res, "response_DRL"), _stream(res, "response_DRH")
    assert drl.gbp == pytest.approx(10 * 5 * 4) and drh.gbp == pytest.approx(-40)
    assert drl.days == pytest.approx(2.0)  # published to 2 Dec 23:00, not the whole month
    assert res.annual(drl) == pytest.approx(200 / 10 * 365 / 2)

    bm = _stream(res, "bm")
    assert bm.gbp == 0 and "0 acceptances" in bm.note  # zero acceptances is a valid result
    assert bm.days == pytest.approx(2.0)  # system prices exist for two settlement days

    ws = _stream(res, "wholesale")
    assert ws.gbp == pytest.approx(-5 * 40 + 10 * 90)  # import 5 MWh @40, export 10 MWh @90

    im = _stream(res, "imbalance")  # DRL: 8 half hours x 10 MW x 0.1 x 0.5 h x 100; DRH the reverse
    assert im.kind == "modelled" and im.gbp == pytest.approx(0.0)
    assert im.low <= im.gbp <= im.high

    cm = _stream(res, "capacity_market")
    assert cm.kind == "input" and res.annual(cm) == 36500

    assert any("confirms" in n for n in res.notes)
    md = report.markdown_report(res)
    assert "Coverage is incomplete" in md and "MODELLED" in md and "Assumptions" in md
    d = report.write_outputs(res, tmp_path / "out")
    assert (d / "daily.csv").read_text().startswith("date,")


def test_system_price_reference_and_unit_mismatch_warning(client):
    asset = model.Asset("V__TEST001", "AG-OTHER", mw=10, mwh=20)
    res = model.estimate(asset, month_window("2026-12"), client, model.Options(price_ref="system", imbalance_method="none"))
    assert _stream(res, "wholesale").gbp == pytest.approx((10 - 5) * 100)
    assert not [s for s in res.streams if s.kind == "modelled"]
    assert any(n.startswith("WARNING") for n in res.notes)


def test_metered_imbalance_for_secondary_unit(client):
    res = model.estimate(model.Asset("V__METER01", "AG-TEST1", mw=10, mwh=20), month_window("2026-12"), client)
    im = _stream(res, "imbalance")
    # metered -5, 12, 1 against PN -5, 10, 0 -> imbalance 0, +2, +1 MWh at system price 100
    assert im.kind == "observed" and im.gbp == pytest.approx(300.0)
    assert im.days == pytest.approx(3 / 48)
    assert res.options.imbalance_used == "metered"
    assert "metered" in report.markdown_report(res)


def test_auto_skips_imbalance_for_primary_unit_and_models_without_metering(client):
    res = model.estimate(model.Asset("T_PRIM-1", "AG-TEST1", mw=10, mwh=20), month_window("2026-12"), client)
    assert not [s for s in res.streams if s.key == "imbalance"]
    assert any("ABSVD" in n for n in res.notes)
    res = model.estimate(model.Asset("V__TEST001", "AG-TEST1", mw=10, mwh=20), month_window("2026-12"), client)
    assert _stream(res, "imbalance").kind == "modelled" and res.options.imbalance_used == "util"


def test_requests_stay_within_seven_days(client):
    w = month_window("2026-12")
    elexon.physical_notifications(client, "V__TEST001", w)
    from urllib.parse import parse_qs, urlparse
    for url in client.session.calls:
        q = parse_qs(urlparse(url).query)
        if "from" in q:
            a = datetime.fromisoformat(q["from"][0].replace("Z", "+00:00"))
            b = datetime.fromisoformat(q["to"][0].replace("Z", "+00:00"))
            assert b - a <= timedelta(days=6)


def test_auction_unit_is_validated_before_going_into_sql(client):
    with pytest.raises(ValueError):
        neso.unit_results(client, "X' OR '1'='1", month_window("2026-12"))


def test_cli_compare(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "Client", lambda **kw: Client(tmp_path / "c", session=FakeSession(_route), sleep=0))
    y = tmp_path / "assets.yaml"
    y.write_text("assets:\n  - {name: Alpha, bmu: V__TEST001, auction_unit: AG-TEST1, mw: 10, mwh: 20}\n"
                 "  - {name: Beta, bmu: V__TEST001, auction_unit: AG-TEST1, mw: 20, mwh: 20}\n")
    assert cli.main(["--compare", str(y), "--month", "2026-12", "--out-dir", str(tmp_path / "o")]) == 0
    out = capsys.readouterr().out
    assert out.index("Alpha") < out.index("Beta")  # same revenue over fewer MW ranks higher

from datetime import date

import pandas as pd

import fetch_prices as fp


def test_market_index_averages_half_hours_and_drops_no_trade(monkeypatch):
    def row(t, price, volume, provider="APXMIDP"):
        return {"startTime": t, "dataProvider": provider,
                "price": price, "volume": volume}

    monkeypatch.setattr(fp, "_market_index_week", lambda start, end: [
        row("2025-01-01T00:30:00Z", 30, 5),
        row("2025-01-01T00:00:00Z", 10, 5),
        row("2025-01-01T00:00:00Z", 0, 0, "N2EXMIDP"),
        row("2025-01-01T01:00:00Z", 50, 5),
        row("2025-01-01T01:30:00Z", 0, 0),
    ])
    s = fp.market_index(date(2025, 1, 1), date(2025, 1, 1))
    assert s.tolist() == [20, 50]
    assert s.index[0] == pd.Timestamp("2025-01-01", tz="UTC")


def test_gas_price_reads_uk_dates_and_converts_units(monkeypatch):
    class Reply:
        text = ('Applicable At,Applicable For,Data Item,Value\n'
                '06/02/2025 11:40:00,05/02/2025,"SAP, Actual Day",4.5\n'
                '05/02/2025 11:40:00,04/02/2025,"SAP, Actual Day",4.0\n')

        def raise_for_status(self):
            pass

    monkeypatch.setattr(fp, "_get", lambda url, params: Reply())
    s = fp.gas_price(date(2025, 2, 4), date(2025, 2, 5))
    assert s.tolist() == [40, 45]
    assert s.index[0] == pd.Timestamp("2025-02-04", tz="UTC")


def test_carbon_price_assigns_averages_to_the_right_months(monkeypatch):
    def row(*cells):
        return "<tr>" + "".join(f"<td>{c}</td>" for c in cells) + "</tr>"

    class Reply:
        def raise_for_status(self):
            pass

        def json(self):
            return {"details": {"body": "<table>" + row(
                "Jan-26", "ref", "£124.44", "Oct, Nov, Dec", "£55.54", "£57.41",
                "£62.13", "No") + row(
                "Feb-26", "ref", "£124.45", "Nov, Dec, Jan", "£57.41", "£62.13",
                "TBD", "No*") + "</table>"}}

    monkeypatch.setattr(fp, "_get", lambda url, params: Reply())
    s = fp.carbon_price()
    assert {f"{t:%Y-%m}": p for t, p in s.items()} == {
        "2025-10": 55.54, "2025-11": 57.41, "2025-12": 62.13}


def test_demand_forecast_uses_latest_version_before_the_auction(monkeypatch):
    def row(published, start, demand):
        return {"publishTime": published, "startTime": start,
                "demand": demand, "boundary": "N"}

    class Reply:
        def raise_for_status(self):
            pass

        def json(self):
            return {"data": [
                row("2025-06-10T07:46:00Z", "2025-06-10T23:00:00Z", 22000),
                row("2025-06-10T07:16:00Z", "2025-06-10T23:00:00Z", 21000),
                # Published 09:46 UK time, after the auction
                row("2025-06-10T08:46:00Z", "2025-06-10T23:00:00Z", 99000),
                # Belongs to the previous delivery day
                row("2025-06-10T07:46:00Z", "2025-06-10T21:30:00Z", 99000),
            ]}

    monkeypatch.setattr(fp, "_get", lambda url, params: Reply())
    s = fp.demand_forecast(date(2025, 6, 11), date(2025, 6, 11))
    assert s.tolist() == [22]


def test_availability_uses_latest_version_for_the_delivery_day(monkeypatch):
    def row(published, day, fuel, mw):
        return {"publishTime": f"2025-06-10T{published}:00:00Z",
                "forecastDate": day, "fuelType": fuel, "outputUsable": mw}

    class Reply:
        def raise_for_status(self):
            pass

        def json(self):
            return {"data": [
                row(21, "2025-06-12", "NUCLEAR", 4500),
                row(21, "2025-06-12", "INTFR", 2000),
                row(21, "2025-06-12", "INTNED", 1000),
                row(21, "2025-06-12", "WIND", 9000),
                row(21, "2025-06-13", "NUCLEAR", 1),
                row(20, "2025-06-12", "NUCLEAR", 2),
            ]}

    asked = []
    monkeypatch.setattr(
        fp, "_get", lambda url, params: asked.append(params) or Reply())
    df = fp.availability(date(2025, 6, 12), date(2025, 6, 12))
    assert df.iloc[0].to_dict() == {"nuclear": 4.5, "interconnectors": 3.0}
    assert asked[0]["publishDateTimeTo"] == "2025-06-10T21:30Z"


def test_neighbour_prices_reads_each_country_from_the_archive(monkeypatch):
    import io
    import zipfile

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for i, country in enumerate(fp.NEIGHBOURS):
            archive.writestr(f"{country}.csv", (
                "Country,ISO3 Code,Datetime (UTC),Datetime (Local),Price (EUR/MWhe)\n"
                f"{country},XXX,2024-12-31 23:00:00,2025-01-01 00:00:00,1\n"
                f"{country},XXX,2025-01-01 00:00:00,2025-01-01 01:00:00,{i + 10}\n"))

    class Reply:
        content = buffer.getvalue()

        def raise_for_status(self):
            pass

    monkeypatch.setattr(fp, "_get", lambda url, params: Reply())
    df = fp.neighbour_prices(date(2025, 1, 1))
    assert df.index.tolist() == [pd.Timestamp("2025-01-01", tz="UTC")]
    assert df.iloc[0].to_dict() == {
        "france": 10, "netherlands": 11, "belgium": 12,
        "norway": 13, "denmark": 14, "ireland": 15}

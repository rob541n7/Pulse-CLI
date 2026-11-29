"""transparency.idx.co.id bundle: ownership table, warnings, ownership movements."""

from datetime import date

import pytest

from pulse.core.idx import transparency as tpx

TP = {
    "companies": [
        {"ticker": "AAAA", "boardId": "Utama", "shareholderCount": 900, "freeFloat": 40.0,
         "freeFloatObligation": 15, "freeFloatStatusId": "Telah Memenuhi", "sectorEn": "Energy",
         "sector": "Energi", "industry": "Batu Bara", "hsc": False, "freeFloatPeriod": "2026-09-30"},
        {"ticker": "BBBB", "boardId": "Akselerasi", "shareholderCount": 50, "freeFloat": 10.0,
         "freeFloatObligation": 7.5, "freeFloatStatusId": "Telah Memenuhi", "sectorEn": "",
         "sector": "Keuangan", "industry": "Bank", "hsc": True, "freeFloatPeriod": "2026-09-30"},
    ],
    "investors": [
        {"shareCode": "AAAA", "date": "2026-10-30", "percentage": 50.0, "controllerAffiliate": "CONTROLLER"},
        {"shareCode": "AAAA", "date": "2026-10-30", "percentage": 5.0, "controllerAffiliate": None},
        {"shareCode": "AAAA", "date": "2026-09-30", "percentage": 60.0, "controllerAffiliate": "CONTROLLER"},
    ],
    "movements": [
        {"company": "AAAA", "investor": "X", "controllerAffiliate": "CONTROLLER", "prevPct": 60.0, "currPct": 50.0, "change": -10.0},
        {"company": "AAAA", "investor": "Y", "controllerAffiliate": None, "prevPct": 4.5, "currPct": 5.0, "change": 0.5},
    ],
    "movement_window": {"start": "2026-09-30", "end": "2026-10-30"},
    "uma": [{"UMADate": "2026-11-20T00:00:00", "CompanyID": "AAAA", "Attachment": "/x.pdf"},
            {"UMADate": "2026-08-01T00:00:00", "CompanyID": "BBBB"}],
    "notation": [{"EmitenCode": "AAAA", "Notation": "N", "Date": "2026-11-26T00:00:00"},
                 {"EmitenCode": "BBBB", "Notation": "E,D", "Date": "2026-11-26T00:00:00", "Description": "E : ekuitas negatif"}],
    "monitoring": [],
    "suspensions": [
        {"kodeEmiten": "AAAA", "tanggalSuspensi": "2026-09-01", "tipeSuspensi": "Suspend", "pengumuman": "P1"},
        {"kodeEmiten": "BBBB", "tanggalSuspensi": "2026-11-25", "tipeSuspensi": "Suspend", "pengumuman": "P2"},
    ],
    "inspections": [{"Description": "Pemeriksaan Transaksi Saham PT B (BBBB)", "ListingDate": "2026-11-06T12:00:00"}],
}  # fmt: skip


def test_ownership_frame_uses_latest_snapshot():
    df = tpx.ownership_frame(TP).set_index("code")
    a = df.loc["AAAA"]
    assert (a.ff_ksei, a.top1_pct, a.holders_1pct, a.ctrl_pct) == (45.0, 50.0, 2, 50.0)
    assert a.board == "Utama" and a.ksei_snapshot == "2026-10-30" and a.sector == "Energy"
    b = df.loc["BBBB"]  # tanpa pemegang >=1%: seluruhnya tersebar
    assert (b.ff_ksei, b.holders_1pct) == (100.0, 0) and b.sector == "Keuangan"


def test_warnings_rules():
    w = tpx.warnings(TP, ["AAAA", "BBBB"], date(2026, 11, 27), traded={"AAAA"})
    assert [x["label"] for x in w["AAAA"]] == [
        "UMA"
    ]  # notasi N netral; suspensi lama tapi bertransaksi
    labels = sorted(x["label"] for x in w["BBBB"])
    assert labels == ["Notasi D,E", "Pemeriksaan Transaksi", "Suspensi"]  # UMA Agustus terlalu lama


def test_movements_filter_and_role():
    m = tpx.movements(TP, ["AAAA"])
    assert len(m["AAAA"]) == 1 and m["AAAA"][0]["role"] == "Pengendali"
    assert m["AAAA"][0]["change"] == pytest.approx(-10.0)
    assert tpx.movement_window(TP) == ("2026-09-30", "2026-10-30")

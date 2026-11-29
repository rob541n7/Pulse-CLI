"""Official OJK-SRO disclosure data from transparency.idx.co.id.

`await pulseIdx.run()` on a transparency.idx.co.id tab (same script as for idx.co.id)
saves pulse_tp_YYYYMMDD.json with:

    companies        board, official free float, HSC flag, sector per listed company
    investors        holders >=1% (KSEI, monthly) with Controller / Affiliate status
    movements        monthly change of every >=1% holding between the two latest snapshots
    uma              Unusual Market Activity announcements
    notation         special notation (Remarks) per company
    monitoring       Papan Pemantauan Khusus members
    suspensions      latest trading suspension / unsuspension events
    inspections      securities transaction examinations (Pemeriksaan Transaksi)

This module turns that bundle into the ownership table the universe and benchmark use,
per-stock warning flags and per-stock ownership movements.
"""

import json
import re
import shutil
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from pulse.core.idx import DATA_DIR
from pulse.utils.logger import get_logger

log = get_logger(__name__)

TP_DIR = DATA_DIR / "transparency"
DOWNLOADS = Path.home() / "Downloads"
UMA_DAYS = 30
NEUTRAL_NOTATION = {"N", "I"}  # papan Ekonomi Baru (dengan / tanpa saham hak suara multipel)
MOVE_MIN_PP = 1.0  # perubahan kepemilikan yang ditampilkan, dalam poin persen


def collect_bundle() -> Path | None:
    """Move pulse_tp_*.json from Downloads into data/transparency; return the newest."""
    TP_DIR.mkdir(parents=True, exist_ok=True)
    for src in sorted(DOWNLOADS.glob("pulse_tp_2*.json")):
        shutil.move(str(src), TP_DIR / src.name)
    files = sorted(TP_DIR.glob("pulse_tp_2*.json"))
    return files[-1] if files else None


def load(path: Path | None = None) -> dict | None:
    path = path or (sorted(TP_DIR.glob("pulse_tp_2*.json")) or [None])[-1]
    if path is None:
        return None
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def ownership_frame(tp: dict) -> pd.DataFrame:
    """Same columns as the legacy ownership.csv, built from official data.

    ff_bei      official free float (%) reported to IDX
    ff_ksei     100% - all holders >=1% (KSEI), the stricter "real" free float
    ctrl_pct    stake of holders flagged Controller or Affiliate of the Controller
    """
    co = pd.DataFrame(tp["companies"])
    if "isShares" in co:
        co = co[co["isShares"].fillna(True).astype(bool)]
    ff = (
        pd.DataFrame(tp.get("free_floats") or []).set_index("ticker")
        if tp.get("free_floats")
        else None
    )
    df = pd.DataFrame(
        {
            "code": co["ticker"],
            "board": co["boardId"],
            "shareholders": co["shareholderCount"],
            "ff_bei": co["freeFloat"],
            "ff_required": co["freeFloatObligation"],
            "ff_status": co["freeFloatStatusId"],
            "sector": co["sectorEn"].where(co["sectorEn"].astype(bool), co["sector"]),
            "industry": co["industry"],
            "hsc_official": co["hsc"],
            "ff_period": co["freeFloatPeriod"],
        }
    ).set_index("code")
    if ff is not None:  # status per laporan terakhir lebih lengkap di endpoint free-floats
        df["ff_status"] = ff["statusId"].reindex(df.index).fillna(df["ff_status"])

    inv = pd.DataFrame(tp["investors"])
    inv = inv[inv["date"] == inv["date"].max()]
    g = inv.groupby("shareCode")
    hold = pd.DataFrame(
        {
            "ff_ksei": 100 - g["percentage"].sum().clip(upper=100),
            "top1_pct": g["percentage"].max(),
            "holders_1pct": g.size(),
            "ctrl_pct": inv[inv["controllerAffiliate"].notna()]
            .groupby("shareCode")["percentage"]
            .sum(),
        }
    )
    df = df.join(hold, how="left")
    # tanpa pemegang >=1%: seluruh saham dianggap tersebar
    none = df["holders_1pct"].isna()
    df.loc[none, ["ff_ksei", "top1_pct", "holders_1pct", "ctrl_pct"]] = [100.0, 0.0, 0, 0.0]
    df["ctrl_pct"] = df["ctrl_pct"].fillna(0.0)
    df["ksei_snapshot"] = str(inv["date"].max())[:10]
    return df.reset_index()


def warnings(
    tp: dict, codes: list[str], on: date, traded: set[str] | None = None
) -> dict[str, list[dict]]:
    """{code: [{kind, label, date, detail, url}]} for the given stocks.

    traded: stocks with regular-market volume on the latest session. The suspension feed
    does not always record the matching unsuspension, so a suspension only counts when
    the stock did not trade.
    """
    want, out = set(codes), {c: [] for c in codes}

    def add(code, kind, label, day, detail="", url=None):
        if code in want:
            out[code].append(
                {"kind": kind, "label": label, "date": day, "detail": detail, "url": url}
            )

    since = str(on - timedelta(days=UMA_DAYS))
    for u in tp.get("uma") or []:
        day = (u.get("UMADate") or "")[:10]
        if day >= since:
            att = u.get("Attachment")
            add(u.get("CompanyID"), "uma", "UMA", day, "Unusual Market Activity",
                f"https://www.idx.co.id{att}" if att else None)  # fmt: skip
    for n in tp.get("notation") or []:
        codes_ = {c.strip() for c in (n.get("Notation") or "").split(",") if c.strip()}
        bad = codes_ - NEUTRAL_NOTATION
        if bad:
            add(n.get("EmitenCode"), "notation", "Notasi " + ",".join(sorted(bad)),
                (n.get("Date") or "")[:10], (n.get("Description") or "").replace("|", ";"))  # fmt: skip
    for m in tp.get("monitoring") or []:
        if not m.get("TanggalKeluar"):
            add(m.get("Kode"), "monitoring", "Pemantauan Khusus", (m.get("TanggalMasuk") or "")[:10],
                f"Papan Pemantauan Khusus, kriteria {m.get('Kriteria')}")  # fmt: skip
    latest: dict[str, dict] = {}
    for s in tp.get("suspensions") or []:
        code = s.get("kodeEmiten") or s.get("securitiesCode")
        day = s.get("tanggalSuspensi") or s.get("tanggalUnsuspensi") or ""
        if code and day >= (latest.get(code, {}).get("_day") or ""):
            latest[code] = {**s, "_day": day}
    for code, s in latest.items():
        if s.get("tipeSuspensi") == "Suspend" and (traded is None or code not in traded):
            add(code, "suspension", "Suspensi", s["_day"][:10], s.get("pengumuman") or "")
    for t in tp.get("inspections") or []:
        m = re.search(r"\(([A-Z]{4})\)", t.get("Description") or "")
        if m:
            add(m.group(1), "inspection", "Pemeriksaan Transaksi", (t.get("ListingDate") or "")[:10],
                t.get("Description") or "", t.get("Prospectus"))  # fmt: skip
    return out


def movements(tp: dict, codes: list[str], min_pp: float = MOVE_MIN_PP) -> dict[str, list[dict]]:
    """{code: [{investor, role, prev, curr, change}]} sorted by |change|, >= min_pp only."""
    want, out = set(codes), {c: [] for c in codes}
    for m in tp.get("movements") or []:
        code = m.get("company")
        if code in want and m.get("change") is not None and abs(m["change"]) >= min_pp:
            role = m.get("controllerAffiliate")
            out[code].append(
                {
                    "investor": m.get("investor"),
                    "role": "Pengendali" if role == "CONTROLLER" else "Afiliasi" if role else "",
                    "prev": m.get("prevPct"),
                    "curr": m.get("currPct"),
                    "change": m["change"],
                }
            )
    for code in out:
        out[code].sort(key=lambda x: -abs(x["change"]))
    return out


def movement_window(tp: dict) -> tuple[str | None, str | None]:
    w = tp.get("movement_window") or {}
    return w.get("start"), w.get("end")

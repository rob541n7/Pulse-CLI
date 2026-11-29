"""IHSG ex-HSC benchmark.

HSC stocks carry a large index weight (~26% in Sep 2026) while their prices are
driven by a handful of holders, so relative strength vs plain IHSG is distorted.

Method: take the official IHSG daily return and strip out the HSC contribution

    r_ex = (r_IHSG - w_hsc * r_hsc) / (1 - w_hsc)

The HSC list for that estimate is the one frozen in the first universe snapshot (Oct 2026),
so later additions to the official list do not rewrite history.

with weights as IDX computes IHSG: capped free-float adjusted market cap (cap 9% per
stock, previous close x listed shares x free float BEI), Papan Akselerasi excluded.
w_hsc is HSC's share of that and r_hsc the weighted HSC return.

From 2 Nov 2026 (Peng-00201/BEI.POP/10-2026) the official IHSG itself excludes HSC stocks
(and adjusts at once when a stock enters/leaves HSC), so from then on ex-HSC simply
follows the official IHSG return (chained on returns, like IDX chains its divisor).

Output columns:
    IHSG        official IHSG close (includes HSC up to 30 Oct 2026, excludes it after)
    IHSG_lama   official IHSG including HSC; stops on the last session before 2 Nov 2026
    IHSG_exHSC  Pulse estimate before 2 Nov 2026, official IHSG from then on; the level is
                anchored to the official IHSG on 30 Oct 2026, so it equals IHSG since 2 Nov
    w_hsc       HSC weight inside the old IHSG; NaN once IHSG no longer contains HSC
"""

import numpy as np
import pandas as pd

from pulse.core.idx import DATA_DIR
from pulse.core.idx.hsc import load_hsc
from pulse.core.idx.ownership import OWNERSHIP_FILE, load_ownership
from pulse.core.idx.prices import PriceDownloadError, fetch_panel
from pulse.core.idx.summary import latest_summary
from pulse.utils.logger import get_logger

log = get_logger(__name__)

IHSG_SYMBOL = "^JKSE"
# Penutupan IHSG resmi dari idx.co.id (GetIndexSummary, COMPOSITE) untuk menambal hari yang
# kosong di Yahoo; kolom: date,close
IHSG_OFFICIAL_FILE = DATA_DIR / "idx" / "ihsg_official.csv"
# Konstituen IHSG + rasio free float resmi dari pengumuman evaluasi indeks BEI
# (Peng-00204/BEI.POP/10-2026, lampiran 9); kolom: code,free_float_pct,index_shares
IHSG_CONSTITUENTS_FILE = DATA_DIR / "idx" / "ihsg_constituents.csv"
# Free float yang dibekukan untuk estimasi ex-HSC sebelum 2 Nov 2026 (NaN = Papan Akselerasi)
BENCHMARK_FF_FILE = DATA_DIR / "idx" / "benchmark_ff.csv"
MAX_DAILY_MOVE = 0.35  # batas ARA/ARB; lebih dari ini dianggap data rusak
IHSG_CAP = 0.09  # bobot maksimum per saham di IHSG
NEW_METHOD_FROM = pd.Timestamp("2026-11-02")  # IHSG resmi tanpa HSC (Peng-00201/BEI.POP/10-2026)


def cap_weights(mcap: pd.DataFrame, cap: float | None = IHSG_CAP) -> pd.DataFrame:
    """Row-wise index weights from (free float) market cap, capped and redistributed."""
    m = mcap.fillna(0).clip(lower=0)
    w = m.div(m.sum(axis=1), axis=0).fillna(0)
    if not cap:
        return w
    feasible = ((m > 0).sum(axis=1) * cap) >= 1
    arr, tol = w.to_numpy(copy=True), 1e-12
    for i in np.flatnonzero(feasible.to_numpy()):
        row = arr[i]
        while (row > cap + tol).any():
            excess = (row - cap).clip(min=0).sum()
            row = np.minimum(row, cap)
            free = np.where(row < cap - tol, row, 0)
            row = row + free / free.sum() * excess
        arr[i] = row
    return pd.DataFrame(arr, index=w.index, columns=w.columns)


def ex_hsc_returns(
    ihsg_ret: pd.Series,
    stock_ret: pd.DataFrame,
    mcap_prev: pd.DataFrame,
    hsc: set[str],
    cap: float | None = IHSG_CAP,
    official_from: pd.Timestamp | None = NEW_METHOD_FROM,
) -> tuple[pd.Series, pd.Series]:
    """Return (ex-HSC daily return, HSC weight in IHSG) given aligned inputs.

    mcap_prev: previous-day free float market cap of the IHSG constituents.
    """
    cols = [c for c in stock_ret.columns if c in hsc]
    w = cap_weights(mcap_prev, cap)
    w_hsc = w[cols].sum(axis=1)
    valid_w = w[cols].where(stock_ret[cols].notna())
    r_hsc = (stock_ret[cols] * w[cols]).sum(axis=1) / valid_w.sum(axis=1)
    r_ex = (ihsg_ret - w_hsc * r_hsc.fillna(0)) / (1 - w_hsc)
    if official_from is not None:
        r_ex = r_ex.where(r_ex.index < official_from, ihsg_ret)
    return r_ex, w_hsc


def estimate_hsc() -> tuple[str, frozenset[str]]:
    """HSC list behind the pre-Nov-2026 ex-HSC estimate: frozen snapshot list, else current."""
    from pulse.core.idx.universe import history_hsc

    return history_hsc() or load_hsc()


def official_ihsg() -> pd.Series:
    if not IHSG_OFFICIAL_FILE.exists():
        return pd.Series(dtype=float)
    df = pd.read_csv(IHSG_OFFICIAL_FILE, parse_dates=["date"])
    return df.set_index("date")["close"].astype(float)


def free_float() -> pd.Series:
    """Free float fraction per code; NaN for Papan Akselerasi (not in IHSG).

    Frozen table (data/idx/benchmark_ff.csv) when present, so the historical ex-HSC
    estimate is identical on every install and never moves with newer ownership data.
    Otherwise: official IHSG ratio from the index evaluation, else BEI, else KSEI free
    float from the pre-November ownership file.
    """
    if BENCHMARK_FF_FILE.exists():
        return pd.read_csv(BENCHMARK_FF_FILE).set_index("code")["ff"]
    own = (pd.read_csv(OWNERSHIP_FILE) if OWNERSHIP_FILE.exists() else load_ownership()).set_index(
        "code"
    )
    ff = own["ff_bei"].fillna(own["ff_ksei"]) / 100
    if IHSG_CONSTITUENTS_FILE.exists():
        official = pd.read_csv(IHSG_CONSTITUENTS_FILE).set_index("code")["free_float_pct"] / 100
        ff = official.combine_first(ff)
    return ff.where(own["board"].reindex(ff.index) != "Akselerasi")


def build_ihsg_ex_hsc(start: str = "2023-01-01", refresh: bool = False) -> pd.DataFrame:
    """DataFrame with columns IHSG, IHSG_lama, IHSG_exHSC, w_hsc (index = trading date)."""
    summary = latest_summary()
    if summary is None:
        raise FileNotFoundError(
            "Butuh file Ringkasan Saham di data/idx/ untuk jumlah saham tercatat"
        )
    shares = summary.set_index("code")["listed_shares"]
    _, hsc = estimate_hsc()

    panel = fetch_panel(
        shares.index.tolist() + [IHSG_SYMBOL], start=start, name="all_stocks", refresh=refresh
    )
    close = panel["close"]
    ihsg = official_ihsg().combine_first(close.pop(IHSG_SYMBOL))
    ihsg = ihsg[ihsg.index <= summary.date.iloc[0]].dropna()  # tanpa sesi berjalan
    if ihsg.empty:
        raise PriceDownloadError("Data IHSG (^JKSE) kosong dari Yahoo. Coba lagi 15-60 menit lagi.")
    close = close.reindex(ihsg.index).ffill(limit=5)
    ret = close.pct_change(fill_method=None).clip(-MAX_DAILY_MOVE, MAX_DAILY_MOVE)
    known = free_float()
    ff = known.reindex(close.columns).fillna(known.median())  # emiten baru: median
    ff[ff.index.isin(known.index[known.isna()])] = 0  # Papan Akselerasi tidak masuk IHSG
    mcap_prev = close.shift(1) * shares.reindex(close.columns) * ff

    r_ex, w_hsc = ex_hsc_returns(ihsg.pct_change(), ret, mcap_prev, hsc)
    old = ihsg.index < NEW_METHOD_FROM
    # Bobot daftar HSC resmi terkini di IHSG lama, pada sesi terakhir sebelum IHSG baru
    now_as_of, now = load_hsc()
    last_old = ihsg.index[old][-1:]
    w_now = cap_weights(mcap_prev.loc[last_old])[[c for c in ret.columns if c in now]].sum(axis=1)
    out = pd.DataFrame(
        {
            "IHSG": ihsg,
            "IHSG_lama": ihsg.where(old),
            "IHSG_exHSC": chain_level((1 + r_ex.fillna(0)).cumprod(), ihsg),
            "w_hsc": w_hsc.where(old),
        }
    )
    out.attrs["hsc_weight_now"] = {
        "weight": float(w_now.iloc[0]) if len(w_now) else None,
        "date": str(last_old[0].date()) if len(last_old) else None,
        "count": len(now),
        "as_of": now_as_of,
    }
    return out


def chain_level(growth: pd.Series, ihsg: pd.Series) -> pd.Series:
    """Scale a cumulative ex-HSC growth path so it meets the official IHSG level.

    Anchored on the last session before the new IHSG (like IDX keeps the index level
    continuous when the constituents change): from 2 Nov 2026 the level then equals the
    official IHSG exactly. Ratios (MA50 filter, RS, returns) are unaffected.
    """
    pre = growth.index[growth.index < NEW_METHOD_FROM]
    anchor = pre[-1] if len(pre) else growth.index[-1]
    return growth * (ihsg.loc[anchor] / growth.loc[anchor])


def hsc_weight_last(bench: pd.DataFrame) -> tuple[float | None, str | None]:
    """Weight of the current official HSC list inside the old IHSG (last pre-Nov session).

    Falls back to the weight of the frozen list behind the ex-HSC estimate.
    """
    now = bench.attrs.get("hsc_weight_now") or {}
    if now.get("weight") is not None:
        return now["weight"], now["date"]
    w = bench["w_hsc"].dropna()
    return (float(w.iloc[-1]), str(w.index[-1].date())) if len(w) else (None, None)


def performance_table(bench: pd.DataFrame, cols=("IHSG_exHSC",)) -> pd.DataFrame:
    """Returns (%) over standard lookbacks, default IHSG ex-HSC (= IHSG resmi baru sejak 2 Nov)."""
    s = bench[list(cols)]
    last = s.iloc[-1]
    ytd_base = s[s.index.year == s.index[-1].year].iloc[0]
    periods = {"1 minggu": 5, "1 bulan": 21, "3 bulan": 63, "6 bulan": 126, "1 tahun": 250}
    cols = {k: (last / s.iloc[-1 - n] - 1) * 100 for k, n in periods.items() if len(s) > n}
    cols["YTD"] = (last / ytd_base - 1) * 100
    return pd.DataFrame(cols)


def format_benchmark(bench: pd.DataFrame) -> str:
    perf = performance_table(bench)
    hsc_as_of, hsc = load_hsc()
    w, w_date = hsc_weight_last(bench)
    lines = [
        f"IHSG ex-HSC (data s/d {bench.index[-1].date()})",
        f"Sebelum {NEW_METHOD_FROM.date()}: ex-HSC = estimasi Pulse; sejak itu = IHSG resmi "
        "(IDX tidak lagi menghitung IHSG dengan HSC)",
        f"Bobot {len(hsc)} saham HSC di IHSG lama: "
        + (f"{w:.1%} per {w_date}" if w is not None else "-")
        + f" (free float, cap 9%; daftar HSC {hsc_as_of})",
        "",
        f"{'Periode':<10} {'ex-HSC':>9}",
    ]
    for p in perf.columns:
        lines.append(f"{p:<10} {perf.at['IHSG_exHSC', p]:>+8.2f}%")
    lines.append(
        f"\nIHSG ex-HSC: {bench.IHSG_exHSC.iloc[-1]:,.2f} | "
        f"MA50: {bench.IHSG_exHSC.rolling(50).mean().iloc[-1]:,.2f}"
    )
    return "\n".join(lines)

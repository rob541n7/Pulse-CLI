/*
 * Pulse - IDX fundamentals & disclosures extractor (runs inside a normal browser tab).
 *
 * idx.co.id blocks non-browser clients, so this script runs in YOUR browser on an
 * idx.co.id page, reads the same JSON/XBRL the website itself uses, and saves one JSON
 * file. One run covers everything the daily update needs: fundamentals, announcements,
 * the daily Ringkasan Saham, the official IHSG close and the official HSC page.
 * `python -m pulse.core.idx daily` picks the file up from your Downloads folder.
 *
 * Run the same script on a https://transparency.idx.co.id tab as well: there
 * `await pulseIdx.run()` saves pulse_tp_YYYYMMDD.json with the official OJK-SRO
 * disclosure data (free float, holders >=1% with controller status, monthly ownership
 * changes, UMA, special notation, suspensions). The browser blocks reading that site
 * from an idx.co.id tab, hence the second tab.
 *
 * Usage (Chrome):
 *   1. Open https://www.idx.co.id/id/perusahaan-tercatat/laporan-keuangan-dan-tahunan/
 *   2. F12 -> Console, paste this whole file, Enter
 *   3. Run:  await pulseIdx.run()          // universe tickers below, saves pulse_idx_YYYYMMDD.json
 *      or:   await pulseIdx.run(["BBCA", "ASII"])
 *   4. Move the downloaded file to Pulse-CLI/data/fundamentals/ and run update_dashboard.bat
 *
 * Requests are sequential with a pause between them to stay polite to idx.co.id.
 * Progress is kept in localStorage: if the page reloads, paste the script again and re-run
 * `await pulseIdx.run()`; finished tickers are skipped.
 */
(() => {
  const DELAY_MS = 400;
  const INSTANT = [
    "Assets", "Liabilities", "Equity", "EquityAttributableToEquityOwnersOfParentEntity",
    "CurrentAssets", "CurrentLiabilities", "CashAndCashEquivalents", "ShortTermBankLoans", "LongTermBankLoans",
  ];
  const DURATION = [
    "SalesAndRevenue", "InterestIncome", "GrossProfit", "ProfitLossBeforeIncomeTax", "ProfitLoss",
    "ProfitLossAttributableToParentEntity", "NetCashFlowsReceivedFromUsedInOperatingActivities",
    "BasicEarningsLossPerShareFromContinuingOperations",
  ];
  const DEI = {
    currency: "DescriptionOfPresentationCurrency", end: "CurrentPeriodEndDate", type: "TypeOfReportOnFinancialStatements",
    sector: "Sector", subsector: "Subsector", industry: "Industry", opinion: "TypeOfAuditorsOpinion",
  };
  // Pengumuman penting (sisanya laporan rutin = noise)
  const EVENTS = [
    ["dividen", /dividen/i],
    ["rups", /rapat umum|rups/i],
    ["buyback", /pembelian kembali|buy ?back/i],
    ["rights_issue", /hmetd|right|penambahan modal|private placement|pmthmetd/i],
    ["transaksi_material", /transaksi material|akuisisi|pengambilalihan|penggabungan|merger|divestasi|penjualan dan pengalihan saham/i],
    ["afiliasi", /transaksi afiliasi|benturan kepentingan/i],
    ["kepemilikan", /perubahan kepemilikan|kepemilikan saham|pengendali/i],
    ["tender_offer", /penawaran tender|tender offer/i],
    ["penjelasan_bursa", /permintaan penjelasan|pemberitaan media|volatilitas|unusual/i],
    ["suspensi", /suspensi|penghentian sementara/i],
    ["stock_split", /pemecahan|stock split|penggabungan nilai nominal/i],
    ["laporan_keuangan", /penyampaian laporan keuangan/i],
  ];
  const NOISE = /registrasi pemegang efek|aktivitas eksplorasi|rencana penyampaian|laporan tahunan|keberlanjutan|esg|public expose|kurs konversi|pengalihan kembali saham/i;
  const DEFAULT_TICKERS = [
    "BBCA", "BBRI", "BMRI", "ASII", "TLKM", "BBNI", "TPIA", "UNTR", "ICBP", "AADI", "ADRO", "EMAS", "BRPT", "ANTM",
    "INDF", "UNVR", "BUMI", "MDKA", "ISAT", "AMRT", "BRMS", "CUAN", "MBMA", "IMPC", "PGAS", "INCO", "CPIN", "PTBA",
    "KLBF", "TAPG", "GGRM", "INKP", "CMRY", "EXCL", "MEDC", "GOTO", "ITMG", "ENRG", "AKRA", "PTRO", "TINS", "TOWR",
    "INTP", "MIKA", "JSMR", "AALI", "MAPA", "EMTK", "JPFA", "PWON", "BBTN", "MGLV", "BNBR", "SINI", "BFIN", "PACK",
    "BUKA", "DEWA", "LSIP", "SMGR", "RAJA", "BUVA", "SCMA", "HRUM", "ESSA", "BSDE", "INDY", "CTRA", "ERAA", "PKPK",
  ];

  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

  async function getJSON(url) {
    for (let attempt = 0; attempt < 3; attempt++) {
      const res = await fetch(url);
      const text = await res.text();
      if (text.startsWith("{") || text.startsWith("[")) return JSON.parse(text);
      await sleep(1500 * (attempt + 1)); // 503 sesaat -> tunggu lalu ulang
    }
    throw new Error("Bukan JSON: " + url);
  }

  async function unzip(buf) {
    const dv = new DataView(buf), files = {};
    let eocd = buf.byteLength - 22;
    while (eocd >= 0 && dv.getUint32(eocd, true) !== 0x06054b50) eocd--;
    const n = dv.getUint16(eocd + 10, true);
    let p = dv.getUint32(eocd + 16, true);
    for (let i = 0; i < n; i++) {
      const method = dv.getUint16(p + 10, true), csize = dv.getUint32(p + 20, true);
      const nlen = dv.getUint16(p + 28, true), elen = dv.getUint16(p + 30, true), clen = dv.getUint16(p + 32, true);
      const lho = dv.getUint32(p + 42, true);
      const name = new TextDecoder().decode(new Uint8Array(buf, p + 46, nlen));
      const start = lho + 30 + dv.getUint16(lho + 26, true) + dv.getUint16(lho + 28, true);
      const data = new Uint8Array(buf, start, csize);
      files[name] = method === 0 ? new TextDecoder().decode(data)
        : await new Response(new Blob([data]).stream().pipeThrough(new DecompressionStream("deflate-raw"))).text();
      p += 46 + nlen + elen + clen;
    }
    return files;
  }

  async function loadReport(code, year, period) {
    const url = `/primary/ListedCompany/GetFinancialReport?indexFrom=1&pageSize=12&year=${year}&reportType=rdf` +
      `&EmitenType=s&periode=${period}&kodeEmiten=${code}&SortColumn=KodeEmiten&SortOrder=asc`;
    const r = await getJSON(url);
    const att = r.Results?.[0]?.Attachments?.find((a) => a.File_Name === "instance.zip");
    if (!att) return null;
    await sleep(DELAY_MS);
    const files = await unzip(await (await fetch(encodeURI(att.File_Path))).arrayBuffer());
    const xml = files[Object.keys(files).find((f) => f.endsWith(".xbrl"))];
    const doc = new DOMParser().parseFromString(xml, "application/xml");
    const facts = {};
    for (const el of doc.documentElement.children) {
      const ctx = el.getAttribute("contextRef");
      const tag = el.tagName.split(":").pop();
      if (ctx) facts[tag + "@" + ctx] = el.textContent.trim();
    }
    const num = (tag, ctx) => {
      const v = facts[tag + "@" + ctx];
      return v === undefined || v === "" || isNaN(Number(v)) ? null : Number(v);
    };
    const pick = (tags, ctx) => Object.fromEntries(tags.map((t) => [t, num(t, ctx)]));
    const dei = Object.fromEntries(Object.entries(DEI).map(([k, t]) => [k, facts[t + "@CurrentYearInstant"] || null]));
    return {
      year, period: period.toUpperCase(), modified: att.File_Modified, ...dei,
      instant: pick(INSTANT, "CurrentYearInstant"),
      current: pick(DURATION, "CurrentYearDuration"),
      prior: pick(DURATION, "PriorYearDuration"),
    };
  }

  async function latestReport(code, year) {
    for (const [y, p] of [[year, "tw3"], [year, "tw2"], [year, "tw1"], [year - 1, "audit"], [year - 1, "tw3"]]) {
      const r = await loadReport(code, y, p);
      await sleep(DELAY_MS);
      if (r) return r;
    }
    return null;
  }

  async function fundamentals(code, year = new Date().getFullYear()) {
    const latest = await latestReport(code, year);
    if (!latest) return { code, error: "laporan tidak ditemukan" };
    // Laporan tahunan terakhir untuk TTM = FY + YTD berjalan - YTD tahun lalu
    const fy = latest.period === "AUDIT" ? null : await loadReport(code, latest.year - 1, "audit");
    return { code, latest, fy: fy && { year: fy.year, current: fy.current, instant: fy.instant, currency: fy.currency } };
  }

  async function announcements(code, since) {
    const r = await getJSON(`/primary/ListedCompany/GetAnnouncement?kodeEmiten=${code}&emitenType=*&indexFrom=0` +
      `&pageSize=100&dateFrom=${since}&dateTo=&lang=id&keyword=`);
    const out = [];
    for (const x of r.Replies || []) {
      const title = (x.pengumuman.JudulPengumuman || "").trim();
      if (NOISE.test(title)) continue;
      const cat = EVENTS.find(([, re]) => re.test(title));
      if (!cat) continue;
      const pdf = (x.attachments || []).find((a) => !a.IsAttachment) || x.attachments?.[0];
      out.push({ date: x.pengumuman.TglPengumuman.slice(0, 10), category: cat[0], title,
                 url: pdf?.FullSavePath || null });
    }
    return out;
  }

  // Data pasar harian: Ringkasan Saham, penutupan IHSG resmi dan halaman HSC resmi.
  async function market(days = 10) {
    const out = { summaries: {}, ihsg: {}, hsc: [] };
    for (let i = 0; i < days; i++) {
      const d = new Date(Date.now() + 7 * 36e5 - i * 864e5); // WIB
      if ([0, 6].includes(d.getUTCDay())) continue;
      const ymd = d.toISOString().slice(0, 10).replaceAll("-", "");
      const idx = await getJSON(`/primary/TradingSummary/GetIndexSummary?length=100&start=0&date=${ymd}`);
      const comp = (idx.data || []).find((x) => x.IndexCode === "COMPOSITE");
      await sleep(DELAY_MS);
      if (!comp) continue; // libur atau data hari ini belum terbit
      out.ihsg[comp.Date.slice(0, 10)] = comp.Close;
      const s = await getJSON(`/primary/TradingSummary/GetStockSummary?length=9999&start=0&date=${ymd}`);
      if (s.data?.length) out.summaries[ymd] = s.data;
      await sleep(DELAY_MS);
    }
    try {
      const html = await (await fetch("/id/perusahaan-tercatat/kepemilikan-saham-terkonsentrasi-tinggi/")).text();
      const src = html.match(/window\.__NUXT__=([\s\S]*?);?<\/script>/)[1];
      const nuxt = (0, eval)("(" + src + ")");
      const table = Object.values(nuxt.fetch || {}).find((v) => Array.isArray(v?.tableData))?.tableData || [];
      out.hsc = table.map((r) => ({ description: r.Description, date: r.ListingDate, url: r.Prospectus }));
    } catch (e) {
      out.hsc_error = String(e);
    }
    return out;
  }

  // transparency.idx.co.id (OJK-SRO): data keterbukaan resmi, dijalankan di tab situs itu.
  async function transparency(onProgress = console.log) {
    const j = async (u) => (await getJSON(u)).data;
    const pages = async (u, label, max = 1e9) => {
      let out = [], off = 0, total = 1, extra = null;
      while (off < total && off < max) {
        const d = await j(`${u}${u.includes("?") ? "&" : "?"}limit=200&offset=${off}`);
        total = d.total; out = out.concat(d.items || []); extra = extra || d; off += 200;
        onProgress(`${label} ${Math.min(off, total)}/${total}`);
        if (!(d.items || []).length) break;
        await sleep(150);
      }
      return [out, extra];
    };
    const out = { source: "transparency.idx.co.id (OJK-SRO)", generated: new Date().toISOString() };
    out.freshness = await j("/api/public/data-freshness");
    [out.companies] = await pages("/api/public/companies?language=en-us", "emiten");
    out.free_floats = (await j("/api/public/free-floats")).items;
    const [inv, invMeta] = await pages("/api/public/investors", "pemegang >=1%");
    out.investors = inv; out.investor_dates = invMeta?.dates;
    const [mov, movMeta] = await pages("/api/public/ownership-movements?sort=change&order=desc", "perubahan kepemilikan");
    out.movements = mov; out.movement_window = { start: movMeta?.startDate, end: movMeta?.endDate };
    out.uma = (await getJSON("/api/public/unusual-market-activity")).Results;
    out.notation = (await getJSON("/api/public/special-notation")).Results;
    out.monitoring = (await getJSON("/api/public/special-monitoring-board")).Results;
    [out.suspensions] = await pages("/api/v1/public/trading-suspensions", "suspensi", 600);
    out.inspections = (await getJSON(`/api/public/transaction-inspections?year=${new Date().getFullYear()}&lang=id&start=0&length=9999`)).items;
    return out;
  }

  // Progres disimpan di localStorage per hari: kalau halaman reload, jalankan lagi dan proses lanjut.
  const storageKey = () => `pulse_idx_${new Date().toISOString().slice(0, 10).replaceAll("-", "")}`;

  async function collect(codes = DEFAULT_TICKERS, { days = 90, onProgress = console.log } = {}) {
    const since = new Date(Date.now() - days * 864e5).toISOString().slice(0, 10).replaceAll("-", "");
    let result = null;
    try { result = JSON.parse(localStorage.getItem(storageKey())); } catch (e) { /* abaikan */ }
    result = result || { source: "idx.co.id (XBRL instance & pengumuman)", since, fundamentals: {}, announcements: {} };
    for (const [i, code] of codes.entries()) {
      if (result.fundamentals[code] && !result.fundamentals[code].error && result.announcements[code]) continue;
      try {
        result.fundamentals[code] = await fundamentals(code);
        result.announcements[code] = await announcements(code, result.since);
      } catch (e) {
        result.fundamentals[code] = { code, error: String(e) };
      }
      try { localStorage.setItem(storageKey(), JSON.stringify(result)); } catch (e) { /* kuota penuh: lanjut tanpa simpan */ }
      onProgress(`${i + 1}/${codes.length} ${code}`);
      await sleep(DELAY_MS);
    }
    result.generated = new Date().toISOString();
    return result;
  }

  async function run(codes = DEFAULT_TICKERS, opts = {}) {
    const ymd = new Date().toISOString().slice(0, 10).replaceAll("-", "");
    const save = (data, name) => {
      const a = document.createElement("a");
      a.href = URL.createObjectURL(new Blob([JSON.stringify(data)], { type: "application/json" }));
      a.download = name;
      a.click();
    };
    if (location.hostname === "transparency.idx.co.id") {
      const tp = await transparency(opts.onProgress);
      save(tp, `pulse_tp_${ymd}.json`);
      return `Tersimpan: pulse_tp_${ymd}.json (${tp.companies.length} emiten, ${tp.investors.length} pemegang >=1%)`;
    }
    const data = await collect(codes, opts);
    (opts.onProgress || console.log)("data pasar (Ringkasan Saham, IHSG, HSC)");
    data.market = await market(opts.marketDays);
    const name = `pulse_idx_${ymd}.json`;
    save(data, name);
    try { localStorage.removeItem(storageKey()); } catch (e) { /* abaikan */ }
    return `Tersimpan: ${name} (${codes.length} saham)`;
  }

  window.pulseIdx = { collect, run, market, transparency, fundamentals, announcements, DEFAULT_TICKERS };
  return "pulseIdx siap. Jalankan: await pulseIdx.run()";
})();

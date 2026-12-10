"use strict";
const $ = id => document.getElementById(id);
let history = [], refreshMs = 1000, show = {};
const deviceHist = { storage: {}, gpu: {} };  // per-device series for rotating cards
let coreHist = [], cpuTempHist = [];
const rotateIdx = count => count > 1 ? Math.floor(Date.now() / 5000) % count : 0;

const fmtBytes = b => {
  if (b == null) return "–";
  const u = ["B", "KB", "MB", "GB", "TB", "PB"]; let i = 0;
  while (b >= 1024 && i < u.length - 1) { b /= 1024; i++; }
  return (b >= 100 ? b.toFixed(0) : b.toFixed(1)) + " " + u[i];
};
const fmtRate = bps => {  // bytes/s -> Mbps 主表示
  const mbps = bps * 8 / 1e6;
  const v = mbps >= 100 ? mbps.toFixed(0) : mbps >= 10 ? mbps.toFixed(1) : mbps.toFixed(2);
  return `${v}<small> Mbps</small>`;
};
const fmtUptime = s => {
  const d = Math.floor(s / 86400), h = Math.floor(s % 86400 / 3600), m = Math.floor(s % 3600 / 60);
  return "稼働 " + (d ? `${d}日 ` : "") + `${h}時間${String(m).padStart(2, "0")}分`;
};
const colorFor = p => p >= 90 ? "var(--red)" : p >= 75 ? "var(--amber)" : "var(--green)";
const barClass = p => p >= 90 ? "crit" : p >= 75 ? "warn" : "";

function setRing(id, pct) {
  const el = $(id);
  if (pct == null) { el.style.strokeDashoffset = 326.7; return; }
  el.style.strokeDashoffset = 326.7 * (1 - Math.min(pct, 100) / 100);
  el.style.stroke = colorFor(pct);
}
function setBig(id, pct) {
  $(id).innerHTML = pct == null ? "–" : `${Math.round(pct)}<small>%</small>`;
}

function drawSpark(canvas, series) {
  // series: [{data:[v|null...], color, fill}]  0-100固定 or 自動スケール
  if (!canvas || canvas.offsetParent === null && canvas.clientWidth === 0) return;
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth, h = canvas.clientHeight;
  if (!w || !h) return;
  if (canvas.width !== w * dpr) { canvas.width = w * dpr; canvas.height = h * dpr; }
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);
  const fixed = series[0].fixedMax;
  let max = fixed || 0;
  if (!fixed) for (const s of series) for (const v of s.data) if (v != null) max = Math.max(max, v);
  max = max * 1.15 || 1;
  // gridlines
  ctx.strokeStyle = "rgba(139,150,165,.18)"; ctx.lineWidth = 1;
  for (const f of [0.25, 0.5, 0.75]) {
    ctx.beginPath(); ctx.moveTo(0, h * f); ctx.lineTo(w, h * f); ctx.stroke();
  }
  for (const s of series) {
    const n = s.data.length; if (n < 2) continue;
    const X = i => w * i / (299);              // 5分=300点で右詰め
    const off = 300 - n;
    const Y = v => h - 2 - (h - 6) * Math.min(v / max, 1);
    if (s.fill) {
      ctx.beginPath();
      let started = false;
      s.data.forEach((v, i) => {
        if (v == null) return;
        const x = X(off + i), y = Y(v);
        if (!started) { ctx.moveTo(x, h); ctx.lineTo(x, y); started = true; }
        else ctx.lineTo(x, y);
      });
      ctx.lineTo(X(299), h); ctx.closePath();
      ctx.fillStyle = s.fill; ctx.fill();
    }
    ctx.beginPath(); ctx.strokeStyle = s.color; ctx.lineWidth = Math.max(1.6, h / 28);
    ctx.lineJoin = "round";
    let started = false;
    s.data.forEach((v, i) => {
      if (v == null) { started = false; return; }
      const x = X(off + i), y = Y(v);
      if (!started) { ctx.moveTo(x, y); started = true; } else ctx.lineTo(x, y);
    });
    ctx.stroke();
  }
}

const hist = key => history.map(p => p[key]);

let coreCells = [];
function renderCores(cores) {
  const box = $("cores");
  if (coreCells.length !== cores.length) {
    box.innerHTML = cores.map((_, i) =>
      `<div class="core"><canvas></canvas>` +
      `<span class="core-label">#${i} <b></b></span></div>`).join("");
    coreCells = [...box.children].map(el => ({
      canvas: el.querySelector("canvas"), label: el.querySelector("b"),
    }));
  }
  if (!cores.length) return;
  // コア数とカードの縦横比から列数を自動決定 (Windowsタスクマネージャー風)
  const aspect = (box.clientWidth || 4) / (box.clientHeight || 3);
  const cols = Math.max(1, Math.min(cores.length,
    Math.round(Math.sqrt(cores.length * aspect))));
  const rows = Math.ceil(cores.length / cols);
  box.style.gridTemplateColumns = `repeat(${cols}, 1fr)`;
  box.style.gridTemplateRows = `repeat(${rows}, 1fr)`;
  cores.forEach((v, i) => {
    coreCells[i].label.textContent = `${Math.round(v)}%`;
    drawSpark(coreCells[i].canvas, [{
      data: coreHist[i] || [v],
      color: v >= 90 ? "#ff5c5c" : v >= 70 ? "#ffb340" : "#4cc2ff",
      fill: v >= 90 ? "rgba(255,92,92,.25)" : v >= 70 ? "rgba(255,179,64,.25)"
                    : "rgba(76,194,255,.25)",
      fixedMax: 100,
    }]);
  });
}

function render(d) {
  document.body.classList.remove("offline");
  $("dot").classList.remove("bad");
  if (d.config) {
    $("title").textContent = d.config.title || "ENOKIOSK";
    refreshMs = d.config.refresh_ms || 1000;
    show = d.config.show || {};
  }
  $("hostname").textContent = d.hostname;
  if (d.system) $("system").textContent =
    [d.system.host, d.system.os, d.system.kernel && "kernel " + d.system.kernel]
      .filter(Boolean).join(" · ");
  $("uptime").textContent = fmtUptime(d.uptime);
  $("clock").textContent = new Date().toLocaleTimeString("ja-JP", { hour: "2-digit", minute: "2-digit" });

  // CPU
  const c = d.cpu;
  setBig("cpu-usage", c.usage); setRing("ring-cpu", c.usage);
  $("cpu-cores").textContent = c.cores_physical && c.cores_physical !== c.core_count
    ? `${c.cores_physical}C / ${c.core_count}T` : `${c.core_count} コア`;
  $("cpu-name").textContent = c.name;
  $("cpu-detail").innerHTML =
    (c.freq_mhz ? `<b>${(c.freq_mhz / 1000).toFixed(2)} GHz</b>` +
      (c.freq_max_mhz && c.freq_max_mhz !== c.freq_mhz ? ` (最大 ${(c.freq_max_mhz / 1000).toFixed(2)})` : "") + "　" : "") +
    `load <b>${c.load.map(x => x.toFixed(2)).join(" / ")}</b>`;
  $("load").textContent = "load " + c.load.map(x => x.toFixed(2)).join(" / ");
  renderCores(show.cores === false ? [] : c.cores);

  // Memory
  const m = d.memory;
  setBig("mem-usage", m.usage); setRing("ring-memory", m.usage);
  $("mem-sub").textContent = fmtBytes(m.total);
  $("mem-name").textContent = `${fmtBytes(m.used)} / ${fmtBytes(m.total)}`;
  $("mem-detail").innerHTML =
    `空き <b>${fmtBytes(m.available)}</b>　キャッシュ <b>${fmtBytes(m.cached)}</b>` +
    (m.swap_total ? `　swap <b>${Math.round(m.swap_usage)}%</b>` : "");

  // Storage (hero = 5秒ごとにマウントを切り替え)
  const stIdx = rotateIdx(d.storage.length);
  const st = d.storage[stIdx];
  if (st) {
    setBig("storage-usage", st.usage); setRing("ring-storage", st.usage);
    $("storage-sub").textContent = st.mount +
      (d.storage.length > 1 ? `　${stIdx + 1}/${d.storage.length}` : "");
    $("storage-name").textContent = `${fmtBytes(st.used)} / ${fmtBytes(st.total)}`;
    $("storage-detail").innerHTML = `空き <b>${fmtBytes(st.free)}</b>　${st.device} (${st.fstype})`;
  }
  $("storage-list").innerHTML = d.storage.map(s =>
    `<div class="row"><div class="row-top"><span class="k">${s.mount}</span>` +
    `<span class="v"><b>${Math.round(s.usage)}%</b>　${fmtBytes(s.used)} / ${fmtBytes(s.total)}</span></div>` +
    `<div class="bar"><div class="fill ${barClass(s.usage)}" style="width:${s.usage}%"></div></div></div>`).join("");

  // GPU (右下、5秒ごとに切り替え、使用率とVRAM使用率を同時表示)
  const gpus = d.gpus || [];
  document.body.classList.toggle("no-gpu", show.gpu === false || gpus.length === 0);
  const gIdx = rotateIdx(gpus.length);
  const g = gpus[gIdx];
  if (g) {
    $("gpu-sub").textContent = gpus.length > 1 ? `${gIdx + 1}/${gpus.length} 基` : g.vendor;
    $("gpu-name").textContent = g.name;
    const setMeter = (valId, barId, pct) => {
      $(valId).textContent = pct == null ? "–%" : `${Math.round(pct)}%`;
      const bar = $(barId);
      bar.style.width = (pct ?? 0) + "%";
      bar.className = "fill" + (barId.includes("vram") ? " vram" : "") +
        (pct >= 90 ? " crit" : pct >= 75 ? " warn" : "");
    };
    setMeter("gpu-usage", "gpu-usage-bar", g.usage);
    setMeter("gpu-vram", "gpu-vram-bar", g.vram_usage);
    const parts = [];
    if (g.vram_total) parts.push(`VRAM <b>${fmtBytes(g.vram_used)} / ${fmtBytes(g.vram_total)}</b>` +
      (g.vram_usage != null ? ` (${Math.round(g.vram_usage)}%)` : ""));
    if (g.temp != null) parts.push(`<b>${Math.round(g.temp)}°C</b>`);
    if (g.power_w != null) parts.push(`<b>${Math.round(g.power_w)} W</b>` +
      (g.power_limit_w ? ` / ${Math.round(g.power_limit_w)} W` : ""));
    if (g.fan_percent != null) parts.push(`ファン <b>${Math.round(g.fan_percent)}%</b>`);
    if (g.clock_mhz) parts.push(`${Math.round(g.clock_mhz)} MHz`);
    $("gpu-detail").innerHTML = parts.join(" ") || "詳細情報なし";
  }

  // Network
  const n = d.network;
  $("net-down").innerHTML = fmtRate(n.down_rate);
  $("net-up").innerHTML = fmtRate(n.up_rate);
  const active = n.interfaces.filter(i => i.state === "up");
  $("net-iface").textContent = active.map(i => i.name + (i.speed_mbps ? ` ${i.speed_mbps >= 1000 ? (i.speed_mbps / 1000) + "G" : i.speed_mbps + "M"}` : "")).join(" · ");
  $("net-detail").innerHTML = n.interfaces.map(i =>
    `${i.name}: ↓${fmtBytes(i.rx_total)} ↑${fmtBytes(i.tx_total)}`).join("　");

  // CPU temperature (右上の丸)
  const ct = d.cpu_temperature;
  if (ct) {
    $("cputemp-value").innerHTML = `${Math.round(ct.celsius)}<small>°C</small>`;
    const ring = $("ring-cputemp");
    ring.style.strokeDashoffset = 326.7 * (1 - Math.min(ct.celsius, 100) / 100);
    ring.style.stroke = ct.celsius >= 90 ? "var(--red)"
      : ct.celsius >= 75 ? "var(--amber)" : "var(--green)";
    $("cputemp-name").textContent = ct.label;
    $("cputemp-detail").innerHTML =
      ct.celsius >= 90 ? "高温です" : ct.celsius >= 75 ? "やや高温" : "正常範囲";
  }

  // Graphs (過去5分)
  drawSpark($("spark-cpu"), [{ data: hist("cpu"), color: "#4cc2ff", fill: "rgba(76,194,255,.16)", fixedMax: 100 }]);
  drawSpark($("spark-memory"), [{ data: hist("memory"), color: "#3ddc84", fill: "rgba(61,220,132,.16)", fixedMax: 100 }]);
  drawSpark($("spark-storage"), [{ data: (st && deviceHist.storage[st.mount]) || hist("storage"), color: "#ffb340", fill: "rgba(255,179,64,.16)", fixedMax: 100 }]);
  drawSpark($("spark-cputemp"), [{ data: cpuTempHist, color: "#3ddc84", fill: "rgba(61,220,132,.16)", fixedMax: 100 }]);
  drawSpark($("spark-gpu"), [{ data: (g && deviceHist.gpu[g.name]) || hist("gpu"), color: "#ff7ab6", fill: "rgba(255,122,182,.16)", fixedMax: 100 }]);
  drawSpark($("spark-net"), [
    { data: hist("down").map(v => v * 8 / 1e6), color: "#4cc2ff", fill: "rgba(76,194,255,.14)" },
    { data: hist("up").map(v => v * 8 / 1e6), color: "#b388ff" },
  ]);
}

async function tick() {
  try {
    const r = await fetch("/api/stats", { cache: "no-store" });
    if (!r.ok) throw new Error(r.status);
    const d = await r.json();
    const gpuUsages = (d.gpus || []).map(g => g.usage).filter(v => v != null);
    history.push({
      t: d.time, cpu: d.cpu.usage, memory: d.memory.usage,
      storage: d.storage.length ? Math.max(...d.storage.map(s => s.usage)) : null,
      gpu: gpuUsages.length ? Math.max(...gpuUsages) : null,
      down: d.network.down_rate, up: d.network.up_rate,
    });
    if (history.length > 300) history = history.slice(-300);
    for (const s of d.storage)
      (deviceHist.storage[s.mount] ??= []).push(s.usage);
    for (const g of d.gpus || [])
      (deviceHist.gpu[g.name] ??= []).push(g.usage ?? g.vram_usage);
    for (const map of [deviceHist.storage, deviceHist.gpu])
      for (const k in map) if (map[k].length > 300) map[k] = map[k].slice(-300);
    d.cpu.cores.forEach((v, i) => (coreHist[i] ??= []).push(v));
    coreHist.forEach(a => { if (a.length > 300) a.splice(0, a.length - 300); });
    if (d.cpu_temperature) {
      cpuTempHist.push(d.cpu_temperature.celsius);
      if (cpuTempHist.length > 300) cpuTempHist = cpuTempHist.slice(-300);
    }
    render(d);
  } catch (e) {
    document.body.classList.add("offline");
    $("dot").classList.add("bad");
  } finally {
    setTimeout(tick, refreshMs);
  }
}

(async () => {
  try {
    const r = await fetch("/api/history", { cache: "no-store" });
    if (r.ok) history = (await r.json()).slice(-300);
  } catch (e) { /* history is optional */ }
  tick();
})();

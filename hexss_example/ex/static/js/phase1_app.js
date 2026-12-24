(() => {
  const $ = (id) => document.getElementById(id);

  const state = {
    datasetId: "easy_case",
    data: null,
    threshold: 150.0,
    polarity: "gt_is_ok",
    filter: "all",
    selectedId: null,
    grayBuf: null,
    xMin: 0,
    xMax: 255,
    cacheBust: Date.now(),
    dragging: false,
    samplePoints: [],
  };

  const canvasOrig = $("canvasOriginal");
  const canvasGray = $("canvasGray");
  const canvasBin = $("canvasBinary");
  const bellCanvas = $("bellCurveCanvas");
  const slider = $("thresholdSlider");

  function isPredOk(val) {
    return state.polarity === "gt_is_ok" ? val >= state.threshold : val <= state.threshold;
  }

  function gaussianPdf(x, mean, std) {
    const s = Math.max(std, 1.0);
    const z = (x - mean) / s;
    return Math.exp(-0.5 * z * z) / (s * Math.sqrt(2 * Math.PI));
  }

  function computeOverlapPct(okStat, ngStat) {
    let area = 0;
    const step = 0.5;
    for (let x = 0; x <= 255; x += step) {
      area += Math.min(gaussianPdf(x, okStat.mean, okStat.std), gaussianPdf(x, ngStat.mean, ngStat.std)) * step;
    }
    return Math.min(100, area * 100);
  }

  function updateDomain(data) {
    const vals = data.samples.map((s) => s.mean_gray);
    const ok = data.stats.ok;
    const ng = data.stats.ng;
    const lo = Math.min(...vals, ok.mean - 3.6 * ok.std, ng.mean - 3.6 * ng.std);
    const hi = Math.max(...vals, ok.mean + 3.6 * ok.std, ng.mean + 3.6 * ng.std);
    state.xMin = Math.max(0, Math.floor((lo - 8) / 10) * 10);
    state.xMax = Math.min(255, Math.ceil((hi + 8) / 10) * 10);
    if (state.xMax - state.xMin < 40) {
      state.xMin = Math.max(0, state.xMin - 20);
      state.xMax = Math.min(255, state.xMax + 20);
    }
    slider.min = String(state.xMin);
    slider.max = String(state.xMax);
  }

  async function loadDataset(dsId, keepSettings = false) {
    const res = await fetch(`/api/datasets/${encodeURIComponent(dsId)}`);
    if (!res.ok) return;
    const data = await res.json();
    state.datasetId = dsId;
    state.data = data;
    updateDomain(data);

    if (!keepSettings) {
      state.threshold = data.suggested_threshold;
      state.polarity = data.suggested_polarity;
    }
    state.threshold = Math.min(state.xMax, Math.max(state.xMin, state.threshold));
    slider.value = String(state.threshold);

    $("datasetTitle").textContent = data.name;
    $("datasetDesc").textContent = data.description;
    $("countOk").textContent = data.stats.ok.count;
    $("countNg").textContent = data.stats.ng.count;
    $("countTotal").textContent = data.samples.length;
    $("statOkMean").textContent = data.stats.ok.mean.toFixed(2);
    $("statOkStd").textContent = data.stats.ok.raw_std.toFixed(2);
    $("statNgMean").textContent = data.stats.ng.mean.toFixed(2);
    $("statNgStd").textContent = data.stats.ng.raw_std.toFixed(2);

    document.querySelectorAll("#datasetTabs .tab-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.dataset === dsId);
    });

    const firstErr = data.samples.find((s) => (isPredOk(s.mean_gray) ? "OK" : "NG") !== s.label);
    const chosen = firstErr || data.samples[0];
    state.selectedId = chosen ? chosen.id : null;
    syncPolarityButtons();
    renderGallery();
    if (chosen) await selectSample(chosen.id, true);
    else refreshLiveViews();
    window.__appShared = { ...(window.__appShared || {}), datasetId: dsId, data, selectedId: state.selectedId, cacheBust: state.cacheBust };
    window.dispatchEvent(new CustomEvent("app:datasetloaded", { detail: window.__appShared }));
  }

  async function selectSample(sampleId, fromExternal = false) {
    if (!state.data) return;
    const sample = state.data.samples.find((s) => s.id === sampleId);
    if (!sample) return;
    state.selectedId = sample.id;

    const img = new Image();
    img.src = `${sample.url}?v=${state.cacheBust}`;
    await new Promise((resolve) => {
      img.onload = resolve;
      img.onerror = resolve;
    });

    const w = canvasOrig.width;
    const h = canvasOrig.height;
    const ctxOrig = canvasOrig.getContext("2d");
    const ctxGray = canvasGray.getContext("2d");
    ctxOrig.clearRect(0, 0, w, h);
    ctxOrig.drawImage(img, 0, 0, w, h);

    const src = ctxOrig.getImageData(0, 0, w, h);
    const grayImg = ctxGray.createImageData(w, h);
    const buf = new Uint8Array(w * h);
    for (let i = 0, p = 0; i < src.data.length; i += 4, p++) {
      const g = Math.round(0.299 * src.data[i] + 0.587 * src.data[i + 1] + 0.114 * src.data[i + 2]);
      buf[p] = g;
      grayImg.data[i] = g;
      grayImg.data[i + 1] = g;
      grayImg.data[i + 2] = g;
      grayImg.data[i + 3] = 255;
    }
    ctxGray.putImageData(grayImg, 0, 0);
    state.grayBuf = buf;

    $("selectedFilename").textContent = sample.filename;
    const truthEl = $("selectedTruthBadge");
    truthEl.textContent = `สถานะจริง: ${sample.label}`;
    truthEl.className = `badge ${sample.label === "OK" ? "ok" : "ng"}`;
    $("selectedMeanVal").textContent = sample.mean_gray.toFixed(2);
    $("selectedStdVal").textContent = sample.std_gray.toFixed(2);

    refreshLiveViews();
    window.__appShared = { ...(window.__appShared || {}), selectedId: sample.id };
    if (!fromExternal) {
      window.dispatchEvent(new CustomEvent("app:sampleselected", { detail: { sampleId: sample.id, source: "phase1" } }));
    }
  }

  function renderBinaryStage() {
    if (!state.grayBuf || !state.data) return;
    const w = canvasBin.width;
    const h = canvasBin.height;
    const ctxBin = canvasBin.getContext("2d");
    const out = ctxBin.createImageData(w, h);
    const gtOk = state.polarity === "gt_is_ok";
    for (let p = 0, i = 0; p < state.grayBuf.length; p++, i += 4) {
      const pass = gtOk ? state.grayBuf[p] >= state.threshold : state.grayBuf[p] <= state.threshold;
      const v = pass ? 255 : 20;
      out.data[i] = v;
      out.data[i + 1] = v;
      out.data[i + 2] = v;
      out.data[i + 3] = 255;
    }
    ctxBin.putImageData(out, 0, 0);

    const sample = state.data.samples.find((s) => s.id === state.selectedId);
    if (!sample) return;
    const pred = isPredOk(sample.mean_gray) ? "OK" : "NG";
    const okMatch = pred === sample.label;
    const predEl = $("selectedPredBadge");
    if (okMatch) {
      predEl.textContent = `ผลตัดสิน: ${pred} (ตรงความจริง)`;
      predEl.className = `badge ${pred === "OK" ? "ok" : "ng"}`;
    } else if (sample.label === "OK") {
      predEl.textContent = "ผลตัดสิน: NG (ของดีตีเสีย!)";
      predEl.className = "badge warn";
    } else {
      predEl.textContent = "ผลตัดสิน: OK (ของเสียหลุดรอด!)";
      predEl.className = "badge ng";
    }
  }

  function renderGallery() {
    const grid = $("sampleGrid");
    if (!state.data) return;
    grid.innerHTML = "";
    state.data.samples.forEach((s) => {
      const pred = isPredOk(s.mean_gray) ? "OK" : "NG";
      const isErr = pred !== s.label;
      if (state.filter === "OK" && s.label !== "OK") return;
      if (state.filter === "NG" && s.label !== "NG") return;
      if (state.filter === "ERROR" && !isErr) return;

      const card = document.createElement("div");
      card.className = `thumb-item ${s.label.toLowerCase()}${s.id === state.selectedId ? " selected" : ""}${isErr ? " misclassified" : ""}`;
      card.title = `${s.filename} | ค่าเฉลี่ย: ${s.mean_gray}`;
      card.innerHTML = `
        ${isErr ? `<span class="thumb-err-tag">${s.label === "OK" ? "ตีเสีย" : "หลุด!"}</span>` : ""}
        <img src="${s.url}?v=${state.cacheBust}" alt="${s.filename}" loading="lazy">
        <div class="thumb-caption">${s.mean_gray.toFixed(1)}</div>
      `;
      card.addEventListener("click", () => selectSample(s.id));
      grid.appendChild(card);
    });
  }

  function updateMetrics() {
    if (!state.data) return;
    let falseNg = 0;
    let falseOk = 0;
    let okTotal = 0;
    let ngTotal = 0;
    state.data.samples.forEach((s) => {
      const predOk = isPredOk(s.mean_gray);
      if (s.label === "OK") {
        okTotal++;
        if (!predOk) falseNg++;
      } else {
        ngTotal++;
        if (predOk) falseOk++;
      }
    });
    const total = okTotal + ngTotal;
    const correct = total - falseNg - falseOk;
    const acc = total ? (correct / total) * 100 : 0;
    const fNgPct = okTotal ? (falseNg / okTotal) * 100 : 0;
    const fOkPct = ngTotal ? (falseOk / ngTotal) * 100 : 0;

    $("thresholdValue").textContent = state.threshold.toFixed(1);
    $("metricAccuracy").textContent = `${acc.toFixed(1)}%`;
    $("metricCorrectCount").textContent = `ทายถูก ${correct} / ${total} ชิ้น`;
    $("metricFalseNg").textContent = `${falseNg} ชิ้น`;
    $("metricFalseNgPct").textContent = `สูญเสียของดีฟรี ${fNgPct.toFixed(1)}%`;
    $("metricFalseOk").textContent = `${falseOk} ชิ้น`;
    $("metricFalseOkPct").textContent = `หลุดไปหาลูกค้า ${fOkPct.toFixed(1)}%`;
    window.__appShared = { ...(window.__appShared || {}), p1Acc: acc };
    window.dispatchEvent(new CustomEvent("app:p1metrics", { detail: { acc } }));

    const overlapPct = computeOverlapPct(state.data.stats.ok, state.data.stats.ng);
    const ovBadge = $("overlapBadge");
    const insight = $("insightBox");
    if (overlapPct < 3 && falseNg === 0 && falseOk === 0) {
      ovBadge.className = "badge ok";
      ovBadge.textContent = `กราฟแยกขาดชัดเจน (ทับซ้อน ${overlapPct.toFixed(1)}%)`;
      insight.className = "insight-box good";
      insight.innerHTML = `<strong>บทสรุปหน้างาน:</strong> งานที่แสงนิ่งและแผลใหญ่ กราฟระฆังคว่ำ 1 มิติแยกขาดจากกัน วางเส้น Threshold ที่ <strong>${state.threshold.toFixed(1)}</strong> ได้ความแม่นยำ 100% โดยไม่ต้องพึ่ง AI`;
    } else {
      ovBadge.className = overlapPct >= 5 ? "badge ng" : "badge warn";
      ovBadge.textContent = `กราฟซ้อนทับกัน ${overlapPct.toFixed(1)}%`;
      insight.className = "insight-box bad";
      insight.innerHTML = `<strong>ข้อจำกัดของ 1 มิติ:</strong> เมื่อแสงหน้างานแกว่ง กราฟ OK และ NG ซ้อนทับกัน! ที่เส้น <strong>${state.threshold.toFixed(1)}</strong> เกิดของดีตีเสีย <strong>${falseNg} ชิ้น</strong> และของเสียหลุดรอด <strong>${falseOk} ชิ้น</strong> (ขยับเส้นหนีฝั่งหนึ่ง อีกฝั่งก็จะพุ่งแทน — นี่คือเหตุผลที่ต้องใช้ AI สกัดหลายมิติในเฟสถัดไป)`;
    }
  }

  function drawBellCurve() {
    if (!state.data) return;
    const ctx = bellCanvas.getContext("2d");
    const W = bellCanvas.width;
    const H = bellCanvas.height;
    const pad = { l: 36, r: 22, t: 30, b: 48 };
    const pw = W - pad.l - pad.r;
    const ph = H - pad.t - pad.b;
    const baseY = pad.t + ph;

    const xToPx = (x) => pad.l + ((x - state.xMin) / (state.xMax - state.xMin)) * pw;
    const pxToX = (px) => state.xMin + ((px - pad.l) / pw) * (state.xMax - state.xMin);

    ctx.clearRect(0, 0, W, H);
    const tx = Math.max(pad.l, Math.min(pad.l + pw, xToPx(state.threshold)));
    const rightIsOk = state.polarity === "gt_is_ok";

    ctx.fillStyle = rightIsOk ? "rgba(254, 226, 226, 0.35)" : "rgba(220, 252, 231, 0.35)";
    ctx.fillRect(pad.l, pad.t, tx - pad.l, ph);
    ctx.fillStyle = rightIsOk ? "rgba(220, 252, 231, 0.35)" : "rgba(254, 226, 226, 0.35)";
    ctx.fillRect(tx, pad.t, pad.l + pw - tx, ph);

    const okS = state.data.stats.ok;
    const ngS = state.data.stats.ng;
    const maxPdf = Math.max(gaussianPdf(okS.mean, okS.mean, okS.std), gaussianPdf(ngS.mean, ngS.mean, ngS.std), 1e-4);
    const scaleY = (ph * 0.78) / maxPdf;

    const fillCurve = (fn, fill, stroke) => {
      ctx.beginPath();
      ctx.moveTo(pad.l, baseY);
      for (let px = 0; px <= pw; px += 2) {
        const x = pxToX(pad.l + px);
        ctx.lineTo(pad.l + px, baseY - fn(x) * scaleY);
      }
      ctx.lineTo(pad.l + pw, baseY);
      ctx.closePath();
      ctx.fillStyle = fill;
      ctx.fill();
      if (stroke) {
        ctx.strokeStyle = stroke;
        ctx.lineWidth = 2.2;
        ctx.stroke();
      }
    };

    fillCurve((x) => gaussianPdf(x, okS.mean, okS.std), "rgba(22, 163, 74, 0.22)", "#16a34a");
    fillCurve((x) => gaussianPdf(x, ngS.mean, ngS.std), "rgba(220, 38, 38, 0.22)", "#dc2626");
    fillCurve(
      (x) => Math.min(gaussianPdf(x, okS.mean, okS.std), gaussianPdf(x, ngS.mean, ngS.std)),
      "rgba(245, 158, 11, 0.58)",
      null
    );

    ctx.strokeStyle = "#94a3b8";
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(pad.l, baseY);
    ctx.lineTo(pad.l + pw, baseY);
    ctx.stroke();

    const stepTick = state.xMax - state.xMin > 110 ? 20 : 10;
    ctx.fillStyle = "#475569";
    ctx.font = "12px Segoe UI, sans-serif";
    ctx.textAlign = "center";
    for (let v = Math.ceil(state.xMin / stepTick) * stepTick; v <= state.xMax; v += stepTick) {
      const px = xToPx(v);
      ctx.strokeStyle = "rgba(148, 163, 184, 0.25)";
      ctx.beginPath();
      ctx.moveTo(px, pad.t);
      ctx.lineTo(px, baseY);
      ctx.stroke();
      ctx.fillText(String(v), px, baseY + 18);
    }
    ctx.fillText("แกนค่าความสว่างเฉลี่ยทั้งภาพ 1 มิติ (0 – 255)", pad.l + pw / 2, H - 8);

    state.samplePoints = [];
    state.data.samples.forEach((s, idx) => {
      const px = xToPx(s.mean_gray);
      const jitter = ((idx % 3) - 1) * 4;
      const py = s.label === "OK" ? baseY - 12 + jitter : baseY - 28 + jitter;
      const isErr = (isPredOk(s.mean_gray) ? "OK" : "NG") !== s.label;
      const isSel = s.id === state.selectedId;
      state.samplePoints.push({ x: px, y: py, id: s.id });

      if (isErr) {
        ctx.beginPath();
        ctx.arc(px, py, 7, 0, Math.PI * 2);
        ctx.fillStyle = "rgba(245, 158, 11, 0.45)";
        ctx.fill();
      }
      ctx.beginPath();
      ctx.arc(px, py, isSel ? 6.5 : 4.5, 0, Math.PI * 2);
      ctx.fillStyle = isSel ? "#ffffff" : s.label === "OK" ? "#16a34a" : "#dc2626";
      ctx.fill();
      ctx.lineWidth = isSel ? 3 : 1.2;
      ctx.strokeStyle = isSel ? "#0f172a" : "#ffffff";
      ctx.stroke();
    });

    ctx.strokeStyle = "#2563eb";
    ctx.lineWidth = 2.6;
    ctx.beginPath();
    ctx.moveTo(tx, pad.t - 4);
    ctx.lineTo(tx, baseY);
    ctx.stroke();

    const tag = `T = ${state.threshold.toFixed(1)}`;
    ctx.font = "bold 12px Consolas, monospace";
    const tw = ctx.measureText(tag).width + 14;
    const bx = Math.max(pad.l, Math.min(pad.l + pw - tw, tx - tw / 2));
    ctx.fillStyle = "#2563eb";
    ctx.fillRect(bx, 4, tw, 20);
    ctx.fillStyle = "#ffffff";
    ctx.fillText(tag, bx + tw / 2, 18);
  }

  function syncPolarityButtons() {
    $("btnPolarityGtOk").classList.toggle("active", state.polarity === "gt_is_ok");
    $("btnPolarityLtOk").classList.toggle("active", state.polarity === "lt_is_ok");
  }

  function refreshLiveViews() {
    renderBinaryStage();
    updateMetrics();
    renderGallery();
    drawBellCurve();
  }

  function setThresholdFromCanvasEvent(e) {
    const rect = bellCanvas.getBoundingClientRect();
    const px = ((e.clientX - rect.left) / rect.width) * bellCanvas.width;
    const padL = 36;
    const pw = bellCanvas.width - padL - 22;
    const ratio = Math.max(0, Math.min(1, (px - padL) / pw));
    const val = Math.round((state.xMin + ratio * (state.xMax - state.xMin)) * 2) / 2;
    state.threshold = val;
    slider.value = String(val);
    refreshLiveViews();
  }

  document.querySelectorAll("#datasetTabs .tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => loadDataset(btn.dataset.dataset, false));
  });

  $("btnRegenerate").addEventListener("click", async () => {
    $("btnRegenerate").disabled = true;
    try {
      await fetch("/api/datasets/regenerate", { method: "POST" });
      state.cacheBust = Date.now();
      await loadDataset(state.datasetId, false);
    } finally {
      $("btnRegenerate").disabled = false;
    }
  });

  slider.addEventListener("input", () => {
    state.threshold = parseFloat(slider.value);
    refreshLiveViews();
  });

  $("btnAutoMidpoint").addEventListener("click", () => {
    if (!state.data) return;
    state.threshold = state.data.suggested_threshold;
    state.polarity = state.data.suggested_polarity;
    slider.value = String(state.threshold);
    syncPolarityButtons();
    refreshLiveViews();
  });

  [$("btnPolarityGtOk"), $("btnPolarityLtOk")].forEach((btn) => {
    btn.addEventListener("click", () => {
      state.polarity = btn.dataset.polarity;
      syncPolarityButtons();
      refreshLiveViews();
    });
  });

  document.querySelectorAll(".filter-group .chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      state.filter = chip.dataset.filter;
      document.querySelectorAll(".filter-group .chip").forEach((c) => c.classList.toggle("active", c === chip));
      renderGallery();
    });
  });

  bellCanvas.addEventListener("pointerdown", (e) => {
    const rect = bellCanvas.getBoundingClientRect();
    const cx = ((e.clientX - rect.left) / rect.width) * bellCanvas.width;
    const cy = ((e.clientY - rect.top) / rect.height) * bellCanvas.height;
    const hit = state.samplePoints.find((pt) => Math.hypot(pt.x - cx, pt.y - cy) <= 9);
    if (hit) {
      selectSample(hit.id);
      return;
    }
    state.dragging = true;
    bellCanvas.setPointerCapture(e.pointerId);
    setThresholdFromCanvasEvent(e);
  });

  bellCanvas.addEventListener("pointermove", (e) => {
    if (state.dragging) setThresholdFromCanvasEvent(e);
  });

  ["pointerup", "pointercancel"].forEach((ev) => {
    bellCanvas.addEventListener(ev, () => {
      state.dragging = false;
    });
  });

  // PHASE2C_BRIDGE_HOOK
  window.addEventListener("app:sampleselected", (e) => {
    if (e.detail && e.detail.source !== "phase1" && e.detail.sampleId) {
      selectSample(e.detail.sampleId, true);
    }
  });

  loadDataset("easy_case", false);
})();

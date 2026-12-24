(() => {
  const $ = (id) => document.getElementById(id);
  const cOrig = $("p2CanvasOrig");
  const cGray = $("p2CanvasGray");
  const cEdge = $("p2CanvasEdge");
  const scatterCanvas = $("scatter2dCanvas");
  const bellCanvas = $("p2BellCanvas");
  if (!scatterCanvas || !bellCanvas) return;

  const angleSlider = $("p2AngleSlider");
  const threshSlider = $("p2ThreshSlider");

  const state = {
    data: null,
    selectedId: null,
    cacheBust: Date.now(),
    yKey: "edge",
    dimMode: "2d",
    animT: 1.0,
    animRaf: 0,
    angle: 90.0,
    threshold: 50.0,
    polarity: "lt_is_ok",
    sMin: -20,
    sMax: 120,
    p1Acc: null,
    grayBuf: null,
    scatterPts: [],
    bellPts: [],
    draggingBell: false,
  };

  function yMeta() {
    return state.data?.phase2?.y_features?.[state.yKey] || null;
  }

  function sampleXY(s) {
    const ym = yMeta();
    return [s.x_norm ?? 50, ym ? (s[ym.norm_key] ?? 50) : 50];
  }

  function weights() {
    const rad = (state.angle * Math.PI) / 180;
    return [Math.cos(rad), Math.sin(rad)];
  }

  function isPredOk(score) {
    return state.polarity === "gt_is_ok" ? score >= state.threshold : score <= state.threshold;
  }

  function gaussianPdf(x, mean, std) {
    const s = Math.max(std, 1.2);
    const z = (x - mean) / s;
    return Math.exp(-0.5 * z * z) / (s * Math.sqrt(2 * Math.PI));
  }

  function calcStats(vals) {
    if (!vals.length) return { mean: 50, std: 4, rawStd: 0 };
    const mean = vals.reduce((a, b) => a + b, 0) / vals.length;
    const variance = vals.reduce((acc, v) => acc + (v - mean) ** 2, 0) / vals.length;
    const rawStd = Math.sqrt(variance);
    return { mean, std: Math.max(rawStd, 1.5), rawStd };
  }

  function applyOptimalForCurrentY() {
    const ym = yMeta();
    if (!ym) return;
    state.angle = ym.optimal.angle_deg;
    state.threshold = ym.optimal.threshold;
    state.polarity = ym.optimal.polarity;
    angleSlider.value = String(state.angle);
    syncControlButtons();
  }

  function recenterThresholdForAngle() {
    if (!state.data) return;
    const [wx, wy] = weights();
    const okS = state.data.samples.filter((s) => s.label === "OK").map(sampleXY);
    const ngS = state.data.samples.filter((s) => s.label === "NG").map(sampleXY);
    if (!okS.length || !ngS.length) return;
    const mOk = okS.reduce((a, p) => a + p[0] * wx + p[1] * wy, 0) / okS.length;
    const mNg = ngS.reduce((a, p) => a + p[0] * wx + p[1] * wy, 0) / ngS.length;
    state.polarity = mOk >= mNg ? "gt_is_ok" : "lt_is_ok";
    state.threshold = Math.round(((mOk + mNg) / 2) * 2) / 2;
    syncControlButtons();
  }

  function animateDim(target) {
    cancelAnimationFrame(state.animRaf);
    const start = state.animT;
    const t0 = performance.now();
    const step = (now) => {
      const p = Math.min(1, (now - t0) / 320);
      const ease = p < 0.5 ? 4 * p * p * p : 1 - Math.pow(-2 * p + 2, 3) / 2;
      state.animT = start + (target - start) * ease;
      drawScatter2D();
      if (p < 1) state.animRaf = requestAnimationFrame(step);
    };
    state.animRaf = requestAnimationFrame(step);
  }

  async function loadSampleCanvases(sampleId) {
    if (!state.data) return;
    const s = state.data.samples.find((it) => it.id === sampleId) || state.data.samples[0];
    if (!s) return;
    state.selectedId = s.id;

    const img = new Image();
    img.src = `${s.url}?v=${state.cacheBust}`;
    await new Promise((res) => { img.onload = res; img.onerror = res; });

    const w = cOrig.width, h = cOrig.height;
    const ctxO = cOrig.getContext("2d");
    const ctxG = cGray.getContext("2d");
    ctxO.clearRect(0, 0, w, h);
    ctxO.drawImage(img, 0, 0, w, h);

    const src = ctxO.getImageData(0, 0, w, h);
    const gImg = ctxG.createImageData(w, h);
    const gray = new Float32Array(w * h);
    for (let i = 0, p = 0; i < src.data.length; i += 4, p++) {
      const v = 0.299 * src.data[i] + 0.587 * src.data[i + 1] + 0.114 * src.data[i + 2];
      gray[p] = v;
      gImg.data[i] = gImg.data[i + 1] = gImg.data[i + 2] = Math.round(v);
      gImg.data[i + 3] = 255;
    }
    ctxG.putImageData(gImg, 0, 0);
    state.grayBuf = gray;

    $("p2SelectedFilename").textContent = s.filename;
    const b = $("p2SelectedBadge");
    b.textContent = `สถานะจริง: ${s.label}`;
    b.className = `badge ${s.label === "OK" ? "ok" : "ng"}`;
    renderEdgeStage();
  }

  function renderEdgeStage() {
    if (!state.grayBuf || !state.data) return;
    const s = state.data.samples.find((it) => it.id === state.selectedId);
    const ym = yMeta();
    if (!s || !ym) return;

    $("p2RawX").textContent = s.mean_gray.toFixed(1);
    $("p2NormX").textContent = s.x_norm.toFixed(0);
    $("p2RawY").textContent = s[ym.key].toFixed(2);
    $("p2NormY").textContent = s[ym.norm_key].toFixed(0);
    const stageLbl = cEdge.previousElementSibling;
    if (stageLbl) {
      stageLbl.textContent = state.yKey === "edge" ? "③ แกน Y: สกัดรอยขอบ" : "③ แกน Y: ความต่างแสงรวม";
    }

    const w = cEdge.width, h = cEdge.height;
    const ctxE = cEdge.getContext("2d");
    const out = ctxE.createImageData(w, h);
    const g = state.grayBuf;

    if (state.yKey === "edge") {
      const sm = new Float32Array(w * h);
      for (let y = 1; y < h - 1; y++) {
        for (let x = 1; x < w - 1; x++) {
          const idx = y * w + x;
          sm[idx] = (g[idx] * 4 + (g[idx - 1] + g[idx + 1] + g[idx - w] + g[idx + w]) * 2 +
            g[idx - w - 1] + g[idx - w + 1] + g[idx + w - 1] + g[idx + w + 1]) / 16;
        }
      }
      for (let y = 0; y < h; y++) {
        for (let x = 0; x < w; x++) {
          const p = y * w + x, i = p * 4;
          let mag = 0;
          if (x >= 4 && x < w - 4 && y >= 4 && y < h - 4) {
            mag = Math.abs(4 * sm[p] - sm[p - 1] - sm[p + 1] - sm[p - w] - sm[p + w]) * 6.2;
          }
          out.data[i] = Math.min(255, Math.round(14 + mag * 1.25));
          out.data[i + 1] = Math.min(255, Math.round(22 + mag * 0.82));
          out.data[i + 2] = Math.min(255, Math.round(42 + mag * 0.25));
          out.data[i + 3] = 255;
        }
      }
    } else {
      const mean = s.mean_gray;
      for (let p = 0, i = 0; p < g.length; p++, i += 4) {
        const diff = Math.min(255, Math.abs(g[p] - mean) * 4.2);
        out.data[i] = Math.min(255, Math.round(20 + diff * 0.9));
        out.data[i + 1] = Math.min(255, Math.round(28 + diff * 0.65));
        out.data[i + 2] = Math.min(255, Math.round(55 + diff));
        out.data[i + 3] = 255;
      }
    }
    ctxE.putImageData(out, 0, 0);
  }

  function refreshAll() {
    if (!state.data || !state.data.phase2) return;
    const ym = yMeta();
    const [wx, wy] = weights();
    $("p2YFeatureDesc").textContent = ym.description;
    $("p2WeightX").textContent = wx.toFixed(2);
    $("p2WeightY").textContent = wy.toFixed(2);
    $("p2AngleVal").textContent = `${state.angle.toFixed(1)}°`;

    const okScores = [], ngScores = [];
    let falseNg = 0, falseOk = 0;
    state.data.samples.forEach((s) => {
      const [x, y] = sampleXY(s);
      const sc = x * wx + y * wy;
      s._p2Score = sc;
      if (s.label === "OK") okScores.push(sc);
      else ngScores.push(sc);
    });

    const okSt = calcStats(okScores);
    const ngSt = calcStats(ngScores);
    const lo = Math.min(...okScores, ...ngScores, okSt.mean - 3.5 * okSt.std, ngSt.mean - 3.5 * ngSt.std);
    const hi = Math.max(...okScores, ...ngScores, okSt.mean + 3.5 * okSt.std, ngSt.mean + 3.5 * ngSt.std);
    state.sMin = Math.floor((lo - 6) / 5) * 5;
    state.sMax = Math.ceil((hi + 6) / 5) * 5;
    if (state.sMax - state.sMin < 30) { state.sMin -= 15; state.sMax += 15; }
    threshSlider.min = String(state.sMin);
    threshSlider.max = String(state.sMax);
    state.threshold = Math.max(state.sMin, Math.min(state.sMax, state.threshold));
    threshSlider.value = String(state.threshold);
    $("p2ThreshVal").textContent = state.threshold.toFixed(1);

    state.data.samples.forEach((s) => {
      const predOk = isPredOk(s._p2Score);
      if (s.label === "OK" && !predOk) falseNg++;
      if (s.label === "NG" && predOk) falseOk++;
    });

    const total = state.data.samples.length;
    const acc = total ? ((total - falseNg - falseOk) / total) * 100 : 0;
    $("p2MetricAcc").textContent = `${acc.toFixed(1)}%`;
    if (state.p1Acc !== null) {
      const diff = acc - state.p1Acc;
      const sign = diff > 0.05 ? `+${diff.toFixed(1)}%` : `${diff.toFixed(1)}%`;
      $("p2MetricCompare").textContent = `เทียบกับ 1 มิติเดิม: ${state.p1Acc.toFixed(1)}% (${sign})`;
    }
    $("p2MetricFalseNg").textContent = `${falseNg} ชิ้น`;
    $("p2MetricFalseNgPct").textContent = `สูญเสียของดีฟรี ${(okScores.length ? (falseNg / okScores.length) * 100 : 0).toFixed(1)}%`;
    $("p2MetricFalseOk").textContent = `${falseOk} ชิ้น`;
    $("p2MetricFalseOkPct").textContent = `หลุดไปหาลูกค้า ${(ngScores.length ? (falseOk / ngScores.length) * 100 : 0).toFixed(1)}%`;

    let overlap = 0;
    const step = (state.sMax - state.sMin) / 240;
    for (let x = state.sMin; x <= state.sMax; x += step) {
      overlap += Math.min(gaussianPdf(x, okSt.mean, okSt.std), gaussianPdf(x, ngSt.mean, ngSt.std)) * step;
    }
    const ovPct = Math.min(100, overlap * 100);
    const ovEl = $("p2OverlapBadge");
    if (ovPct < 3 && falseNg === 0 && falseOk === 0) {
      ovEl.className = "badge ok";
      ovEl.textContent = `กราฟแยกขาด 100% (ทับซ้อน ${ovPct.toFixed(1)}%)`;
    } else {
      ovEl.className = ovPct >= 5 ? "badge ng" : "badge warn";
      ovEl.textContent = `กราฟยังทับซ้อน ${ovPct.toFixed(1)}%`;
    }

    drawScatter2D();
    drawProjectedBell(okSt, ngSt);
  }

  function drawScatter2D() {
    if (!state.data) return;
    const ctx = scatterCanvas.getContext("2d");
    const W = scatterCanvas.width, H = scatterCanvas.height;
    const pad = { l: 48, r: 20, t: 18, b: 42 };
    const pw = W - pad.l - pad.r, ph = H - pad.t - pad.b;
    const toPx = (x, y) => [pad.l + ((x + 6) / 112) * pw, pad.t + ph - ((y + 6) / 112) * ph];

    ctx.clearRect(0, 0, W, H);
    const [wx, wy] = weights();
    const x0 = state.threshold * wx, y0 = state.threshold * wy;
    const tx = -wy, ty = wx;
    const p1 = [x0 - 300 * tx, y0 - 300 * ty];
    const p2 = [x0 + 300 * tx, y0 + 300 * ty];

    ctx.save();
    ctx.beginPath();
    ctx.rect(pad.l, pad.t, pw, ph);
    ctx.clip();
    const fillHalf = (sign, color) => {
      const q1 = toPx(p1[0], p1[1]), q2 = toPx(p2[0], p2[1]);
      const q3 = toPx(p2[0] + sign * 400 * wx, p2[1] + sign * 400 * wy);
      const q4 = toPx(p1[0] + sign * 400 * wx, p1[1] + sign * 400 * wy);
      ctx.beginPath();
      ctx.moveTo(q1[0], q1[1]); ctx.lineTo(q2[0], q2[1]);
      ctx.lineTo(q3[0], q3[1]); ctx.lineTo(q4[0], q4[1]);
      ctx.closePath();
      ctx.fillStyle = color;
      ctx.fill();
    };
    const posIsOk = state.polarity === "gt_is_ok";
    fillHalf(1, posIsOk ? "rgba(220, 252, 231, 0.45)" : "rgba(254, 226, 226, 0.45)");
    fillHalf(-1, posIsOk ? "rgba(254, 226, 226, 0.45)" : "rgba(220, 252, 231, 0.45)");

    const b1 = toPx(p1[0], p1[1]), b2 = toPx(p2[0], p2[1]);
    ctx.strokeStyle = "#2563eb";
    ctx.lineWidth = 2.5;
    ctx.setLineDash([6, 4]);
    ctx.beginPath();
    ctx.moveTo(b1[0], b1[1]); ctx.lineTo(b2[0], b2[1]);
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.restore();

    ctx.strokeStyle = "#cbd5e1";
    ctx.lineWidth = 1;
    ctx.fillStyle = "#475569";
    ctx.font = "11px Segoe UI, sans-serif";
    for (let v = 0; v <= 100; v += 25) {
      const [gx] = toPx(v, 0);
      const [, gy] = toPx(0, v);
      ctx.beginPath(); ctx.moveTo(gx, pad.t); ctx.lineTo(gx, pad.t + ph); ctx.stroke();
      ctx.beginPath(); ctx.moveTo(pad.l, gy); ctx.lineTo(pad.l + pw, gy); ctx.stroke();
      ctx.textAlign = "center"; ctx.fillText(String(v), gx, pad.t + ph + 16);
      ctx.textAlign = "right"; ctx.fillText(String(v), pad.l - 6, gy + 4);
    }
    ctx.strokeStyle = "#94a3b8";
    ctx.strokeRect(pad.l, pad.t, pw, ph);
    ctx.textAlign = "center";
    ctx.fillText("แกน X: สเกลความสว่างเฉลี่ยทั้งภาพ (0 – 100)", pad.l + pw / 2, H - 6);
    ctx.save();
    ctx.translate(14, pad.t + ph / 2);
    ctx.rotate(-Math.PI / 2);
    ctx.fillText(`แกน Y: ${yMeta().label} (0 – 100)`, 0, 0);
    ctx.restore();

    state.scatterPts = [];
    state.data.samples.forEach((s, idx) => {
      const [x, y] = sampleXY(s);
      const yCollapsed = 4 + ((idx % 3) - 1) * 2.2;
      const yDisp = yCollapsed + (y - yCollapsed) * state.animT;
      const [px, py] = toPx(x, yDisp);
      const isErr = (isPredOk(s._p2Score) ? "OK" : "NG") !== s.label;
      const isSel = s.id === state.selectedId;
      state.scatterPts.push({ x: px, y: py, id: s.id });

      if (isErr) {
        ctx.beginPath(); ctx.arc(px, py, 8, 0, Math.PI * 2);
        ctx.fillStyle = "rgba(245, 158, 11, 0.45)"; ctx.fill();
      }
      ctx.beginPath(); ctx.arc(px, py, isSel ? 7 : 5, 0, Math.PI * 2);
      ctx.fillStyle = isSel ? "#ffffff" : s.label === "OK" ? "#16a34a" : "#dc2626";
      ctx.fill();
      ctx.lineWidth = isSel ? 3 : 1.3;
      ctx.strokeStyle = isSel ? "#0f172a" : "#ffffff";
      ctx.stroke();
    });
  }

  function drawProjectedBell(okSt, ngSt) {
    const ctx = bellCanvas.getContext("2d");
    const W = bellCanvas.width, H = bellCanvas.height;
    const pad = { l: 34, r: 20, t: 28, b: 42 };
    const pw = W - pad.l - pad.r, ph = H - pad.t - pad.b, baseY = pad.t + ph;
    const xToPx = (v) => pad.l + ((v - state.sMin) / (state.sMax - state.sMin)) * pw;
    const pxToX = (px) => state.sMin + ((px - pad.l) / pw) * (state.sMax - state.sMin);

    ctx.clearRect(0, 0, W, H);
    const tx = Math.max(pad.l, Math.min(pad.l + pw, xToPx(state.threshold)));
    const rightOk = state.polarity === "gt_is_ok";
    ctx.fillStyle = rightOk ? "rgba(254, 226, 226, 0.35)" : "rgba(220, 252, 231, 0.35)";
    ctx.fillRect(pad.l, pad.t, tx - pad.l, ph);
    ctx.fillStyle = rightOk ? "rgba(220, 252, 231, 0.35)" : "rgba(254, 226, 226, 0.35)";
    ctx.fillRect(tx, pad.t, pad.l + pw - tx, ph);

    const maxPdf = Math.max(gaussianPdf(okSt.mean, okSt.mean, okSt.std), gaussianPdf(ngSt.mean, ngSt.mean, ngSt.std), 1e-4);
    const scaleY = (ph * 0.76) / maxPdf;
    const fillCurve = (fn, fill, stroke) => {
      ctx.beginPath(); ctx.moveTo(pad.l, baseY);
      for (let px = 0; px <= pw; px += 2) ctx.lineTo(pad.l + px, baseY - fn(pxToX(pad.l + px)) * scaleY);
      ctx.lineTo(pad.l + pw, baseY); ctx.closePath();
      ctx.fillStyle = fill; ctx.fill();
      if (stroke) { ctx.strokeStyle = stroke; ctx.lineWidth = 2.2; ctx.stroke(); }
    };
    fillCurve((x) => gaussianPdf(x, okSt.mean, okSt.std), "rgba(22, 163, 74, 0.22)", "#16a34a");
    fillCurve((x) => gaussianPdf(x, ngSt.mean, ngSt.std), "rgba(220, 38, 38, 0.22)", "#dc2626");
    fillCurve((x) => Math.min(gaussianPdf(x, okSt.mean, okSt.std), gaussianPdf(x, ngSt.mean, ngSt.std)), "rgba(245, 158, 11, 0.58)", null);

    ctx.strokeStyle = "#94a3b8"; ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(pad.l, baseY); ctx.lineTo(pad.l + pw, baseY); ctx.stroke();
    ctx.fillStyle = "#475569"; ctx.font = "11px Segoe UI, sans-serif"; ctx.textAlign = "center";
    const step = state.sMax - state.sMin > 120 ? 25 : 15;
    for (let v = Math.ceil(state.sMin / step) * step; v <= state.sMax; v += step) {
      ctx.fillText(String(v), xToPx(v), baseY + 16);
    }
    ctx.fillText("แกนคะแนนรวมหลังยุบจาก 2 มิติ (Projected Neuron Score)", pad.l + pw / 2, H - 6);

    state.bellPts = [];
    state.data.samples.forEach((s, idx) => {
      const px = xToPx(s._p2Score);
      const py = (s.label === "OK" ? baseY - 11 : baseY - 25) + ((idx % 3) - 1) * 3.2;
      const isSel = s.id === state.selectedId;
      state.bellPts.push({ x: px, y: py, id: s.id });
      ctx.beginPath(); ctx.arc(px, py, isSel ? 6.5 : 4.2, 0, Math.PI * 2);
      ctx.fillStyle = isSel ? "#ffffff" : s.label === "OK" ? "#16a34a" : "#dc2626";
      ctx.fill();
      ctx.lineWidth = isSel ? 2.8 : 1.1;
      ctx.strokeStyle = isSel ? "#0f172a" : "#ffffff";
      ctx.stroke();
    });

    ctx.strokeStyle = "#2563eb"; ctx.lineWidth = 2.5;
    ctx.beginPath(); ctx.moveTo(tx, pad.t - 4); ctx.lineTo(tx, baseY); ctx.stroke();
    const tag = `Score = ${state.threshold.toFixed(1)}`;
    ctx.font = "bold 11px Consolas, monospace";
    const tw = ctx.measureText(tag).width + 12;
    const bx = Math.max(pad.l, Math.min(pad.l + pw - tw, tx - tw / 2));
    ctx.fillStyle = "#2563eb"; ctx.fillRect(bx, 4, tw, 19);
    ctx.fillStyle = "#ffffff"; ctx.fillText(tag, bx + tw / 2, 17);
  }

  function syncControlButtons() {
    $("btnYEdge").classList.toggle("active", state.yKey === "edge");
    $("btnYContrast").classList.toggle("active", state.yKey === "contrast");
    $("btnDim1D").classList.toggle("active", state.dimMode === "1d");
    $("btnDim2D").classList.toggle("active", state.dimMode === "2d");
    $("btnP2PolGt").classList.toggle("active", state.polarity === "gt_is_ok");
    $("btnP2PolLt").classList.toggle("active", state.polarity === "lt_is_ok");
  }

  function pickSample(sampleId) {
    loadSampleCanvases(sampleId).then(() => refreshAll());
    window.dispatchEvent(new CustomEvent("app:sampleselected", { detail: { sampleId, source: "phase2" } }));
  }

  [$("btnYEdge"), $("btnYContrast")].forEach((btn) => {
    btn.addEventListener("click", () => {
      state.yKey = btn.dataset.ykey;
      state.dimMode = "2d";
      applyOptimalForCurrentY();
      renderEdgeStage();
      animateDim(1.0);
      refreshAll();
    });
  });

  $("btnDim1D").addEventListener("click", () => {
    state.dimMode = "1d";
    state.angle = 0.0;
    angleSlider.value = "0";
    recenterThresholdForAngle();
    animateDim(0.0);
    refreshAll();
  });

  $("btnDim2D").addEventListener("click", () => {
    state.dimMode = "2d";
    applyOptimalForCurrentY();
    animateDim(1.0);
    refreshAll();
  });

  $("btnPreset1D").addEventListener("click", () => {
    state.angle = 0.0;
    angleSlider.value = "0";
    recenterThresholdForAngle();
    refreshAll();
  });

  $("btnAutoOptimal2D").addEventListener("click", () => {
    state.dimMode = "2d";
    applyOptimalForCurrentY();
    animateDim(1.0);
    refreshAll();
  });

  angleSlider.addEventListener("input", () => {
    state.angle = parseFloat(angleSlider.value);
    if (state.dimMode === "1d" && state.angle > 0.5) {
      state.dimMode = "2d";
      animateDim(1.0);
    }
    recenterThresholdForAngle();
    refreshAll();
  });

  threshSlider.addEventListener("input", () => {
    state.threshold = parseFloat(threshSlider.value);
    refreshAll();
  });

  [$("btnP2PolGt"), $("btnP2PolLt")].forEach((btn) => {
    btn.addEventListener("click", () => {
      state.polarity = btn.dataset.pol;
      syncControlButtons();
      refreshAll();
    });
  });

  scatterCanvas.addEventListener("pointerdown", (e) => {
    const r = scatterCanvas.getBoundingClientRect();
    const cx = ((e.clientX - r.left) / r.width) * scatterCanvas.width;
    const cy = ((e.clientY - r.top) / r.height) * scatterCanvas.height;
    const hit = state.scatterPts.find((p) => Math.hypot(p.x - cx, p.y - cy) <= 9);
    if (hit) pickSample(hit.id);
  });

  const updateThreshFromBell = (e) => {
    const r = bellCanvas.getBoundingClientRect();
    const px = ((e.clientX - r.left) / r.width) * bellCanvas.width;
    const ratio = Math.max(0, Math.min(1, (px - 34) / (bellCanvas.width - 54)));
    state.threshold = Math.round((state.sMin + ratio * (state.sMax - state.sMin)) * 2) / 2;
    threshSlider.value = String(state.threshold);
    refreshAll();
  };

  bellCanvas.addEventListener("pointerdown", (e) => {
    const r = bellCanvas.getBoundingClientRect();
    const cx = ((e.clientX - r.left) / r.width) * bellCanvas.width;
    const cy = ((e.clientY - r.top) / r.height) * bellCanvas.height;
    const hit = state.bellPts.find((p) => Math.hypot(p.x - cx, p.y - cy) <= 9);
    if (hit) { pickSample(hit.id); return; }
    state.draggingBell = true;
    bellCanvas.setPointerCapture(e.pointerId);
    updateThreshFromBell(e);
  });
  bellCanvas.addEventListener("pointermove", (e) => { if (state.draggingBell) updateThreshFromBell(e); });
  ["pointerup", "pointercancel"].forEach((ev) => bellCanvas.addEventListener(ev, () => { state.draggingBell = false; }));

  function ingestShared(detail) {
    if (!detail || !detail.data) return;
    state.data = detail.data;
    state.cacheBust = detail.cacheBust || Date.now();
    if (typeof detail.p1Acc === "number") state.p1Acc = detail.p1Acc;
    state.yKey = detail.data.phase2?.default_y || "edge";
    state.dimMode = "2d";
    state.animT = 1.0;
    applyOptimalForCurrentY();
    const sid = detail.selectedId || detail.data.samples[0]?.id;
    if (sid) loadSampleCanvases(sid).then(() => refreshAll());
  }

  window.addEventListener("app:datasetloaded", (e) => ingestShared(e.detail));
  window.addEventListener("app:sampleselected", (e) => {
    if (e.detail && e.detail.source !== "phase2" && e.detail.sampleId) {
      loadSampleCanvases(e.detail.sampleId).then(() => refreshAll());
    }
  });
  window.addEventListener("app:p1metrics", (e) => {
    if (e.detail && typeof e.detail.acc === "number") {
      state.p1Acc = e.detail.acc;
      refreshAll();
    }
  });
  window.addEventListener("app:phasechange", (e) => {
    if (e.detail?.phase === "phase2") refreshAll();
  });

  if (window.__appShared?.data) ingestShared(window.__appShared);
})();

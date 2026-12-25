/* ==========================================================================
   WarpDrive Grafana-Grade Server & API Gateway Monitor (v7.0)
   - Animated 3D SVG Arc Gauges (CPU, RAM, Disk, Health Score)
   - 7-Day Downsampled Time-Series Charts (Chart.js 4)
   - Multi-Node Fleet Selector + Smart Diagnostics Engine
   ========================================================================== */
(() => {
  const sm = {
    range: "24h",
    selectedNodeId: null,
    overview: null,
    nodeData: null,
    gatewayData: null,
    charts: {},
    timer: null,
    refreshMs: 30000,
    prevGaugeVals: {},
    tiltBound: false,
  };

  function escHtml(v) {
    return String(v ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function isDark() {
    return document.documentElement.getAttribute("data-theme") === "dark";
  }

  function fmtFa(num, digits = 0) {
    const n = Number(num || 0);
    return n.toLocaleString("fa-IR", {
      minimumFractionDigits: digits,
      maximumFractionDigits: digits,
    });
  }

  function fmtBytes(bytes) {
    const b = Math.max(0, Number(bytes || 0));
    if (b >= 1024 ** 4) return `${(b / 1024 ** 4).toFixed(2)} TB`;
    if (b >= 1024 ** 3) return `${(b / 1024 ** 3).toFixed(1)} GB`;
    if (b >= 1024 ** 2) return `${(b / 1024 ** 2).toFixed(1)} MB`;
    if (b >= 1024) return `${(b / 1024).toFixed(1)} KB`;
    return `${Math.round(b)} B`;
  }

  function fmtSpeed(bps) {
    const b = Math.max(0, Number(bps || 0));
    if (b >= 1024 ** 3) return `${(b / 1024 ** 3).toFixed(2)} GB/s`;
    if (b >= 1024 ** 2) return `${(b / 1024 ** 2).toFixed(2)} MB/s`;
    if (b >= 1024) return `${(b / 1024).toFixed(1)} KB/s`;
    return `${Math.round(b)} B/s`;
  }

  function fmtUptime(sec) {
    const s = Math.max(0, Math.floor(Number(sec || 0)));
    if (!s) return "—";
    const d = Math.floor(s / 86400);
    const h = Math.floor((s % 86400) / 3600);
    const m = Math.floor((s % 3600) / 60);
    if (d > 0) return `${fmtFa(d)} روز و ${fmtFa(h)} ساعت`;
    if (h > 0) return `${fmtFa(h)} ساعت و ${fmtFa(m)} دقیقه`;
    return `${fmtFa(m)} دقیقه`;
  }

  function ltr(v) {
    return `<bdi dir="ltr">${escHtml(v)}</bdi>`;
  }

  function isMostlyLatin(str) {
    return /^[0-9A-Za-z.%/:,\-\s]+$/.test(String(str || "").trim());
  }

  function gaugePalette(val, invert = false) {
    // Normal (CPU/RAM/Disk): 0-60 emerald, 60-85 amber, 85-100 coral
    // Inverted (Health): 80-100 emerald, 55-80 amber, 0-55 coral
    if (invert) {
      if (val >= 80) return { start: "#10b981", end: "#34d399", glow: "rgba(16,185,129,0.45)", label: "سالم" };
      if (val >= 55) return { start: "#f59e0b", end: "#fbbf24", glow: "rgba(245,158,11,0.45)", label: "هشدار" };
      return { start: "#ef4444", end: "#fb7185", glow: "rgba(239,68,68,0.48)", label: "بحرانی" };
    }
    if (val >= 85) return { start: "#dc2626", end: "#fb7185", glow: "rgba(239,68,68,0.48)", label: "بحرانی" };
    if (val >= 65) return { start: "#d97706", end: "#fbbf24", glow: "rgba(245,158,11,0.42)", label: "بالا" };
    return { start: "#0d9488", end: "#34d399", glow: "rgba(16,185,129,0.40)", label: "نرمال" };
  }

  function polarToCartesian(cx, cy, r, angleDeg) {
    const rad = ((angleDeg - 90) * Math.PI) / 180.0;
    return { x: cx + r * Math.cos(rad), y: cy + r * Math.sin(rad) };
  }

  function describeArc(cx, cy, r, startAngle, endAngle) {
    const start = polarToCartesian(cx, cy, r, startAngle);
    const end = polarToCartesian(cx, cy, r, endAngle);
    const largeArc = endAngle - startAngle <= 180 ? "0" : "1";
    return `M ${start.x.toFixed(2)} ${start.y.toFixed(2)} A ${r} ${r} 0 ${largeArc} 1 ${end.x.toFixed(2)} ${end.y.toFixed(2)}`;
  }

  /**
   * Render a Grafana-inspired 240-degree 3D SVG Arc Gauge with smooth spring sweep,
   * outer threshold reference band, radial tick marks, and glowing tip indicator.
   */
  function renderGauge3D(containerId, value, options = {}) {
    const el = document.getElementById(containerId);
    if (!el) return;
    const clamped = Math.max(0, Math.min(100, Number(value || 0)));
    const invert = !!options.invert;
    const unit = options.unit ?? "%";
    const subText = options.subText || "";
    const pal = gaugePalette(clamped, invert);

    const cx = 100;
    const cy = 96;
    const r = 70;
    const rOuter = 82;
    const startDeg = 240;
    const sweepDeg = 240;
    const endDeg = startDeg + sweepDeg;

    const fullPath = describeArc(cx, cy, r, startDeg, endDeg);
    const arcLen = (2 * Math.PI * r * sweepDeg) / 360;
    const targetOffset = arcLen * (1 - clamped / 100);
    const prevVal = sm.prevGaugeVals[containerId] ?? 0;
    const prevOffset = arcLen * (1 - prevVal / 100);
    sm.prevGaugeVals[containerId] = clamped;

    // Outer thin Grafana threshold band (green / amber / red zones)
    const seg1 = invert
      ? describeArc(cx, cy, rOuter, startDeg, startDeg + sweepDeg * 0.55)
      : describeArc(cx, cy, rOuter, startDeg, startDeg + sweepDeg * 0.65);
    const seg2 = invert
      ? describeArc(cx, cy, rOuter, startDeg + sweepDeg * 0.55, startDeg + sweepDeg * 0.8)
      : describeArc(cx, cy, rOuter, startDeg + sweepDeg * 0.65, startDeg + sweepDeg * 0.85);
    const seg3 = invert
      ? describeArc(cx, cy, rOuter, startDeg + sweepDeg * 0.8, endDeg)
      : describeArc(cx, cy, rOuter, startDeg + sweepDeg * 0.85, endDeg);

    const c1 = invert ? "#ef4444" : "#10b981";
    const c2 = "#f59e0b";
    const c3 = invert ? "#10b981" : "#ef4444";

    // Radial tick marks
    let ticks = "";
    for (let i = 0; i <= 20; i++) {
      const ang = startDeg + (sweepDeg * i) / 20;
      const major = i % 5 === 0;
      const p1 = polarToCartesian(cx, cy, r - (major ? 14 : 11), ang);
      const p2 = polarToCartesian(cx, cy, r - 8, ang);
      ticks += `<line x1="${p1.x.toFixed(1)}" y1="${p1.y.toFixed(1)}" x2="${p2.x.toFixed(1)}" y2="${p2.y.toFixed(1)}" class="sm-g-tick ${major ? "major" : ""}" />`;
    }

    // Glowing indicator orb on tip of active arc
    const tipAng = startDeg + (sweepDeg * clamped) / 100;
    const tipPt = polarToCartesian(cx, cy, r, tipAng);
    const gradId = `smGrad_${containerId}`;
    const glowId = `smGlow_${containerId}`;
    const subLabel = subText || pal.label;
    const subDir = isMostlyLatin(subLabel) ? 'direction="ltr" unicode-bidi="isolate"' : "";

    el.innerHTML = `
      <svg viewBox="0 0 200 154" class="sm-gauge-svg" aria-label="${escHtml(containerId)}">
        <defs>
          <linearGradient id="${gradId}" x1="0%" y1="100%" x2="100%" y2="0%">
            <stop offset="0%" stop-color="${pal.start}" />
            <stop offset="100%" stop-color="${pal.end}" />
          </linearGradient>
          <filter id="${glowId}" x="-30%" y="-30%" width="160%" height="160%">
            <feDropShadow dx="0" dy="0" stdDeviation="3.5" flood-color="${pal.glow}" />
          </filter>
        </defs>
        <path d="${seg1}" fill="none" stroke="${c1}" stroke-width="2.5" stroke-opacity="0.38" stroke-linecap="round" />
        <path d="${seg2}" fill="none" stroke="${c2}" stroke-width="2.5" stroke-opacity="0.38" />
        <path d="${seg3}" fill="none" stroke="${c3}" stroke-width="2.5" stroke-opacity="0.38" stroke-linecap="round" />
        ${ticks}
        <path d="${fullPath}" fill="none" class="sm-g-track" stroke-width="12" stroke-linecap="round" />
        <path
          d="${fullPath}"
          fill="none"
          stroke="url(#${gradId})"
          stroke-width="12"
          stroke-linecap="round"
          filter="url(#${glowId})"
          stroke-dasharray="${arcLen.toFixed(2)}"
          stroke-dashoffset="${prevOffset.toFixed(2)}"
          class="sm-g-arc"
          data-target-offset="${targetOffset.toFixed(2)}"
        />
        <circle cx="${tipPt.x.toFixed(2)}" cy="${tipPt.y.toFixed(2)}" r="5" fill="#ffffff" stroke="${pal.end}" stroke-width="2.5" filter="url(#${glowId})" />
        <text x="100" y="96" text-anchor="middle" direction="ltr" unicode-bidi="isolate" class="sm-g-val" fill="${pal.end}">
          ${unit === "%" ? `${clamped.toFixed(1)}%` : `${Math.round(clamped)}${unit}`}
        </text>
        <text x="100" y="116" text-anchor="middle" ${subDir} class="sm-g-sub">${escHtml(subLabel)}</text>
      </svg>
    `;

    requestAnimationFrame(() => {
      const arc = el.querySelector(".sm-g-arc");
      if (arc) {
        arc.style.strokeDashoffset = arc.dataset.targetOffset;
      }
    });
  }

  function bind3DTilt() {
    if (sm.tiltBound) return;
    if (window.matchMedia("(pointer: coarse)").matches) return;
    sm.tiltBound = true;
    document.querySelectorAll("#tab-server-monitor .sm-tilt-card").forEach((card) => {
      card.addEventListener("mousemove", (e) => {
        const rect = card.getBoundingClientRect();
        const x = (e.clientX - rect.left) / rect.width - 0.5;
        const y = (e.clientY - rect.top) / rect.height - 0.5;
        const rotY = (x * 8).toFixed(2);
        const rotX = (-y * 8).toFixed(2);
        card.style.transform = `rotateX(${rotX}deg) rotateY(${rotY}deg) translateZ(6px)`;
        card.style.setProperty("--mx", `${((x + 0.5) * 100).toFixed(1)}%`);
        card.style.setProperty("--my", `${((y + 0.5) * 100).toFixed(1)}%`);
      });
      card.addEventListener("mouseleave", () => {
        card.style.transform = "rotateX(0deg) rotateY(0deg) translateZ(0px)";
      });
    });
  }

  function renderFleetStrip() {
    const ov = sm.overview;
    if (!ov) return;
    const sum = ov.fleet_summary || {};
    const badgesEl = document.getElementById("sm-fleet-badges");
    if (badgesEl) {
      badgesEl.innerHTML = `
        <span class="sm-mini-stat ok">● ${fmtFa(sum.online_nodes)} / ${fmtFa(sum.total_nodes)} سرور آنلاین</span>
        ${sum.critical_nodes > 0 ? `<span class="sm-mini-stat crit">🚨 ${fmtFa(sum.critical_nodes)} بحرانی</span>` : ""}
        ${sum.warning_nodes > 0 ? `<span class="sm-mini-stat warn">⚠️ ${fmtFa(sum.warning_nodes)} هشدار</span>` : ""}
        <span class="sm-mini-stat info">⚡ API گیتوی: ${fmtFa(ov.gateway_summary?.total_requests || 0)} درخواست</span>
      `;
    }

    const strip = document.getElementById("sm-fleet-strip");
    if (!strip) return;
    const nodes = ov.nodes || [];
    if (!nodes.length) {
      strip.innerHTML = `<div class="sm-empty">هیچ سروری ثبت نشده است. از بخش «سرورها، بکاپ و تنظیمات» سرور اضافه کنید.</div>`;
      return;
    }

    strip.innerHTML = nodes
      .map((n, idx) => {
        const latest = n.latest || {};
        const online = !!latest.is_online;
        const active = n.id === sm.selectedNodeId;
        const lvl = n.health_level || "unknown";
        const cpu = Number(latest.cpu_percent || 0);
        const ram = Number(latest.mem_percent || 0);
        const ping = Number(latest.api_latency_ms || 0);
        return `
          <button type="button" class="sm-node-card ${active ? "active" : ""} lvl-${lvl}" data-node-id="${n.id}" style="animation-delay:${idx * 45}ms">
            <div class="sm-node-top">
              <span class="sm-node-dot ${online ? "on" : "off"}"></span>
              <strong class="sm-node-name">${escHtml(n.name)}</strong>
              <span class="sm-health-chip lvl-${lvl}">${fmtFa(n.health_score)}/۱۰۰</span>
            </div>
            <div class="sm-node-bars">
              <div class="sm-micro-bar">
                <span>${ltr(`CPU ${cpu.toFixed(0)}%`)}</span>
                <div class="sm-bar-track"><div class="sm-bar-fill" style="width:${Math.min(100, cpu)}%;background:${cpu >= 85 ? "#ef4444" : cpu >= 65 ? "#f59e0b" : "#10b981"}"></div></div>
              </div>
              <div class="sm-micro-bar">
                <span>${ltr(`RAM ${ram.toFixed(0)}%`)}</span>
                <div class="sm-bar-track"><div class="sm-bar-fill" style="width:${Math.min(100, ram)}%;background:${ram >= 85 ? "#ef4444" : ram >= 65 ? "#f59e0b" : "#06b6d4"}"></div></div>
              </div>
            </div>
            <div class="sm-node-meta">
              <span>${online ? `پینگ ${ltr(`${ping.toFixed(0)} ms`)}` : "آفلاین"}</span>
              <span>${escHtml(n.top_issue)}</span>
            </div>
          </button>
        `;
      })
      .join("");

    strip.querySelectorAll(".sm-node-card").forEach((btn) => {
      btn.addEventListener("click", () => {
        const nid = Number(btn.dataset.nodeId);
        if (nid && nid !== sm.selectedNodeId) {
          sm.selectedNodeId = nid;
          renderFleetStrip();
          loadSelectedNodeAndGateway();
        }
      });
    });
  }

  function renderGaugesAndSpecs() {
    const d = sm.nodeData;
    if (!d) return;
    const latest = d.latest || {};
    const diag = d.diagnostics || { health_score: 0, health_level: "unknown", issues: [] };

    // 1. CPU Gauge
    renderGauge3D("sm-gauge-cpu", latest.cpu_percent || 0, {
      unit: "%",
      subText: latest.cpu_speed_mhz ? `${Math.round(latest.cpu_speed_mhz)} MHz` : undefined,
    });
    document.getElementById("sm-g-cpu-cores").textContent = `${fmtFa(latest.cpu_cores || 1)} هسته`;
    document.getElementById("sm-g-cpu-foot").innerHTML = `لود اورج: ${ltr(
      `${Number(latest.load_1 || 0).toFixed(2)} / ${Number(latest.load_5 || 0).toFixed(2)} / ${Number(latest.load_15 || 0).toFixed(2)}`
    )}`;

    // 2. RAM Gauge
    renderGauge3D("sm-gauge-ram", latest.mem_percent || 0, {
      unit: "%",
      subText: latest.mem_total_bytes ? `${fmtBytes(latest.mem_used_bytes)} / ${fmtBytes(latest.mem_total_bytes)}` : undefined,
    });
    document.getElementById("sm-g-ram-cap").innerHTML = latest.mem_total_bytes ? ltr(fmtBytes(latest.mem_total_bytes)) : "—";
    document.getElementById("sm-g-ram-foot").innerHTML = latest.swap_total_bytes
      ? `حافظه Swap: ${ltr(`${Number(latest.swap_percent || 0).toFixed(1)}% (${fmtBytes(latest.swap_used_bytes)})`)}`
      : "حافظه Swap: غیرفعال";

    // 3. Disk Gauge
    const freeDisk = Math.max(0, Number(latest.disk_total_bytes || 0) - Number(latest.disk_used_bytes || 0));
    renderGauge3D("sm-gauge-disk", latest.disk_percent || 0, {
      unit: "%",
      subText: latest.disk_total_bytes ? `${fmtBytes(latest.disk_used_bytes)} / ${fmtBytes(latest.disk_total_bytes)}` : undefined,
    });
    document.getElementById("sm-g-disk-cap").innerHTML = latest.disk_total_bytes ? ltr(fmtBytes(latest.disk_total_bytes)) : "—";
    document.getElementById("sm-g-disk-foot").innerHTML = latest.disk_total_bytes ? `فضای آزاد: ${ltr(fmtBytes(freeDisk))}` : "—";

    // 4. Composite Health Score Gauge
    renderGauge3D("sm-gauge-health", diag.health_score || 0, {
      invert: true,
      unit: "",
      subText: diag.health_level === "healthy" ? "پایدار و سالم" : diag.health_level === "warning" ? "نیاز به توجه" : "وضعیت بحرانی",
    });
    document.getElementById("sm-g-health-ping").innerHTML = ltr(`${Number(latest.api_latency_ms || 0).toFixed(0)} ms`);
    const xrayTxt = (latest.xray_state || "—").toUpperCase();
    document.getElementById("sm-g-health-foot").innerHTML = `هسته ${ltr(xrayTxt)} • آپتایم: ${escHtml(fmtUptime(latest.uptime_seconds))}`;

    // Diagnostics list + 6-point SRE threshold checklist
    const badgeEl = document.getElementById("sm-diag-status-badge");
    const lvlMap = { healthy: "🟢 سالم", warning: "🟡 هشدار", critical: "🔴 بحرانی", unknown: "⚪ نامشخص" };
    if (badgeEl) {
      badgeEl.textContent = lvlMap[diag.health_level] || "—";
      badgeEl.className = `sm-panel-badge lvl-${diag.health_level}`;
    }

    const diagList = document.getElementById("sm-diag-list");
    if (diagList) {
      const issues = diag.issues || [];
      const issuesHtml = issues
        .map((it) => {
          const icon = it.severity === "critical" ? "octagon-alert" : it.severity === "warning" ? "triangle-alert" : "check-circle-2";
          return `
            <div class="sm-diag-item sev-${escHtml(it.severity)}">
              <div class="sm-diag-icon"><i data-lucide="${icon}"></i></div>
              <div class="sm-diag-body">
                <div class="sm-diag-title">${escHtml(it.title)}</div>
                <div class="sm-diag-detail">${escHtml(it.detail)}</div>
              </div>
            </div>
          `;
        })
        .join("");

      const cores = Math.max(Number(latest.cpu_cores || 1), 1);
      const checks = [
        { label: "هسته Xray", ok: latest.xray_state === "running", val: latest.xray_state === "running" ? "فعال" : (latest.xray_state || "خطا") },
        { label: "فشار CPU", ok: Number(latest.cpu_percent || 0) < 75, val: ltr(`${Number(latest.cpu_percent || 0).toFixed(1)}%`) },
        { label: "صف پردازش (Load)", ok: Number(latest.load_1 || 0) < cores, val: ltr(`${Number(latest.load_1 || 0).toFixed(2)} / ${cores}`) },
        { label: "حافظه رم", ok: Number(latest.mem_percent || 0) < 80, val: ltr(`${Number(latest.mem_percent || 0).toFixed(1)}%`) },
        { label: "فضای دیسک", ok: Number(latest.disk_percent || 0) < 80, val: ltr(`${Number(latest.disk_percent || 0).toFixed(1)}%`) },
        { label: "پینگ API سرور", ok: Number(latest.api_latency_ms || 0) < 700, val: ltr(`${Number(latest.api_latency_ms || 0).toFixed(0)} ms`) },
      ];
      const checksHtml = `
        <div class="sm-check-grid">
          ${checks
            .map(
              (ch) => `
            <div class="sm-check-pill ${ch.ok ? "ok" : "bad"}">
              <span>${ch.ok ? "✓" : "✕"} ${escHtml(ch.label)}</span>
              <strong>${ch.val}</strong>
            </div>`
            )
            .join("")}
        </div>
      `;
      diagList.innerHTML = issuesHtml + checksHtml;
    }

    // Live Specs Grid (with proper Bidi isolation on every unit/number)
    const upBadge = document.getElementById("sm-uptime-ratio-badge");
    if (upBadge) upBadge.innerHTML = `دسترس‌پذیری بازه: ${ltr(`${Number(d.uptime_percent || 0).toFixed(1)}%`)}`;

    const specsEl = document.getElementById("sm-specs-grid");
    if (specsEl) {
      const specs = [
        { k: "وضعیت هسته Xray", v: `${latest.xray_state === "running" ? "🟢 در حال اجرا" : "🔴 " + escHtml(latest.xray_state || "نامشخص")} ${latest.xray_version ? ltr(`(v${latest.xray_version})`) : ""}` },
        { k: "کاربران آنلاین", v: `${fmtFa(latest.online_clients || 0)} نفر (کل: ${fmtFa(d.node?.last_client_count || 0)})` },
        { k: "کانکشن‌های TCP / UDP", v: `${ltr(`TCP ${Number(latest.tcp_count || 0).toLocaleString("en-US")}`)} • ${ltr(`UDP ${Number(latest.udp_count || 0).toLocaleString("en-US")}`)}` },
        { k: "سرعت لحظه‌ای شبکه", v: `${ltr(`↓ ${fmtSpeed(latest.net_down_bps)}`)} | ${ltr(`↑ ${fmtSpeed(latest.net_up_bps)}`)}` },
        { k: "ترافیک کل سرور", v: `دریافت ${ltr(fmtBytes(latest.net_recv_bytes))} | ارسال ${ltr(fmtBytes(latest.net_sent_bytes))}` },
        { k: "IP عمومی و آپتایم", v: `${ltr(latest.public_ipv4 || "—")} • ${escHtml(fmtUptime(latest.uptime_seconds))}` },
        { k: "پروسه پنل 3x-ui", v: `${fmtFa(latest.app_threads || 0)} رشته • رم ${ltr(fmtBytes(latest.app_mem_bytes))}` },
        { k: "زمان پاسخ API سرور", v: `${ltr(`${Number(latest.api_latency_ms || 0).toFixed(1)} ms`)} (${fmtFa(d.sample_count || 0)} نمونه)` },
      ];
      specsEl.innerHTML = specs
        .map(
          (s) => `
          <div class="sm-spec-tile">
            <span class="sm-spec-k">${escHtml(s.k)}</span>
            <strong class="sm-spec-v">${s.v}</strong>
          </div>`
        )
        .join("");
    }
    if (typeof refreshIcons === "function") refreshIcons();
  }

  function makeGradient(ctx, colorTop, colorBottom) {
    const g = ctx.createLinearGradient(0, 0, 0, 220);
    g.addColorStop(0, colorTop);
    g.addColorStop(1, colorBottom);
    return g;
  }

  function chartColors() {
    const dark = isDark();
    return {
      grid: dark ? "rgba(226, 238, 234, 0.08)" : "rgba(15, 23, 42, 0.07)",
      tick: dark ? "#8ea69f" : "#64748b",
      tooltipBg: dark ? "rgba(9, 20, 18, 0.95)" : "rgba(13, 33, 29, 0.94)",
      tooltipBorder: dark ? "rgba(52, 211, 153, 0.30)" : "rgba(15, 92, 77, 0.25)",
    };
  }

  function destroyChart(key) {
    if (sm.charts[key]) {
      sm.charts[key].destroy();
      delete sm.charts[key];
    }
  }

  function renderStatStrip(elId, rows) {
    const el = document.getElementById(elId);
    if (!el) return;
    el.innerHTML = rows
      .map((r) => {
        const items = r.items || [
          { k: "فعلی", v: r.cur },
          { k: "میانگین", v: r.avg },
          { k: "بیشینه", v: r.max },
        ];
        const valsHtml = items
          .map((it) => `<span>${escHtml(it.k)}: <b dir="ltr">${escHtml(it.v)}</b></span>`)
          .join("");
        return `
        <div class="sm-stat-row">
          <span class="sm-stat-lbl"><i class="sm-stat-dot" style="background:${r.color}"></i>${escHtml(r.label)}</span>
          <span class="sm-stat-vals">${valsHtml}</span>
        </div>`;
      })
      .join("");
  }

  function baseOptions(yTitle, extra = {}) {
    const c = chartColors();
    return {
      responsive: true,
      maintainAspectRatio: false,
      animation: { duration: 450, easing: "easeOutQuart" },
      interaction: { mode: "index", intersect: false },
      plugins: {
        legend: {
          position: "top",
          align: "end",
          labels: {
            color: c.tick,
            boxWidth: 10,
            boxHeight: 10,
            usePointStyle: true,
            pointStyle: "circle",
            font: { family: "Vazirmatn", size: 11 },
          },
        },
        tooltip: {
          backgroundColor: c.tooltipBg,
          borderColor: c.tooltipBorder,
          borderWidth: 1,
          titleColor: "#f8fafc",
          bodyColor: "#e2e8f0",
          padding: 10,
          cornerRadius: 8,
          titleFont: { family: "Vazirmatn", size: 12, weight: "bold" },
          bodyFont: { family: "Vazirmatn", size: 11.5 },
        },
      },
      scales: {
        x: {
          grid: { color: c.grid, drawBorder: false },
          ticks: { color: c.tick, maxTicksLimit: 6, autoSkipPadding: 18, maxRotation: 0, font: { family: "Vazirmatn", size: 10.5 } },
        },
        y: {
          beginAtZero: true,
          grid: { color: c.grid, drawBorder: false },
          ticks: { color: c.tick, font: { family: "Vazirmatn", size: 10.5 } },
          title: yTitle ? { display: true, text: yTitle, color: c.tick, font: { family: "Vazirmatn", size: 10.5 } } : { display: false },
        },
      },
      ...extra,
    };
  }

  function renderAllCharts() {
    if (typeof Chart === "undefined") return;
    const d = sm.nodeData;
    const gw = sm.gatewayData;
    const c = chartColors();

    if (d && d.series) {
      const s = d.series;
      const st = d.stats || {};
      const labels = s.labels.length ? s.labels : ["—"];

      // 1. CPU % & Load Average
      destroyChart("cpu");
      const cpuCanvas = document.getElementById("sm-chart-cpu");
      if (cpuCanvas) {
        const ctx = cpuCanvas.getContext("2d");
        const cores = Number(d.latest?.cpu_cores || 1);
        document.getElementById("sm-meta-cpu").innerHTML = `سقف اشباع لود: ${ltr(cores.toFixed(1))}`;
        sm.charts.cpu = new Chart(ctx, {
          type: "line",
          data: {
            labels,
            datasets: [
              {
                label: "CPU (%)",
                data: s.cpu,
                yAxisID: "y",
                borderColor: "#10b981",
                backgroundColor: makeGradient(ctx, "rgba(16,185,129,0.32)", "rgba(16,185,129,0.01)"),
                fill: true,
                tension: 0.35,
                borderWidth: 2,
                pointRadius: 0,
                pointHoverRadius: 4,
              },
              {
                label: "Load 1m",
                data: s.load_1,
                yAxisID: "y1",
                borderColor: "#f59e0b",
                borderWidth: 2,
                tension: 0.35,
                pointRadius: 0,
                pointHoverRadius: 4,
              },
              {
                label: "Load 5m",
                data: s.load_5,
                yAxisID: "y1",
                borderColor: "#06b6d4",
                borderWidth: 1.5,
                borderDash: [4, 3],
                tension: 0.35,
                pointRadius: 0,
              },
              {
                label: "Load 15m",
                data: s.load_15,
                yAxisID: "y1",
                borderColor: "#94a3b8",
                borderWidth: 1.3,
                borderDash: [2, 3],
                tension: 0.35,
                pointRadius: 0,
              },
            ],
          },
          options: baseOptions("CPU %", {
            scales: {
              x: { grid: { color: c.grid }, ticks: { color: c.tick, maxTicksLimit: 6, autoSkipPadding: 18, maxRotation: 0, font: { family: "Vazirmatn", size: 10.5 } } },
              y: {
                position: "left",
                min: 0,
                max: 100,
                grid: { color: c.grid },
                ticks: { color: c.tick, callback: (v) => `${v}%`, font: { family: "Vazirmatn", size: 10.5 } },
              },
              y1: {
                position: "right",
                beginAtZero: true,
                grid: { drawOnChartArea: false },
                ticks: { color: "#f59e0b", font: { family: "Vazirmatn", size: 10.5 } },
              },
            },
          }),
        });
        renderStatStrip("sm-stats-cpu", [
          { color: "#10b981", label: "CPU", cur: `${st.cpu?.current ?? 0}%`, avg: `${st.cpu?.avg ?? 0}%`, max: `${st.cpu?.max ?? 0}%` },
          { color: "#f59e0b", label: "Load 1m", cur: `${st.load_1?.current ?? 0}`, avg: `${st.load_1?.avg ?? 0}`, max: `${st.load_1?.max ?? 0}` },
        ]);
      }

      // 2. RAM & Swap %
      destroyChart("ram");
      const ramCanvas = document.getElementById("sm-chart-ram");
      if (ramCanvas) {
        const ctx = ramCanvas.getContext("2d");
        document.getElementById("sm-meta-ram").innerHTML = d.latest?.mem_total_bytes
          ? `${ltr(fmtBytes(d.latest.mem_used_bytes))} از ${ltr(fmtBytes(d.latest.mem_total_bytes))}`
          : "—";
        sm.charts.ram = new Chart(ctx, {
          type: "line",
          data: {
            labels,
            datasets: [
              {
                label: "RAM (%)",
                data: s.mem,
                borderColor: "#06b6d4",
                backgroundColor: makeGradient(ctx, "rgba(6,182,212,0.32)", "rgba(6,182,212,0.01)"),
                fill: true,
                tension: 0.35,
                borderWidth: 2,
                pointRadius: 0,
                pointHoverRadius: 4,
              },
              {
                label: "Swap (%)",
                data: s.swap,
                borderColor: "#f59e0b",
                backgroundColor: makeGradient(ctx, "rgba(245,158,11,0.18)", "rgba(245,158,11,0.0)"),
                fill: true,
                tension: 0.35,
                borderWidth: 1.6,
                borderDash: [4, 3],
                pointRadius: 0,
              },
            ],
          },
          options: baseOptions("%", {
            scales: {
              x: { grid: { color: c.grid }, ticks: { color: c.tick, maxTicksLimit: 6, autoSkipPadding: 18, maxRotation: 0, font: { family: "Vazirmatn", size: 10.5 } } },
              y: { min: 0, max: 100, grid: { color: c.grid }, ticks: { color: c.tick, callback: (v) => `${v}%`, font: { family: "Vazirmatn", size: 10.5 } } },
            },
          }),
        });
        renderStatStrip("sm-stats-ram", [
          { color: "#06b6d4", label: "RAM", cur: `${st.mem?.current ?? 0}%`, avg: `${st.mem?.avg ?? 0}%`, max: `${st.mem?.max ?? 0}%` },
        ]);
      }

      // 3. Network Bandwidth Download / Upload (MB/s)
      destroyChart("traffic");
      const trCanvas = document.getElementById("sm-chart-traffic");
      if (trCanvas) {
        const ctx = trCanvas.getContext("2d");
        const pt = d.period_traffic || {};
        document.getElementById("sm-meta-traffic").innerHTML = `حجم بازه: ${ltr(`↓ ${fmtBytes(pt.recv_bytes)}`)} | ${ltr(`↑ ${fmtBytes(pt.sent_bytes)}`)}`;
        sm.charts.traffic = new Chart(ctx, {
          type: "line",
          data: {
            labels,
            datasets: [
              {
                label: "دانلود (MB/s)",
                data: s.net_down_mbs,
                borderColor: "#06b6d4",
                backgroundColor: makeGradient(ctx, "rgba(6,182,212,0.30)", "rgba(6,182,212,0.01)"),
                fill: true,
                tension: 0.35,
                borderWidth: 2,
                pointRadius: 0,
                pointHoverRadius: 4,
              },
              {
                label: "آپلود (MB/s)",
                data: s.net_up_mbs,
                borderColor: "#10b981",
                backgroundColor: makeGradient(ctx, "rgba(16,185,129,0.24)", "rgba(16,185,129,0.01)"),
                fill: true,
                tension: 0.35,
                borderWidth: 2,
                pointRadius: 0,
                pointHoverRadius: 4,
              },
            ],
          },
          options: baseOptions("MB/s"),
        });
        renderStatStrip("sm-stats-traffic", [
          { color: "#06b6d4", label: "دانلود", cur: `${st.net_down_mbs?.current ?? 0} MB/s`, avg: `${st.net_down_mbs?.avg ?? 0} MB/s`, max: `${st.net_down_mbs?.max ?? 0} MB/s` },
          { color: "#10b981", label: "آپلود", cur: `${st.net_up_mbs?.current ?? 0} MB/s`, avg: `${st.net_up_mbs?.avg ?? 0} MB/s`, max: `${st.net_up_mbs?.max ?? 0} MB/s` },
        ]);
      }

      // 4. TCP & UDP Connections + Online Users
      destroyChart("conns");
      const cnCanvas = document.getElementById("sm-chart-conns");
      if (cnCanvas) {
        const ctx = cnCanvas.getContext("2d");
        const totC = Number(d.latest?.tcp_count || 0) + Number(d.latest?.udp_count || 0);
        document.getElementById("sm-meta-conns").textContent = `مجموع فعلی: ${fmtFa(totC)} اتصال`;
        sm.charts.conns = new Chart(ctx, {
          type: "line",
          data: {
            labels,
            datasets: [
              {
                label: "TCP",
                data: s.tcp,
                borderColor: "#14b8a6",
                backgroundColor: makeGradient(ctx, "rgba(20,184,166,0.28)", "rgba(20,184,166,0.01)"),
                fill: true,
                tension: 0.35,
                borderWidth: 2,
                pointRadius: 0,
                pointHoverRadius: 4,
              },
              {
                label: "UDP",
                data: s.udp,
                borderColor: "#f59e0b",
                backgroundColor: makeGradient(ctx, "rgba(245,158,11,0.22)", "rgba(245,158,11,0.01)"),
                fill: true,
                tension: 0.35,
                borderWidth: 2,
                pointRadius: 0,
                pointHoverRadius: 4,
              },
              {
                label: "کاربران آنلاین",
                data: s.online_clients,
                borderColor: "#38bdf8",
                borderWidth: 1.6,
                borderDash: [4, 3],
                tension: 0.35,
                pointRadius: 0,
              },
            ],
          },
          options: baseOptions("تعداد"),
        });
        renderStatStrip("sm-stats-conns", [
          { color: "#14b8a6", label: "TCP", cur: fmtFa(st.tcp?.current ?? 0), avg: fmtFa(st.tcp?.avg ?? 0), max: fmtFa(st.tcp?.max ?? 0) },
          { color: "#f59e0b", label: "UDP", cur: fmtFa(st.udp?.current ?? 0), avg: fmtFa(st.udp?.avg ?? 0), max: fmtFa(st.udp?.max ?? 0) },
        ]);
      }
    }

    // 5. API Gateway Requests (2xx / 4xx / 5xx) + Avg Latency
    if (gw && gw.series) {
      destroyChart("gateway");
      const gwCanvas = document.getElementById("sm-chart-gateway");
      const sum = gw.summary || {};
      const gs = gw.series;
      const gLabels = gs.labels.length ? gs.labels : ["—"];

      const pillsEl = document.getElementById("sm-gw-pills");
      if (pillsEl) {
        const bd = sum.breakdown || {};
        pillsEl.innerHTML = `
          <span class="sm-mini-stat ok">${ltr(`2xx: ${Number(sum.status_2xx || 0).toLocaleString("en-US")}`)}</span>
          <span class="sm-mini-stat warn">${ltr(`4xx: ${Number(sum.status_4xx || 0).toLocaleString("en-US")}`)}</span>
          <span class="sm-mini-stat ${sum.status_5xx > 0 ? "crit" : "info"}">${ltr(`5xx: ${Number(sum.status_5xx || 0).toLocaleString("en-US")}`)}</span>
          <span class="sm-mini-stat info">${ltr(`P95: ${Number(sum.p95_latency_ms || 0).toFixed(0)} ms`)}</span>
          <span class="sm-mini-stat">پنل: ${fmtFa(bd.panel || 0)} • مینی‌اپ: ${fmtFa(bd.miniapp || 0)} • پورتال: ${fmtFa(bd.portal || 0)}</span>
        `;
      }

      if (gwCanvas) {
        const ctx = gwCanvas.getContext("2d");
        sm.charts.gateway = new Chart(ctx, {
          type: "bar",
          data: {
            labels: gLabels,
            datasets: [
              {
                type: "bar",
                label: "موفق (2xx/3xx)",
                data: gs.ok,
                yAxisID: "y",
                backgroundColor: "rgba(16, 185, 129, 0.72)",
                borderRadius: 4,
                stack: "req",
              },
              {
                type: "bar",
                label: "خطای کلاینت (4xx)",
                data: gs.err4xx,
                yAxisID: "y",
                backgroundColor: "rgba(245, 158, 11, 0.85)",
                borderRadius: 4,
                stack: "req",
              },
              {
                type: "bar",
                label: "خطای سرور (5xx)",
                data: gs.err5xx,
                yAxisID: "y",
                backgroundColor: "rgba(239, 68, 68, 0.90)",
                borderRadius: 4,
                stack: "req",
              },
              {
                type: "line",
                label: "میانگین تاخیر گیتوی (ms)",
                data: gs.avg_latency_ms,
                yAxisID: "y1",
                borderColor: "#38bdf8",
                borderWidth: 2,
                tension: 0.35,
                pointRadius: 0,
                pointHoverRadius: 4,
              },
            ],
          },
          options: baseOptions("درخواست", {
            scales: {
              x: { stacked: true, grid: { color: c.grid }, ticks: { color: c.tick, maxTicksLimit: 8, autoSkipPadding: 18, maxRotation: 0, font: { family: "Vazirmatn", size: 10.5 } } },
              y: { stacked: true, beginAtZero: true, position: "left", grid: { color: c.grid }, ticks: { color: c.tick, font: { family: "Vazirmatn", size: 10.5 } } },
              y1: { beginAtZero: true, position: "right", grid: { drawOnChartArea: false }, ticks: { color: "#38bdf8", callback: (v) => `${v}ms`, font: { family: "Vazirmatn", size: 10.5 } } },
            },
          }),
        });
      }

      renderStatStrip("sm-stats-gateway", [
        {
          color: "#10b981",
          label: "درخواست‌های گیتوی",
          items: [
            { k: "مجموع بازه", v: fmtFa(sum.total_requests || 0) },
            { k: "میانگین هر بازه", v: fmtFa(gw.stats?.requests?.avg ?? 0) },
            { k: "بیشینه", v: fmtFa(gw.stats?.requests?.max ?? 0) },
          ],
        },
        {
          color: "#38bdf8",
          label: "تأخیر و خطا",
          items: [
            { k: "میانگین", v: `${sum.avg_latency_ms ?? 0} ms` },
            { k: "P95", v: `${sum.p95_latency_ms ?? 0} ms` },
            { k: "نرخ خطا", v: `${sum.error_rate_percent ?? 0}%` },
          ],
        },
      ]);

      const pathsEl = document.getElementById("sm-gw-top-paths");
      if (pathsEl) {
        const tp = gw.top_paths || [];
        pathsEl.innerHTML = tp.length
          ? tp.map((p) => `<span class="sm-route-chip"><code dir="ltr">${escHtml(p.path)}</code><b>${fmtFa(p.count)}</b></span>`).join("")
          : `<span class="muted">هنوز درخواستی ثبت نشده است.</span>`;
      }
    }
  }

  async function loadSelectedNodeAndGateway() {
    if (!sm.selectedNodeId) return;
    try {
      const [nd, gw] = await Promise.all([
        api(`/api/server-monitor/nodes/${sm.selectedNodeId}/metrics?range=${encodeURIComponent(sm.range)}`),
        api(`/api/server-monitor/gateway?range=${encodeURIComponent(sm.range)}`),
      ]);
      sm.nodeData = nd;
      sm.gatewayData = gw;
      renderGaugesAndSpecs();
      renderAllCharts();
      bind3DTilt();
    } catch (err) {
      if (typeof toast === "function") toast(err.message, "error");
    }
  }

  async function loadServerMonitorTab() {
    try {
      const ov = await api(`/api/server-monitor/overview?range=${encodeURIComponent(sm.range)}`);
      sm.overview = ov;
      const nodes = ov.nodes || [];
      if (!sm.selectedNodeId || !nodes.some((n) => n.id === sm.selectedNodeId)) {
        sm.selectedNodeId = nodes.length ? nodes[0].id : null;
      }
      renderFleetStrip();
      await loadSelectedNodeAndGateway();
      scheduleAutoRefresh();
    } catch (err) {
      if (typeof toast === "function") toast(err.message, "error");
    }
  }

  function pauseServerMonitorAutoRefresh() {
    if (sm.timer) {
      clearInterval(sm.timer);
      sm.timer = null;
    }
  }

  function scheduleAutoRefresh() {
    pauseServerMonitorAutoRefresh();
    const tabEl = document.getElementById("tab-server-monitor");
    if (!tabEl || !tabEl.classList.contains("active")) return;
    if (sm.refreshMs > 0) {
      sm.timer = setInterval(() => {
        if (document.getElementById("tab-server-monitor")?.classList.contains("active")) {
          loadServerMonitorTab();
        } else {
          pauseServerMonitorAutoRefresh();
        }
      }, sm.refreshMs);
    }
  }

  // Event listeners
  document.querySelectorAll("#sm-range-group .sm-range-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      sm.range = btn.dataset.range || "24h";
      document.querySelectorAll("#sm-range-group .sm-range-btn").forEach((b) => b.classList.toggle("active", b === btn));
      loadServerMonitorTab();
    });
  });

  document.getElementById("sm-refresh-select")?.addEventListener("change", (e) => {
    sm.refreshMs = Number(e.target.value || 0);
    scheduleAutoRefresh();
  });

  document.getElementById("sm-btn-collect")?.addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    try {
      await api("/api/server-monitor/collect-now", { method: "POST" });
      if (typeof toast === "function") toast("متریک‌های لحظه‌ای همه سرورها بروزرسانی شد.");
      await loadServerMonitorTab();
    } catch (err) {
      if (typeof toast === "function") toast(err.message, "error");
    } finally {
      btn.disabled = false;
    }
  });

  window.loadServerMonitorTab = loadServerMonitorTab;
  window.pauseServerMonitorAutoRefresh = pauseServerMonitorAutoRefresh;
  window.rerenderServerMonitorCharts = () => {
    if (sm.nodeData || sm.gatewayData) {
      renderAllCharts();
    }
  };
})();

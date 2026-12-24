/* ==========================================================================
   Meridian — Theme-Synced Slim ECharts Wrapper (FT / Economist Visual Spec)
   Reads live CSS custom properties from :root / [data-theme="dark"].
   Features: unit-aware axis & tooltip formatting, crisp bar widths & direct
   value labels, institutional palette, event-date markers, reduced-motion.
   ========================================================================== */
(function () {
  "use strict";

  const instances = [];

  function cssVar(name, fallback) {
    const val = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
    return val || fallback;
  }

  function themePalette() {
    return {
      paper: cssVar("--paper", "#f7f7f4"),
      white: cssVar("--white", "#fdfdfb"),
      ink: cssVar("--ink", "#171916"),
      muted: cssVar("--muted", "#4b4e46"),
      line: cssVar("--line", "#d6d7cf"),
      accent: cssVar("--accent", "#e85d35"),
      accentDark: cssVar("--accent-dark", "#b8401b"),
      kept: cssVar("--kept", "#14693b"),
      partial: cssVar("--partial", "#8a5305"),
      broken: cssVar("--broken", "#b02a20"),
      mono: cssVar("--mono", "IBM Plex Mono, monospace"),
      sans: cssVar("--font-sans", "Inter, sans-serif"),
    };
  }

  function fmtVal(val, unit, compact) {
    if (val === null || val === undefined || isNaN(Number(val))) return "—";
    const n = Number(val);
    const u = String(unit || "");
    if (u.toLowerCase().includes("billion")) {
      return "$" + (Math.abs(n) >= 100 && compact ? n.toFixed(0) : n.toFixed(1)) + "B";
    }
    if (u === "%" || u === "% of GDP") {
      return n.toFixed(compact && Math.abs(n) >= 10 ? 0 : 1) + "%";
    }
    if (u.toLowerCase().includes("usd/bbl") || u.toLowerCase().includes("usd/")) {
      return "$" + (Math.abs(n) >= 100 ? n.toFixed(0) : n.toFixed(1));
    }
    if (u.toLowerCase().includes("index")) {
      return n.toFixed(compact ? 0 : 1);
    }
    if (u.toLowerCase().includes("ships")) {
      return Math.round(n) + (compact ? "" : " ships");
    }
    return Math.abs(n) >= 100 ? n.toFixed(0) : n.toFixed(2).replace(/\.00$/, "");
  }

  function buildOption(spec) {
    const p = themePalette();
    // Institutional FT/Economist editorial palette: Orange accent, Deep Ink, Forest Green, Amber, Slate
    const colors = [p.accent, p.ink, p.kept, p.partial, p.broken];
    const seriesList = Array.isArray(spec.series) ? spec.series : [];
    const unit = String(spec.unit || "");

    const xList = [];
    const xSeen = new Set();
    seriesList.forEach((s) => {
      (s.points || []).forEach((pt) => {
        const k = String(pt.x);
        if (!xSeen.has(k)) {
          xSeen.add(k);
          xList.push(k);
        }
      });
    });
    const isTimeAxis = xList.length > 0 && xList.every((x) => /^\d{4}(?:-\d{2}){0,2}$/.test(x));
    const xLabels = isTimeAxis ? xList.sort() : xList;
    const isBar = spec.chart_type === "bar" || spec.chart_type === "stacked_bar";
    const isHorizontalBar = spec.chart_type === "bar" && !isTimeAxis && xLabels.length >= 2 && xLabels.length <= 6;
    const showBarLabels = isBar && xLabels.length <= 7 && seriesList.length <= 3;

    // Event-date vertical marker
    let markerX = null;
    if (isTimeAxis && spec.event_date && xLabels.length) {
      const ev = String(spec.event_date);
      if (xLabels.includes(ev)) markerX = ev;
      else if (xLabels.includes(ev.slice(0, 7))) markerX = ev.slice(0, 7);
      else if (xLabels.includes(ev.slice(0, 4))) markerX = ev.slice(0, 4);
    }

    const eSeries = seriesList.map((s, idx) => {
      const ptMap = {};
      (s.points || []).forEach((pt) => {
        ptMap[String(pt.x)] = pt.y;
      });
      const chartType = isBar ? "bar" : "line";
      const obj = {
        name: s.name || "Series",
        type: chartType,
        data: xLabels.map((x) => (ptMap[x] !== undefined ? ptMap[x] : null)),
        smooth: false,
        symbolSize: xLabels.length > 24 ? 0 : 5,
        showSymbol: xLabels.length <= 16,
        lineStyle: { width: idx === 0 ? 2.5 : 2 },
      };

      if (isBar) {
        obj.barMaxWidth = isHorizontalBar ? 24 : 28;
        obj.barGap = "18%";
        obj.barCategoryGap = "28%";
        obj.itemStyle = {
          borderRadius: isHorizontalBar ? [0, 2, 2, 0] : [2, 2, 0, 0],
        };
        if (showBarLabels) {
          obj.label = {
            show: true,
            position: isHorizontalBar ? "right" : "top",
            distance: 5,
            color: p.ink,
            fontFamily: p.mono,
            fontSize: 11,
            fontWeight: 600,
            formatter: function (params) {
              return fmtVal(params.value, unit, true);
            },
          };
        }
      }

      if (spec.chart_type === "stacked_bar") obj.stack = "total";
      if (spec.chart_type === "area") obj.areaStyle = { opacity: 0.12 };
      if (idx === 0 && markerX && !isBar) {
        obj.markLine = {
          silent: true,
          symbol: "none",
          lineStyle: { color: p.accent, type: "dashed", width: 1.5 },
          label: {
            formatter: "Event: " + spec.event_date,
            color: p.accent,
            fontFamily: p.mono,
            fontSize: 10,
            position: "insideEndTop",
          },
          data: [{ xAxis: markerX }],
        };
      }
      return obj;
    });

    const catAxis = {
      type: "category",
      data: xLabels,
      axisLine: { lineStyle: { color: p.line } },
      axisTick: { show: !isBar, lineStyle: { color: p.line } },
      axisLabel: { color: p.muted, fontFamily: p.mono, fontSize: 11, margin: 10 },
    };
    const valAxis = {
      type: "value",
      name: unit && !unit.includes("Billion") && unit !== "%" ? unit : "",
      nameTextStyle: { color: p.muted, fontFamily: p.mono, fontSize: 10.5, padding: [0, 0, 4, 0] },
      splitLine: { lineStyle: { color: p.line, type: "dashed", opacity: 0.55 } },
      axisLabel: {
        color: p.muted,
        fontFamily: p.mono,
        fontSize: 11,
        formatter: function (v) {
          return fmtVal(v, unit, true);
        },
      },
    };

    const isMobile = typeof window !== "undefined" && window.innerWidth <= 640;

    return {
      animation: !window.matchMedia("(prefers-reduced-motion: reduce)").matches,
      backgroundColor: "transparent",
      color: colors,
      textStyle: { fontFamily: p.sans, color: p.ink },
      tooltip: {
        trigger: "axis",
        confine: true,
        axisPointer: { type: isBar ? "shadow" : "line", shadowStyle: { color: "rgba(128,128,128,0.08)" } },
        backgroundColor: p.white,
        borderColor: p.line,
        borderWidth: 1,
        padding: isMobile ? [6, 9] : [8, 12],
        textStyle: { color: p.ink, fontFamily: p.mono, fontSize: isMobile ? 11 : 12 },
        valueFormatter: function (v) {
          return fmtVal(v, unit, false);
        },
      },
      legend: {
        type: "scroll",
        top: 0,
        left: 0,
        itemWidth: isMobile ? 11 : 14,
        itemHeight: 8,
        itemGap: isMobile ? 10 : 16,
        textStyle: { color: p.muted, fontFamily: p.mono, fontSize: isMobile ? 10 : 11 },
      },
      grid: {
        left: isMobile ? 6 : 16,
        right: isHorizontalBar ? (isMobile ? 40 : 54) : (isMobile ? 10 : 18),
        top: showBarLabels && !isHorizontalBar ? (isMobile ? 38 : 44) : (isMobile ? 32 : 38),
        bottom: isMobile ? 18 : 24,
        containLabel: true,
      },
      xAxis: isHorizontalBar ? valAxis : catAxis,
      yAxis: isHorizontalBar ? catAxis : valAxis,
      series: eSeries,
    };
  }

  function renderChartEl(el) {
    if (!window.echarts || !el) return;
    const raw = el.getAttribute("data-chart-spec");
    if (!raw) return;
    let spec;
    try {
      spec = JSON.parse(raw);
    } catch (_) {
      return;
    }
    const existing = window.echarts.getInstanceByDom(el);
    const chart = existing || window.echarts.init(el, null, { renderer: "canvas" });
    chart.setOption(buildOption(spec), true);
    el.classList.add("is-ready");
    if (!existing) {
      instances.push({ el, chart, spec });
      if (window.ResizeObserver) {
        new ResizeObserver(() => chart.resize()).observe(el);
      }
    }
  }

  function refreshAllThemes() {
    instances.forEach((item) => {
      item.chart.setOption(buildOption(item.spec), true);
    });
  }

  function initAll() {
    document.querySelectorAll(".js-meridian-chart").forEach(renderChartEl);

    new MutationObserver(() => refreshAllThemes()).observe(document.documentElement, {
      attributes: true,
      attributeFilter: ["data-theme"],
    });

    document.addEventListener("click", (e) => {
      const tab = e.target.closest(".js-chart-tab");
      if (tab) {
        const targetId = tab.getAttribute("data-target-chart");
        document.querySelectorAll(".js-chart-tab").forEach((b) => b.classList.remove("active"));
        tab.classList.add("active");
        document.querySelectorAll(".js-chart-panel").forEach((panel) => {
          const show = panel.id === targetId;
          panel.style.display = show ? "block" : "none";
          if (show) {
            const stage = panel.querySelector(".js-meridian-chart");
            if (stage) {
              renderChartEl(stage);
              const inst = window.echarts && window.echarts.getInstanceByDom(stage);
              if (inst) inst.resize();
            }
          }
        });
      }

      const copyBtn = e.target.closest(".js-copy-embed");
      if (copyBtn) {
        const embedUrl = window.location.origin + copyBtn.getAttribute("data-embed-path");
        const snippet = `<iframe src="${embedUrl}" width="100%" height="380" style="border:1px solid #d6d7cf;" loading="lazy"></iframe>`;
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(snippet).then(() => {
            const orig = copyBtn.textContent;
            copyBtn.textContent = "Embed Copied";
            setTimeout(() => { copyBtn.textContent = orig; }, 1800);
          });
        }
      }
    });
  }

  function resizeVisibleCharts() {
    document.querySelectorAll(".js-meridian-chart").forEach((stage) => {
      if (stage.offsetParent !== null) {
        renderChartEl(stage);
        const inst = window.echarts && window.echarts.getInstanceByDom(stage);
        if (inst) inst.resize();
      }
    });
  }
  window.meridianResizeCharts = resizeVisibleCharts;

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initAll);
  } else {
    initAll();
  }
})();

/* ==========================================================================
   Meridian — Theme-Synced Slim ECharts Wrapper (Light & Dark Auto-Sync)
   Reads live CSS custom properties from :root / [data-theme="dark"].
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
      kept: cssVar("--kept", "#14693b"),
      partial: cssVar("--partial", "#8a5305"),
      broken: cssVar("--broken", "#b02a20"),
      mono: cssVar("--mono", "IBM Plex Mono, monospace"),
      sans: cssVar("--font-sans", "Inter, sans-serif"),
    };
  }

  function buildOption(spec) {
    const p = themePalette();
    const colors = [p.accent, p.kept, p.partial, p.ink, p.broken];
    const seriesList = Array.isArray(spec.series) ? spec.series : [];

    // Unified sorted X axis (keep natural order for non-date category comparisons)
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
    const isHorizontalBar = spec.chart_type === "bar" && !isTimeAxis && xLabels.length >= 2 && xLabels.length <= 6;

    // Event-date vertical marker matching exact X label or YYYY-MM / YYYY prefix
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
      const chartType = spec.chart_type === "bar" || spec.chart_type === "stacked_bar" ? "bar" : "line";
      const obj = {
        name: s.name || "Series",
        type: chartType,
        data: xLabels.map((x) => (ptMap[x] !== undefined ? ptMap[x] : null)),
        smooth: false,
        symbolSize: 5,
        lineStyle: { width: 2 },
      };
      if (isHorizontalBar) {
        obj.barMaxWidth = 28;
        obj.label = {
          show: true,
          position: "right",
          color: p.ink,
          fontFamily: p.mono,
          fontSize: 11,
        };
      }
      if (spec.chart_type === "stacked_bar") obj.stack = "total";
      if (spec.chart_type === "area") obj.areaStyle = { opacity: 0.14 };
      if (idx === 0 && markerX) {
        obj.markLine = {
          silent: true,
          symbol: "none",
          lineStyle: { color: p.accent, type: "dashed", width: 1.5 },
          label: {
            formatter: "Event: " + spec.event_date,
            color: p.accent,
            fontFamily: p.mono,
            fontSize: 10,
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
      axisLabel: { color: p.muted, fontFamily: p.mono, fontSize: 11 },
    };
    const valAxis = {
      type: "value",
      name: spec.unit || "",
      nameTextStyle: { color: p.muted, fontFamily: p.mono, fontSize: 11 },
      splitLine: { lineStyle: { color: p.line, type: "dashed" } },
      axisLabel: { color: p.muted, fontFamily: p.mono, fontSize: 11 },
    };

    return {
      animation: !window.matchMedia("(prefers-reduced-motion: reduce)").matches,
      backgroundColor: "transparent",
      color: colors,
      textStyle: { fontFamily: p.sans, color: p.ink },
      tooltip: {
        trigger: "axis",
        backgroundColor: p.white,
        borderColor: p.line,
        borderWidth: 1,
        textStyle: { color: p.ink, fontFamily: p.mono, fontSize: 12 },
      },
      legend: {
        top: 0,
        left: 0,
        textStyle: { color: p.muted, fontFamily: p.mono, fontSize: 11 },
      },
      grid: { left: 48, right: isHorizontalBar ? 42 : 18, top: 38, bottom: 32, containLabel: true },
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

    // Watch data-theme changes on <html> to re-theme charts seamlessly
    new MutationObserver(() => refreshAllThemes()).observe(document.documentElement, {
      attributes: true,
      attributeFilter: ["data-theme"],
    });

    // Chart tab switcher on Dossier detail page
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

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initAll);
  } else {
    initAll();
  }
})();

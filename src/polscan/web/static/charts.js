// Renders a Chart.js chart for every <canvas data-chart="ID">, from the JSON in
// <script type="application/json" id="ID">: {"type", "labels", "datasets", "x_title", "y_title"}
// and the optional keys "horizontal", "stacked", "value_max" and "links" (see
// polscan/web/charts.py). A click on a bar or point that has a link opens it.
// Put the canvas into <div class="chart"> (app.css gives it its height) and keep the JSON next
// to it, so that an HTMX swap replaces both. Colours come from the custom properties of
// app.css. Loaded with "defer", after chart.umd.js; no inline script is needed
// (Content-Security-Policy).
(function () {
  "use strict";

  var SERIES_SLOTS = 5;
  var COMPACT = new Intl.NumberFormat("en", { notation: "compact", maximumFractionDigits: 1 });

  function cssValue(name, fallback) {
    var value = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
    return value || fallback;
  }

  function theme() {
    var series = [];
    for (var i = 1; i <= SERIES_SLOTS; i++) {
      series.push(cssValue("--series-" + i, "#0fa3c7"));
    }
    return {
      text: cssValue("--muted", "#8b98b8"),
      strong: cssValue("--fg", "#d7e1f4"),
      grid: cssValue("--grid", "#1a2338"),
      axis: cssValue("--border", "#243049"),
      surface: cssValue("--panel", "#0d1220"),
      series: series
    };
  }

  // Only paths of this site: a link never leaves the origin. The URL parser decides, because
  // it also reads "/\\host" and "/<tab>/host" as another site.
  function safeLink(url) {
    if (typeof url !== "string" || url.charAt(0) !== "/") {
      return null;
    }
    try {
      return new URL(url, window.location.origin).origin === window.location.origin ? url : null;
    } catch (err) {
      return null;
    }
  }

  function linkOf(spec, datasetIndex, index) {
    var dataset = (spec.datasets || [])[datasetIndex] || {};
    var own = Array.isArray(dataset.links) ? dataset.links[index] : null;
    var shared = Array.isArray(spec.links) ? spec.links[index] : null;
    return safeLink(own) || safeLink(shared);
  }

  function colorOf(dataset, position, colors) {
    if (typeof dataset.color_var === "string" && /^--[a-z0-9-]+$/.test(dataset.color_var)) {
      return cssValue(dataset.color_var, colors.series[0]);
    }
    var slot = Number.isInteger(dataset.slot) ? dataset.slot : position + 1;
    return colors.series[(slot - 1) % SERIES_SLOTS];
  }

  function styled(dataset, position, spec, colors) {
    var color = colorOf(dataset, position, colors);
    var out = Object.assign({}, dataset);
    delete out.links;
    delete out.slot;
    delete out.color_var;
    out.backgroundColor = color;
    if (spec.type === "line") {
      out.borderColor = color;
      out.borderWidth = 2;
      out.pointRadius = 2;
      out.pointHoverRadius = 5;
      out.pointHitRadius = 12;
    } else {
      out.borderRadius = 4;
      out.maxBarThickness = 28;
      out.hoverBackgroundColor = color;
      // A gap in the colour of the surface between the segments of a stack.
      out.borderColor = colors.surface;
      out.borderWidth = spec.stacked ? 1 : 0;
    }
    return out;
  }

  function scale(title, isValue, spec, colors) {
    var out = {
      stacked: Boolean(spec.stacked),
      title: { display: Boolean(title), text: title || "", color: colors.text },
      ticks: { color: colors.text },
      border: { color: colors.axis },
      grid: { display: isValue, color: colors.grid }
    };
    if (isValue) {
      out.beginAtZero = spec.type !== "line";
      out.ticks.callback = function (value) {
        return typeof value === "number" ? COMPACT.format(value) : value;
      };
      if (typeof spec.value_max === "number") {
        out.max = spec.value_max;
      }
    }
    return out;
  }

  // The element under the pointer; for a chart with one dataset the whole column counts.
  function elementAt(chart, event, spec) {
    var found = chart.getElementsAtEventForMode(event, "nearest", { intersect: true }, false);
    if (!found.length && (spec.datasets || []).length === 1) {
      // Along the axis of the labels: the row of a horizontal chart, else the column.
      var axis = spec.horizontal ? "y" : "x";
      found = chart.getElementsAtEventForMode(event, "index", { intersect: false, axis: axis }, false);
    }
    return found.length ? found[0] : null;
  }

  function destroy(canvas) {
    var chart = typeof Chart === "undefined" ? null : Chart.getChart(canvas);
    if (chart) {
      chart.destroy();
    }
  }

  function render(canvas) {
    if (typeof Chart === "undefined") {
      return;
    }
    var source = document.getElementById(canvas.dataset.chart);
    if (!source) {
      return;
    }
    var spec;
    try {
      spec = JSON.parse(source.textContent);
    } catch (err) {
      return;
    }
    var colors = theme();
    var datasets = (spec.datasets || []).map(function (dataset, position) {
      return styled(dataset, position, spec, colors);
    });
    var horizontal = Boolean(spec.horizontal);
    destroy(canvas);
    new Chart(canvas, {
      type: spec.type || "line",
      data: { labels: spec.labels || [], datasets: datasets },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        animation: false,
        indexAxis: horizontal ? "y" : "x",
        interaction: { mode: "index", intersect: false, axis: horizontal ? "y" : "x" },
        scales: {
          x: scale(spec.x_title, horizontal, spec, colors),
          y: scale(spec.y_title, !horizontal, spec, colors)
        },
        plugins: {
          legend: {
            display: datasets.length > 1,
            labels: { color: colors.text, boxWidth: 12, boxHeight: 12 }
          },
          tooltip: {
            backgroundColor: colors.surface,
            borderColor: colors.axis,
            borderWidth: 1,
            titleColor: colors.strong,
            bodyColor: colors.strong,
            footerColor: colors.text,
            footerFont: { weight: "normal" },
            callbacks: {
              footer: function (items) {
                for (var i = 0; i < items.length; i++) {
                  if (linkOf(spec, items[i].datasetIndex, items[i].dataIndex)) {
                    return "Select to open the list";
                  }
                }
                return "";
              }
            }
          }
        },
        onHover: function (event, active, chart) {
          var element = event.native ? elementAt(chart, event.native, spec) : null;
          var link = element ? linkOf(spec, element.datasetIndex, element.index) : null;
          chart.canvas.style.cursor = link ? "pointer" : "default";
        },
        onClick: function (event, active, chart) {
          var element = event.native ? elementAt(chart, event.native, spec) : null;
          var link = element ? linkOf(spec, element.datasetIndex, element.index) : null;
          if (link) {
            window.location.assign(link);
          }
        }
      }
    });
  }

  function isChartCanvas(node) {
    return node instanceof Element && node.matches("canvas[data-chart]");
  }

  function renderAll(root) {
    if (isChartCanvas(root)) {
      render(root);
    }
    var canvases = root.querySelectorAll("canvas[data-chart]");
    for (var i = 0; i < canvases.length; i++) {
      render(canvases[i]);
    }
  }

  document.addEventListener("DOMContentLoaded", function () {
    renderAll(document);
  });
  // Content swapped in by HTMX (also when it restores a page from its history).
  document.addEventListener("htmx:afterSwap", function (event) {
    renderAll(event.target);
  });
  // HTMX fires this for every element it removes: release the chart of a removed canvas.
  document.addEventListener("htmx:beforeCleanupElement", function (event) {
    if (isChartCanvas(event.target)) {
      destroy(event.target);
    }
  });
})();

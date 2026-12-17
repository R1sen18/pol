// Renders a Chart.js chart for every <canvas data-chart="ID">, from the JSON in
// <script type="application/json" id="ID">: {"type", "labels", "datasets", "x_title", "y_title"}.
// Put the canvas into <div class="chart"> (app.css gives it its height) and keep the JSON next
// to it, so that an HTMX swap replaces both.
// Loaded with "defer", after chart.umd.js; no inline script is needed (Content-Security-Policy).
(function () {
  "use strict";

  function axis(title) {
    return { title: { display: Boolean(title), text: title || "" } };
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
    var datasets = spec.datasets || [];
    destroy(canvas);
    new Chart(canvas, {
      type: spec.type || "line",
      data: { labels: spec.labels || [], datasets: datasets },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        animation: false,
        scales: { x: axis(spec.x_title), y: axis(spec.y_title) },
        plugins: { legend: { display: datasets.length > 1 } }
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

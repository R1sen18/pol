// Renders a Chart.js chart for every <canvas data-chart="ID">, from the JSON in
// <script type="application/json" id="ID">: {"type", "labels", "datasets", "x_title", "y_title"}.
// Loaded with "defer", after chart.umd.js; no inline script is needed (Content-Security-Policy).
(function () {
  "use strict";

  function axis(title) {
    return { title: { display: Boolean(title), text: title || "" } };
  }

  function render(canvas) {
    if (canvas.dataset.chartRendered === "1" || typeof Chart === "undefined") {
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
    canvas.dataset.chartRendered = "1";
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

  function renderAll(root) {
    var canvases = (root || document).querySelectorAll("canvas[data-chart]");
    for (var i = 0; i < canvases.length; i++) {
      render(canvases[i]);
    }
  }

  document.addEventListener("DOMContentLoaded", function () {
    renderAll(document);
  });
  // Charts inside content swapped in by HTMX.
  document.addEventListener("htmx:afterSwap", function (event) {
    renderAll(event.target);
  });
})();

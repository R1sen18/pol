// Sorts the rows of a <table class="sortable"> when a column header is selected.
// A header takes part when it carries data-sort="num" or data-sort="text". The first selection
// puts the highest numbers (or A before Z) first, the next one reverses the order. A cell is
// compared by its data-value attribute when it has one, else by its text. Rows that have no
// number in a numeric column stay at the end in both directions.
// Only the rows in the page are sorted: a table that shows one page of a longer list says so
// next to it. Loaded with "defer"; no inline script is needed (Content-Security-Policy).
(function () {
  "use strict";

  function cellValue(row, column, numeric) {
    var cell = row.cells[column];
    if (!cell) {
      return numeric ? NaN : "";
    }
    var raw = cell.dataset.value !== undefined ? cell.dataset.value : cell.textContent;
    raw = raw.trim();
    if (!numeric) {
      return raw.toLowerCase();
    }
    var cleaned = raw.replace(/[$,%\s]/g, "");
    return cleaned === "" ? NaN : Number(cleaned);
  }

  function compare(a, b, numeric, descending) {
    if (numeric) {
      var aMissing = Number.isNaN(a);
      var bMissing = Number.isNaN(b);
      if (aMissing || bMissing) {
        return aMissing === bMissing ? 0 : aMissing ? 1 : -1;
      }
      return descending ? b - a : a - b;
    }
    var order = a < b ? -1 : a > b ? 1 : 0;
    return descending ? -order : order;
  }

  function sortBy(table, header, descending) {
    var numeric = header.dataset.sort === "num";
    var column = header.cellIndex;
    var body = table.tBodies[0];
    if (!body) {
      return;
    }
    var rows = Array.prototype.map.call(body.rows, function (row, position) {
      return { row: row, position: position, value: cellValue(row, column, numeric) };
    });
    rows.sort(function (a, b) {
      return compare(a.value, b.value, numeric, descending) || a.position - b.position;
    });
    rows.forEach(function (entry) {
      body.appendChild(entry.row);
    });
    var headers = table.tHead.querySelectorAll("th[data-sort]");
    for (var i = 0; i < headers.length; i++) {
      headers[i].removeAttribute("aria-sort");
    }
    header.setAttribute("aria-sort", descending ? "descending" : "ascending");
  }

  // Idempotent: a page that HTMX restores from its history already carries the buttons.
  function enhance(table) {
    if (!table.tHead) {
      return;
    }
    var headers = table.tHead.querySelectorAll("th[data-sort]");
    Array.prototype.forEach.call(headers, function (header) {
      if (header.querySelector("button.sort")) {
        return;
      }
      var button = document.createElement("button");
      button.type = "button";
      button.className = "sort";
      while (header.firstChild) {
        button.appendChild(header.firstChild);
      }
      header.appendChild(button);
    });
  }

  function enhanceAll(root) {
    if (root instanceof Element && root.matches("table.sortable")) {
      enhance(root);
    }
    var tables = root.querySelectorAll("table.sortable");
    for (var i = 0; i < tables.length; i++) {
      enhance(tables[i]);
    }
  }

  document.addEventListener("DOMContentLoaded", function () {
    enhanceAll(document);
  });
  // One listener for every table, so that buttons restored from the HTMX history work too.
  document.addEventListener("click", function (event) {
    var button = event.target instanceof Element ? event.target.closest("button.sort") : null;
    var header = button ? button.closest("th[data-sort]") : null;
    var table = header ? header.closest("table.sortable") : null;
    if (!table) {
      return;
    }
    var current = header.getAttribute("aria-sort");
    var descending = current ? current === "ascending" : header.dataset.sort === "num";
    sortBy(table, header, descending);
  });
  // Tables swapped in by HTMX.
  document.addEventListener("htmx:afterSwap", function (event) {
    enhanceAll(event.target);
  });
})();

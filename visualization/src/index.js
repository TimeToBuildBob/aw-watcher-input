const aw_client = require("aw-client");
// Browserify doesn't understand the "exports" field in chart.js's package.json,
// so require the UMD build directly.
const Chart = require("chart.js/dist/chart.umd.js");
const { binEvents } = require("./bins");

const url = new URL(window.location.href); // www.test.com/?filename=test

// Helper for sum-reduce
function add(accumulator, a) {
  return accumulator + a;
}

const VALID_THEMES = ["light", "dark", "auto"];

function normalizeTheme(theme) {
  return VALID_THEMES.includes(theme) ? theme : null;
}

function getStoredThemePreference() {
  try {
    return normalizeTheme(localStorage.getItem("theme"));
  } catch (_err) {
    return null;
  }
}

function resolveThemePreference() {
  return getStoredThemePreference() || "auto";
}

function resolveActualTheme(themePreference) {
  if (themePreference === "light" || themePreference === "dark") {
    return themePreference;
  }

  if (window.matchMedia) {
    return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  }
  return "light";
}

let chart;
let chartEvents;

function applyTheme(actualTheme) {
  document.documentElement.dataset.theme = actualTheme;

  // Letters and grid lines of the chart (light: the defaults of Chart.js)
  const dark = actualTheme === "dark";
  Chart.defaults.color = dark ? "#e4e9f2" : "#666";
  Chart.defaults.borderColor = dark ? "rgba(228, 233, 242, 0.15)" : "rgba(0, 0, 0, 0.1)";
  // A chart keeps the colours it was made with, so make a new one
  if (chart) {
    chart.destroy();
    renderChart(chartEvents);
  }
}

function applyCurrentTheme() {
  const themePreference = resolveThemePreference();
  const actualTheme = resolveActualTheme(themePreference);
  applyTheme(actualTheme);
}

function installThemeSync() {
  window.addEventListener("storage", (event) => {
    if (event.key === "theme") {
      applyCurrentTheme();
    }
  });

  if (!window.matchMedia) {
    return;
  }

  const mediaQuery = window.matchMedia("(prefers-color-scheme: dark)");
  const onSystemThemeChange = () => {
    if (resolveThemePreference() === "auto") {
      applyCurrentTheme();
    }
  };

  if (mediaQuery.addEventListener) {
    mediaQuery.addEventListener("change", onSystemThemeChange);
  } else if (mediaQuery.addListener) {
    mediaQuery.addListener(onSystemThemeChange);
  }
}

// TODO: Avoid testing-port assumption
const testing = url.port != 5600;

let today_start = new Date();
today_start.setHours(0, 0, 0, 0);

let today_end = new Date();
today_end.setHours(23, 59, 59, 999);

const start = url.searchParams.get("start") || today_start;
const end = url.searchParams.get("end") || today_end;
const hostname = url.searchParams.get("hostname");
//console.log(hostname, start, end);

const aw = new aw_client.AWClient("aw-watcher-input", {
  testing: testing,
  baseURL: url.origin,
});

function renderChart(events) {
  chartEvents = events;
  const { labels, presses, clicks } = binEvents(events, start, end);
  chart = new Chart(document.getElementById("chart"), {
    type: "bar",
    data: {
      labels: labels,
      datasets: [
        { label: "Key presses", data: presses, backgroundColor: "#4e79a7" },
        { label: "Mouse clicks", data: clicks, backgroundColor: "#f28e2b" },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      animation: false,
      interaction: { mode: "index", intersect: false },
      scales: {
        y: { beginAtZero: true, ticks: { precision: 0 } },
      },
    },
  });
}

function load() {
  applyCurrentTheme();
  installThemeSync();

  const statusEl = document.getElementById("status");
  const pressesEl = document.getElementById("presses");
  const clicksEl = document.getElementById("clicks");
  const bucketName = `aw-watcher-input_${hostname}`;

  aw.getBuckets()
    .then((bs) => {
      if (bs[bucketName] === undefined) {
        throw `no bucket called ${bucketName}`;
      }
    })
    .then(() => {
      return aw.getEvents(bucketName, { start: start, end: end });
    })
    .then((events) => {
      console.debug(events);
      const presses = events.map((e) => e.data.presses || 0).reduce(add, 0);
      const clicks = events.map((e) => e.data.clicks || 0).reduce(add, 0);
      pressesEl.append(presses);
      clicksEl.append(clicks);
      renderChart(events);
    })
    .catch((msg) => statusEl.append(msg));
}

load();

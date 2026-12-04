// Illustrative data only. This demo never calls the market or Discord.
const samples = {
  "24h": { label: "24 hours", asks: [52, 50.8, 48, 47.8, 49.5, 48.5, 50.4, 53.6, 51, 49.3, 48.2] },
  "7d": { label: "7 days", asks: [51, 48, 54, 47, 42.5, 48, 47, 52, 47.5, 56.4, 61, 55, 50.3, 53, 45.5, 48, 47, 54.4, 51.4, 54.4, 49.4, 50.8, 48.2] },
  "14d": { label: "14 days", asks: [57, 48, 44, 49, 51, 47, 43, 41.5, 51, 56, 61, 59, 49, 50, 46, 54, 49, 48.2] },
  "30d": { label: "30 days", asks: [62, 67, 59, 63, 54, 56, 48, 52, 54, 46, 43, 46, 40.3, 51, 48, 56, 61, 55, 51, 54, 49, 48.2] },
};

const buttons = document.querySelectorAll("[data-period]");
const chartTitle = document.querySelector("#chart-label");
const startLabel = document.querySelector("#start-label");
const rangeLabel = document.querySelector("#range-label");
const askRange = document.querySelector("#ask-range");
const line = document.querySelector("#line");
const area = document.querySelector("#area");
const latest = document.querySelector("#latest");

function formatGold(price) {
  const silver = Math.round(price * 100);
  const remainder = silver % 100;
  return `${Math.floor(silver / 100)}g${remainder ? ` ${remainder}s` : ""}`;
}

function updateChart(period) {
  const { label, asks } = samples[period];
  const points = asks.map((price, index) => {
    const x = 28 + (index * 406) / (asks.length - 1);
    const y = 118 - (price - 40) * 3.6;
    return `${x.toFixed(2)} ${y.toFixed(2)}`;
  });
  const path = `M${points.join(" L")}`;
  line.setAttribute("d", path);
  area.setAttribute("d", `${path} V118H28Z`);
  latest.setAttribute("cy", points.at(-1).split(" ")[1]);
  chartTitle.textContent = `Sample ${period} lowest ask in gold`;
  startLabel.textContent = `${label} ago`;
  rangeLabel.textContent = `${period} ask range`;
  askRange.textContent = `${formatGold(Math.min(...asks))} – ${formatGold(Math.max(...asks))}`;
  for (const button of buttons) {
    button.setAttribute("aria-pressed", String(button.dataset.period === period));
  }
}

for (const button of buttons) {
  button.addEventListener("click", () => updateChart(button.dataset.period));
}

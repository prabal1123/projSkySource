(function () {
  if (typeof Chart === "undefined") { return; }

  function read(id) {
    var el = document.getElementById(id);
    if (el === null) { return null; }
    try { return JSON.parse(el.textContent); } catch (e) { return null; }
  }

  Chart.defaults.font.family = '"DM Sans", system-ui, sans-serif';
  Chart.defaults.color = "#64748b";

  var trend = read("hr-trend-data");
  var trendCanvas = document.getElementById("chartTrend");
  if (trend && trendCanvas) {
    new Chart(trendCanvas, {
      type: "line",
      data: {
        labels: trend.map(function (d) { return d.label; }),
        datasets: [
          {
            label: "Present",
            data: trend.map(function (d) { return d.present; }),
            borderColor: "#4263eb",
            backgroundColor: "rgba(66, 99, 235, 0.12)",
            fill: true,
            tension: 0.35,
            pointRadius: 3
          },
          {
            label: "Absent",
            data: trend.map(function (d) { return d.absent; }),
            borderColor: "#f08c00",
            backgroundColor: "transparent",
            tension: 0.35,
            pointRadius: 3
          }
        ]
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        plugins: { legend: { position: "bottom", labels: { usePointStyle: true, boxWidth: 8 } } },
        scales: {
          y: { beginAtZero: true, ticks: { precision: 0 }, grid: { color: "#eef1f6" } },
          x: { grid: { display: false } }
        }
      }
    });
  }

  var today = read("hr-today-data");
  var todayCanvas = document.getElementById("chartToday");
  if (today && todayCanvas) {
    new Chart(todayCanvas, {
      type: "doughnut",
      data: {
        labels: ["Present", "Absent", "On leave", "Not marked"],
        datasets: [{
          data: [today.present, today.absent, today.leave, today.not_marked],
          backgroundColor: ["#4263eb", "#f08c00", "#91a7ff", "#dbe4ff"],
          borderWidth: 0
        }]
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        cutout: "68%",
        plugins: { legend: { position: "bottom", labels: { usePointStyle: true, boxWidth: 8 } } }
      }
    });
  }
})();

const REFRESH_INTERVAL = 15000;
const STRATEGY_COLORS = {
    vwap_reversion: "#3b82f6",
    volume_momentum: "#22c55e",
    orb_breakout: "#eab308",
};

function updateClock() {
    const now = new Date();
    document.getElementById("clock").textContent = now.toLocaleString("ko-KR", {
        timeZone: "Asia/Tokyo",
        year: "numeric", month: "2-digit", day: "2-digit",
        hour: "2-digit", minute: "2-digit", second: "2-digit",
    });
}

async function fetchJSON(url) {
    const resp = await fetch(url);
    return resp.json();
}

async function updateSummary() {
    const data = await fetchJSON("/api/today");
    document.getElementById("total-trades").textContent = data.total || 0;
    const wr = data.win_rate || 0;
    document.getElementById("win-rate").textContent = `${(wr * 100).toFixed(1)}%`;
    const pnl = data.net_pnl || 0;
    const pnlEl = document.getElementById("net-pnl");
    pnlEl.textContent = `$${pnl.toFixed(2)}`;
    pnlEl.className = `stat-value ${pnl >= 0 ? "positive" : "negative"}`;
    document.getElementById("win-loss").textContent = `${data.wins || 0} / ${data.losses || 0}`;
}

async function updatePositions() {
    const data = await fetchJSON("/api/positions");
    const tbody = document.querySelector("#positions-table tbody");
    const noPos = document.getElementById("no-positions");
    tbody.innerHTML = "";
    if (!data.length) { noPos.style.display = "block"; return; }
    noPos.style.display = "none";
    for (const p of data) {
        const pnlClass = (p.unrealized_pnl_pct || 0) >= 0 ? "positive" : "negative";
        const strategies = JSON.parse(p.strategy_signals || "[]").join(", ");
        tbody.innerHTML += `<tr>
            <td><strong>${p.symbol}</strong></td>
            <td>${p.quantity}</td>
            <td>$${Number(p.avg_entry_price).toFixed(2)}</td>
            <td class="${pnlClass}">${(p.unrealized_pnl_pct * 100).toFixed(2)}%</td>
            <td>${strategies}</td>
        </tr>`;
    }
}

async function updateTrades() {
    const data = await fetchJSON("/api/trades");
    const tbody = document.querySelector("#trades-table tbody");
    const noTrades = document.getElementById("no-trades");
    tbody.innerHTML = "";
    if (!data.length) { noTrades.style.display = "block"; return; }
    noTrades.style.display = "none";
    for (const t of data) {
        const pnlClass = (t.pnl || 0) >= 0 ? "positive" : "negative";
        const strategies = JSON.parse(t.strategy_signals || "[]").join(", ");
        const holdMin = (t.hold_minutes || 0).toFixed(0);
        tbody.innerHTML += `<tr>
            <td><strong>${t.symbol}</strong></td>
            <td>$${Number(t.entry_price).toFixed(2)}</td>
            <td>$${Number(t.exit_price || 0).toFixed(2)}</td>
            <td>${t.quantity}</td>
            <td class="${pnlClass}">$${Number(t.pnl || 0).toFixed(2)}</td>
            <td class="${pnlClass}">${(t.pnl_pct * 100).toFixed(2)}%</td>
            <td>${holdMin}m</td>
            <td>${t.exit_reason || ""}</td>
            <td>${strategies}</td>
        </tr>`;
    }
}

let pnlChart = null;
async function updatePnLChart() {
    const data = await fetchJSON("/api/pnl-history");
    const labels = data.map(d => d.trade_date).reverse();
    const values = data.map(d => d.net_pnl || 0).reverse();
    const cumulative = [];
    let sum = 0;
    for (const v of values) { sum += v; cumulative.push(sum); }

    const ctx = document.getElementById("pnl-chart").getContext("2d");
    if (pnlChart) pnlChart.destroy();
    pnlChart = new Chart(ctx, {
        type: "bar",
        data: {
            labels,
            datasets: [
                {
                    label: "Daily P&L ($)",
                    data: values,
                    backgroundColor: values.map(v => v >= 0 ? "#22c55e88" : "#ef444488"),
                    borderColor: values.map(v => v >= 0 ? "#22c55e" : "#ef4444"),
                    borderWidth: 1,
                    order: 2,
                },
                {
                    label: "Cumulative ($)",
                    data: cumulative,
                    type: "line",
                    borderColor: "#3b82f6",
                    backgroundColor: "transparent",
                    borderWidth: 2,
                    pointRadius: 2,
                    order: 1,
                },
            ],
        },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            scales: {
                x: { ticks: { color: "#6b7280" }, grid: { color: "#2a2d3a" } },
                y: { ticks: { color: "#6b7280" }, grid: { color: "#2a2d3a" } },
            },
            plugins: { legend: { labels: { color: "#e1e4ed" } } },
        },
    });
}

const STRATEGY_DESC = {
    vwap_reversion: {
        label: "VWAP 평균회귀",
        desc: "가격이 거래량가중평균(VWAP)에서 크게 벗어나면 되돌아올 것을 노리는 역추세 전략. 횡보장에서 강함.",
        tags: ["역추세", "횡보장", "장 중반"],
    },
    volume_momentum: {
        label: "거래량 모멘텀",
        desc: "거래량이 평균 3배 이상 급증하며 가격이 상승 중인 종목을 따라가는 추세추종 전략. 급등장에서 강함.",
        tags: ["추세추종", "급등장", "아무 때나"],
    },
    orb_breakout: {
        label: "시가범위 돌파 (ORB)",
        desc: "장 시작 5분간 형성된 고가/저가 범위를 돌파하면 그 방향으로 진입하는 추세추종 전략. 방향성 장에서 강함.",
        tags: ["추세추종", "방향성 장", "장 초반"],
    },
};

async function updateWeights() {
    const data = await fetchJSON("/api/weights");
    const container = document.getElementById("weights-container");
    container.innerHTML = "";
    for (const [name, weight] of Object.entries(data)) {
        const pct = (weight * 100).toFixed(0);
        const color = STRATEGY_COLORS[name] || "#6b7280";
        const info = STRATEGY_DESC[name];
        const tagsHTML = info ? info.tags.map(t => `<span class="strat-tag">${t}</span>`).join("") : "";
        const descHTML = info ? `<div class="strat-detail" id="detail-${name}">
            <div class="strat-detail-label">${info.label}</div>
            <div class="strat-detail-desc">${info.desc}</div>
            <div class="strat-detail-tags">${tagsHTML}</div>
        </div>` : "";
        container.innerHTML += `<div class="weight-bar" onclick="toggleDetail('${name}')" style="cursor:pointer">
            <span class="name">${name.replace(/_/g, " ")}</span>
            <div class="bar"><div class="bar-fill" style="width:${pct}%;background:${color}"></div></div>
            <span class="pct">${pct}%</span>
            <span class="expand-icon" id="icon-${name}">▸</span>
        </div>${descHTML}`;
    }
}

function toggleDetail(name) {
    const el = document.getElementById(`detail-${name}`);
    const icon = document.getElementById(`icon-${name}`);
    if (!el) return;
    const isOpen = el.classList.toggle("open");
    icon.textContent = isOpen ? "▾" : "▸";
}

async function updateStrategyPerf() {
    const data = await fetchJSON("/api/strategy-performance");
    const tbody = document.querySelector("#strategy-table tbody");
    tbody.innerHTML = "";
    const grouped = {};
    for (const row of data) {
        if (!grouped[row.strategy]) grouped[row.strategy] = { wins: 0, losses: 0, pnl: 0, count: 0 };
        grouped[row.strategy].wins += row.wins;
        grouped[row.strategy].losses += row.losses;
        grouped[row.strategy].pnl += row.avg_pnl_pct;
        grouped[row.strategy].count++;
    }
    for (const [name, s] of Object.entries(grouped)) {
        const total = s.wins + s.losses;
        const wr = total > 0 ? (s.wins / total * 100).toFixed(1) : "0.0";
        const avgPnl = s.count > 0 ? (s.pnl / s.count * 100).toFixed(2) : "0.00";
        const pnlClass = parseFloat(avgPnl) >= 0 ? "positive" : "negative";
        tbody.innerHTML += `<tr>
            <td>${name.replace(/_/g, " ")}</td>
            <td>${wr}%</td>
            <td class="${pnlClass}">${avgPnl}%</td>
            <td>${total}</td>
        </tr>`;
    }
}

async function updateAnalystReports() {
    const data = await fetchJSON("/api/analyst-reports");
    const container = document.getElementById("analyst-reports");
    if (!data.length) { container.innerHTML = '<p class="muted">No reports yet</p>'; return; }
    container.innerHTML = "";
    for (const r of data) {
        container.innerHTML += `<div class="report-item">
            <div class="report-date">${r.report_date}</div>
            <div class="report-text">${(r.analysis || "").replace(/</g, "&lt;")}</div>
        </div>`;
    }
}

async function refreshAll() {
    await Promise.all([
        updateSummary(),
        updatePositions(),
        updateTrades(),
        updatePnLChart(),
        updateWeights(),
        updateStrategyPerf(),
        updateAnalystReports(),
    ]);
}

setInterval(updateClock, 1000);
updateClock();
refreshAll();
setInterval(refreshAll, REFRESH_INTERVAL);

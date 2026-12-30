const REFRESH_INTERVAL = 15000;
const STRATEGY_COLORS = {
    vwap_reversion: "#3b82f6",
    volume_momentum: "#22c55e",
    orb_breakout: "#eab308",
    ema_crossover: "#a855f7",
    rsi_momentum: "#ec4899",
};

// ===== Tab navigation =====
let currentTab = "overview";
document.querySelectorAll(".tab").forEach(btn => {
    btn.addEventListener("click", () => {
        document.querySelectorAll(".tab").forEach(b => b.classList.remove("active"));
        document.querySelectorAll(".tab-content").forEach(c => c.classList.remove("active"));
        btn.classList.add("active");
        const tab = btn.dataset.tab;
        document.getElementById(`tab-${tab}`).classList.add("active");
        currentTab = tab;
        if (tab === "trades") loadTradeHistory();
        if (tab === "strategies") { updateWeights(); updateStrategyPerf(); updateAnalystReports(); }
        if (tab === "review") loadReviewDates();
    });
});

// ===== Date/Range mode toggle =====
document.querySelectorAll(".filter-btn[data-mode]").forEach(btn => {
    btn.addEventListener("click", () => {
        document.querySelectorAll(".filter-btn[data-mode]").forEach(b => b.classList.remove("active"));
        btn.classList.add("active");
        const mode = btn.dataset.mode;
        document.getElementById("date-single").style.display = mode === "single" ? "flex" : "none";
        document.getElementById("date-range").style.display = mode === "range" ? "flex" : "none";
        loadTradeHistory();
    });
});

// Set default dates
const today = new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Tokyo" });
document.getElementById("trade-date").value = today;
document.getElementById("trade-from").value = today;
document.getElementById("trade-to").value = today;

document.getElementById("trade-date").addEventListener("change", () => loadTradeHistory());
document.getElementById("trade-from").addEventListener("change", () => loadTradeHistory());
document.getElementById("trade-to").addEventListener("change", () => loadTradeHistory());
document.getElementById("strategy-filter").addEventListener("change", () => loadTradeHistory());

// ===== Utility =====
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

// ===== Overview tab =====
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
                    borderWidth: 1, order: 2,
                },
                {
                    label: "Cumulative ($)",
                    data: cumulative,
                    type: "line",
                    borderColor: "#3b82f6",
                    backgroundColor: "transparent",
                    borderWidth: 2, pointRadius: 2, order: 1,
                },
            ],
        },
        options: {
            responsive: true, maintainAspectRatio: false,
            scales: {
                x: { ticks: { color: "#6b7280" }, grid: { color: "#2a2d3a" } },
                y: { ticks: { color: "#6b7280" }, grid: { color: "#2a2d3a" } },
            },
            plugins: { legend: { labels: { color: "#e1e4ed" } } },
        },
    });
}

// ===== Trading History tab =====
let histPage = 1;

async function loadTradeHistory(page) {
    if (page) histPage = page;
    else histPage = 1;

    const isRange = document.querySelector(".filter-btn[data-mode='range']").classList.contains("active");
    const strategy = document.getElementById("strategy-filter").value;
    let url;

    if (isRange) {
        const from = document.getElementById("trade-from").value;
        const to = document.getElementById("trade-to").value;
        url = `/api/trades?from=${from}&to=${to}&page=${histPage}&per_page=20`;
    } else {
        const d = document.getElementById("trade-date").value;
        url = `/api/trades?date=${d}&page=${histPage}&per_page=20`;
    }
    if (strategy) url += `&strategy=${strategy}`;

    const data = await fetchJSON(url);

    // Update summary for selected period
    let summaryUrl;
    if (isRange) {
        const from = document.getElementById("trade-from").value;
        const to = document.getElementById("trade-to").value;
        summaryUrl = `/api/summary?from=${from}&to=${to}`;
    } else {
        summaryUrl = `/api/summary?date=${document.getElementById("trade-date").value}`;
    }
    const summary = await fetchJSON(summaryUrl);
    document.getElementById("hist-total").textContent = summary.total || 0;
    const wr = summary.win_rate || 0;
    document.getElementById("hist-winrate").textContent = `${(wr * 100).toFixed(1)}%`;
    const pnl = summary.net_pnl || 0;
    const pnlEl = document.getElementById("hist-pnl");
    pnlEl.textContent = `$${pnl.toFixed(2)}`;
    pnlEl.className = `stat-value ${pnl >= 0 ? "positive" : "negative"}`;
    document.getElementById("hist-wl").textContent = `${summary.wins || 0} / ${summary.losses || 0}`;

    // Render trades
    const trades = data.trades || data;
    const tbody = document.querySelector("#hist-trades-table tbody");
    const noTrades = document.getElementById("hist-no-trades");
    tbody.innerHTML = "";

    if (!trades.length) {
        noTrades.style.display = "block";
        document.getElementById("pagination").innerHTML = "";
        return;
    }
    noTrades.style.display = "none";

    for (const t of trades) {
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

    // Pagination
    if (data.total_pages) {
        renderPagination(data.page, data.total_pages, data.total);
    } else {
        document.getElementById("pagination").innerHTML = "";
    }
}

function renderPagination(current, totalPages, totalItems) {
    const container = document.getElementById("pagination");
    if (totalPages <= 1) { container.innerHTML = ""; return; }

    let html = `<button class="page-btn" ${current <= 1 ? "disabled" : ""} onclick="loadTradeHistory(${current - 1})">&lt;</button>`;

    const pages = [];
    if (totalPages <= 7) {
        for (let i = 1; i <= totalPages; i++) pages.push(i);
    } else {
        pages.push(1);
        if (current > 3) pages.push("...");
        for (let i = Math.max(2, current - 1); i <= Math.min(totalPages - 1, current + 1); i++) pages.push(i);
        if (current < totalPages - 2) pages.push("...");
        pages.push(totalPages);
    }

    for (const p of pages) {
        if (p === "...") {
            html += `<span class="page-info">...</span>`;
        } else {
            html += `<button class="page-btn ${p === current ? "active" : ""}" onclick="loadTradeHistory(${p})">${p}</button>`;
        }
    }

    html += `<button class="page-btn" ${current >= totalPages ? "disabled" : ""} onclick="loadTradeHistory(${current + 1})">&gt;</button>`;
    html += `<span class="page-info">${totalItems} trades</span>`;
    container.innerHTML = html;
}

// ===== Strategies tab =====
const STRATEGY_DESC = {
    vwap_reversion: { label: "VWAP Reversion", desc: "VWAP deviation mean-reversion strategy.", tags: ["Counter-trend", "Sideways"] },
    volume_momentum: { label: "Volume Momentum", desc: "Volume spike + price momentum trend-following.", tags: ["Trend", "Breakout"] },
    orb_breakout: { label: "ORB Breakout", desc: "Opening range breakout strategy.", tags: ["Trend", "Open"] },
    ema_crossover: { label: "EMA Crossover", desc: "9/21 EMA crossover trend strategy.", tags: ["Trend", "Medium-term"] },
    rsi_momentum: { label: "RSI Momentum", desc: "RSI oversold bounce momentum strategy.", tags: ["Momentum", "Dip-buy"] },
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
            <span class="expand-icon" id="icon-${name}">&#9656;</span>
        </div>${descHTML}`;
    }
}

function toggleDetail(name) {
    const el = document.getElementById(`detail-${name}`);
    const icon = document.getElementById(`icon-${name}`);
    if (!el) return;
    const isOpen = el.classList.toggle("open");
    icon.innerHTML = isOpen ? "&#9662;" : "&#9656;";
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

// ===== Daily Review tab =====
let reviewDatesLoaded = false;

async function loadReviewDates() {
    const select = document.getElementById("review-date-select");
    if (!reviewDatesLoaded) {
        const dates = await fetchJSON("/api/daily-reviews");
        select.innerHTML = "";
        const seen = new Set();
        for (const d of dates) {
            if (seen.has(d.date)) continue;
            seen.add(d.date);
            const opt = document.createElement("option");
            opt.value = d.date;
            opt.textContent = d.date;
            select.appendChild(opt);
        }
        if (!dates.length) {
            select.innerHTML = '<option value="">No reviews</option>';
        }
        reviewDatesLoaded = true;
        select.addEventListener("change", () => loadReview(select.value));
    }
    if (select.value) loadReview(select.value);
}

async function loadReview(date) {
    if (!date) return;
    const content = document.getElementById("review-content");
    const empty = document.getElementById("review-empty");
    const actionsContainer = document.getElementById("review-actions-container");

    try {
        const data = await fetchJSON(`/api/daily-review/${date}`);
        if (data.error) {
            content.innerHTML = "";
            empty.style.display = "block";
            actionsContainer.style.display = "none";
            return;
        }
        empty.style.display = "none";
        content.innerHTML = typeof marked !== "undefined" && marked.parse
            ? marked.parse(data.content || "")
            : (data.content || "").replace(/</g, "&lt;").replace(/\n/g, "<br>");

        // Load action items
        const actions = await fetchJSON(`/api/review-actions/${date}`);
        if (actions.length) {
            actionsContainer.style.display = "block";
            const list = document.getElementById("review-actions-list");
            list.innerHTML = "";
            for (const a of actions) {
                list.innerHTML += `<div class="action-item">
                    <span class="action-priority ${a.priority}">${a.priority}</span>
                    <div class="action-info">
                        <div class="action-title">${a.title}</div>
                        <div class="action-desc">${a.description || ""}</div>
                    </div>
                    <span class="action-status ${a.status}">${a.status}</span>
                </div>`;
            }
        } else {
            actionsContainer.style.display = "none";
        }
    } catch (e) {
        content.innerHTML = "";
        empty.style.display = "block";
        actionsContainer.style.display = "none";
    }
}

// ===== Refresh =====
async function refreshOverview() {
    await Promise.all([updateSummary(), updatePositions(), updatePnLChart()]);
}

async function refreshAll() {
    if (currentTab === "overview") await refreshOverview();
}

setInterval(updateClock, 1000);
updateClock();
refreshOverview();
setInterval(refreshAll, REFRESH_INTERVAL);

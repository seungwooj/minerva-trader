const REFRESH_INTERVAL = 15000;
const STRATEGY_COLORS = {
    vwap_reversion: "#3b82f6",
    volume_momentum: "#22c55e",
    orb_breakout: "#eab308",
    ema_crossover: "#a855f7",
    rsi_momentum: "#ec4899",
    daily_breakout: "#f97316",
    daily_pullback: "#14b8a6",
    daily_bear_pullback: "#0ea5e9",
    daily_defensive: "#facc15",
    daily_inverse: "#ef4444",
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
        if (tab === "strategies") updateStrategyPerf();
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

// Set default dates (세션 날짜: core/database.py의 session_date와 같이 21시에 전환)
const today = new Date(Date.now() + 3 * 3600 * 1000).toLocaleDateString("en-CA", { timeZone: "Asia/Tokyo" });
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
    daily_breakout: { label: "신고가 돌파", desc: "상승장에서 55일 신고가를 넘은 주식. 20일 최저가를 깨면 매도.", tags: ["일봉", "상승장"] },
    daily_pullback: { label: "눌림목", desc: "상승장에서 200일 평균 위 주식이 급락하면 매수. 5일 평균 회복 또는 10거래일에 매도.", tags: ["일봉", "상승장"] },
    daily_bear_pullback: { label: "하락장 눌림목", desc: "하락장에서 200일 평균 위에서 버티는 주식·ETF의 급락을 매수.", tags: ["일봉", "하락장"] },
    daily_defensive: { label: "방어 자산 돌파", desc: "금·은·채권 ETF의 55일 신고가 돌파.", tags: ["일봉", "방어"] },
    daily_inverse: { label: "인버스 반등", desc: "하락 추세 지수가 3일 연속 오르면 -1배 인버스 매수. -3% 또는 10거래일에 매도.", tags: ["일봉", "하락장"] },
};

async function updateStrategyPerf() {
    const data = await fetchJSON("/api/strategy-performance");
    const tbody = document.querySelector("#strategy-table tbody");
    tbody.innerHTML = "";
    const grouped = {};
    for (const row of data) {
        if (!grouped[row.strategy]) grouped[row.strategy] = { wins: 0, losses: 0, pnl: 0, count: 0 };
        grouped[row.strategy].wins += row.wins;
        grouped[row.strategy].losses += row.losses;
        const trades = row.trades_taken ?? row.wins + row.losses; // 손익 0원 거래 포함
        grouped[row.strategy].pnl += row.avg_pnl_pct * trades;
        grouped[row.strategy].count += trades;
    }
    for (const [name, s] of Object.entries(grouped)) {
        const total = s.count;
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

function splitSections(md) {
    const secs = {};
    let cur = null;
    for (const line of md.split("\n")) {
        const h2 = line.match(/^##\s+(.+)/);
        if (h2) { cur = h2[1].trim(); secs[cur] = []; continue; }
        if (cur) secs[cur].push(line);
    }
    for (const k of Object.keys(secs)) secs[k] = secs[k].join("\n").trim();
    return secs;
}

function extractKPI(md) {
    const pnl = md.match(/순 P&L.*?\*\*(.+?)\*\*/);
    const trades = md.match(/총 거래.*?(\d+)건/);
    const wl = md.match(/(\d+)승\s+(\d+)패(?:\s+(\d+)무)?/);
    const overnight = md.match(/(\d+)건 오버나잇/);
    const commission = md.match(/수수료.*?\*\*\$?([\d.]+)/);
    return {
        pnl: pnl ? pnl[1] : "N/A",
        trades: trades ? trades[1] : "0",
        wins: wl ? wl[1] : "0",
        losses: wl ? wl[2] : "0",
        even: wl && wl[3] ? wl[3] : "0",
        overnight: overnight ? overnight[1] : "0",
        commission: commission ? "$" + commission[1] : "N/A",
    };
}

function extractStrategies(md) {
    const strats = [];
    const stratSection = md.match(/## 전략별 성과\n([\s\S]*?)(?=\n---|\n## )/);
    if (!stratSection) return strats;
    const block = stratSection[1];
    const re = /###\s+(.+?)\s*\((\d+)건/g;
    let m;
    while ((m = re.exec(block)) !== null) {
        const name = m[1];
        const count = parseInt(m[2]);
        const sub = block.substring(m.index, block.indexOf("\n###", m.index + 1) > 0 ? block.indexOf("\n###", m.index + 1) : block.length);
        const hasIssue = /문제|과진입|판단 불가/.test(sub);
        const isGood = /양호|궁합 좋|성공/.test(sub);
        const summary = sub.match(/- \*\*(?:문제|제안)\*\*:\s*(.+)/);
        strats.push({ name, count, status: hasIssue ? (count > 5 ? "bad" : "warn") : isGood ? "good" : "na", note: summary ? summary[1] : "" });
    }
    return strats;
}

function extractNumberedItems(text) {
    const items = [];
    const re = /^(\d+)\.\s+\*\*(.+?)\*\*\s*—\s*([\s\S]*?)(?=\n\d+\.\s+\*\*|\n---|\n##|$)/gm;
    let m;
    while ((m = re.exec(text)) !== null) {
        const resolved = /✅/.test(m[3]);
        items.push({ num: parseInt(m[1]), title: m[2], desc: m[3].trim().replace(/✅.*$/, "").trim(), resolved });
    }
    return items;
}

function extractRecommendations(text) {
    if (!text) return [];
    const recs = [];
    let curPriority = "medium";
    for (const line of text.split("\n")) {
        if (/###\s*Critical/i.test(line)) { curPriority = "critical"; continue; }
        if (/###\s*High/i.test(line)) { curPriority = "high"; continue; }
        if (/###\s*Medium/i.test(line)) { curPriority = "medium"; continue; }
        const m = line.match(/^-\s+\*\*#(\d+)\*\*\s+(.+)/);
        if (m) { recs.push({ num: parseInt(m[1]), priority: curPriority, desc: m[2].replace(/\*\*/g, "") }); continue; }
        const m2 = line.match(/^-\s+(.+)/);
        if (m2 && m2[1].trim()) { recs.push({ num: null, priority: curPriority, desc: m2[1].replace(/\*\*/g, "") }); }
    }
    return recs;
}

function renderKPI(kpi) {
    const pnlClass = kpi.pnl.includes("-") ? "negative" : "positive";
    const decided = parseInt(kpi.wins) + parseInt(kpi.losses) + parseInt(kpi.even);
    const wr = decided > 0 ? (parseInt(kpi.wins) / decided * 100).toFixed(0) + "%" : "0%";
    const even = kpi.even !== "0" ? ` / ${kpi.even}E` : "";
    return `<div class="kpi-card"><div class="kpi-label">순 P&L</div><div class="kpi-value ${pnlClass}">${kpi.pnl}</div></div>
        <div class="kpi-card"><div class="kpi-label">승률</div><div class="kpi-value">${wr}</div><div class="kpi-sub">${kpi.wins}W / ${kpi.losses}L${even}</div></div>
        <div class="kpi-card"><div class="kpi-label">거래</div><div class="kpi-value">${kpi.trades}</div><div class="kpi-sub">${kpi.overnight} overnight</div></div>
        <div class="kpi-card"><div class="kpi-label">수수료</div><div class="kpi-value">${kpi.commission}</div><div class="kpi-sub">손실 대비 비중</div></div>`;
}

function renderStrategies(strats) {
    if (!strats.length) return "";
    const maxCount = Math.max(...strats.map(s => s.count), 1);
    const colors = { good: "var(--green)", warn: "var(--yellow)", bad: "var(--red)", na: "var(--text-muted)" };
    const labels = { good: "양호", warn: "주의", bad: "문제", na: "미평가" };
    let html = '<div class="card wide"><h2>전략별 성과</h2><div style="display:flex;flex-direction:column;gap:8px">';
    for (const s of strats) {
        const pct = (s.count / maxCount * 100).toFixed(0);
        html += `<div class="strat-card"><span class="strat-name">${s.name}</span><div class="strat-bar"><div class="strat-bar-fill" style="width:${pct}%;background:${colors[s.status]}"></div></div><span class="strat-stats">${s.count}건</span><span class="strat-badge ${s.status}">${labels[s.status]}</span></div>`;
        if (s.note) html += `<div style="padding:0 16px 4px 112px;font-size:0.75rem;color:var(--text-muted)">${s.note}</div>`;
    }
    return html + "</div></div>";
}

function renderProblems(items) {
    if (!items.length) return "";
    let html = '<div class="card wide"><h2>문제 확인</h2><div class="numbered-list">';
    for (const p of items) {
        html += `<div class="numbered-item"><span class="item-num">${p.num}</span><div class="item-body"><div class="item-title">${p.title}</div><div class="item-desc">${p.desc}</div></div></div>`;
    }
    return html + "</div></div>";
}

function renderSolutions(items) {
    if (!items.length) return "";
    let html = '<div class="card wide"><h2>해결 방안</h2><div class="numbered-list">';
    for (const s of items) {
        const badge = s.resolved ? '<span class="sol-badge resolved">해결됨</span>' : '<span class="sol-badge pending">미해결</span>';
        html += `<div class="numbered-item${s.resolved ? " solved" : ""}"><span class="item-num">${s.num}</span><div class="item-body"><div class="item-title">${s.title} ${badge}</div><div class="item-desc">${s.desc}</div></div></div>`;
    }
    return html + "</div></div>";
}

function renderRecommendations(recs, date) {
    if (!recs.length) return "";
    const groups = { critical: [], high: [], medium: [] };
    for (const r of recs) (groups[r.priority] || groups.medium).push(r);
    const prioLabel = { critical: "Critical", high: "High", medium: "Medium" };
    const prioClass = { critical: "critical", high: "high", medium: "medium" };
    let html = '<div class="card wide"><h2>개선 권고</h2>';
    for (const [prio, list] of Object.entries(groups)) {
        if (!list.length) continue;
        html += `<div class="rec-group"><div class="rec-group-label"><span class="action-priority ${prioClass[prio]}">${prioLabel[prio]}</span></div>`;
        for (const r of list) {
            const numTag = r.num ? `<span class="rec-num">#${r.num}</span> ` : "";
            html += `<div class="rec-item" data-num="${r.num}"><div class="rec-info">${numTag}${r.desc}</div><div class="rec-actions"><button class="rec-btn approve" onclick="approveRec(event,'${date}',${r.num})">승인</button><button class="rec-btn reject" onclick="rejectRec(event,'${date}',${r.num})">거부</button></div></div>`;
        }
        html += "</div>";
    }
    html += `<div style="margin-top:16px;text-align:center"><button id="submit-btn" class="rec-btn submit" onclick="submitDecisions('${date}')" style="padding:10px 24px;font-size:0.9rem;font-weight:600;background:var(--accent,#2563eb);color:#fff;border:none;border-radius:6px;cursor:pointer">결정 및 리뷰 전송</button><button id="reset-btn" class="rec-btn" onclick="resetDecisions('${date}')" style="display:none;padding:10px 24px;font-size:0.9rem;font-weight:600;margin-left:8px;cursor:pointer">수정</button><div id="submit-status" style="margin-top:8px;font-size:0.8rem"></div></div>`;
    return html + "</div>";
}

async function loadActionStates(date) {
    try {
        const res = await fetch(`/api/review-actions/${date}`);
        const actions = await res.json();
        let hasDecided = false;
        for (const a of actions) {
            const num = a.action_key.replace("rec_", "");
            const item = document.querySelector(`.rec-item[data-num="${num}"]`);
            if (!item) continue;
            if (a.status === "approved") {
                item.style.opacity = "0.5";
                item.querySelector(".rec-actions").innerHTML = '<span class="sol-badge resolved">승인됨</span>';
                hasDecided = true;
            } else if (a.status === "rejected") {
                item.querySelector(".rec-actions").innerHTML = '<span class="sol-badge rejected">거부됨</span>';
                hasDecided = true;
            }
        }
        const submitBtn = document.getElementById("submit-btn");
        const resetBtn = document.getElementById("reset-btn");
        // 결정한 항목이 하나라도 있으면 고칠 수 있어야 한다.
        if (resetBtn && hasDecided) resetBtn.style.display = "inline-block";
        const sent = await (await fetch(`/api/review-actions/${date}/submission`)).json();
        if (submitBtn && sent.submitted_at) {
            setSubmitEnabled(submitBtn, false);
            if (resetBtn) resetBtn.style.display = "inline-block";
        }
    } catch (err) {}
}

function renderAnalysis(sections) {
    const keys = Object.keys(sections).filter(k => /SELL 보류|오버나잇|수수료/.test(k));
    if (!keys.length) return "";
    let html = '<button onclick="toggleSection(\'analysis\')" id="analysis-btn" class="toggle-btn">추가 분석 보기 ▼</button><div id="analysis-wrap" class="toggle-wrap">';
    for (const k of keys) {
        const rendered = typeof marked !== "undefined" && marked.parse ? marked.parse(sections[k]) : sections[k].replace(/</g, "&lt;").replace(/\n/g, "<br>");
        html += `<div class="card wide" style="margin-top:12px"><h2>${k}</h2><div class="review-markdown">${rendered}</div></div>`;
    }
    return html + "</div>";
}

async function approveRec(e, date, num) {
    const actions = await (await fetch(`/api/review-actions/${date}`)).json();
    const action = actions.find(a => a.action_key === `rec_${num}`);
    if (action) {
        await fetch(`/api/review-actions/${action.id}/approve`, { method: "POST" });
        const submitBtn = document.getElementById("submit-btn");
        if (submitBtn) setSubmitEnabled(submitBtn, true); // 새 결정은 다시 전송해야 한다
    }
    const btn = e.target;
    btn.closest(".rec-item").style.opacity = "0.5";
    btn.closest(".rec-actions").innerHTML = '<span class="sol-badge resolved">승인됨</span>';
}

async function rejectRec(e, date, num) {
    const actions = await (await fetch(`/api/review-actions/${date}`)).json();
    const action = actions.find(a => a.action_key === `rec_${num}`);
    if (action) {
        await fetch(`/api/review-actions/${action.id}/reject`, { method: "POST" });
        const submitBtn = document.getElementById("submit-btn");
        if (submitBtn) setSubmitEnabled(submitBtn, true); // 새 결정은 다시 전송해야 한다
    }
    const btn = e.target;
    btn.closest(".rec-actions").innerHTML = '<span class="sol-badge rejected">거부됨</span>';
}

const IMPL_STATUS_LABELS = {
    none: "",
    queued: "대기",
    implementing: "구현 중",
    pr_created: "PR 생성됨",
    partial: "일부 구현",
    merged: "머지 완료",
    reverted: "되돌림",
    skipped: "스킵",
    unknown: "",
};
const IMPL_STATUS_COLORS = {
    queued: "#f59e0b",
    implementing: "#3b82f6",
    pr_created: "#8b5cf6",
    partial: "#f97316",
    merged: "#22c55e",
    reverted: "#ef4444",
    skipped: "#94a3b8",
};

async function loadImplementationStatus(date) {
    try {
        const res = await fetch(`/api/review-actions/${date}/implementation-status`);
        const items = await res.json();
        for (const item of items) {
            const label = IMPL_STATUS_LABELS[item.implementation_status];
            const color = IMPL_STATUS_COLORS[item.implementation_status] || "#94a3b8";
            const num = item.action_key.replace("rec_", "");
            const el = document.querySelector(`.rec-item[data-num="${num}"]`);
            if (!el) continue;
            let badge = el.querySelector(".impl-status-badge");
            if (!label) {
                if (badge) badge.remove();
                continue;
            }
            if (!badge) {
                badge = document.createElement("span");
                badge.className = "impl-status-badge";
                badge.style.cssText = "font-size:0.7rem;padding:2px 6px;border-radius:4px;margin-left:8px;font-weight:600;";
                const info = el.querySelector(".rec-info");
                if (info) info.appendChild(badge);
            }
            badge.textContent = label;
            badge.style.background = color + "22";
            badge.style.color = color;
            badge.title = [
                item.pr_number ? `PR #${item.pr_number} (${item.branch_name || ""})` : "",
                item.commit_sha ? `commit ${item.commit_sha}` : "",
                item.implementation_note || "",
            ].filter(Boolean).join(" · ");
        }
    } catch (err) {}
}

function escapeHtml(text) {
    return String(text ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function renderSubmitSummary(data) {
    const muted = "font-size:0.75rem;color:var(--text-secondary,#94a3b8)";
    const group = (title, lines) => lines.length
        ? `<div style="margin-top:6px"><strong>${title} (${lines.length}건)</strong>${lines.map(l => `<div>• ${l}</div>`).join("")}</div>`
        : "";
    let html = `<div>전송 완료 (승인 ${data.approved}, 거부 ${data.rejected}, 미결정 ${data.pending})</div>`;
    const impl = data.implementation;
    if (data.engine_error) {
        html += `<div style="color:#ef4444">구현 요청 처리에 실패했습니다: ${escapeHtml(data.engine_error)}<br>결정은 저장되어 있습니다. 다시 전송해 주세요.</div>`;
    } else if (!impl) {
        html += `<div style="${muted}">결정한 항목이 없어 구현 요청은 없습니다.</div>`;
    } else {
        const dispatched = impl.dispatched || [];
        const skipped = impl.skipped || [];
        const cancelled = impl.cancelled || [];
        const reverts = impl.revert_needed || [];
        let body = group("구현 대기 등록", dispatched.map(d => `${escapeHtml(d.title)} → ${escapeHtml(d.branch)}`));
        if (dispatched.length) body += `<div style="${muted}">아직 대기 상태입니다. 구현 세션이 처리하면 PR이 만들어지고, 머지는 직접 해 주세요.</div>`;
        body += group("시작 안 함", skipped.map(s => `${escapeHtml(s.title)}: ${escapeHtml(s.reason)}`));
        body += group("대기 취소", cancelled.map(c => escapeHtml(c.title)));
        body += group("되돌림 필요", reverts.map(r => {
            const notes = [];
            if ((r.dependencies || []).length) notes.push("겹치는 항목: " + r.dependencies.map(d => d.title).join(", "));
            if (r.dependency_error) notes.push("의존성 확인 불가: " + r.dependency_error);
            else if ((r.unchecked || []).length) notes.push("확인 못 한 항목: " + r.unchecked.join(", "));
            else if (!(r.dependencies || []).length) notes.push("겹치는 항목 없음");
            return `${escapeHtml(r.title)}: ${escapeHtml(r.implementation_info)}<br><span style="${muted}">${escapeHtml(notes.join(" / "))}</span>`;
        }));
        if (reverts.length) body += `<div style="${muted}">되돌림 작업 파일만 만들었습니다. 되돌리기 전까지 코드는 그대로입니다.</div>`;
        html += body || `<div style="${muted}">새로 시작하거나 취소할 구현이 없습니다.</div>`;
    }
    if (data.slack_error) html += `<div style="color:#ef4444">Slack 알림 전송에 실패했습니다.</div>`;
    return html;
}

function setSubmitEnabled(btn, enabled) {
    btn.disabled = !enabled;
    btn.style.opacity = enabled ? "1" : "0.4";
    btn.style.cursor = enabled ? "pointer" : "default";
}

async function submitDecisions(date) {
    const statusEl = document.getElementById("submit-status");
    const submitBtn = document.getElementById("submit-btn");
    const resetBtn = document.getElementById("reset-btn");
    statusEl.textContent = "전송 중...";
    statusEl.style.color = "";
    setSubmitEnabled(submitBtn, false);
    try {
        const res = await fetch(`/api/review-actions/${date}/submit`, { method: "POST" });
        const data = await res.json();
        if (data.result === "submitted") {
            statusEl.innerHTML = renderSubmitSummary(data);
            // 구현 요청 처리에 실패했으면 결정을 지우지 않고 바로 다시 보낼 수 있게 둔다.
            if (data.engine_error) setSubmitEnabled(submitBtn, true);
            resetBtn.style.display = "inline-block";
            loadImplementationStatus(date);
        } else {
            statusEl.textContent = data.error || "전송 실패";
            statusEl.style.color = "#ef4444";
            setSubmitEnabled(submitBtn, true);
        }
    } catch (err) {
        statusEl.textContent = "전송 실패";
        statusEl.style.color = "#ef4444";
        setSubmitEnabled(submitBtn, true);
    }
}

async function resetDecisions(date) {
    const statusEl = document.getElementById("submit-status");
    const submitBtn = document.getElementById("submit-btn");
    const resetBtn = document.getElementById("reset-btn");
    statusEl.textContent = "초기화 중...";
    try {
        await fetch(`/api/review-actions/${date}/reset`, { method: "POST" });
        submitBtn.disabled = false;
        submitBtn.style.opacity = "1";
        submitBtn.style.cursor = "pointer";
        resetBtn.style.display = "none";
        statusEl.textContent = "";
        await loadActionStates(date);
        document.querySelectorAll(".rec-item").forEach(item => {
            item.style.opacity = "1";
            const num = item.dataset.num;
            const actionsDiv = item.querySelector(".rec-actions");
            if (actionsDiv && !actionsDiv.querySelector(".rec-btn")) {
                actionsDiv.innerHTML = `<button class="rec-btn approve" onclick="approveRec(event,'${date}',${num})">승인</button><button class="rec-btn reject" onclick="rejectRec(event,'${date}',${num})">거부</button>`;
            }
        });
    } catch (err) {
        statusEl.textContent = "초기화 실패";
        statusEl.style.color = "#ef4444";
    }
}

function toggleSection(id) {
    const wrap = document.getElementById(id + "-wrap");
    const btn = document.getElementById(id + "-btn");
    if (!wrap || !btn) return;
    const open = wrap.classList.toggle("open");
    btn.textContent = btn.textContent.replace(/[▼▲]/, open ? "▲" : "▼");
}

async function loadReview(date) {
    if (!date) return;
    const els = ["review-kpi", "review-strategies", "review-problems", "review-solutions", "review-recommendations", "review-analysis-wrap", "review-content"].map(id => document.getElementById(id));
    const empty = document.getElementById("review-empty");
    const fullBtn = document.getElementById("full-review-btn");

    try {
        const data = await fetchJSON(`/api/daily-review/${date}`);
        if (data.error) { els.forEach(e => { if (e) e.innerHTML = ""; }); empty.style.display = "block"; fullBtn.style.display = "none"; return; }
        empty.style.display = "none";
        const md = data.content || "";
        const sections = splitSections(md);

        const kpiEl = els[0]; kpiEl.innerHTML = renderKPI(extractKPI(md)); kpiEl.style.gridTemplateColumns = "repeat(4, 1fr)";
        els[1].innerHTML = renderStrategies(extractStrategies(md));

        const problems = extractNumberedItems(sections["문제 확인"] || "");
        const solutions = extractNumberedItems(sections["해결 방안"] || "");
        const recs = extractRecommendations(sections["개선 권고"] || "");
        els[2].innerHTML = renderProblems(problems);
        els[3].innerHTML = renderSolutions(solutions);
        els[4].innerHTML = renderRecommendations(recs, date);
        await loadActionStates(date);
        await loadImplementationStatus(date);
        els[5].innerHTML = renderAnalysis(sections);

        els[6].innerHTML = typeof marked !== "undefined" && marked.parse ? marked.parse(md) : md.replace(/</g, "&lt;").replace(/\n/g, "<br>");
        fullBtn.style.display = "inline-block";
        document.getElementById("full-review-wrap").classList.remove("open");
        fullBtn.textContent = "상세 리뷰 전문 보기 ▼";
    } catch (e) { els.forEach(e => { if (e) e.innerHTML = ""; }); empty.style.display = "block"; fullBtn.style.display = "none"; }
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

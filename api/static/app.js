const PALETTE = ["#38bdf8", "#f472b6", "#22c55e", "#f59e0b", "#a78bfa", "#fb7185"];

const state = {
    status: null,
    sessions: [],
    chartMode: "diff", // 'diff' | 'channel'
    pairs: [{ id: 1, a: 1, b: 2, subtractMean: false }],
    nextPairId: 2,
    autoUpdateTimer: null,
    selectedSessionId: "current",
    chart: null,
    uiBusy: false,
};

function showToast(msg, type = "info") {
    const el = document.getElementById("toast");
    el.textContent = msg;
    el.className = "toast visible " + (type === "error" ? "error" : type === "success" ? "success" : "");
    clearTimeout(el._t);
    el._t = setTimeout(() => el.classList.remove("visible"), 4000);
}

async function apiFetch(url, options = {}) {
    const opts = {
        headers: { "Content-Type": "application/json", ...(options.headers || {}) },
        ...options,
    };
    const resp = await fetch(url, opts);
    if (resp.status === 401) {
        window.location.href = "/login";
        throw new Error("Sesja wygasła.");
    }
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
        throw new Error(data.error || `Błąd HTTP ${resp.status}`);
    }
    return data;
}

function setControlsLocked(locked) {
    document.querySelectorAll(".lock-on-measure").forEach((el) => {
        el.disabled = locked;
    });
}

async function runAction(fn, successMsg = null) {
    state.uiBusy = true;
    setControlsLocked(true);
    try {
        const res = await fn();
        if (successMsg) showToast(successMsg, "success");
        await refreshStatus();
        return res;
    } catch (err) {
        showToast(err.message, "error");
        await refreshStatus();
    } finally {
        state.uiBusy = false;
        applyLockState();
    }
}

function applyLockState() {
    const measuring = !!(state.status && state.status.is_measuring);
    const busy = state.uiBusy || !!(state.status && state.status.is_busy);
    setControlsLocked(measuring || busy);

    const startBtn = document.getElementById("btn-start");
    const stopBtn = document.getElementById("btn-stop");
    if (startBtn) startBtn.disabled = measuring || busy;
    if (stopBtn) stopBtn.disabled = !measuring;
}

async function refreshStatus() {
    try {
        const st = await apiFetch("/api/status");
        const firstLoad = !state.status;
        state.status = st;

        // Topbar
        const dot = document.getElementById("status-dot");
        dot.className = "dot " + (st.is_measuring ? "measuring" : (st.connected ? "connected" : ""));

        const connPill = document.getElementById("pill-conn");
        connPill.textContent = st.connected ? `POŁĄCZONY (${st.device_mode.toUpperCase()})` : "ROZŁĄCZONY";
        connPill.className = "pill " + (st.connected ? "ok" : "err");

        const measPill = document.getElementById("pill-meas");
        measPill.textContent = st.is_measuring
            ? `POMIAR AKTYWNY (#${st.current_session_id})`
            : "GOTOWY (IDLE)";
        measPill.className = "pill " + (st.is_measuring ? "warn" : "ok");

        // Active measurement banner (widoczny dla wszystkich użytkowników)
        const banner = document.getElementById("active-banner");
        if (st.is_measuring) {
            const limitText = st.sample_limit > 0 ? ` / ${st.sample_limit}` : " (bez limitu)";
            document.getElementById("banner-text").textContent =
                `Trwa pomiar (Sesja #${st.current_session_id}) uruchomiony przez: ${st.started_by} — zebrano próbek: ${st.sample_count}${limitText}`;
            banner.classList.add("visible");
        } else {
            banner.classList.remove("visible");
        }

        // Sync pól konfiguracji (przy pierwszym ładowaniu lub gdy użytkownik nie edytuje)
        if (firstLoad) {
            document.getElementById("cfg-port").value = st.port;
            document.getElementById("cfg-baud").value = st.baudrate;
            document.getElementById("cfg-mode").value = st.device_mode;
            document.getElementById("cfg-interval").value = st.read_interval;
            document.getElementById("cfg-refclk").value = st.ref_clk;
            renderChannelControls(st);
            renderPairsEditor();
        } else {
            updateChannelControlValues(st);
        }

        renderLiveCards(st);
        applyLockState();
    } catch (err) {
        console.error("Błąd odświeżania statusu:", err);
    }
}

function renderChannelControls(st) {
    const container = document.getElementById("channels-grid");
    container.innerHTML = "";
    st.available_channels.forEach((ch) => {
        const active = st.active_channels.includes(ch);
        const th = st.thresholds[String(ch)] ?? 0.8;
        const ed = st.edges[String(ch)] ?? "r";

        const box = document.createElement("div");
        box.className = "ch-box" + (active ? "" : " inactive");
        box.id = `ch-box-${ch}`;
        box.innerHTML = `
            <div class="ch-header">
                <label style="color:var(--text);display:flex;align-items:center;gap:6px;cursor:pointer;">
                    <input type="checkbox" class="lock-on-measure ch-active-cb" data-ch="${ch}" ${active ? "checked" : ""}>
                    Wejście ${ch}
                </label>
                <span style="font-size:0.75rem;color:var(--muted)" id="ch-badge-${ch}">${active ? "AKTYWNE" : "wyłączone"}</span>
            </div>
            <div class="row" style="margin:0;">
                <input type="number" step="0.05" class="lock-on-measure" id="th-input-${ch}" value="${th}" style="width:82px" title="Próg napięcia [V]">
                <span style="font-size:0.8rem;color:var(--muted)">V</span>
                <button class="sm lock-on-measure" onclick="setThreshold(${ch})">Ustaw próg</button>
            </div>
            <div class="row" style="margin:0;">
                <select class="lock-on-measure" id="edge-select-${ch}">
                    <option value="r" ${ed === "r" ? "selected" : ""}>Rosnące (r)</option>
                    <option value="f" ${ed === "f" ? "selected" : ""}>Opadające (f)</option>
                </select>
                <button class="sm lock-on-measure" onclick="setEdge(${ch})">Zbocze</button>
            </div>
        `;
        container.appendChild(box);
    });
}

function updateChannelControlValues(st) {
    st.available_channels.forEach((ch) => {
        const active = st.active_channels.includes(ch);
        const box = document.getElementById(`ch-box-${ch}`);
        const badge = document.getElementById(`ch-badge-${ch}`);
        if (box) box.classList.toggle("inactive", !active);
        if (badge) badge.textContent = active ? "AKTYWNE" : "wyłączone";
    });
}

function renderLiveCards(st) {
    const grid = document.getElementById("live-cards");
    grid.innerHTML = "";
    st.active_channels.forEach((ch) => {
        const last = st.last_values[String(ch)];
        const card = document.createElement("div");
        card.className = "live-card";
        const valText = last ? `${Number(last.value_ns).toFixed(3)} ns` : "Brak danych";
        const metaText = last
            ? `Event #${last.event_cnt} • ${new Date(last.timestamp).toLocaleTimeString()}`
            : `Próg: ${st.thresholds[String(ch)]} V | Zbocze: ${st.edges[String(ch)]}`;
        card.innerHTML = `
            <div class="ch-name">KANAŁ WEJŚCIOWY ${ch}</div>
            <div class="ch-val">${valText}</div>
            <div class="ch-meta">${metaText}</div>
        `;
        grid.appendChild(card);
    });
}

async function scanPorts() {
    await runAction(async () => {
        const data = await apiFetch("/api/device/ports");
        const sel = document.getElementById("port-suggestions");
        sel.innerHTML = `<option value="">-- Wykryte porty (${data.ports.length}) --</option>`;
        data.ports.forEach((p) => {
            const opt = document.createElement("option");
            opt.value = p.device;
            opt.textContent = `${p.device} (${p.description})`;
            sel.appendChild(opt);
        });
    }, "Zeskanowano porty szeregowe.");
}

async function saveDeviceConfig() {
    const activeChannels = Array.from(document.querySelectorAll(".ch-active-cb:checked"))
        .map((cb) => Number(cb.dataset.ch));
    if (activeChannels.length === 0) {
        showToast("Wybierz co najmniej jeden aktywny kanał.", "error");
        return;
    }
    const payload = {
        port: document.getElementById("cfg-port").value.trim(),
        baudrate: Number(document.getElementById("cfg-baud").value),
        mode: document.getElementById("cfg-mode").value,
        read_interval: Number(document.getElementById("cfg-interval").value),
        active_channels: activeChannels,
    };
    await runAction(
        () => apiFetch("/api/device/config", { method: "PUT", body: JSON.stringify(payload) }),
        "Zapisano konfigurację urządzenia i aktywne kanały."
    );
    renderPairsEditor();
}

async function connectDevice() {
    await runAction(() => apiFetch("/api/device/connect", { method: "POST" }), "Połączono z urządzeniem.");
}

async function disconnectDevice() {
    await runAction(() => apiFetch("/api/device/disconnect", { method: "POST" }), "Rozłączono z urządzeniem.");
}

async function calibrateDevice() {
    const res = await runAction(() => apiFetch("/api/device/calibration", { method: "POST" }));
    if (res) showToast(`Kalibracja: ${res.message}`, "success");
}

async function configureAll() {
    await runAction(() => apiFetch("/api/device/configure-all", { method: "POST" }), "Wysłano pełną konfigurację do TIA-V110.");
}

async function setThreshold(ch) {
    const val = Number(document.getElementById(`th-input-${ch}`).value);
    await runAction(
        () => apiFetch(`/api/device/thresholds/${ch}`, { method: "PUT", body: JSON.stringify({ value: val }) }),
        `Ustawiono próg CH${ch} = ${val} V.`
    );
}

async function refreshThresholds() {
    await runAction(async () => {
        const res = await apiFetch("/api/device/thresholds?refresh=1");
        Object.entries(res.thresholds).forEach(([ch, val]) => {
            const inp = document.getElementById(`th-input-${ch}`);
            if (inp && val !== null) inp.value = val;
        });
    }, "Odczytano progi ze sprzętu.");
}

async function setEdge(ch) {
    const val = document.getElementById(`edge-select-${ch}`).value;
    await runAction(
        () => apiFetch(`/api/device/edges/${ch}`, { method: "PUT", body: JSON.stringify({ value: val }) }),
        `Ustawiono zbocze CH${ch} = ${val}.`
    );
}

async function setRefClk() {
    const mode = document.getElementById("cfg-refclk").value;
    await runAction(
        () => apiFetch("/api/device/ref-clock", { method: "PUT", body: JSON.stringify({ mode }) }),
        `Ustawiono zegar referencyjny: ${mode}.`
    );
}

async function setMeasModeTI() {
    const res = await runAction(() =>
        apiFetch("/api/device/measurement/mode", { method: "PUT", body: JSON.stringify({ mode: "TI" }) })
    );
    if (res) showToast(`Tryb TI: ${res.message}`, "success");
}

async function startMeasurement() {
    const limit = Number(document.getElementById("meas-limit").value || 0);
    const name = document.getElementById("meas-name").value.trim();
    const res = await runAction(() =>
        apiFetch("/api/device/measurement/start", {
            method: "POST",
            body: JSON.stringify({ limit, name }),
        })
    );
    if (res && res.session) {
        showToast(`Rozpoczęto sesję #${res.session.id} (folder: ${res.session.folder}).`, "success");
        state.selectedSessionId = String(res.session.id);
        await refreshSessions();
        await plotChart(true);
    }
}

async function stopMeasurement() {
    try {
        const res = await apiFetch("/api/device/measurement/stop", { method: "POST" });
        showToast(res.message || "Zatrzymano pomiar.", "success");
        await refreshStatus();
        await refreshSessions();
        await plotChart(false);
    } catch (err) {
        showToast(err.message, "error");
    }
}

async function fetchIp() {
    const res = await runAction(() => apiFetch("/api/device/ip"));
    if (res) {
        document.getElementById("console-out").textContent = `getIP -> ${res.message}`;
        showToast(`IP urządzenia: ${res.message}`, "success");
    }
}

async function setIpConfig() {
    const mode = document.getElementById("ip-mode").value;
    const body = mode === "DHCP" ? { mode } : {
        mode,
        ip: document.getElementById("ip-addr").value.trim(),
        mask: document.getElementById("ip-mask").value.trim(),
        gw: document.getElementById("ip-gw").value.trim(),
        dns: document.getElementById("ip-dns").value.trim(),
    };
    const res = await runAction(() => apiFetch("/api/device/ip", { method: "POST", body: JSON.stringify(body) }));
    if (res) {
        document.getElementById("console-out").textContent = `setIP -> ${res.message}`;
        showToast(`Ustawiono IP (${mode}).`, "success");
    }
}

async function sendRawCommand() {
    const inp = document.getElementById("raw-cmd");
    const cmd = inp.value.trim();
    if (!cmd) return;
    const res = await runAction(() =>
        apiFetch("/api/device/raw", { method: "POST", body: JSON.stringify({ command: cmd }) })
    );
    if (res) {
        document.getElementById("console-out").textContent = `> ${res.command}\n${res.response}`;
    }
}

async function showDeviceHelp() {
    const res = await runAction(() => apiFetch("/api/device/help"));
    if (res) {
        document.getElementById("console-out").textContent = res.message;
    }
}

// --- Sesje i wykresy ---

async function refreshSessions() {
    try {
        const data = await apiFetch("/api/sessions?limit=50");
        state.sessions = data.sessions || [];
        const sel = document.getElementById("chart-session");
        const prev = sel.value || state.selectedSessionId;
        sel.innerHTML = `<option value="current">Bieżąca / Najnowsza sesja</option>`;
        state.sessions.forEach((s) => {
            const opt = document.createElement("option");
            opt.value = String(s.id);
            opt.textContent = `#${s.id} ${s.name} (${s.username}, ${s.sample_count} próbek, ${s.status})`;
            sel.appendChild(opt);
        });
        if (Array.from(sel.options).some((o) => o.value === prev)) {
            sel.value = prev;
        }
        renderSessionsTable();
    } catch (err) {
        console.error(err);
    }
}

function renderSessionsTable() {
    const tbody = document.getElementById("sessions-tbody");
    tbody.innerHTML = "";
    if (state.sessions.length === 0) {
        tbody.innerHTML = `<tr><td colspan="7" style="color:var(--muted);text-align:center;">Brak zapisanych sesji pomiarowych.</td></tr>`;
        return;
    }
    state.sessions.forEach((s) => {
        const tr = document.createElement("tr");
        const started = s.started_at ? new Date(s.started_at).toLocaleString() : "-";
        tr.innerHTML = `
            <td>#${s.id}</td>
            <td><strong>${escapeHtml(s.name)}</strong></td>
            <td>${escapeHtml(s.username)} <span style="color:var(--muted);font-size:0.78rem">(${escapeHtml(s.folder)}/)</span></td>
            <td>[${(s.active_channels || []).join(", ")}]</td>
            <td>${s.sample_count}</td>
            <td><span class="pill ${s.status === "running" ? "warn" : "ok"}">${s.status}</span></td>
            <td>${started}</td>
            <td>
                <button class="sm" onclick="selectSessionForChart(${s.id})">Wykres</button>
                <a class="btn sm" href="/api/sessions/${s.id}/export">CSV</a>
                ${s.status !== "running" ? `<button class="sm danger" onclick="deleteSession(${s.id})">Usuń</button>` : ""}
            </td>
        `;
        tbody.appendChild(tr);
    });
}

function escapeHtml(str) {
    return String(str || "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

async function deleteSession(id) {
    if (!confirm(`Czy na pewno usunąć sesję #${id} z bazy SQLite?`)) return;
    try {
        await apiFetch(`/api/sessions/${id}`, { method: "DELETE" });
        showToast(`Usunięto sesję #${id}.`, "success");
        await refreshSessions();
    } catch (err) {
        showToast(err.message, "error");
    }
}

function selectSessionForChart(id) {
    const sel = document.getElementById("chart-session");
    sel.value = String(id);
    state.selectedSessionId = String(id);
    plotChart(true);
    document.getElementById("charts-card").scrollIntoView({ behavior: "smooth" });
}

function switchChartTab(mode) {
    state.chartMode = mode;
    document.getElementById("tab-diff").classList.toggle("active", mode === "diff");
    document.getElementById("tab-channel").classList.toggle("active", mode === "channel");
    document.getElementById("diff-controls").style.display = mode === "diff" ? "flex" : "none";
    document.getElementById("channel-controls").style.display = mode === "channel" ? "flex" : "none";
    plotChart(true);
}

function renderPairsEditor() {
    const channels = state.status ? state.status.available_channels : [1, 2, 3, 4, 5, 6];
    const container = document.getElementById("pairs-list");
    container.innerHTML = "";
    state.pairs.forEach((pair) => {
        const optsA = channels.map((c) => `<option value="${c}" ${c === pair.a ? "selected" : ""}>CH${c}</option>`).join("");
        const optsB = channels.map((c) => `<option value="${c}" ${c === pair.b ? "selected" : ""}>CH${c}</option>`).join("");
        const el = document.createElement("div");
        el.className = "pair-item";
        el.innerHTML = `
            <select onchange="updatePair(${pair.id}, 'a', Number(this.value))">${optsA}</select>
            <span>−</span>
            <select onchange="updatePair(${pair.id}, 'b', Number(this.value))">${optsB}</select>
            <label style="display:inline-flex;align-items:center;gap:4px;cursor:pointer;color:var(--text);">
                <input type="checkbox" ${pair.subtractMean ? "checked" : ""} onchange="updatePair(${pair.id}, 'subtractMean', this.checked)">
                Odejmij średnią
            </label>
            ${state.pairs.length > 1 ? `<button class="sm danger" onclick="removePair(${pair.id})">×</button>` : ""}
        `;
        container.appendChild(el);
    });
}

function addPair() {
    const channels = state.status ? state.status.available_channels : [1, 2, 3, 4, 5, 6];
    state.pairs.push({ id: state.nextPairId++, a: channels[0], b: channels[1] || channels[0], subtractMean: false });
    renderPairsEditor();
}

function removePair(id) {
    state.pairs = state.pairs.filter((p) => p.id !== id);
    renderPairsEditor();
    plotChart(true);
}

function updatePair(id, key, val) {
    const pair = state.pairs.find((p) => p.id === id);
    if (pair) pair[key] = val;
    plotChart(true);
}

async function plotChart(resetZoom = false) {
    const sessionId = document.getElementById("chart-session").value || "current";
    const limit = Number(document.getElementById("chart-limit").value || 500);
    const statsBar = document.getElementById("stats-bar");
    statsBar.innerHTML = "";

    try {
        if (state.chartMode === "diff") {
            const series = [];
            for (let i = 0; i < state.pairs.length; i++) {
                const p = state.pairs[i];
                const url = `/api/data/difference?input1=${p.a}&input2=${p.b}&session_id=${encodeURIComponent(sessionId)}&limit=${limit}&subtract_mean=${p.subtractMean ? 1 : 0}`;
                const data = await apiFetch(url);
                const color = PALETTE[i % PALETTE.length];
                const label = `CH${p.a} − CH${p.b}` + (p.subtractMean ? " (bez średniej)" : "");
                series.push({
                    id: `pair-${p.id}`,
                    name: label,
                    color,
                    mean: p.subtractMean ? 0 : data.mean_float,
                    points: (data.points || []).map((pt) => ({
                        x: pt.index,
                        y: pt.plot_value_ns,
                        meta: { exact: pt.diff_ns, timestamp: pt.timestamp },
                    })),
                });

                if (data.count > 0) {
                    const chip = document.createElement("div");
                    chip.className = "stat-chip";
                    chip.innerHTML = `<span style="color:${color};font-weight:700;">CH${p.a}−CH${p.b}</span>: `
                        + `N=<strong>${data.count}</strong> | `
                        + `Średnia=<strong>${Number(data.mean_float).toFixed(4)} ns</strong> | `
                        + `Std=<strong>${Number(data.std_ns).toFixed(4)} ns</strong>`;
                    statsBar.appendChild(chip);
                }
            }
            state.chart.setData(series, {
                yLabel: "Różnica czasu [ns]",
                xLabel: "Numer pary próbek",
                resetZoom,
            });
        } else {
            const detrend = document.getElementById("chk-detrend").checked;
            const channels = state.status ? state.status.active_channels : [1, 2];
            const series = [];
            for (let i = 0; i < channels.length; i++) {
                const ch = channels[i];
                const url = `/api/data/channel/${ch}?session_id=${encodeURIComponent(sessionId)}&limit=${limit}&detrend=${detrend ? 1 : 0}`;
                const data = await apiFetch(url);
                const color = PALETTE[i % PALETTE.length];
                series.push({
                    id: `ch-${ch}`,
                    name: `CH${ch}` + (detrend ? " (detrend)" : ""),
                    color,
                    points: (data.data || []).map((pt, idx) => ({
                        x: pt.index || idx + 1,
                        y: detrend ? pt.detrended_float : pt.value_ns,
                        meta: { exact: detrend ? pt.detrended_ns : pt.parsed_value, timestamp: pt.timestamp },
                    })),
                });
                if (data.count > 0) {
                    const chip = document.createElement("div");
                    chip.className = "stat-chip";
                    chip.innerHTML = `<span style="color:${color};font-weight:700;">CH${ch}</span>: Próbek=<strong>${data.count}</strong>`;
                    statsBar.appendChild(chip);
                }
            }
            state.chart.setData(series, {
                yLabel: detrend ? "Odchylenie po detrendingu [ns]" : "Znacznik czasu [ns]",
                xLabel: "Numer próbki",
                resetZoom,
            });
        }
    } catch (err) {
        showToast(err.message, "error");
    }
}

function toggleAutoUpdate() {
    const btn = document.getElementById("btn-auto-update");
    if (state.autoUpdateTimer) {
        clearInterval(state.autoUpdateTimer);
        state.autoUpdateTimer = null;
        btn.textContent = "Start Auto-odświeżanie";
        btn.classList.remove("primary");
    } else {
        plotChart(false);
        state.autoUpdateTimer = setInterval(() => {
            plotChart(false);
            refreshSessions();
        }, 2000);
        btn.textContent = "Stop Auto-odświeżanie";
        btn.classList.add("primary");
    }
}

function toggleIpFields() {
    const isStatic = document.getElementById("ip-mode").value === "Static";
    document.getElementById("ip-static-fields").style.display = isStatic ? "flex" : "none";
}

window.addEventListener("DOMContentLoaded", async () => {
    state.chart = new TDCChart(
        document.getElementById("tdc-chart"),
        document.getElementById("chart-tooltip"),
        document.getElementById("chart-legend")
    );

    document.getElementById("port-suggestions").addEventListener("change", (e) => {
        if (e.target.value) document.getElementById("cfg-port").value = e.target.value;
    });

    await refreshStatus();
    await refreshSessions();
    await plotChart(true);

    setInterval(refreshStatus, 1500);
});

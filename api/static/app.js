const PALETTE = ["#38bdf8", "#f472b6", "#22c55e", "#f59e0b", "#a78bfa", "#fb7185"];

const charts = { main: null, archive: null };

const viewState = {
    activeView: "main",
    status: null,
    uiBusy: false,
    autoUpdateTimer: null,
    dismissedErrorText: null,
    archiveSessions: [],
    selectedArchiveId: null,
    main: {
        chartMode: "diff",
        pairs: [{ id: 1, a: 1, b: 2, subtractMean: false, offsetNs: "" }],
        nextPairId: 2,
    },
    archive: {
        chartMode: "diff",
        pairs: [{ id: 1, a: 1, b: 2, subtractMean: false, offsetNs: "" }],
        nextPairId: 2,
    },
};

function formatDurationSeconds(sec) {
    if (sec === null || sec === undefined || sec <= 0) return "00:00:00";
    const total = Math.max(0, Math.round(Number(sec)));
    const days = Math.floor(total / 86400);
    const hours = Math.floor((total % 86400) / 3600);
    const mins = Math.floor((total % 3600) / 60);
    const secs = total % 60;
    const pad = (n) => String(n).padStart(2, "0");
    return days > 0 ? `${days}d ${pad(hours)}:${pad(mins)}:${pad(secs)}` : `${pad(hours)}:${pad(mins)}:${pad(secs)}`;
}

function onDurationPresetChange() {
    const val = document.getElementById("meas-duration-preset").value;
    document.getElementById("meas-duration-custom-wrap").style.display = val === "custom" ? "inline-flex" : "none";
}

function getSelectedDurationArg() {
    const preset = document.getElementById("meas-duration-preset").value;
    if (preset === "0") return 0;
    if (preset !== "custom") return preset;
    const num = Number(document.getElementById("meas-duration-custom-val").value || 0);
    const unit = document.getElementById("meas-duration-custom-unit").value || "h";
    if (num <= 0) return 0;
    return `${num}${unit}`;
}

function dismissErrorBanner() {
    if (viewState.status && viewState.status.last_error) {
        viewState.dismissedErrorText = viewState.status.last_error;
    }
    document.getElementById("error-banner").classList.remove("visible");
}

async function inspectLastErrorSession() {
    const sid = viewState.status && viewState.status.last_error_session_id;
    switchView("archive");
    if (sid) {
        await loadArchiveSessions();
        await openArchiveSession(sid);
    }
}

function showToast(msg, type = "info") {
    const el = document.getElementById("toast");
    el.textContent = msg;
    el.className = "toast visible " + (type === "error" ? "error" : type === "success" ? "success" : "");
    clearTimeout(el._t);
    el._t = setTimeout(() => el.classList.remove("visible"), 4200);
}

function escapeHtml(str) {
    return String(str || "").replace(/[&<>"']/g, (c) => ({
        "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[c]));
}

/**
 * Formatuje dokładny string Decimal bez przechodzenia przez JS 64-bit float dla dużych liczb,
 * oraz bezpiecznie obsługuje notację naukową (np. 1.23E-7) bez ucinania wykładnika.
 */
function formatDecimalString(decStr, decimals = 6) {
    if (decStr === null || decStr === undefined) return "Brak danych";
    const s = String(decStr).trim();
    if (!s) return "Brak danych";
    if (/[eE]/.test(s)) {
        const num = Number(s);
        if (!Number.isFinite(num)) return s;
        if (num === 0) return "0";
        return Math.abs(num) < 1e-4 ? num.toExponential(Math.min(decimals, 4)) : num.toFixed(decimals);
    }
    const dot = s.indexOf(".");
    if (dot === -1) return s;
    const trimmed = s.slice(0, dot + 1 + decimals).replace(/\.?0+$/, "");
    return trimmed === "-0" || trimmed === "" ? "0" : trimmed;
}

/** Dodaje spacje co 3 cyfry w części całkowitej (np. 12000000012.45 -> '12 000 000 012.45'). */
function groupThousands(numStr) {
    const [intPart, fracPart] = String(numStr).split(".");
    const grouped = intPart.replace(/\B(?=(\d{3})+(?!\d))/g, " ");
    return fracPart !== undefined ? `${grouped}.${fracPart}` : grouped;
}

/**
 * Formatuje wartość w nanosekundach na czytelną dla człowieka jednostkę (ps / ns / µs / ms / s),
 * zachowując dokładny zapis w ns do wyświetlenia jako podpis.
 */
function formatReadableNs(decStr) {
    if (decStr === null || decStr === undefined || decStr === "") {
        return { human: "Brak danych", exactNs: "" };
    }
    const num = Number(decStr);
    const exactNs = `${groupThousands(formatDecimalString(decStr, 4))} ns`;
    if (!Number.isFinite(num)) return { human: exactNs, exactNs };
    const abs = Math.abs(num);
    if (abs === 0) return { human: "0 ns", exactNs: "0 ns" };
    if (abs < 1) return { human: `${(num * 1000).toFixed(2)} ps`, exactNs };
    if (abs < 1e3) return { human: `${num.toFixed(3)} ns`, exactNs };
    if (abs < 1e6) return { human: `${(num / 1e3).toFixed(3)} µs`, exactNs };
    if (abs < 1e9) return { human: `${(num / 1e6).toFixed(3)} ms`, exactNs };
    return { human: `${groupThousands((num / 1e9).toFixed(3))} s`, exactNs };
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

// --- Nawigacja pomiędzy 4 zakładkami ---

function switchView(name) {
    viewState.activeView = name;
    ["main", "settings", "archive", "help"].forEach((v) => {
        document.getElementById(`view-${v}`).classList.toggle("active", v === name);
        document.getElementById(`nav-${v}`).classList.toggle("active", v === name);
    });
    if (name === "main" && charts.main) {
        charts.main.resize();
        charts.main.render();
    }
    if (name === "archive") {
        loadArchiveSessions();
        if (charts.archive && viewState.selectedArchiveId) {
            setTimeout(() => {
                charts.archive.resize();
                charts.archive.render();
            }, 30);
        }
    }
}

// --- Blokada przycisków podczas pomiaru / wysyłki komend ---

function setControlsLocked(locked) {
    document.querySelectorAll(".lock-on-measure").forEach((el) => {
        el.disabled = locked;
    });
}

function applyLockState() {
    const measuring = !!(viewState.status && viewState.status.is_measuring);
    const busy = viewState.uiBusy || !!(viewState.status && viewState.status.is_busy);
    setControlsLocked(measuring || busy);

    const startBtn = document.getElementById("btn-start");
    const stopBtn = document.getElementById("btn-stop");
    if (startBtn) startBtn.disabled = measuring || busy;
    if (stopBtn) stopBtn.disabled = !measuring;
}

async function runAction(fn, successMsg = null) {
    viewState.uiBusy = true;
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
        viewState.uiBusy = false;
        applyLockState();
    }
}

// --- Odświeżanie statusu sprzętu ---

async function refreshStatus() {
    try {
        const st = await apiFetch("/api/status");
        const firstLoad = !viewState.status;
        viewState.status = st;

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

        const portBadge = document.getElementById("main-port-badge");
        if (portBadge) {
            portBadge.textContent = `Tryb: ${st.device_mode.toUpperCase()} • Port: ${st.port} • Kanały: [${st.active_channels.join(", ")}]`;
        }

        const banner = document.getElementById("active-banner");
        if (st.is_measuring) {
            const limitText = st.sample_limit > 0 ? ` / ${st.sample_limit}` : "";
            const timeText = st.duration_limit_s > 0
                ? ` • Czas: ${formatDurationSeconds(st.elapsed_s)} (pozostało: ${formatDurationSeconds(st.remaining_s)})`
                : ` • Czas: ${formatDurationSeconds(st.elapsed_s)}`;
            const warnText = st.error_count > 0 ? ` • Ostrzeżenia/retry: ${st.error_count}` : "";
            document.getElementById("banner-text").textContent =
                `Trwa pomiar (Sesja #${st.current_session_id}) uruchomiony przez: ${st.started_by} — próbki: ${st.sample_count}${limitText}${timeText}${warnText}`;
            banner.classList.add("visible");
        } else {
            banner.classList.remove("visible");
        }

        // Globalny baner błędu (widoczny gdy wystąpił błąd pomiaru lub portu)
        const errBanner = document.getElementById("error-banner");
        if (st.last_error && st.last_error !== viewState.dismissedErrorText) {
            const sidLabel = st.last_error_session_id ? ` (Sesja #${st.last_error_session_id})` : "";
            document.getElementById("error-banner-text").textContent = `Błąd pomiaru/sprzętu${sidLabel}: ${st.last_error}`;
            document.getElementById("error-banner-inspect").style.display = st.last_error_session_id ? "inline-flex" : "none";
            errBanner.classList.add("visible");
        } else {
            errBanner.classList.remove("visible");
        }

        if (firstLoad) {
            document.getElementById("cfg-port").value = st.port;
            document.getElementById("cfg-baud").value = st.baudrate;
            document.getElementById("cfg-mode").value = st.device_mode;
            document.getElementById("cfg-interval").value = st.read_interval;
            document.getElementById("cfg-refclk").value = st.ref_clk;
            document.getElementById("cfg-datacnt").value = st.data_cnt_command || "dataCnt";
            renderChannelControls(st);
            populateStabilityChannelSelects("main", st.available_channels, st.active_channels);
            populateStabilityChannelSelects("archive", st.available_channels, st.active_channels);
            renderPairsEditor("main");
            renderPairsEditor("archive");
        } else {
            updateChannelControlValues(st);
        }

        renderLiveCards(st);
        applyLockState();
    } catch (err) {
        console.error("Błąd odświeżania statusu:", err);
    }
}

function populateStabilityChannelSelects(ctx, available, active) {
    const c1 = document.getElementById(`${ctx}-stab-ch1`);
    const c2 = document.getElementById(`${ctx}-stab-ch2`);
    if (!c1 || !c2) return;
    const def1 = (active && active[0]) || available[0] || 1;
    const def2 = (active && active[1]) || available[1] || def1;
    c1.innerHTML = available.map((ch) => `<option value="${ch}" ${ch === def1 ? "selected" : ""}>CH${ch}</option>`).join("");
    c2.innerHTML = available.map((ch) => `<option value="${ch}" ${ch === def2 ? "selected" : ""}>CH${ch}</option>`).join("");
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
        const fmt = last ? formatReadableNs(last.parsed_value) : null;
        const valText = fmt ? fmt.human : "Brak danych";
        const exactText = last ? `${groupThousands(formatDecimalString(last.parsed_value, 6))} ns` : "";
        const metaText = last
            ? `Impuls #${last.event_cnt} • ${new Date(last.timestamp).toLocaleTimeString()}`
            : `Próg: ${st.thresholds[String(ch)]} V | Zbocze: ${st.edges[String(ch)]}`;
        card.innerHTML = `
            <div class="ch-name">KANAŁ WEJŚCIOWY ${ch}</div>
            <div class="ch-val">${valText}</div>
            ${exactText ? `<div class="ch-exact">${exactText}</div>` : ""}
            <div class="ch-meta">${metaText}</div>
        `;
        grid.appendChild(card);
    });
}

// --- Sterowanie sprzętem (Ustawienia + Pomiar) ---

async function scanPorts() {
    await runAction(async () => {
        const data = await apiFetch("/api/device/ports");
        const sel = document.getElementById("port-suggestions");
        sel.innerHTML = `<option value="">-- Wykryte porty (${data.ports.length}) --</option><option value="auto">auto (wykryj automatycznie)</option>`;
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
        data_cnt_command: document.getElementById("cfg-datacnt").value.trim() || "dataCnt",
        active_channels: activeChannels,
    };
    await runAction(
        () => apiFetch("/api/device/config", { method: "PUT", body: JSON.stringify(payload) }),
        "Zapisano ustawienia portu COM i aktywne kanały."
    );
    renderPairsEditor("main");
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
    const duration = getSelectedDurationArg();
    viewState.dismissedErrorText = null;
    const res = await runAction(() =>
        apiFetch("/api/device/measurement/start", {
            method: "POST",
            body: JSON.stringify({ limit, name, duration }),
        })
    );
    if (res && res.session) {
        const durInfo = res.session.duration_limit_s > 0
            ? `, czas: ${formatDurationSeconds(res.session.duration_limit_s)}`
            : "";
        showToast(`Rozpoczęto sesję #${res.session.id} (folder: ${res.session.folder}/${durInfo}).`, "success");
        await plotView("main", true);
    }
}

async function stopMeasurement() {
    try {
        const res = await apiFetch("/api/device/measurement/stop", { method: "POST" });
        showToast(res.message || "Zatrzymano pomiar.", "success");
        await refreshStatus();
        await plotView("main", false);
        if (viewState.activeView === "archive") {
            await loadArchiveSessions();
        }
    } catch (err) {
        showToast(err.message, "error");
    }
}

function toggleIpFields() {
    const isStatic = document.getElementById("ip-mode").value === "Static";
    document.getElementById("ip-static-fields").style.display = isStatic ? "flex" : "none";
}

async function fetchIp() {
    const res = await runAction(() => apiFetch("/api/device/ip"));
    if (res) {
        document.getElementById("ip-output").textContent = `Odczytane IP: ${res.message}`;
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
        document.getElementById("ip-output").textContent = `Odpowiedź setIP: ${res.message}`;
        showToast(`Ustawiono IP (${mode}).`, "success");
    }
}

async function showDeviceHelp() {
    const res = await runAction(() => apiFetch("/api/device/help"));
    if (res) document.getElementById("console-out").textContent = res.message;
}

async function quickRaw(cmd) {
    document.getElementById("raw-cmd").value = cmd;
    await sendRawCommand();
}

async function sendRawCommand() {
    const cmd = document.getElementById("raw-cmd").value.trim();
    if (!cmd) return;
    const res = await runAction(() =>
        apiFetch("/api/device/raw", { method: "POST", body: JSON.stringify({ command: cmd }) })
    );
    if (res) {
        document.getElementById("console-out").textContent = `> ${res.command}\n${res.response}`;
    }
}

// --- Wspólny silnik wykresów dla Głównego ekranu ('main') oraz Archiwum ('archive') ---

function setChartMode(ctx, mode) {
    viewState[ctx].chartMode = mode;
    ["diff", "channel", "norm", "tie", "mtie", "tdev"].forEach((m) => {
        const btn = document.getElementById(`${ctx}-tab-${m}`);
        if (btn) btn.classList.toggle("active", m === mode);
    });
    const isStab = ["tie", "mtie", "tdev"].includes(mode);
    document.getElementById(`${ctx}-ctrl-diff`).style.display = mode === "diff" ? "flex" : "none";
    document.getElementById(`${ctx}-ctrl-channel`).style.display = mode === "channel" ? "flex" : "none";
    const normCtrl = document.getElementById(`${ctx}-ctrl-norm`);
    if (normCtrl) normCtrl.style.display = mode === "norm" ? "flex" : "none";
    document.getElementById(`${ctx}-ctrl-stability`).style.display = isStab ? "flex" : "none";
    document.getElementById(`${ctx}-btn-csv-stability`).style.display = isStab ? "inline-flex" : "none";

    // Domyślnie skala logarytmiczna zaznaczona dla MTIE/TDEV, a odznaczona dla zwykłych wykresów
    const logChk = document.getElementById(`${ctx}-chk-log`);
    if (logChk) {
        logChk.checked = (mode === "mtie" || mode === "tdev");
    }
    plotView(ctx, true);
}

function onStabilitySourceChange(ctx) {
    const src = document.getElementById(`${ctx}-stab-source`).value;
    document.getElementById(`${ctx}-stab-ch2-wrap`).style.display = src === "pair" ? "inline" : "none";
    plotView(ctx, true);
}

function onTau0ModeChange(ctx) {
    const mode = document.getElementById(`${ctx}-stab-tau0-mode`).value;
    document.getElementById(`${ctx}-stab-tau0-val`).style.display = mode === "manual" ? "inline-block" : "none";
    plotView(ctx, true);
}

function onNormRateChange(ctx) {
    const rateInp = document.getElementById(`${ctx}-norm-rate`);
    const autoChk = document.getElementById(`${ctx}-norm-auto`);
    if (rateInp) {
        const clean = rateInp.value.trim().replace(/\s+/g, "").replace(",", ".");
        rateInp.value = clean;
        if (clean && Number(clean) !== 0 && autoChk) {
            autoChk.checked = false;
        }
    }
    plotView(ctx, true);
}

function onNormAutoChange(ctx) {
    const rateInp = document.getElementById(`${ctx}-norm-rate`);
    const autoChk = document.getElementById(`${ctx}-norm-auto`);
    if (autoChk && autoChk.checked && rateInp) {
        rateInp.value = "";
    }
    plotView(ctx, true);
}

function renderPairsEditor(ctx) {
    const channels = viewState.status ? viewState.status.available_channels : [1, 2, 3, 4, 5, 6];
    const container = document.getElementById(`${ctx}-pairs-list`);
    if (!container) return;
    container.innerHTML = "";
    const pairs = viewState[ctx].pairs;
    pairs.forEach((pair) => {
        const optsA = channels.map((c) => `<option value="${c}" ${c === pair.a ? "selected" : ""}>CH${c}</option>`).join("");
        const optsB = channels.map((c) => `<option value="${c}" ${c === pair.b ? "selected" : ""}>CH${c}</option>`).join("");
        const el = document.createElement("div");
        el.className = "pair-item";
        el.innerHTML = `
            <select onchange="updatePair('${ctx}', ${pair.id}, 'a', Number(this.value))">${optsA}</select>
            <span>−</span>
            <select onchange="updatePair('${ctx}', ${pair.id}, 'b', Number(this.value))">${optsB}</select>
            <label style="display:inline-flex;align-items:center;gap:4px;cursor:pointer;color:var(--text);">
                <input type="checkbox" ${pair.subtractMean ? "checked" : ""} onchange="updatePair('${ctx}', ${pair.id}, 'subtractMean', this.checked)">
                Wyzeruj średnią
            </label>
            <label style="display:inline-flex;align-items:center;gap:4px;color:var(--muted);" title="Ręczny stały offset odejmowany od (A − B) bez uśredniania, np. 2502158">
                Offset [ns]:
                <input type="text" value="${escapeHtml(pair.offsetNs || "")}" placeholder="0"
                       style="width:104px;padding:3px 6px;"
                       onchange="updatePairOffset('${ctx}', ${pair.id}, this.value)">
            </label>
            ${pairs.length > 1 ? `<button class="sm danger" onclick="removePair('${ctx}', ${pair.id})">×</button>` : ""}
        `;
        container.appendChild(el);
    });
}

function addPair(ctx) {
    const channels = viewState.status ? viewState.status.available_channels : [1, 2, 3, 4, 5, 6];
    viewState[ctx].pairs.push({
        id: viewState[ctx].nextPairId++,
        a: channels[0],
        b: channels[1] || channels[0],
        subtractMean: false,
        offsetNs: "",
    });
    renderPairsEditor(ctx);
}

function removePair(ctx, id) {
    viewState[ctx].pairs = viewState[ctx].pairs.filter((p) => p.id !== id);
    renderPairsEditor(ctx);
    plotView(ctx, true);
}

function updatePair(ctx, id, key, val) {
    const pair = viewState[ctx].pairs.find((p) => p.id === id);
    if (pair) {
        pair[key] = val;
        if (key === "subtractMean" && val) {
            pair.offsetNs = "";
            renderPairsEditor(ctx);
        }
    }
    plotView(ctx, true);
}

function updatePairOffset(ctx, id, rawVal) {
    const pair = viewState[ctx].pairs.find((p) => p.id === id);
    if (!pair) return;
    const cleaned = String(rawVal || "").trim().replace(/\s+/g, "").replace(",", ".");
    pair.offsetNs = cleaned;
    if (cleaned !== "" && Number(cleaned) !== 0) {
        pair.subtractMean = false;
        renderPairsEditor(ctx);
    }
    plotView(ctx, true);
}

function _buildStabilityQuery(ctx) {
    const sessionId = ctx === "main" ? "current" : String(viewState.selectedArchiveId || "");
    const limit = Number(document.getElementById(`${ctx}-limit`).value || 500);
    const windowSec = ctx === "main" ? Number(document.getElementById("main-window").value || 0) : 0;
    const source = document.getElementById(`${ctx}-stab-source`).value;
    const ch1 = document.getElementById(`${ctx}-stab-ch1`).value;
    const ch2 = document.getElementById(`${ctx}-stab-ch2`).value;
    const tau0Mode = document.getElementById(`${ctx}-stab-tau0-mode`).value;
    const tau0 = tau0Mode === "manual" ? document.getElementById(`${ctx}-stab-tau0-val`).value : "auto";
    const removeDrift = document.getElementById(`${ctx}-stab-drift`).checked ? 1 : 0;

    const params = new URLSearchParams({
        mode: source,
        input1: ch1,
        session_id: sessionId,
        limit: String(limit),
        tau0,
        remove_drift: String(removeDrift),
        grid: "log",
        mask: "none",
    });
    if (source === "pair") params.set("input2", ch2);
    if (windowSec > 0) params.set("window_sec", String(windowSec));
    return params;
}

function exportStabilityCsv(ctx) {
    const mode = viewState[ctx].chartMode;
    const params = _buildStabilityQuery(ctx);
    params.set("section", mode === "tie" ? "tie" : "mtie_tdev");
    window.location.href = `/api/data/stability/export?${params.toString()}`;
}

function exportChartPng(ctx) {
    const mode = viewState[ctx].chartMode;
    const sid = ctx === "archive" ? (viewState.selectedArchiveId || "archiwum") : "biezaca";
    charts[ctx].exportPng(`tdc_${sid}_${mode}.png`);
}

async function plotView(ctx, resetZoom = false) {
    const chart = charts[ctx];
    if (!chart) return;
    if (ctx === "archive" && !viewState.selectedArchiveId) return;

    const sessionId = ctx === "main" ? "current" : String(viewState.selectedArchiveId);
    const limit = Number(document.getElementById(`${ctx}-limit`).value || 500);
    const windowSec = ctx === "main" ? Number(document.getElementById("main-window").value || 0) : 0;
    const windowQs = windowSec > 0 ? `&window_sec=${windowSec}` : "";
    const mode = viewState[ctx].chartMode;
    const useLog = !!(document.getElementById(`${ctx}-chk-log`) && document.getElementById(`${ctx}-chk-log`).checked);
    const statsBar = document.getElementById(`${ctx}-stats-bar`);
    statsBar.innerHTML = "";
    const loadingEl = document.getElementById(`${ctx}-loading`);
    if (loadingEl) loadingEl.classList.add("visible");

    try {
        if (mode === "diff") {
            const series = [];
            const topOffsetNotes = [];
            for (let i = 0; i < viewState[ctx].pairs.length; i++) {
                const p = viewState[ctx].pairs[i];
                const rawOff = (!p.subtractMean && p.offsetNs) ? String(p.offsetNs).trim() : "";
                const offQs = rawOff ? `&offset_ns=${encodeURIComponent(rawOff)}` : "";
                const url = `/api/data/difference?input1=${p.a}&input2=${p.b}&session_id=${encodeURIComponent(sessionId)}&limit=${limit}&subtract_mean=${p.subtractMean ? 1 : 0}${offQs}${windowQs}`;
                const data = await apiFetch(url);
                const color = PALETTE[i % PALETTE.length];
                const appliedOffset = (!p.subtractMean && data.offset_ns && data.offset_ns !== "0") ? data.offset_ns : null;
                const isShifted = !!(p.subtractMean || appliedOffset);
                const label = `CH${p.a} − CH${p.b}`
                    + (p.subtractMean ? " (bez średniej)" : (appliedOffset ? ` (offset −${appliedOffset} ns)` : ""));
                const meanLine = p.subtractMean
                    ? 0
                    : (appliedOffset && data.mean_float !== null ? data.mean_float - Number(appliedOffset) : data.mean_float);
                if (data.count > 0) {
                    if (appliedOffset) {
                        const offFmt = formatReadableNs(appliedOffset);
                        topOffsetNotes.push(`Offset ręczny CH${p.a}−CH${p.b}: ${offFmt.human} (${offFmt.exactNs})`);
                    } else if (p.subtractMean && data.mean_ns) {
                        const meanFmtTop = formatReadableNs(data.mean_ns);
                        topOffsetNotes.push(`Odjęta średnia CH${p.a}−CH${p.b}: ${meanFmtTop.human} (${meanFmtTop.exactNs})`);
                    }
                }
                series.push({
                    id: `pair-${p.id}`,
                    name: label,
                    color,
                    mean: meanLine,
                    points: (data.points || []).map((pt) => {
                        const shownStr = isShifted && pt.display_diff_ns !== undefined
                            ? pt.display_diff_ns
                            : pt.diff_ns;
                        return {
                            x: pt.index,
                            y: pt.plot_value_ns,
                            meta: {
                                xTitle: "Próbka",
                                exact: formatDecimalString(shownStr, 6),
                                fullExact: isShifted ? formatDecimalString(pt.diff_ns, 6) : null,
                                timestamp: pt.timestamp,
                            },
                        };
                    }),
                });
                if (data.count > 0) {
                    const skipped = (data.unmatched_a || 0) + (data.unmatched_b || 0);
                    const skipNote = skipped > 0 ? ` | <span style="color:#fde68a">Niesparowane: ${skipped}</span>` : "";
                    const offNote = appliedOffset ? ` | Offset ręczny: <strong>${groupThousands(appliedOffset)} ns</strong>` : "";
                    const meanFmt = formatReadableNs(data.mean_ns);
                    const stdFmt = formatReadableNs(data.std_ns);
                    const chip = document.createElement("div");
                    chip.className = "stat-chip";
                    chip.innerHTML = `<span style="color:${color};font-weight:700;">CH${p.a}−CH${p.b}</span>: `
                        + `Próbek: <strong>${data.count}</strong> | `
                        + `Średnia: <strong>${meanFmt.human}</strong> | `
                        + `Rozrzut (Std): <strong>${stdFmt.human}</strong>${offNote}${skipNote}`
                        + `<span class="sub-ns">Dokładna średnia: ${meanFmt.exactNs}</span>`;
                    statsBar.appendChild(chip);
                }
            }
            chart.setData(series, {
                yLabel: useLog ? "Różnica czasu [ns] (log)" : "Różnica czasu [ns]",
                xLabel: "Numer pary próbek",
                xUnit: "",
                yUnit: "ns",
                xScale: "linear",
                yScale: useLog ? "log" : "linear",
                yOffsetLabel: topOffsetNotes.join("  |  "),
                emptyMessage: useLog
                    ? "Brak dodatnich wartości do wyświetlenia w skali logarytmicznej (odznacz skalę log)."
                    : "Brak danych pomiarowych do wyświetlenia.",
                resetZoom,
            });
            return;
        }

        if (mode === "channel") {
            const detrend = document.getElementById(`${ctx}-chk-detrend`).checked;
            let channels = viewState.status ? viewState.status.active_channels : [1, 2];
            if (ctx === "archive") {
                const sObj = viewState.archiveSessions.find((s) => s.id === viewState.selectedArchiveId);
                if (sObj && sObj.active_channels && sObj.active_channels.length) {
                    channels = sObj.active_channels;
                }
            }
            const series = [];
            for (let i = 0; i < channels.length; i++) {
                const ch = channels[i];
                const url = `/api/data/channel/${ch}?session_id=${encodeURIComponent(sessionId)}&limit=${limit}&detrend=${detrend ? 1 : 0}${windowQs}`;
                const data = await apiFetch(url);
                const color = PALETTE[i % PALETTE.length];
                series.push({
                    id: `ch-${ch}`,
                    name: `CH${ch}` + (detrend ? " (detrend)" : ""),
                    color,
                    points: (data.data || []).map((pt, idx) => ({
                        x: pt.index || idx + 1,
                        y: detrend ? pt.detrended_float : pt.value_ns,
                        meta: {
                            xTitle: "Próbka",
                            exact: formatDecimalString(detrend ? pt.detrended_ns : pt.parsed_value, 6),
                            timestamp: pt.timestamp,
                        },
                    })),
                });
                if (data.count > 0) {
                    const chip = document.createElement("div");
                    chip.className = "stat-chip";
                    chip.innerHTML = `<span style="color:${color};font-weight:700;">CH${ch}</span>: Próbek=<strong>${data.count}</strong>`;
                    statsBar.appendChild(chip);
                }
            }
            chart.setData(series, {
                yLabel: (detrend ? "Odchylenie po detrendingu [ns]" : "Znacznik czasu [ns]") + (useLog ? " (log)" : ""),
                xLabel: "Numer próbki",
                xUnit: "",
                yUnit: "ns",
                xScale: "linear",
                yScale: useLog ? "log" : "linear",
                emptyMessage: useLog
                    ? "Brak dodatnich wartości do wyświetlenia w skali logarytmicznej (odznacz skalę log)."
                    : "Brak danych pomiarowych do wyświetlenia.",
                resetZoom,
            });
            return;
        }

        if (mode === "norm") {
            const periodInp = document.getElementById(`${ctx}-norm-period`);
            const rateInp = document.getElementById(`${ctx}-norm-rate`);
            const autoChk = document.getElementById(`${ctx}-norm-auto`);
            const periodSecRaw = ((periodInp && periodInp.value) || "1").trim().replace(/\s+/g, "").replace(",", ".");
            const periodSecStr = periodSecRaw || "1";
            const autoSlope = !!(autoChk && autoChk.checked);
            const rateRaw = (!autoSlope && rateInp) ? rateInp.value.trim().replace(/\s+/g, "").replace(",", ".") : "";
            const rateQs = rateRaw ? `&rate_offset_ns=${encodeURIComponent(rateRaw)}` : "";
            const autoQs = autoSlope ? "&auto_slope=1" : "";

            let channels = viewState.status ? viewState.status.active_channels : [1, 2];
            if (ctx === "archive") {
                const sObj = viewState.archiveSessions.find((s) => s.id === viewState.selectedArchiveId);
                if (sObj && sObj.active_channels && sObj.active_channels.length) {
                    channels = sObj.active_channels;
                }
            }
            const series = [];
            const topSlopeNotes = [];
            for (let i = 0; i < channels.length; i++) {
                const ch = channels[i];
                const url = `/api/data/channel/${ch}?session_id=${encodeURIComponent(sessionId)}&limit=${limit}&normalize=1&period_sec=${encodeURIComponent(periodSecStr)}${rateQs}${autoQs}${windowQs}`;
                const data = await apiFetch(url);
                const color = PALETTE[i % PALETTE.length];
                const st = data.stats;
                const appliedRate = (st && st.applied_rate_ns_per_period && st.applied_rate_ns_per_period !== "0")
                    ? st.applied_rate_ns_per_period
                    : null;
                series.push({
                    id: `norm-ch-${ch}`,
                    name: `CH${ch}` + (autoSlope ? " (auto-składowa)" : (appliedRate ? ` (−${formatDecimalString(appliedRate, 4)} ns/s)` : ` (bez ${periodSecStr} s)`)),
                    color,
                    points: (data.data || []).map((pt, idx) => ({
                        x: pt.index || idx + 1,
                        y: pt.normalized_float,
                        meta: {
                            xTitle: "Próbka",
                            exact: formatDecimalString(pt.normalized_ns, 6),
                            timestamp: pt.timestamp,
                        },
                    })),
                });
                if (data.count > 0 && st) {
                    const driftFmt = formatReadableNs(st.drift_total_ns);
                    const spanFmt = formatReadableNs(st.span_ns);
                    const dropNote = st.dropped_pulses > 0
                        ? ` | <span style="color:#fde68a">Pominięte impulsy: ${st.dropped_pulses}</span>`
                        : "";
                    let slopeHtml = "";
                    if (appliedRate) {
                        const rateFmt = formatDecimalString(appliedRate, 6);
                        const ppmFmt = formatDecimalString(st.ppm_offset, 6);
                        const effPerFmt = groupThousands(formatDecimalString(st.effective_period_ns, 6));
                        slopeHtml = ` | Składowa: <strong>${rateFmt} ns/okres</strong> (${ppmFmt} ppm)`;
                        topSlopeNotes.push(`CH${ch} składowa: ${rateFmt} ns/okres (${ppmFmt} ppm, okres: ${effPerFmt} ns)`);
                    }
                    const chip = document.createElement("div");
                    chip.className = "stat-chip";
                    chip.innerHTML = `<span style="color:${color};font-weight:700;">CH${ch}</span>: `
                        + `Próbek: <strong>${data.count}</strong> | `
                        + `Rozpiętość: <strong>${spanFmt.human}</strong> | `
                        + `Dryft: <strong>${driftFmt.human}</strong>${slopeHtml}${dropNote}`
                        + `<span class="sub-ns">${appliedRate ? `Okres efektywny: ${groupThousands(formatDecimalString(st.effective_period_ns, 6))} ns` : `Dryft dokładnie: ${driftFmt.exactNs}`}</span>`;
                    statsBar.appendChild(chip);
                }
            }
            chart.setData(series, {
                yLabel: `Kanały znormalizowane [ns]` + (useLog ? " (log)" : ""),
                xLabel: "Numer próbki",
                xUnit: "",
                yUnit: "ns",
                xScale: "linear",
                yScale: useLog ? "log" : "linear",
                yOffsetLabel: topSlopeNotes.join("  |  "),
                emptyMessage: useLog
                    ? "Brak dodatnich wartości do wyświetlenia w skali logarytmicznej (odznacz skalę log)."
                    : "Brak danych pomiarowych do wyświetlenia.",
                resetZoom,
            });
            return;
        }

        // Tryby metrologiczne: TIE, MTIE, TDEV
        const params = _buildStabilityQuery(ctx);
        const data = await apiFetch(`/api/data/stability?${params.toString()}`);
        const srcLabel = data.mode === "pair" ? `CH${data.input1} − CH${data.input2}` : `CH${data.input1}`;
        const skippedStab = data.pairing ? ((data.pairing.unmatched_a || 0) + (data.pairing.unmatched_b || 0)) : 0;
        const skippedChip = skippedStab > 0
            ? `<div class="stat-chip" style="border-color:var(--warning);color:#fde68a;">Pominięto niesparowanych impulsów: <strong>${skippedStab}</strong></div>`
            : "";

        if (mode === "tie") {
            const tie = data.tie;
            if (tie.count > 0) {
                const ptpFmt = formatReadableNs(tie.peak_to_peak_ns);
                const rmsFmt = formatReadableNs(tie.rms_ns);
                statsBar.innerHTML = `
                    <div class="stat-chip">Źródło: <strong>${srcLabel}</strong> (N=${tie.count}, τ₀=${data.tau0_s} s)</div>
                    <div class="stat-chip">Rozpiętość (max−min): <strong>${ptpFmt.human}</strong><span class="sub-ns">${ptpFmt.exactNs}</span></div>
                    <div class="stat-chip">RMS: <strong>${rmsFmt.human}</strong><span class="sub-ns">${rmsFmt.exactNs}</span></div>
                    ${tie.slope_ns_per_s ? `<div class="stat-chip">Usunięty dryft: <strong>${formatDecimalString(tie.slope_ns_per_s, 4)} ns/s</strong></div>` : ""}
                    ${skippedChip}
                `;
            }
            chart.setData(
                [
                    {
                        id: "tie-series",
                        name: `TIE (${srcLabel})${data.remove_drift ? " [bez dryftu]" : ""}`,
                        color: "#38bdf8",
                        points: (tie.points || []).map((pt) => ({
                            x: pt.t_s,
                            y: pt.value_ns,
                            meta: { xTitle: "Czas t", exact: formatDecimalString(pt.tie_ns, 6), timestamp: pt.timestamp },
                        })),
                    },
                ],
                {
                    xLabel: "Czas t [s]",
                    yLabel: useLog ? "TIE [ns] (log)" : "TIE [ns]",
                    xUnit: "s",
                    yUnit: "ns",
                    xScale: "linear",
                    yScale: useLog ? "log" : "linear",
                    emptyMessage: useLog
                        ? "Brak dodatnich wartości TIE dla skali logarytmicznej (odznacz skalę log)."
                        : "Za mało danych do obliczenia TIE.",
                    resetZoom,
                }
            );
            return;
        }

        if (mode === "mtie") {
            const mtiePts = useLog
                ? (data.mtie || []).filter((p) => p.value_ns > 0 && p.tau_s > 0)
                : (data.mtie || []);
            const series = [
                {
                    id: "mtie-series",
                    name: `MTIE (${srcLabel})`,
                    color: "#22c55e",
                    points: mtiePts.map((pt) => ({
                        x: pt.tau_s,
                        y: pt.value_ns,
                        meta: { xTitle: "Okno τ", exact: formatDecimalString(pt.mtie_ns, 6) },
                    })),
                },
            ];
            if (mtiePts.length > 0) {
                const maxMtie = mtiePts[mtiePts.length - 1];
                const mtieFmt = formatReadableNs(maxMtie.mtie_ns);
                statsBar.innerHTML = `
                    <div class="stat-chip">Źródło: <strong>${srcLabel}</strong> (N=${data.sample_count})</div>
                    <div class="stat-chip">Najgorszy rozjazd MTIE (τ=${maxMtie.tau_s}s): <strong>${mtieFmt.human}</strong><span class="sub-ns">${mtieFmt.exactNs}</span></div>
                    ${skippedChip}
                `;
            }
            chart.setData(series, {
                xLabel: useLog ? "Interwał obserwacji τ [s] (log)" : "Interwał obserwacji τ [s]",
                yLabel: useLog ? "MTIE(τ) [ns] (log)" : "MTIE(τ) [ns]",
                xUnit: "s",
                yUnit: "ns",
                xScale: useLog ? "log" : "linear",
                yScale: useLog ? "log" : "linear",
                emptyMessage: "Wymagane min. 2 próbki do wykresu MTIE.",
                resetZoom,
            });
            return;
        }

        if (mode === "tdev") {
            const tdevPts = useLog
                ? (data.tdev || []).filter((p) => p.value_ns > 0 && p.tau_s > 0)
                : (data.tdev || []);
            const series = [
                {
                    id: "tdev-series",
                    name: `TDEV (${srcLabel})`,
                    color: "#f59e0b",
                    points: tdevPts.map((pt) => ({
                        x: pt.tau_s,
                        y: pt.value_ns,
                        meta: { xTitle: "Okno τ", exact: formatDecimalString(pt.tdev_ns, 6) },
                    })),
                },
            ];
            if (tdevPts.length > 0) {
                const minTdev = tdevPts.reduce((a, b) => (a.value_ns < b.value_ns ? a : b));
                const tdevFmt = formatReadableNs(minTdev.tdev_ns);
                statsBar.innerHTML = `
                    <div class="stat-chip">Źródło: <strong>${srcLabel}</strong> (N=${data.sample_count})</div>
                    <div class="stat-chip">Najlepsza stabilność TDEV (τ=${minTdev.tau_s}s): <strong>${tdevFmt.human}</strong><span class="sub-ns">${tdevFmt.exactNs}</span></div>
                    ${skippedChip}
                `;
            }
            chart.setData(series, {
                xLabel: useLog ? "Interwał uśredniania τ [s] (log)" : "Interwał uśredniania τ [s]",
                yLabel: useLog ? "TDEV(τ) [ns] (log)" : "TDEV(τ) [ns]",
                xUnit: "s",
                yUnit: "ns",
                xScale: useLog ? "log" : "linear",
                yScale: useLog ? "log" : "linear",
                emptyMessage: "Wymagane min. 4 próbki do obliczenia TDEV (N >= 3n + 1).",
                resetZoom,
            });
        }
    } catch (err) {
        showToast(err.message, "error");
    } finally {
        if (loadingEl) loadingEl.classList.remove("visible");
    }
}

function toggleAutoUpdate() {
    const btn = document.getElementById("btn-auto-update");
    if (viewState.autoUpdateTimer) {
        clearInterval(viewState.autoUpdateTimer);
        viewState.autoUpdateTimer = null;
        btn.textContent = "Auto-odświeżanie";
        btn.classList.remove("primary");
    } else {
        plotView("main", false);
        viewState.autoUpdateTimer = setInterval(() => {
            if (viewState.activeView === "main") {
                plotView("main", false);
            }
        }, 2000);
        btn.textContent = "Stop auto-odświeżania";
        btn.classList.add("primary");
    }
}

// --- Zakładka ARCHIWUM: filtry, tabela, podgląd na ekranie i pobieranie ---

async function loadUsersFilter() {
    try {
        const data = await apiFetch("/api/users");
        const sel = document.getElementById("flt-user");
        sel.innerHTML = `<option value="">Wszyscy</option>`;
        (data.users || []).forEach((u) => {
            const opt = document.createElement("option");
            opt.value = u;
            opt.textContent = u;
            sel.appendChild(opt);
        });
    } catch (err) {
        console.error(err);
    }
}

function clearArchiveFilters() {
    document.getElementById("flt-user").value = "";
    document.getElementById("flt-search").value = "";
    document.getElementById("flt-status").value = "";
    document.getElementById("flt-channel").value = "";
    document.getElementById("flt-from").value = "";
    document.getElementById("flt-to").value = "";
    loadArchiveSessions();
}

async function loadArchiveSessions() {
    const params = new URLSearchParams({ limit: "200" });
    const u = document.getElementById("flt-user").value;
    const s = document.getElementById("flt-search").value.trim();
    const st = document.getElementById("flt-status").value;
    const ch = document.getElementById("flt-channel").value;
    const df = document.getElementById("flt-from").value;
    const dt = document.getElementById("flt-to").value;

    if (u) params.set("username", u);
    if (s) params.set("search", s);
    if (st) params.set("status", st);
    if (ch) params.set("channel", ch);
    if (df) params.set("date_from", df);
    if (dt) params.set("date_to", dt);

    try {
        const data = await apiFetch(`/api/sessions?${params.toString()}`);
        viewState.archiveSessions = data.sessions || [];
        document.getElementById("archive-count-badge").textContent =
            `Znaleziono sesji: ${viewState.archiveSessions.length}`;
        renderArchiveTable();
    } catch (err) {
        showToast(err.message, "error");
    }
}

function renderArchiveTable() {
    const tbody = document.getElementById("archive-tbody");
    tbody.innerHTML = "";
    if (viewState.archiveSessions.length === 0) {
        tbody.innerHTML = `<tr><td colspan="8" style="color:var(--muted);text-align:center;">Brak sesji pasujących do wybranych filtrów.</td></tr>`;
        return;
    }
    viewState.archiveSessions.forEach((s) => {
        const tr = document.createElement("tr");
        if (s.id === viewState.selectedArchiveId) tr.className = "selected-row";
        const started = s.started_at ? new Date(s.started_at).toLocaleString() : "-";
        const hasErr = s.status === "error" || !!s.error_message;
        const errTitle = s.error_message ? ` title="${escapeHtml(s.error_message)}"` : "";
        const errHint = hasErr
            ? ` <span style="color:#fca5a5;font-size:0.75rem;">(zobacz błąd)</span>`
            : (s.error_count > 0 ? ` <span style="color:#fde68a;font-size:0.75rem;">(${s.error_count} ostrz.)</span>` : "");
        tr.innerHTML = `
            <td>#${s.id}</td>
            <td><strong>${escapeHtml(s.name)}</strong>${errHint}</td>
            <td>${escapeHtml(s.username)} <span style="color:var(--muted);font-size:0.76rem">(${escapeHtml(s.folder)}/)</span></td>
            <td>[${(s.active_channels || []).join(", ")}]</td>
            <td>${s.sample_count}</td>
            <td><span class="pill ${s.status === "running" ? "warn" : (s.status === "error" ? "err" : "ok")}"${errTitle}>${s.status}</span></td>
            <td>${started}</td>
            <td>
                <button class="sm primary" onclick="openArchiveSession(${s.id})">${hasErr ? "Podgląd / Błąd" : "Podgląd"}</button>
                <a class="btn sm" href="/api/sessions/${s.id}/export">CSV</a>
                ${s.status !== "running" ? `<button class="sm danger" onclick="deleteSession(${s.id})">Usuń</button>` : ""}
            </td>
        `;
        tbody.appendChild(tr);
    });
}

async function openArchiveSession(sessionId) {
    try {
        const data = await apiFetch(`/api/sessions/${sessionId}`);
        const s = data.session;
        viewState.selectedArchiveId = s.id;
        renderArchiveTable();

        const card = document.getElementById("archive-detail-card");
        card.style.display = "block";
        document.getElementById("archive-detail-title").textContent = `Sesja #${s.id}: ${s.name}`;

        // Przyciski pobierania CSV (cała sesja + per kanał)
        const dlWrap = document.getElementById("archive-downloads");
        const chButtons = (s.active_channels || []).map(
            (ch) => `<a class="btn sm" href="/api/sessions/${s.id}/export?channel=${ch}">CSV CH${ch}</a>`
        ).join("");
        dlWrap.innerHTML = `
            <a class="btn sm primary" href="/api/sessions/${s.id}/export">Pobierz pełny CSV</a>
            ${chButtons}
        `;

        // Metadane sesji
        const started = s.started_at ? new Date(s.started_at).toLocaleString() : "-";
        const stopped = s.stopped_at ? new Date(s.stopped_at).toLocaleString() : "w trakcie";
        const durChip = s.duration_limit_s > 0
            ? `<div class="stat-chip">Limit czasu: <strong>${formatDurationSeconds(s.duration_limit_s)}</strong></div>`
            : "";
        document.getElementById("archive-meta-bar").innerHTML = `
            <div class="stat-chip">Użytkownik: <strong>${escapeHtml(s.username)}</strong> (folder: ${escapeHtml(s.folder)}/)</div>
            <div class="stat-chip">Status: <strong>${s.status}</strong></div>
            <div class="stat-chip">Próbki: <strong>${s.sample_count}</strong></div>
            ${durChip}
            <div class="stat-chip">Kanały: <strong>[${(s.active_channels || []).join(", ")}]</strong></div>
            <div class="stat-chip">Start: <strong>${started}</strong></div>
            <div class="stat-chip">Stop: <strong>${stopped}</strong></div>
        `;

        // Podgląd błędów / ostrzeżeń / ponowień komunikacji sesji
        const errBox = document.getElementById("archive-error-box");
        const errLog = s.error_log || [];
        if (s.error_message || errLog.length > 0) {
            const isFatal = s.status === "error" || !!s.error_message;
            const logHtml = errLog.length > 0
                ? `<ul class="error-log-list">${errLog.map((e) => {
                    const t = e.timestamp ? new Date(e.timestamp).toLocaleString() : "";
                    return `<li><span style="color:var(--muted)">[${escapeHtml(t)}]</span> <span class="lvl-${escapeHtml(e.level)}">[${escapeHtml(e.level)}]</span> ${escapeHtml(e.message)}</li>`;
                }).join("")}</ul>`
                : "";
            errBox.className = "session-error-panel" + (isFatal ? "" : " warn-only");
            errBox.innerHTML = `
                <div class="session-error-title">${isFatal ? "Szczegóły błędu nieudanego pomiaru" : "Dziennik ostrzeżeń i ponowień komunikacji"}</div>
                ${s.error_message ? `<div style="font-size:0.86rem;color:#fecaca;margin-bottom:6px;"><strong>Przyczyna:</strong> ${escapeHtml(s.error_message)}</div>` : ""}
                ${logHtml}
            `;
            errBox.style.display = "block";
        } else {
            errBox.style.display = "none";
            errBox.innerHTML = "";
        }

        // Oryginalne pliki TXT z folderu użytkownika
        const txtWrap = document.getElementById("archive-txt-files");
        const files = s.txt_files || [];
        if (files.length > 0) {
            txtWrap.innerHTML = `<span style="font-size:0.82rem;color:var(--muted);align-self:center;">Pliki TXT:</span>`
                + files.map((f) =>
                    `<a class="btn sm" href="/api/sessions/${s.id}/files/${encodeURIComponent(f.filename)}">${escapeHtml(f.filename)} (${f.size_bytes} B)</a>`
                ).join("");
        } else {
            txtWrap.innerHTML = "";
        }

        // Dopasuj kanały w kontrolkach wykresu Archiwum do kanałów sesji
        const avail = viewState.status ? viewState.status.available_channels : [1, 2, 3, 4, 5, 6];
        populateStabilityChannelSelects("archive", avail, s.active_channels);
        if (s.active_channels && s.active_channels.length >= 2) {
            viewState.archive.pairs = [
                { id: 1, a: s.active_channels[0], b: s.active_channels[1], subtractMean: false, offsetNs: "" },
            ];
            renderPairsEditor("archive");
        } else if (s.active_channels && s.active_channels.length === 1 && viewState.archive.chartMode === "diff") {
            setChartMode("archive", "norm");
            charts.archive.resize();
            card.scrollIntoView({ behavior: "smooth", block: "nearest" });
            return;
        }

        charts.archive.resize();
        await plotView("archive", true);
        card.scrollIntoView({ behavior: "smooth", block: "nearest" });
    } catch (err) {
        showToast(err.message, "error");
    }
}

async function importMeasurementFiles() {
    const fileInput = document.getElementById("import-files");
    const nameInput = document.getElementById("import-name");
    const chSelect = document.getElementById("import-default-ch");
    const btn = document.getElementById("btn-import-data");

    if (!fileInput || !fileInput.files || fileInput.files.length === 0) {
        showToast("Wybierz co najmniej jeden plik (CSV lub TXT) do zaimportowania.", "error");
        return;
    }

    const formData = new FormData();
    for (const file of fileInput.files) {
        formData.append("files", file);
    }
    if (nameInput && nameInput.value.trim()) {
        formData.append("name", nameInput.value.trim());
    }
    if (chSelect) {
        formData.append("default_channel", chSelect.value || "1");
    }

    if (btn) btn.disabled = true;
    try {
        const resp = await fetch("/api/sessions/import", {
            method: "POST",
            body: formData,
        });
        if (resp.status === 401) {
            window.location.href = "/login";
            return;
        }
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok) {
            throw new Error(data.error || `Błąd importu (HTTP ${resp.status})`);
        }
        showToast(data.message || "Zaimportowano dane.", "success");
        fileInput.value = "";
        if (nameInput) nameInput.value = "";
        await loadArchiveSessions();
        if (data.session && data.session.id) {
            await openArchiveSession(data.session.id);
        }
    } catch (err) {
        showToast(err.message, "error");
    } finally {
        if (btn) btn.disabled = false;
    }
}

async function deleteSession(id) {
    if (!confirm(`Czy na pewno usunąć sesję #${id} z bazy SQLite?`)) return;
    try {
        await apiFetch(`/api/sessions/${id}`, { method: "DELETE" });
        showToast(`Usunięto sesję #${id}.`, "success");
        if (viewState.selectedArchiveId === id) {
            viewState.selectedArchiveId = null;
            document.getElementById("archive-detail-card").style.display = "none";
        }
        await loadArchiveSessions();
    } catch (err) {
        showToast(err.message, "error");
    }
}

// --- Inicjalizacja ---

window.addEventListener("DOMContentLoaded", async () => {
    charts.main = new TDCChart(
        document.getElementById("main-chart"),
        document.getElementById("main-tooltip"),
        document.getElementById("main-legend")
    );
    charts.archive = new TDCChart(
        document.getElementById("archive-chart"),
        document.getElementById("archive-tooltip"),
        document.getElementById("archive-legend")
    );

    document.getElementById("port-suggestions").addEventListener("change", (e) => {
        if (e.target.value) document.getElementById("cfg-port").value = e.target.value;
    });

    await loadUsersFilter();
    await refreshStatus();
    await plotView("main", true);

    setInterval(refreshStatus, 1500);
});

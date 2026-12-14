/**
 * Lekki, 100% offline interaktywny silnik wykresów na HTML5 Canvas dla danych TDC (ns).
 * Obsługuje: skale liniowe i log-log (dla MTIE / TDEV), wiele serii, linie przerywane (średnia i maski ITU-T),
 * tooltip z dokładnymi wartościami Decimal, zoom prostokątem i kółkiem, reset oraz eksport PNG.
 */
class TDCChart {
    constructor(canvasEl, tooltipEl, legendEl) {
        this.canvas = canvasEl;
        this.ctx = canvasEl.getContext("2d");
        this.tooltip = tooltipEl;
        this.legendEl = legendEl;

        this.series = []; // { id, name, color, points: [{x, y, meta}], mean?: number, dashed?: bool, hidden?: bool }
        this.yLabel = "Wartość [ns]";
        this.xLabel = "Numer próbki";
        this.xUnit = "";
        this.yUnit = "ns";
        this.xScale = "linear"; // 'linear' | 'log'
        this.yScale = "linear"; // 'linear' | 'log'
        this.yOffsetLabel = "";
        this.emptyMessage = "Brak danych pomiarowych do wyświetlenia.";

        this.zoom = null; // w przestrzeni przetransformowanej (linear lub log10)
        this.dragStart = null;
        this.dragCurrent = null;
        this.hoverPoint = null;

        this.pad = { top: 22, right: 24, bottom: 44, left: 96 };
        this._bindEvents();
        this.resize();
    }

    _bindEvents() {
        window.addEventListener("resize", () => {
            this.resize();
            this.render();
        });

        this.canvas.addEventListener("mousedown", (e) => {
            const pos = this._eventPos(e);
            if (this._inPlot(pos.x, pos.y)) {
                this.dragStart = pos;
                this.dragCurrent = pos;
            }
        });

        this.canvas.addEventListener("mousemove", (e) => {
            const pos = this._eventPos(e);
            if (this.dragStart) {
                this.dragCurrent = pos;
                this.render();
                return;
            }
            this._updateHover(pos.x, pos.y);
        });

        window.addEventListener("mouseup", () => {
            if (this.dragStart && this.dragCurrent) {
                const dx = Math.abs(this.dragCurrent.x - this.dragStart.x);
                const dy = Math.abs(this.dragCurrent.y - this.dragStart.y);
                if (dx > 12 && dy > 12) {
                    this._applyBoxZoom(this.dragStart, this.dragCurrent);
                }
            }
            this.dragStart = null;
            this.dragCurrent = null;
            this.render();
        });

        this.canvas.addEventListener("mouseleave", () => {
            this.hoverPoint = null;
            if (this.tooltip) this.tooltip.style.display = "none";
            this.render();
        });

        this.canvas.addEventListener("dblclick", () => {
            this.resetZoom();
        });

        this.canvas.addEventListener("wheel", (e) => {
            e.preventDefault();
            const bounds = this._getBounds();
            if (!bounds) return;
            const factor = e.deltaY < 0 ? 0.8 : 1.25;
            const pos = this._eventPos(e);
            const plot = this._plotRect();
            const relX = Math.max(0, Math.min(1, (pos.x - plot.left) / plot.w));
            const relY = Math.max(0, Math.min(1, 1 - (pos.y - plot.top) / plot.h));

            const curXRange = bounds.xMax - bounds.xMin;
            const curYRange = bounds.yMax - bounds.yMin;
            const focusX = bounds.xMin + relX * curXRange;
            const focusY = bounds.yMin + relY * curYRange;

            const newXRange = curXRange * factor;
            const newYRange = curYRange * factor;
            this.zoom = {
                xMin: focusX - relX * newXRange,
                xMax: focusX + (1 - relX) * newXRange,
                yMin: focusY - relY * newYRange,
                yMax: focusY + (1 - relY) * newYRange,
            };
            this.render();
        }, { passive: false });
    }

    resize() {
        if (!this.canvas || !this.canvas.parentElement) return;
        const rect = this.canvas.parentElement.getBoundingClientRect();
        if (rect.width < 10 || rect.height < 10) return;
        const dpr = window.devicePixelRatio || 1;
        this.width = Math.max(300, rect.width);
        this.height = Math.max(240, rect.height);
        this.canvas.width = Math.floor(this.width * dpr);
        this.canvas.height = Math.floor(this.height * dpr);
        this.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    }

    _plotRect() {
        return {
            left: this.pad.left,
            top: this.pad.top,
            w: Math.max(10, (this.width || 600) - this.pad.left - this.pad.right),
            h: Math.max(10, (this.height || 400) - this.pad.top - this.pad.bottom),
        };
    }

    _inPlot(x, y) {
        const p = this._plotRect();
        return x >= p.left && x <= p.left + p.w && y >= p.top && y <= p.top + p.h;
    }

    _eventPos(e) {
        const rect = this.canvas.getBoundingClientRect();
        return { x: e.clientX - rect.left, y: e.clientY - rect.top };
    }

    _tx(v) {
        if (this.xScale === "log") {
            return v > 0 ? Math.log10(v) : NaN;
        }
        return v;
    }

    _ty(v) {
        if (this.yScale === "log") {
            return v > 0 ? Math.log10(v) : NaN;
        }
        return v;
    }

    setData(seriesList, options = {}) {
        const prevHidden = {};
        this.series.forEach((s) => { prevHidden[s.id] = !!s.hidden; });
        this.series = seriesList.map((s) => ({
            ...s,
            hidden: prevHidden[s.id] || false,
        }));
        if (options.yLabel !== undefined) this.yLabel = options.yLabel;
        if (options.xLabel !== undefined) this.xLabel = options.xLabel;
        if (options.xUnit !== undefined) this.xUnit = options.xUnit;
        if (options.yUnit !== undefined) this.yUnit = options.yUnit;
        this.xScale = options.xScale || "linear";
        this.yScale = options.yScale || "linear";
        this.yOffsetLabel = options.yOffsetLabel || "";
        this.emptyMessage = options.emptyMessage || "Brak danych pomiarowych do wyświetlenia.";
        if (options.resetZoom) this.zoom = null;
        this.resize();
        this._renderLegend();
        this.render();
    }

    resetZoom() {
        this.zoom = null;
        this.render();
    }

    exportPng(filename = "wykres_tdc.png") {
        this.render();
        const link = document.createElement("a");
        link.download = filename;
        link.href = this.canvas.toDataURL("image/png");
        link.click();
    }

    _renderLegend() {
        if (!this.legendEl) return;
        this.legendEl.innerHTML = "";
        this.series.forEach((s) => {
            const item = document.createElement("div");
            item.className = "legend-item" + (s.hidden ? " hidden-series" : "");
            const style = s.dashed
                ? `border-top:2px dashed ${s.color};height:0;`
                : `background:${s.color};`;
            item.innerHTML = `<span class="legend-swatch" style="${style}"></span><span>${s.name}</span>`;
            item.onclick = () => {
                s.hidden = !s.hidden;
                item.classList.toggle("hidden-series", s.hidden);
                this.render();
            };
            this.legendEl.appendChild(item);
        });
    }

    _getDataBounds() {
        let xMin = Infinity, xMax = -Infinity, yMin = Infinity, yMax = -Infinity;
        let count = 0;
        for (const s of this.series) {
            if (s.hidden) continue;
            for (const pt of s.points) {
                const tx = this._tx(pt.x);
                const ty = this._ty(pt.y);
                if (!Number.isFinite(tx) || !Number.isFinite(ty)) continue;
                if (tx < xMin) xMin = tx;
                if (tx > xMax) xMax = tx;
                if (ty < yMin) yMin = ty;
                if (ty > yMax) yMax = ty;
                count++;
            }
            if (typeof s.mean === "number") {
                const tm = this._ty(s.mean);
                if (Number.isFinite(tm)) {
                    if (tm < yMin) yMin = tm;
                    if (tm > yMax) yMax = tm;
                }
            }
        }
        if (count === 0) return null;
        if (xMin === xMax) {
            const pad = this.xScale === "log" ? 0.5 : 1;
            xMin -= pad;
            xMax += pad;
        } else if (this.xScale === "log") {
            const pad = (xMax - xMin) * 0.05;
            xMin -= pad;
            xMax += pad;
        }
        if (yMin === yMax) {
            const pad = this.yScale === "log" ? 0.5 : (Math.abs(yMin) * 0.05 || 1);
            yMin -= pad;
            yMax += pad;
        } else {
            const yPad = (yMax - yMin) * 0.1;
            yMin -= yPad;
            yMax += yPad;
        }
        return { xMin, xMax, yMin, yMax };
    }

    _getBounds() {
        return this.zoom || this._getDataBounds();
    }

    _txToPx(tx, b, p) {
        return p.left + ((tx - b.xMin) / (b.xMax - b.xMin)) * p.w;
    }

    _tyToPx(ty, b, p) {
        return p.top + p.h - ((ty - b.yMin) / (b.yMax - b.yMin)) * p.h;
    }

    _applyBoxZoom(p1, p2) {
        const b = this._getBounds();
        const plot = this._plotRect();
        if (!b) return;
        const left = Math.max(plot.left, Math.min(p1.x, p2.x));
        const right = Math.min(plot.left + plot.w, Math.max(p1.x, p2.x));
        const top = Math.max(plot.top, Math.min(p1.y, p2.y));
        const bottom = Math.min(plot.top + plot.h, Math.max(p1.y, p2.y));

        const xMin = b.xMin + ((left - plot.left) / plot.w) * (b.xMax - b.xMin);
        const xMax = b.xMin + ((right - plot.left) / plot.w) * (b.xMax - b.xMin);
        const yMax = b.yMin + (1 - (top - plot.top) / plot.h) * (b.yMax - b.yMin);
        const yMin = b.yMin + (1 - (bottom - plot.top) / plot.h) * (b.yMax - b.yMin);
        if (xMax > xMin && yMax > yMin) {
            this.zoom = { xMin, xMax, yMin, yMax };
        }
    }

    _updateHover(mx, my) {
        const b = this._getBounds();
        const p = this._plotRect();
        if (!b || !this._inPlot(mx, my)) {
            this.hoverPoint = null;
            if (this.tooltip) this.tooltip.style.display = "none";
            this.render();
            return;
        }

        let best = null;
        let bestDist = 28;
        for (const s of this.series) {
            if (s.hidden) continue;
            for (const pt of s.points) {
                const tx = this._tx(pt.x);
                const ty = this._ty(pt.y);
                if (!Number.isFinite(tx) || !Number.isFinite(ty)) continue;
                const px = this._txToPx(tx, b, p);
                const py = this._tyToPx(ty, b, p);
                const dist = Math.hypot(px - mx, py - my);
                if (dist < bestDist) {
                    bestDist = dist;
                    best = { series: s, pt, px, py };
                }
            }
        }

        this.hoverPoint = best;
        if (best && this.tooltip) {
            const meta = best.pt.meta || {};
            const xDesc = this.xUnit
                ? `${this._fmtVal(best.pt.x)} ${this.xUnit}`
                : `#${best.pt.x}`;
            const yAxis = this._buildAxisTicks(b.yMin, b.yMax, this.yScale, 6, true, true);
            const axisUnitInfo = { unit: yAxis.displayUnit || this.yUnit, factor: yAxis.unitFactor || 1 };
            const lines = [
                `<strong style="color:${best.series.color}">${best.series.name}</strong>`,
                `${meta.xTitle || "X"}: <strong>${xDesc}</strong>`,
            ];
            if (yAxis.offset !== 0) {
                const axisRelStr = meta.exact
                    ? this._subtractIntFromDecimalStr(meta.exact, yAxis.offset)
                    : null;
                const relNum = axisRelStr !== null ? Number(axisRelStr) : (best.pt.y - yAxis.offset);
                const axisValText = this.yUnit === "ns"
                    ? this._formatInUnit(relNum, axisUnitInfo, true)
                    : (axisRelStr !== null ? `${axisRelStr} ${this.yUnit}` : `${relNum >= 0 ? "+" : ""}${this._fmtVal(relNum)} ${this.yUnit}`);
                lines.push(`Wartość: <strong>${axisValText}</strong>`);
            } else if (meta.fullExact) {
                const valNum = Number(String(meta.exact || best.pt.y).replace(/\s+/g, ""));
                const axisValText = (this.yUnit === "ns" && Number.isFinite(valNum))
                    ? this._formatInUnit(valNum, axisUnitInfo, true)
                    : `${meta.exact || this._fmtVal(best.pt.y)} ${this.yUnit}`;
                lines.push(`Wartość: <strong>${axisValText}</strong>`);
            } else if (this.yUnit === "ns") {
                const valNum = Number(String(meta.exact || best.pt.y).replace(/\s+/g, ""));
                const primaryText = (this.yScale === "linear" && Number.isFinite(valNum))
                    ? this._formatInUnit(valNum, axisUnitInfo, false)
                    : (Number.isFinite(valNum) ? this._formatNsAuto(valNum, false) : `${meta.exact || this._fmtVal(best.pt.y)} ns`);
                lines.push(`Wartość: <strong>${primaryText}</strong>`);
            } else {
                const yRawText = meta.exact ? `${meta.exact} ${this.yUnit}` : `${this._fmtVal(best.pt.y)} ${this.yUnit}`;
                lines.push(`Wartość: <strong>${yRawText}</strong>`);
            }
            if (meta.timestamp) lines.push(`Czas: ${new Date(meta.timestamp).toLocaleTimeString()}`);
            this.tooltip.innerHTML = lines.join("<br>");
            this.tooltip.style.display = "block";

            const tipW = this.tooltip.offsetWidth || 190;
            const tipH = this.tooltip.offsetHeight || 72;
            const left = (best.px + 14 + tipW > this.width) ? best.px - tipW - 14 : best.px + 14;
            const top = Math.max(8, Math.min(this.height - tipH - 8, best.py - tipH / 2));
            this.tooltip.style.left = `${left}px`;
            this.tooltip.style.top = `${top}px`;
        } else if (this.tooltip) {
            this.tooltip.style.display = "none";
        }
        this.render();
    }

    _pickTimeUnit(magnitudeNs) {
        const abs = Math.abs(magnitudeNs);
        if (!Number.isFinite(abs) || abs === 0) return { unit: "ns", factor: 1 };
        if (abs < 1) return { unit: "ps", factor: 1e-3 };
        if (abs < 1e3) return { unit: "ns", factor: 1 };
        if (abs < 1e6) return { unit: "µs", factor: 1e3 };
        if (abs < 1e9) return { unit: "ms", factor: 1e6 };
        return { unit: "s", factor: 1e9 };
    }

    _formatInUnit(valNs, unitInfo, signed = false) {
        if (!Number.isFinite(valNs)) return "-";
        const scaled = valNs / unitInfo.factor;
        const decimals = (unitInfo.unit === "ms" || unitInfo.unit === "s") ? 6
            : (unitInfo.unit === "µs" || unitInfo.unit === "ns") ? 4
            : 3;
        const fixed = scaled.toFixed(decimals).replace(/\.?0+$/, "");
        const clean = (fixed === "-0" || fixed === "") ? "0" : fixed;
        const prefix = signed && !clean.startsWith("-") && clean !== "0" ? "+" : "";
        return `${prefix}${this._groupThousands(clean)} ${unitInfo.unit}`;
    }

    _formatNsAuto(valNs, signed = false) {
        if (!Number.isFinite(valNs)) return "-";
        const unitInfo = this._pickTimeUnit(valNs);
        return this._formatInUnit(valNs, unitInfo, signed);
    }

    _groupThousands(valStr) {
        const str = String(valStr).trim();
        const parts = str.split(".");
        parts[0] = parts[0].replace(/\B(?=(\d{3})+(?!\d))/g, " ");
        return parts.join(".");
    }

    _subtractIntFromDecimalStr(str, offsetInt) {
        const clean = String(str).replace(/\s+/g, "");
        const m = clean.match(/^([+-]?)(\d+)(?:\.(\d+))?$/);
        if (!m || !Number.isSafeInteger(offsetInt) || typeof BigInt === "undefined") return null;
        try {
            const sign = m[1] === "-" ? -1n : 1n;
            const intPart = BigInt(m[2]);
            const fracStr = m[3] || "";
            const scale = 10n ** BigInt(fracStr.length);
            const valScaled = sign * (intPart * scale + BigInt(fracStr || "0"));
            const diffScaled = valScaled - BigInt(offsetInt) * scale;
            const outSign = diffScaled < 0n ? "-" : "+";
            const absScaled = diffScaled < 0n ? -diffScaled : diffScaled;
            const outInt = absScaled / scale;
            if (fracStr.length === 0) return `${outSign}${outInt}`;
            const outFrac = (absScaled % scale).toString().padStart(fracStr.length, "0");
            return `${outSign}${outInt}.${outFrac}`;
        } catch (_e) {
            return null;
        }
    }

    _fmtVal(v, stepHint = null) {
        if (!Number.isFinite(v)) return "-";
        const abs = Math.abs(v);
        if (abs === 0) return "0";
        if (stepHint !== null && stepHint > 0 && abs < 1e7) {
            const dec = Math.max(0, Math.min(6, Math.ceil(-Math.log10(stepHint)) + 1));
            return v.toFixed(dec);
        }
        if (abs >= 1e7 || abs < 1e-4) return v.toExponential(3);
        if (abs >= 1000) return v.toFixed(2);
        if (abs >= 1) return v.toFixed(4);
        return v.toFixed(5);
    }

    _buildAxisTicks(minT, maxT, scale, count, allowOffset = false, autoTimeUnit = false) {
        if (scale !== "log") {
            const span = Math.abs(maxT - minT);
            const maxAbs = Math.max(Math.abs(minT), Math.abs(maxT));
            let offset = 0;
            // Gdy duże wartości (np. 2 502 158 ns) zmieniają się tylko o ułamek ns,
            // pokazuj offset u góry osi Y zamiast identycznych etykiet.
            if (allowOffset && maxAbs >= 1e5 && span > 0 && span < maxAbs * 1e-2) {
                offset = Math.trunc(minT);
            }
            const relMax = Math.max(Math.abs(minT - offset), Math.abs(maxT - offset));
            const unitInfo = (autoTimeUnit && this.yUnit === "ns")
                ? this._pickTimeUnit(relMax > 0 ? relMax : span)
                : { unit: this.yUnit || "", factor: 1 };
            const stepScaled = (span / Math.max(1, count)) / unitInfo.factor;
            const ticks = [];
            for (let i = 0; i <= count; i++) {
                const v = minT + (i / count) * (maxT - minT);
                const relScaled = (v - offset) / unitInfo.factor;
                const prefix = offset !== 0 && relScaled >= 0 ? "+" : "";
                ticks.push({ t: v, label: prefix + this._fmtVal(relScaled, stepScaled), major: true });
            }
            return { ticks, offset, displayUnit: unitInfo.unit, unitFactor: unitInfo.factor };
        }
        const minExp = Math.floor(minT);
        const maxExp = Math.ceil(maxT);
        const ticks = [];
        for (let e = minExp; e <= maxExp; e++) {
            for (const mult of [1, 2, 5]) {
                const val = mult * Math.pow(10, e);
                const tv = Math.log10(val);
                if (tv >= minT - 1e-6 && tv <= maxT + 1e-6) {
                    const label = mult === 1
                        ? (e >= -2 && e <= 4 ? String(val) : `1e${e}`)
                        : (maxExp - minExp <= 3 ? this._fmtVal(val) : "");
                    ticks.push({ t: tv, label, major: mult === 1 });
                }
            }
        }
        if (ticks.length < 2) {
            for (let i = 0; i <= 4; i++) {
                const tv = minT + (i / 4) * (maxT - minT);
                ticks.push({ t: tv, label: this._fmtVal(Math.pow(10, tv)), major: true });
            }
        }
        return { ticks, offset: 0, displayUnit: this.yUnit || "", unitFactor: 1 };
    }

    render() {
        if (!this.width || !this.height) return;
        const ctx = this.ctx;
        ctx.clearRect(0, 0, this.width, this.height);
        ctx.fillStyle = "#090f1d";
        ctx.fillRect(0, 0, this.width, this.height);

        const p = this._plotRect();
        const b = this._getBounds();

        if (!b) {
            ctx.fillStyle = "#64748b";
            ctx.font = "14px sans-serif";
            ctx.textAlign = "center";
            ctx.fillText(this.emptyMessage, this.width / 2, this.height / 2);
            return;
        }

        // Siatka i etykiety osi
        ctx.font = "11px ui-monospace, Consolas, monospace";

        const yAxis = this._buildAxisTicks(b.yMin, b.yMax, this.yScale, 6, true, true);
        for (const tk of yAxis.ticks) {
            const py = this._tyToPx(tk.t, b, p);
            ctx.strokeStyle = tk.major ? "#1e293b" : "#141d2e";
            ctx.lineWidth = 1;
            ctx.beginPath();
            ctx.moveTo(p.left, py);
            ctx.lineTo(p.left + p.w, py);
            ctx.stroke();

            if (tk.label) {
                ctx.fillStyle = "#94a3b8";
                ctx.textAlign = "right";
                ctx.textBaseline = "middle";
                ctx.fillText(tk.label, p.left - 8, py);
            }
        }
        const topOffsetParts = [];
        if (this.yOffsetLabel) {
            topOffsetParts.push(this.yOffsetLabel);
        }
        if (yAxis.offset !== 0) {
            const offsetExact = `${yAxis.offset >= 0 ? "+" : ""}${this._groupThousands(yAxis.offset)} ${this.yUnit}`;
            const offsetHuman = this.yUnit === "ns" ? this._formatNsAuto(yAxis.offset, true) : "";
            const offsetText = (offsetHuman && !offsetHuman.endsWith(" ns"))
                ? `Offset Y: ${offsetHuman} (${offsetExact})`
                : `Offset Y: ${offsetExact}`;
            topOffsetParts.push(offsetText);
        }
        if (topOffsetParts.length > 0) {
            ctx.fillStyle = "#38bdf8";
            ctx.textAlign = "left";
            ctx.textBaseline = "bottom";
            ctx.fillText(topOffsetParts.join("  |  "), p.left, p.top - 5);
        }

        const xAxis = this._buildAxisTicks(b.xMin, b.xMax, this.xScale, 8, false);
        for (const tk of xAxis.ticks) {
            const px = this._txToPx(tk.t, b, p);
            ctx.strokeStyle = tk.major ? "#1e293b" : "#141d2e";
            ctx.lineWidth = 1;
            ctx.beginPath();
            ctx.moveTo(px, p.top);
            ctx.lineTo(px, p.top + p.h);
            ctx.stroke();

            if (tk.label) {
                ctx.fillStyle = "#94a3b8";
                ctx.textAlign = "center";
                ctx.textBaseline = "top";
                const lbl = (this.xScale === "linear" && !this.xUnit)
                    ? String(Math.round(tk.t))
                    : tk.label;
                ctx.fillText(lbl, px, p.top + p.h + 6);
            }
        }

        // Opisy osi
        ctx.fillStyle = "#cbd5e1";
        ctx.font = "12px sans-serif";
        ctx.textAlign = "center";
        ctx.fillText(this.xLabel, p.left + p.w / 2, this.height - 15);

        const renderedYLabel = (this.yUnit === "ns" && yAxis.displayUnit && yAxis.displayUnit !== "ns")
            ? this.yLabel.replace("[ns]", `[${yAxis.displayUnit}]`)
            : this.yLabel;
        ctx.save();
        ctx.translate(16, p.top + p.h / 2);
        ctx.rotate(-Math.PI / 2);
        ctx.fillText(renderedYLabel, 0, 0);
        ctx.restore();

        // Obszar danych
        ctx.save();
        ctx.beginPath();
        ctx.rect(p.left, p.top, p.w, p.h);
        ctx.clip();

        if (this.yScale === "linear" && b.yMin <= 0 && b.yMax >= 0) {
            const zy = this._tyToPx(0, b, p);
            ctx.strokeStyle = "#475569";
            ctx.lineWidth = 1.2;
            ctx.beginPath();
            ctx.moveTo(p.left, zy);
            ctx.lineTo(p.left + p.w, zy);
            ctx.stroke();
        }

        for (const s of this.series) {
            if (s.hidden || s.points.length === 0) continue;

            if (typeof s.mean === "number") {
                const tm = this._ty(s.mean);
                if (Number.isFinite(tm)) {
                    const my = this._tyToPx(tm, b, p);
                    ctx.save();
                    ctx.strokeStyle = s.color;
                    ctx.globalAlpha = 0.65;
                    ctx.setLineDash([6, 4]);
                    ctx.lineWidth = 1.3;
                    ctx.beginPath();
                    ctx.moveTo(p.left, my);
                    ctx.lineTo(p.left + p.w, my);
                    ctx.stroke();
                    ctx.restore();
                }
            }

            ctx.save();
            ctx.strokeStyle = s.color;
            ctx.lineWidth = s.dashed ? 1.8 : 1.7;
            if (s.dashed) ctx.setLineDash([7, 4]);
            ctx.beginPath();
            let started = false;
            for (const pt of s.points) {
                const tx = this._tx(pt.x);
                const ty = this._ty(pt.y);
                if (!Number.isFinite(tx) || !Number.isFinite(ty)) continue;
                const px = this._txToPx(tx, b, p);
                const py = this._tyToPx(ty, b, p);
                if (!started) {
                    ctx.moveTo(px, py);
                    started = true;
                } else {
                    ctx.lineTo(px, py);
                }
            }
            ctx.stroke();
            ctx.restore();

            if (!s.dashed && s.points.length <= 120) {
                ctx.fillStyle = s.color;
                for (const pt of s.points) {
                    const tx = this._tx(pt.x);
                    const ty = this._ty(pt.y);
                    if (!Number.isFinite(tx) || !Number.isFinite(ty)) continue;
                    const px = this._txToPx(tx, b, p);
                    const py = this._tyToPx(ty, b, p);
                    ctx.beginPath();
                    ctx.arc(px, py, 2.8, 0, Math.PI * 2);
                    ctx.fill();
                }
            }
        }

        if (this.hoverPoint) {
            const { px, py, series } = this.hoverPoint;
            ctx.strokeStyle = "rgba(148, 163, 184, 0.4)";
            ctx.setLineDash([3, 3]);
            ctx.beginPath();
            ctx.moveTo(px, p.top);
            ctx.lineTo(px, p.top + p.h);
            ctx.moveTo(p.left, py);
            ctx.lineTo(p.left + p.w, py);
            ctx.stroke();
            ctx.setLineDash([]);

            ctx.fillStyle = series.color;
            ctx.strokeStyle = "#ffffff";
            ctx.lineWidth = 2;
            ctx.beginPath();
            ctx.arc(px, py, 5, 0, Math.PI * 2);
            ctx.fill();
            ctx.stroke();
        }

        if (this.dragStart && this.dragCurrent) {
            const x = Math.min(this.dragStart.x, this.dragCurrent.x);
            const y = Math.min(this.dragStart.y, this.dragCurrent.y);
            const w = Math.abs(this.dragCurrent.x - this.dragStart.x);
            const h = Math.abs(this.dragCurrent.y - this.dragStart.y);
            ctx.fillStyle = "rgba(56, 189, 248, 0.16)";
            ctx.strokeStyle = "#38bdf8";
            ctx.lineWidth = 1;
            ctx.fillRect(x, y, w, h);
            ctx.strokeRect(x, y, w, h);
        }

        ctx.restore();
        ctx.strokeStyle = "#334155";
        ctx.lineWidth = 1;
        ctx.strokeRect(p.left, p.top, p.w, p.h);
    }
}

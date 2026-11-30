/**
 * Lekki, 100% offline interaktywny silnik wykresów na HTML5 Canvas dla danych TDC (ns).
 * Obsługuje: wiele serii, przerywaną linię średniej, najeżdżanie z dokładnym tooltipem,
 * zoom prostokątem (przeciągnięcie myszką), zoom kółkiem, reset (podwójne kliknięcie) i legendę.
 */
class TDCChart {
    constructor(canvasEl, tooltipEl, legendEl) {
        this.canvas = canvasEl;
        this.ctx = canvasEl.getContext("2d");
        this.tooltip = tooltipEl;
        this.legendEl = legendEl;

        this.series = []; // { id, name, color, points: [{x, y, meta}], mean?: number, hidden?: bool }
        this.yLabel = "Wartość [ns]";
        this.xLabel = "Numer próbki";

        this.zoom = null; // { xMin, xMax, yMin, yMax }
        this.dragStart = null;
        this.dragCurrent = null;
        this.hoverPoint = null;

        this.pad = { top: 22, right: 24, bottom: 44, left: 96 };
        this._bindEvents();
        this._resize();
    }

    _bindEvents() {
        window.addEventListener("resize", () => {
            this._resize();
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
            this.tooltip.style.display = "none";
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

    _resize() {
        const rect = this.canvas.parentElement.getBoundingClientRect();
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
            w: Math.max(10, this.width - this.pad.left - this.pad.right),
            h: Math.max(10, this.height - this.pad.top - this.pad.bottom),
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

    setData(seriesList, options = {}) {
        const prevHidden = {};
        this.series.forEach((s) => { prevHidden[s.id] = !!s.hidden; });
        this.series = seriesList.map((s) => ({
            ...s,
            hidden: prevHidden[s.id] || false,
        }));
        if (options.yLabel) this.yLabel = options.yLabel;
        if (options.xLabel) this.xLabel = options.xLabel;
        if (options.resetZoom) this.zoom = null;
        this._renderLegend();
        this.render();
    }

    resetZoom() {
        this.zoom = null;
        this.render();
    }

    _renderLegend() {
        if (!this.legendEl) return;
        this.legendEl.innerHTML = "";
        this.series.forEach((s) => {
            const item = document.createElement("div");
            item.className = "legend-item" + (s.hidden ? " hidden-series" : "");
            item.innerHTML = `<span class="legend-swatch" style="background:${s.color}"></span><span>${s.name}</span>`;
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
                if (!Number.isFinite(pt.x) || !Number.isFinite(pt.y)) continue;
                if (pt.x < xMin) xMin = pt.x;
                if (pt.x > xMax) xMax = pt.x;
                if (pt.y < yMin) yMin = pt.y;
                if (pt.y > yMax) yMax = pt.y;
                count++;
            }
            if (typeof s.mean === "number" && Number.isFinite(s.mean)) {
                if (s.mean < yMin) yMin = s.mean;
                if (s.mean > yMax) yMax = s.mean;
            }
        }
        if (count === 0) return null;
        if (xMin === xMax) { xMin -= 1; xMax += 1; }
        if (yMin === yMax) {
            const pad = Math.abs(yMin) * 0.05 || 1;
            yMin -= pad;
            yMax += pad;
        } else {
            const yPad = (yMax - yMin) * 0.08;
            yMin -= yPad;
            yMax += yPad;
        }
        return { xMin, xMax, yMin, yMax };
    }

    _getBounds() {
        return this.zoom || this._getDataBounds();
    }

    _xToPx(x, b, p) {
        return p.left + ((x - b.xMin) / (b.xMax - b.xMin)) * p.w;
    }

    _yToPx(y, b, p) {
        return p.top + p.h - ((y - b.yMin) / (b.yMax - b.yMin)) * p.h;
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
            this.tooltip.style.display = "none";
            this.render();
            return;
        }

        let best = null;
        let bestDist = 28;
        for (const s of this.series) {
            if (s.hidden) continue;
            for (const pt of s.points) {
                const px = this._xToPx(pt.x, b, p);
                const py = this._yToPx(pt.y, b, p);
                const dist = Math.hypot(px - mx, py - my);
                if (dist < bestDist) {
                    bestDist = dist;
                    best = { series: s, pt, px, py };
                }
            }
        }

        this.hoverPoint = best;
        if (best) {
            const meta = best.pt.meta || {};
            const lines = [
                `<strong style="color:${best.series.color}">${best.series.name}</strong>`,
                `Próbka: #${best.pt.x}`,
                `Wartość: <strong>${this._fmtVal(best.pt.y)} ns</strong>`,
            ];
            if (meta.exact) lines.push(`Dokładna: ${meta.exact} ns`);
            if (meta.timestamp) lines.push(`Czas: ${new Date(meta.timestamp).toLocaleTimeString()}`);
            this.tooltip.innerHTML = lines.join("<br>");
            this.tooltip.style.display = "block";

            const tipW = this.tooltip.offsetWidth || 180;
            const tipH = this.tooltip.offsetHeight || 70;
            const left = (best.px + 14 + tipW > this.width) ? best.px - tipW - 14 : best.px + 14;
            const top = Math.max(8, Math.min(this.height - tipH - 8, best.py - tipH / 2));
            this.tooltip.style.left = `${left}px`;
            this.tooltip.style.top = `${top}px`;
        } else {
            this.tooltip.style.display = "none";
        }
        this.render();
    }

    _fmtVal(v) {
        const abs = Math.abs(v);
        if (abs >= 1e7) return v.toExponential(4);
        if (abs >= 1000) return v.toFixed(2);
        return v.toFixed(4);
    }

    render() {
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
            ctx.fillText("Brak danych pomiarowych do wyświetlenia.", this.width / 2, this.height / 2);
            return;
        }

        // Siatka i osie
        ctx.strokeStyle = "#1e293b";
        ctx.lineWidth = 1;
        ctx.fillStyle = "#94a3b8";
        ctx.font = "11px ui-monospace, Consolas, monospace";

        const yTicks = 6;
        for (let i = 0; i <= yTicks; i++) {
            const frac = i / yTicks;
            const yVal = b.yMin + frac * (b.yMax - b.yMin);
            const py = this._yToPx(yVal, b, p);
            ctx.beginPath();
            ctx.moveTo(p.left, py);
            ctx.lineTo(p.left + p.w, py);
            ctx.stroke();

            ctx.textAlign = "right";
            ctx.textBaseline = "middle";
            ctx.fillText(this._fmtVal(yVal), p.left - 8, py);
        }

        const xTicks = 8;
        for (let i = 0; i <= xTicks; i++) {
            const frac = i / xTicks;
            const xVal = b.xMin + frac * (b.xMax - b.xMin);
            const px = this._xToPx(xVal, b, p);
            ctx.beginPath();
            ctx.moveTo(px, p.top);
            ctx.lineTo(px, p.top + p.h);
            ctx.stroke();

            ctx.textAlign = "center";
            ctx.textBaseline = "top";
            ctx.fillText(String(Math.round(xVal)), px, p.top + p.h + 6);
        }

        // Etykiety osi
        ctx.fillStyle = "#cbd5e1";
        ctx.font = "12px sans-serif";
        ctx.textAlign = "center";
        ctx.fillText(this.xLabel, p.left + p.w / 2, this.height - 16);

        ctx.save();
        ctx.translate(16, p.top + p.h / 2);
        ctx.rotate(-Math.PI / 2);
        ctx.fillText(this.yLabel, 0, 0);
        ctx.restore();

        // Clip do wnętrza wykresu
        ctx.save();
        ctx.beginPath();
        ctx.rect(p.left, p.top, p.w, p.h);
        ctx.clip();

        // Linia zera jeśli w zakresie
        if (b.yMin <= 0 && b.yMax >= 0) {
            const zy = this._yToPx(0, b, p);
            ctx.strokeStyle = "#475569";
            ctx.lineWidth = 1.2;
            ctx.beginPath();
            ctx.moveTo(p.left, zy);
            ctx.lineTo(p.left + p.w, zy);
            ctx.stroke();
        }

        // Serie danych
        for (const s of this.series) {
            if (s.hidden || s.points.length === 0) continue;

            // Przerywana linia średniej
            if (typeof s.mean === "number" && Number.isFinite(s.mean)) {
                const my = this._yToPx(s.mean, b, p);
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

            // Linia ciągła
            ctx.strokeStyle = s.color;
            ctx.lineWidth = 1.7;
            ctx.beginPath();
            s.points.forEach((pt, idx) => {
                const px = this._xToPx(pt.x, b, p);
                const py = this._yToPx(pt.y, b, p);
                if (idx === 0) ctx.moveTo(px, py);
                else ctx.lineTo(px, py);
            });
            ctx.stroke();

            // Punkty gdy mało próbek
            if (s.points.length <= 120) {
                ctx.fillStyle = s.color;
                for (const pt of s.points) {
                    const px = this._xToPx(pt.x, b, p);
                    const py = this._yToPx(pt.y, b, p);
                    ctx.beginPath();
                    ctx.arc(px, py, 2.8, 0, Math.PI * 2);
                    ctx.fill();
                }
            }
        }

        // Zaznaczenie hover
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

        // Prostokąt zoomu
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

        // Ramka obszaru wykresu
        ctx.strokeStyle = "#334155";
        ctx.lineWidth = 1;
        ctx.strokeRect(p.left, p.top, p.w, p.h);
    }
}

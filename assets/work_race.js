(() => {
    const root = element.querySelector("[data-race-view]");
    if (!root || root.dataset.ready) return;
    root.dataset.ready = "true";

    const api = "/work/api/race";
    const coin = new Intl.NumberFormat("id-ID");
    const form = root.querySelector("form");
    const fields = form.querySelector("fieldset");
    let csrf = "";
    let busy = false;

    async function request(path, data) {
        const options = data ? {
            method: "POST",
            headers: {"Content-Type": "application/json", "X-Office-CSRF": csrf},
            body: JSON.stringify(data),
        } : {};
        const response = await fetch(api + path, {...options, cache: "no-store", credentials: "same-origin"});
        if (!response.ok) {
            const payload = await response.json().catch(() => ({}));
            const error = new Error(payload.error || "Layanan balapan sementara tidak tersedia.");
            error.status = response.status;
            throw error;
        }
        return response.json();
    }

    function refreshWhileVisible(refresh) {
        let visible = false;
        const observer = new IntersectionObserver(([entry]) => {
            visible = entry.isIntersecting;
            if (visible) refresh();
        });
        observer.observe(root);
        const timer = setInterval(() => {
            if (!root.isConnected) {
                clearInterval(timer);
                observer.disconnect();
            } else if (visible && !document.hidden) {
                refresh();
            }
        }, 5000);
    }

    function mountWorker() {
        const canvas = root.querySelector("canvas");
        const context = canvas.getContext("2d");
        const balance = root.querySelector("[data-race-balance]");
        const payout = root.querySelector("[data-race-payout]");
        const resultBox = root.querySelector(".cw-race-result");
        const title = root.querySelector("[data-race-result]");
        const detail = root.querySelector("[data-race-detail]");
        const amount = form.elements.amount;
        const lanes = Array.from(root.querySelectorAll(".cw-race-lanes span"), (row) => {
            const swatch = row.querySelector("i");
            return {id: swatch.dataset.lane, name: row.textContent, swatch};
        });
        const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");
        const milestones = [0, 950, 1850, 2750, 3550];
        let race = null;
        let elapsed = 0;
        let multiplier = 0;
        let loading = false;
        let retry = null;

        function show(phase, message, extra = "", outcome = "") {
            root.dataset.phase = phase;
            title.textContent = message;
            detail.textContent = extra;
            resultBox.dataset.outcome = outcome;
        }

        function updatePayout() {
            payout.textContent = amount.value
                ? `Hadiah menang · ${coin.format(Number(amount.value) * multiplier)} Coin (${multiplier}×)`
                : "Hadiah menang —";
        }

        async function refresh() {
            if (busy || loading || retry) return;
            loading = true;
            try {
                const state = await request("/state");
                if (busy) return;
                csrf = state.csrf;
                multiplier = state.payout_multiplier;
                const existing = Array.from(amount.options, (option) => Number(option.value));
                if (existing.join(",") !== state.denominations.join(",")) {
                    const selected = Number(amount.value);
                    amount.replaceChildren(...state.denominations.map((n) => new Option(`${coin.format(n)} Coin`, n)));
                    if (state.denominations.includes(selected)) amount.value = String(selected);
                }
                balance.textContent = coin.format(state.balance_coin);
                fields.disabled = false;
                updatePayout();
            } catch (error) {
                if (!csrf || error.status === 401 || error.status === 403) {
                    fields.disabled = true;
                    show("error", "Balapan belum tersedia", error.message);
                }
            } finally {
                loading = false;
            }
        }

        function progress(color) {
            const runner = race?.finish_order.find((item) => item.color === color);
            if (!runner) return 0;
            if (elapsed >= runner.finish_ms) return 1;
            const times = [...milestones, runner.finish_ms];
            const distances = [0, ...runner.progress, 1];
            const end = times.findIndex((time) => elapsed < time);
            const start = end - 1;
            const segment = (elapsed - times[start]) / (times[end] - times[start]);
            return distances[start] + (distances[end] - distances[start]) * segment;
        }

        function draw() {
            const width = canvas.clientWidth;
            const height = canvas.clientHeight;
            if (!context || !width || !height) return;
            const dpr = window.devicePixelRatio || 1;
            const pixelWidth = Math.round(width * dpr);
            const pixelHeight = Math.round(height * dpr);
            if (canvas.width !== pixelWidth || canvas.height !== pixelHeight) {
                canvas.width = pixelWidth;
                canvas.height = pixelHeight;
            }
            context.setTransform(dpr, 0, 0, dpr, 0, 0);
            const theme = getComputedStyle(root);
            const selected = form.elements["race-color"].value;
            const laneHeight = height / lanes.length;
            const radius = Math.min(11, laneHeight * 0.27);
            const start = radius + 5;
            const line = width - 8;
            const finish = line - radius - 1;
            const step = 4;

            context.clearRect(0, 0, width, height);
            lanes.forEach(({id}, index) => {
                const y = index * laneHeight;
                context.fillStyle = theme.getPropertyValue(index % 2 ? "--race-asphalt" : "--race-stripe");
                context.fillRect(0, y, width, laneHeight);
                context.fillStyle = theme.getPropertyValue("--race-line");
                context.fillRect(0, y + laneHeight - 1, width, 1);
                if (id === selected) {
                    context.fillStyle = "#ffffff20";
                    context.fillRect(0, y, line, laneHeight - 1);
                }
            });
            context.fillStyle = "#bdc9d5";
            context.fillRect(start + radius + 2, 0, 1, height);
            for (let y = 0; y < height; y += step) {
                const row = Math.floor(y / step);
                context.fillStyle = row % 2 ? "#1b2633" : "#e5edf5";
                context.fillRect(line, y, step, step);
                context.fillStyle = row % 2 ? "#e5edf5" : "#1b2633";
                context.fillRect(line + step, y, step, step);
            }

            lanes.forEach(({id, swatch}, index) => {
                const x = start + (finish - start) * progress(id);
                const y = (index + 0.5) * laneHeight;
                const first = race?.winner_color === id && progress(id) === 1;
                context.beginPath();
                context.arc(x, y, radius, 0, 2 * Math.PI);
                context.fillStyle = getComputedStyle(swatch).getPropertyValue("--lane");
                context.fill();
                context.lineWidth = first ? 2.5 : 1.5;
                context.strokeStyle = first ? "#ffd449" : "#f1f5f9";
                context.stroke();
            });
        }

        function reveal() {
            const winner = lanes.find((lane) => lane.id === race.winner_color);
            balance.textContent = coin.format(race.balance_coin);
            const bet = coin.format(race.bet_coin);
            const prize = coin.format(race.payout_coin);
            show("finished", race.won ? `${winner.name} finis pertama · Kamu menang` : `${winner.name} finis pertama · Kamu kalah`,
                race.won ? `Biaya ${bet} Coin. Hadiah ${prize} Coin.` : `Biaya ${bet} Coin.`,
                race.won ? "win" : "loss");
            if (root.isConnected) trigger("click", {});
        }

        function animate() {
            const duration = race.finish_order.at(-1).finish_ms;
            if (reducedMotion.matches) {
                elapsed = duration;
                draw();
                return Promise.resolve();
            }
            show("running", "Balapan berlangsung…", "Saldo dan hasil ditampilkan setelah finis.");
            const began = performance.now();
            return new Promise((done) => {
                function frame(now) {
                    elapsed = reducedMotion.matches ? duration : Math.max(0, Math.min(now - began, duration));
                    draw();
                    if (elapsed < duration) requestAnimationFrame(frame);
                    else done();
                }
                requestAnimationFrame(frame);
            });
        }

        form.addEventListener("change", () => {
            updatePayout();
            draw();
        });
        form.addEventListener("submit", async (event) => {
            event.preventDefault();
            if (busy || fields.disabled || !amount.value) return;
            const start = form.querySelector("button");
            const selection = retry || {
                color: form.elements["race-color"].value,
                amount: Number(amount.value),
                request_id: Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) =>
                    byte.toString(16).padStart(2, "0")).join(""),
            };
            busy = true;
            fields.disabled = true;
            retry = null;
            start.textContent = "Mulai Balapan";
            const headerStats = document.getElementById("cw-worker-stats");
            if (headerStats) {
                headerStats.style.setProperty("--race-held-balance", JSON.stringify(`${balance.textContent} Coin`));
                headerStats.setAttribute("data-race-running", "");
            }
            show("preparing", "Menyiapkan balapan…");
            try {
                const outcome = await request("/start", selection);
                race = outcome;
                elapsed = 0;
                await animate();
                reveal();
            } catch (error) {
                if (!error.status || error.status >= 500) {
                    retry = selection;
                    start.textContent = "Coba Lagi";
                    show("error", "Koneksi balapan terputus", "Coba lagi untuk melanjutkan ronde yang sama.");
                } else {
                    show("error", "Balapan ditolak", error.message);
                }
            } finally {
                if (headerStats) {
                    headerStats.removeAttribute("data-race-running");
                    headerStats.style.removeProperty("--race-held-balance");
                }
                busy = false;
                fields.disabled = false;
                for (const control of [...form.elements["race-color"], amount]) control.disabled = Boolean(retry);
                if (!retry) refresh();
            }
        });
        new ResizeObserver(draw).observe(canvas);
        refreshWhileVisible(refresh);
    }

    function mountAdmin() {
        const list = root.querySelector(".cw-race-options");
        const indicator = root.querySelector(".cw-race-mode");
        const activeMode = root.querySelector("[data-race-mode]");
        const status = root.querySelector(".cw-race-admin-status");
        const {mode, winner, multiplier, new_amount: amount} = form.elements;
        const add = form.querySelector("[data-race-add]");
        let committed = null;
        let options = [];
        let dirty = false;
        let pending = false;

        function renderOptions() {
            list.replaceChildren(...options.map((option) => {
                const row = document.createElement("li");
                const value = document.createElement("strong");
                value.textContent = `${coin.format(option.amount)} Coin`;
                const label = document.createElement("label");
                const enabled = document.createElement("input");
                enabled.type = "checkbox";
                enabled.checked = option.enabled;
                enabled.setAttribute("aria-label", `Aktifkan ${value.textContent}`);
                enabled.addEventListener("change", () => { option.enabled = enabled.checked; });
                label.append(enabled, "Aktif");
                const remove = document.createElement("button");
                remove.type = "button";
                remove.textContent = "Hapus";
                remove.setAttribute("aria-label", `Hapus ${value.textContent}`);
                remove.addEventListener("click", () => {
                    options = options.filter((item) => item !== option);
                    dirty = true;
                    renderOptions();
                    add.focus();
                });
                row.append(value, label, remove);
                return row;
            }));
        }

        function apply(state) {
            const label = Array.from(mode.options).find((item) => item.value === state.mode).text;
            const color = Array.from(winner.options).find((item) => item.value === state.winner_color)?.text;
            const suffix = {
                override_once: " · Ronde berikutnya",
                override_locked: " · Berlaku untuk setiap ronde",
                random: "",
            }[state.mode];
            const message = color ? `${label} · ${color}${suffix}` : label;
            indicator.dataset.mode = state.mode;
            if (activeMode.textContent !== message) activeMode.textContent = message;
            if (dirty) {
                if (state.revision !== committed.revision) {
                    status.textContent = "Pengaturan aktif telah berubah. Muat ulang sebelum menyimpan.";
                }
                return;
            }
            if (committed?.revision === state.revision) return;
            committed = state;
            options = state.denominations.map((item) => ({...item}));
            multiplier.value = state.payout_multiplier;
            mode.value = state.mode;
            winner.value = state.winner_color || winner.options[0].value;
            winner.disabled = mode.value === "random";
            renderOptions();
        }

        async function refresh(reset = false) {
            if (busy || pending) return;
            pending = true;
            try {
                const state = await request("/admin/config");
                if (busy) return;
                csrf = state.csrf;
                if (reset) {
                    dirty = false;
                    committed = null;
                    status.textContent = "Pengaturan aktif dimuat ulang.";
                }
                apply(state);
                fields.disabled = false;
            } catch (error) {
                status.textContent = error.message;
            } finally {
                pending = false;
            }
        }

        form.addEventListener("change", (event) => {
            if (event.target === amount) return;
            dirty = true;
            winner.disabled = mode.value === "random";
        });
        form.addEventListener("input", (event) => {
            if (event.target === multiplier) dirty = true;
        });
        add.addEventListener("click", () => {
            const value = amount.valueAsNumber;
            if (!Number.isInteger(value) || !amount.checkValidity()) {
                status.textContent = "Isi nominal baru dengan bilangan bulat positif dalam batas yang diizinkan.";
            } else if (options.some((option) => option.amount === value)) {
                status.textContent = "Nominal tersebut sudah ada.";
            } else {
                options.push({amount: value, enabled: true});
                options.sort((a, b) => a.amount - b.amount);
                dirty = true;
                renderOptions();
                amount.value = "";
                status.textContent = "Nominal ditambahkan. Simpan untuk menerapkan perubahan.";
            }
        });
        amount.addEventListener("keydown", (event) => {
            if (event.key === "Enter") {
                event.preventDefault();
                add.click();
            }
        });
        form.querySelector("[data-race-reload]").addEventListener("click", () => refresh(true));
        form.addEventListener("submit", async (event) => {
            event.preventDefault();
            if (busy || !committed) return;
            const data = {
                revision: committed.revision,
                denominations: options,
                payout_multiplier: multiplier.valueAsNumber,
                mode: mode.value,
                winner_color: mode.value === "random" ? null : winner.value,
            };
            busy = true;
            fields.disabled = true;
            try {
                const state = await request("/admin/config", data);
                dirty = false;
                apply(state);
                status.textContent = "Pengaturan balapan tersimpan.";
            } catch (error) {
                status.textContent = error.message;
            } finally {
                fields.disabled = false;
                busy = false;
            }
        });
        refreshWhileVisible(refresh);
    }

    if (root.dataset.raceView === "worker") mountWorker();
    else mountAdmin();
})();

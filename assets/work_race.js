(() => {
    const root = element.querySelector("[data-race-view]");
    if (!root || root.dataset.ready) return;
    root.dataset.ready = "true";

    const api = "/work/api/race";
    const coin = new Intl.NumberFormat("id-ID");
    const form = root.querySelector("form.cw-race-form, form.cw-race-admin");
    const fields = form.querySelector("fieldset");
    let csrf = "";
    let busy = false;

    async function request(path, data, {signal, timeoutMs = 15000} = {}) {
        const controller = new AbortController();
        let onAbort = null;
        if (signal) {
            if (signal.aborted) {
                controller.abort(signal.reason);
            } else {
                onAbort = () => controller.abort(signal.reason);
                signal.addEventListener("abort", onAbort, {once: true});
            }
        }
        const timeoutId = setTimeout(() => controller.abort(), timeoutMs);
        const options = data ? {
            method: "POST",
            headers: {"Content-Type": "application/json", "X-Office-CSRF": csrf},
            body: JSON.stringify(data),
        } : {};
        try {
            const response = await fetch(api + path, {
                ...options,
                signal: controller.signal,
                cache: "no-store",
                credentials: "same-origin",
            });
            if (!response.ok) {
                const payload = await response.json().catch(() => ({}));
                const error = new Error(payload.error || "Layanan balapan sementara tidak tersedia.");
                error.status = response.status;
                throw error;
            }
            return await response.json();
        } catch (err) {
            if (signal?.aborted) {
                const abortErr = err instanceof Error ? err : new Error("Permintaan dibatalkan.");
                abortErr.aborted = true;
                throw abortErr;
            }
            if (err?.name === "AbortError" || controller.signal.aborted) {
                const timeoutErr = new Error("Permintaan melebihi batas waktu. Periksa koneksi Anda.");
                timeoutErr.isTimeout = true;
                throw timeoutErr;
            }
            throw err;
        } finally {
            clearTimeout(timeoutId);
            if (signal && onAbort) signal.removeEventListener("abort", onAbort);
        }
    }

    function refreshWhileVisible(refresh, dispose, shouldSkip) {
        const BASE_DELAY_MS = 5000;
        const MAX_DELAY_MS = 60000;
        let visible = false;
        let disposed = false;
        let authStopped = false;
        let inFlight = false;
        let timer = 0;
        let currentDelay = BASE_DELAY_MS;

        function cleanup() {
            if (disposed) return;
            disposed = true;
            clearTimeout(timer);
            timer = 0;
            observer.disconnect();
            document.removeEventListener("visibilitychange", onVisibility);
            dispose?.();
        }

        function schedule(ms) {
            if (disposed || authStopped || document.hidden) return;
            clearTimeout(timer);
            timer = setTimeout(runOnce, ms);
        }

        async function runOnce() {
            if (disposed || authStopped) return;
            if (!root.isConnected) {
                cleanup();
                return;
            }
            if (document.hidden) return;
            if (!visible || shouldSkip?.()) {
                schedule(BASE_DELAY_MS);
                return;
            }
            if (inFlight) return;
            inFlight = true;
            try {
                const result = await refresh();
                if (result && typeof result === "object") {
                    if (result.aborted || result.skipped) {
                        // Keep currentDelay unchanged
                    } else if (result.ok === false) {
                        if (result.status === 401 || result.status === 403) {
                            authStopped = true;
                            clearTimeout(timer);
                            timer = 0;
                        } else {
                            currentDelay = Math.min(MAX_DELAY_MS, currentDelay * 2);
                        }
                    } else {
                        currentDelay = BASE_DELAY_MS;
                    }
                } else {
                    currentDelay = BASE_DELAY_MS;
                }
            } catch (err) {
                if (err?.status === 401 || err?.status === 403) {
                    authStopped = true;
                    clearTimeout(timer);
                    timer = 0;
                } else if (!err?.aborted && err?.name !== "AbortError") {
                    currentDelay = Math.min(MAX_DELAY_MS, currentDelay * 2);
                }
            } finally {
                inFlight = false;
                if (!disposed && !authStopped && !document.hidden) {
                    schedule(currentDelay);
                }
            }
        }

        const observer = new IntersectionObserver(([entry]) => {
            visible = entry.isIntersecting;
            if (!root.isConnected) {
                cleanup();
                return;
            }
            if (visible && !document.hidden && !authStopped && !disposed) {
                clearTimeout(timer);
                timer = 0;
                if (!shouldSkip?.()) runOnce();
                else schedule(BASE_DELAY_MS);
            }
        });
        observer.observe(root);

        const onVisibility = () => {
            if (document.hidden) {
                clearTimeout(timer);
                timer = 0;
                return;
            }
            if (!root.isConnected) {
                cleanup();
                return;
            }
            if (!authStopped && visible && !shouldSkip?.()) {
                runOnce();
            } else {
                schedule(currentDelay);
            }
        };
        document.addEventListener("visibilitychange", onVisibility);
    }

    function mountWorker() {
        const track = root.querySelector(".cw-race-track");
        const canvas = track.querySelector("canvas");
        const context = canvas.getContext("2d");
        const balance = root.querySelector("[data-race-balance]");
        const payout = root.querySelector("[data-race-payout]");
        const poolHint = root.querySelector("[data-race-pool-hint]");
        const podium = root.querySelector(".cw-race-result");
        const amount = form.elements.amount;
        const selection = form.elements["race-color"];
        const lanes = Array.from(track.querySelectorAll(".cw-race-lanes span"), (row) => {
            const swatch = row.querySelector("i");
            return {id: swatch.dataset.lane, name: row.textContent.trim(), color: getComputedStyle(swatch).getPropertyValue("--lane").trim()};
        });
        const laneById = new Map(lanes.map((lane) => [lane.id, lane]));
        const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");
        const arenaNames = {classic: "Klasik", grass: "Rumput Hijau", pool: "Kolam Renang"};
        const arenaKey = "celeste_work_race_arena";
        const cameraKey = "celeste_work_race_camera";
        const milestones = [0, 950, 1850, 2750, 3550];
        let arena = preference(arenaKey, "classic");
        let camera = preference(cameraKey, "iso");
        if (!Object.hasOwn(arenaNames, arena)) arena = "classic";
        if (!["iso", "side", "chase", "2d"].includes(camera)) camera = "iso";

        const scene = document.createElement("div");
        scene.className = "cw-race-scene";
        track.before(scene);
        scene.innerHTML = `
            <div class="cw-race-toolbar">
                <label>Arena <select data-race-arena>
                    <option value="classic">Klasik</option><option value="grass">Rumput Hijau</option><option value="pool">Kolam Renang</option>
                </select></label>
                <label>Kamera <select data-race-camera>
                    <option value="iso">Isometrik</option><option value="side">Samping</option><option value="chase">Kejar</option>
                </select></label>
                <button type="button" data-race-flat aria-pressed="false">2D</button>
            </div>`;
        scene.append(track);
        track.classList.add("cw-race-stage");
        track.innerHTML = `
            <canvas data-race-webgl aria-hidden="true" hidden></canvas>
            <div class="cw-race-stage-labels" aria-hidden="true"><b>START</b><b>FINISH</b></div>
            <div class="cw-race-stage-top" aria-hidden="true">
                <span data-race-arena-label></span>
                <span class="cw-race-signal"><i></i><span data-race-signal>Siap di start</span></span>
            </div>
            <div class="cw-race-flash" aria-hidden="true"></div>
            <div class="cw-race-confetti" aria-hidden="true"></div>
            <div class="cw-race-banner" hidden>
                <div class="cw-race-banner-head"><strong data-race-outcome></strong><b data-race-prize aria-hidden="true"></b></div>
                <div class="cw-race-compare">
                    <div><span>Pemenang</span><b data-race-winner></b></div>
                    <div><span>Pilihanmu</span><b data-race-pick></b></div>
                </div>
                <div class="cw-race-banner-footer"><span data-race-cost></span><strong data-race-new-balance></strong></div>
            </div>`;
        track.prepend(canvas);
        canvas.dataset.raceCanvas = "";
        podium.removeAttribute("role");
        podium.removeAttribute("aria-live");
        podium.removeAttribute("aria-atomic");
        podium.className = "cw-race-podium";
        podium.innerHTML = `
            <div class="cw-race-podium-head"><h3>Ringkasan Finis</h3><span data-race-detail>Pilih warna dan nominal untuk mulai.</span></div>
            <ol aria-label="Urutan finis"></ol>
            <span class="cw-race-sr" role="status" aria-live="polite" aria-atomic="true"></span>`;

        const arenaSelect = scene.querySelector("[data-race-arena]");
        const cameraSelect = scene.querySelector("[data-race-camera]");
        const flatButton = scene.querySelector("[data-race-flat]");
        const webglCanvas = track.querySelector("[data-race-webgl]");
        const banner = track.querySelector(".cw-race-banner");
        const signal = track.querySelector("[data-race-signal]");
        const sceneLabel = track.querySelector("[data-race-arena-label]");
        const flash = track.querySelector(".cw-race-flash");
        const confetti = track.querySelector(".cw-race-confetti");
        const detail = podium.querySelector("[data-race-detail]");
        const announcement = podium.querySelector("[role=status]");
        const lastCamera = camera === "2d" ? "iso" : camera;
        cameraSelect.value = lastCamera;
        arenaSelect.value = arena;

        const podiumRows = lanes.map((_, index) => {
            const row = document.createElement("li");
            row.innerHTML = '<b>#' + (index + 1) + '</b><span><i></i><span data-race-place>—</span></span><small></small>';
            return row;
        });
        podium.querySelector("ol").append(...podiumRows);

        let renderer = null;
        let webglFailed = false;
        let mounting = false;
        let race = null;
        let runners = new Map();
        let elapsed = 0;
        let multiplier = 0;
        let readyDenominations = null;
        let loading = false;
        let requestVersion = 0;
        let stateAbortController = null;
        let retry = null;
        let raceFrame = 0;
        let prizeFrame = 0;
        let flashEffect = null;
        let resetClock = false;
        let revealed = false;

        function preference(key, fallback) {
            try { return localStorage.getItem(key) || fallback; } catch (_) { return fallback; }
        }

        function savePreference(key, value) {
            try { localStorage.setItem(key, value); } catch (_) { /* Private browsing may deny storage. */ }
        }

        function phase(name, text, message) {
            root.dataset.phase = name;
            signal.textContent = text;
            if (message) {
                detail.textContent = message;
                announcement.textContent = message;
            }
        }

        function loadRenderer() {
            if (window.WorkRace3D) return Promise.resolve(window.WorkRace3D);
            if (!window.workRace3DLoading) {
                window.workRace3DLoading = new Promise((resolve, reject) => {
                    const script = document.createElement("script");
                    script.src = api + "/assets/work_race3d.js";
                    script.onload = () => {
                        if (window.WorkRace3D) {
                            resolve(window.WorkRace3D);
                        } else {
                            window.workRace3DLoading = null;
                            script.remove();
                            reject(new Error("Modul renderer 3D tidak ditemukan."));
                        }
                    };
                    script.onerror = (err) => {
                        window.workRace3DLoading = null;
                        script.remove();
                        reject(err || new Error("Gagal memuat renderer 3D."));
                    };
                    document.head.append(script);
                });
            }
            return window.workRace3DLoading;
        }

        function fallback() {
            webglFailed = true;
            renderer?.destroy();
            renderer = null;
            setView();
        }

        function setView() {
            if (!root.isConnected) return;
            const wants3D = camera !== "2d" && !webglFailed;
            if (wants3D && !renderer && !mounting && track.clientWidth) {
                mounting = true;
                loadRenderer().then((module) => {
                    if (!root.isConnected || camera === "2d") return;
                    renderer = module?.mount(webglCanvas, {onFailure: fallback});
                    if (!renderer) webglFailed = true;
                }).catch(fallback).finally(() => {
                    mounting = false;
                    setView();
                });
            }
            const show3D = wants3D && Boolean(renderer);
            webglCanvas.hidden = !show3D;
            canvas.hidden = show3D;
            track.dataset.view = show3D ? "3d" : "2d";
            flatButton.setAttribute("aria-pressed", String(!show3D));
            flatButton.disabled = webglFailed;
            sceneLabel.textContent = show3D ? arenaNames[arena] : "Klasik 2D";
            draw();
        }

        function updatePayout() {
            payout.textContent = amount.value
                ? "Hadiah menang · " + coin.format(Number(amount.value) * multiplier) + " Coin (" + multiplier + "×)"
                : "Hadiah menang —";
            if (poolHint) {
                const selected = Number(amount.value);
                const insufficient = Boolean(amount.value)
                    && Array.isArray(readyDenominations)
                    && !readyDenominations.includes(selected);
                poolHint.hidden = !insufficient;
                poolHint.textContent = insufficient
                    ? "Kas arena sedang tidak mencukupi untuk hadiah maksimal. Pilih nominal lebih kecil atau tunggu pengisian kas."
                    : "";
            }
        }

        async function refresh() {
            if (busy || loading || retry) return {skipped: true};
            loading = true;
            const version = requestVersion;
            if (stateAbortController) stateAbortController.abort();
            const ac = new AbortController();
            stateAbortController = ac;
            try {
                const state = await request("/state", undefined, {signal: ac.signal});
                if (busy || version !== requestVersion || !root.isConnected) return {aborted: true};
                csrf = state.csrf;
                multiplier = state.payout_multiplier;
                readyDenominations = Array.isArray(state.pool_ready_denominations)
                    ? state.pool_ready_denominations
                    : null;
                const existing = Array.from(amount.options, (option) => Number(option.value));
                if (existing.join(",") !== state.denominations.join(",")) {
                    const selected = Number(amount.value);
                    amount.replaceChildren(...state.denominations.map((n) => new Option(coin.format(n) + " Coin", n)));
                    if (state.denominations.includes(selected)) amount.value = String(selected);
                }
                balance.textContent = coin.format(state.balance_coin);
                fields.disabled = false;
                updatePayout();
                return {ok: true};
            } catch (error) {
                if (error?.aborted || error?.name === "AbortError" || busy || version !== requestVersion) {
                    return {aborted: true};
                }
                if (!csrf || error.status === 401 || error.status === 403) {
                    fields.disabled = true;
                    phase("error", "Belum tersedia", error.message);
                }
                return {ok: false, status: error.status};
            } finally {
                if (stateAbortController === ac) stateAbortController = null;
                loading = false;
            }
        }

        function prepare(outcome) {
            race = outcome;
            const first = outcome.finish_order[0].finish_ms;
            runners = new Map(outcome.finish_order.map((lane, rank) => {
                const stop = lane.finish_ms + 320;
                const times = [...milestones, first, lane.finish_ms, stop];
                const distances = [0, ...lane.progress, 1 - rank * 0.044, 1, 1.139 - rank * 0.018];
                if (rank === 0) {
                    times.splice(5, 1);
                    distances.splice(5, 1);
                }
                const slopes = times.slice(1).map((time, i) => (distances[i + 1] - distances[i]) / (time - times[i]));
                const tangents = [0, ...slopes.slice(1).map((slope, i) => {
                    const previous = slopes[i];
                    return 2 * slope * previous / (slope + previous);
                }), 0];
                return [lane.color, {times, distances, tangents, finish: lane.finish_ms}];
            }));
        }

        function progress(runner, t) {
            if (!runner || t <= 0) return 0;
            const {times, distances, tangents} = runner;
            const end = times.findIndex((time) => t < time);
            if (end < 0) return distances.at(-1);
            const start = end - 1;
            const duration = times[end] - times[start];
            const u = (t - times[start]) / duration;
            const blend = u * u * (3 - 2 * u);
            return distances[start] * (1 - blend) + distances[end] * blend
                + duration * u * (1 - u) * (tangents[start] * (1 - u) - tangents[end] * u);
        }

        function frameState() {
            const winnerIndex = revealed ? lanes.findIndex((lane) => lane.id === race.winner_color) : -1;
            const first = race?.finish_order[0];
            return {
                arena, camera, elapsed, winnerIndex,
                round: race?.round_id,
                selected: revealed ? race.selected_color : selection.value,
                reduced: reducedMotion.matches,
                ready: root.dataset.phase === "ready",
                photo: first && elapsed >= first.finish_ms
                    ? {age: (elapsed - first.finish_ms) / 1000, index: lanes.findIndex((lane) => lane.id === first.color)}
                    : null,
                lanes: lanes.map((lane) => {
                    const runner = runners.get(lane.id);
                    const position = progress(runner, elapsed);
                    return {...lane, position, speed: (progress(runner, elapsed + 36) - position) * (1000 / 36),
                        finishAge: runner && elapsed >= runner.finish ? (elapsed - runner.finish) / 1000 : -1};
                }),
            };
        }

        function drawFlat(state) {
            const width = track.clientWidth;
            const height = track.clientHeight;
            if (!context || !width || !height) return;
            const dpr = Math.min(2, devicePixelRatio || 1);
            const pixelWidth = Math.round(width * dpr);
            const pixelHeight = Math.round(height * dpr);
            if (canvas.width !== pixelWidth || canvas.height !== pixelHeight) {
                canvas.width = pixelWidth;
                canvas.height = pixelHeight;
            }
            context.setTransform(dpr, 0, 0, dpr, 0, 0);
            const top = 61;
            const bottom = height - 15;
            const laneHeight = (bottom - top) / 6;
            const radius = Math.min(12, laneHeight * 0.24);
            const start = Math.max(47, width * 0.13);
            const line = width * 0.84;
            const travel = line - radius - start;
            const park = (position) => start + travel * position;
            const dark = document.documentElement.dataset.ciTheme === "dark";
            const turf = context.createLinearGradient(0, 0, 0, height);
            turf.addColorStop(0, dark ? "#172f34" : "#38564e");
            turf.addColorStop(1, "#172d2c");
            context.fillStyle = turf;
            context.fillRect(0, 0, width, height);
            context.fillStyle = "#10201e";
            context.fillRect(9, top - 5, width - 18, bottom - top + 10);

            state.lanes.forEach((lane, index) => {
                const y = top + index * laneHeight;
                const center = y + laneHeight / 2;
                const selected = lane.id === state.selected;
                context.fillStyle = index % 2 ? "#81483e" : "#925344";
                context.fillRect(12, y, width - 24, laneHeight);
                for (let mark = 0; mark < 42; mark++) {
                    context.fillStyle = mark % 2 ? "#ffffff10" : "#391a162e";
                    context.fillRect(14 + (mark * 67 + index * 53) % (width - 30), y + 2 + mark * 17 % (laneHeight - 4), 2, 1);
                }
                if (selected || state.winnerIndex === index) {
                    context.fillStyle = state.winnerIndex === index ? "#ffe58063" : lane.color + "49";
                    context.fillRect(start - 12, y + 1, width - start, laneHeight - 2);
                }
                context.fillStyle = "#eddbbd8c";
                context.fillRect(12, y, width - 24, 1);

                context.fillStyle = "#262f34";
                context.fillRect(14, center - 12, 28, 24);
                context.fillStyle = "#657275";
                context.fillRect(14, center - 12, 28, 2);
                context.fillStyle = lane.color;
                context.fillRect(15, center - 9, 4, 18);
                context.fillStyle = "#fff4dc";
                context.font = "700 11px ui-monospace, monospace";
                context.textAlign = "center";
                context.textBaseline = "middle";
                context.fillText(String(index + 1), 30, center + 1);
                context.strokeStyle = "#ffe5ba78";
                context.lineWidth = 1.4;
                const arrow = start + radius + 7;
                for (const shift of [0, 5]) {
                    context.beginPath();
                    context.moveTo(arrow + shift, center - 4);
                    context.lineTo(arrow + shift + 4, center);
                    context.lineTo(arrow + shift, center + 4);
                    context.stroke();
                }
                context.fillStyle = state.ready ? "#ffcb55" : state.elapsed > 0 ? "#8bffc1" : "#516461";
                context.fillRect(14, y + 3, 5, 2);
            });
            context.fillStyle = "#f7e4bfbd";
            context.fillRect(start + radius + 2, top, 2, bottom - top);
            context.fillRect(12, bottom - 1, width - 24, 1);
            for (let y = top, index = 0; y < bottom; y += 5, index++) {
                const size = Math.min(5, bottom - y);
                context.fillStyle = index % 2 ? "#fff2ce" : "#232728";
                context.fillRect(line, y, 5, size);
                context.fillStyle = index % 2 ? "#232728" : "#fff2ce";
                context.fillRect(line + 5, y, 5, size);
            }
            context.strokeStyle = "#ffe9a7";
            context.lineWidth = 2;
            context.beginPath();
            context.moveTo(line + 1, top);
            if (!state.photo) {
                context.lineTo(line + 1, bottom);
            } else if (state.photo.age < 0.45 && !state.reduced) {
                const tear = top + (state.photo.index + 0.5) * laneHeight;
                const drift = state.photo.age * 24;
                context.lineTo(line + drift, tear - 7 - drift);
                context.moveTo(line + drift, tear + 7 + drift);
                context.lineTo(line + 1, bottom);
            }
            context.stroke();

            state.lanes.forEach((lane, index) => {
                const x = park(lane.position);
                const y = top + (index + 0.5) * laneHeight;
                context.beginPath();
                context.ellipse(x + 1, y + radius * 0.73, radius * 1.16, radius * 0.56, 0, 0, Math.PI * 2);
                context.fillStyle = "#23141485";
                context.fill();
                const ball = context.createRadialGradient(x - radius * 0.38, y - radius * 0.45, 0, x, y, radius * 1.12);
                ball.addColorStop(0, "#ffffff");
                ball.addColorStop(0.32, lane.color);
                ball.addColorStop(1, "#101b23");
                context.beginPath();
                context.arc(x, y, radius, 0, Math.PI * 2);
                context.fillStyle = ball;
                context.fill();
                context.strokeStyle = lane.id === state.selected ? "#ffffff" : "#ffffff86";
                context.lineWidth = 1;
                context.stroke();
                if (state.winnerIndex === index) {
                    context.beginPath();
                    context.arc(x, y, radius + 4, 0, Math.PI * 2);
                    context.strokeStyle = "#ffe67a";
                    context.lineWidth = 2;
                    context.stroke();
                }
            });
        }

        function draw() {
            if (!track.clientWidth || !track.clientHeight || document.hidden) return;
            const state = frameState();
            if (renderer && camera !== "2d") {
                const labels = renderer.render(state);
                if (labels) {
                    const width = track.clientWidth;
                    const height = track.clientHeight;
                    for (const [name, [x, y]] of Object.entries(labels)) {
                        const inset = name === "start" ? 26 : 29;
                        const left = Math.max(inset, Math.min(width - inset, x * width / 100));
                        const top = Math.max(36, Math.min(height * 0.82, y * height / 100));
                        const anchor = name === "start" ? 0.15 : 0.85;
                        track.style.setProperty("--race-" + name + "-x", (left - width * anchor).toFixed(1) + "px");
                        track.style.setProperty("--race-" + name + "-y", (top - 39).toFixed(1) + "px");
                    }
                    return;
                }
                if (renderer) return;
            }
            drawFlat(state);
        }

        function colorBadge(node, id, suffix = "") {
            const swatch = document.createElement("i");
            swatch.dataset.lane = id;
            node.replaceChildren(swatch, laneById.get(id).name + suffix);
        }

        function clearResult() {
            cancelAnimationFrame(raceFrame);
            raceFrame = 0;
            cancelAnimationFrame(prizeFrame);
            prizeFrame = 0;
            revealed = false;
            banner.hidden = true;
            confetti.replaceChildren();
            flashEffect?.cancel();
            delete track.dataset.flash;
            podiumRows.forEach((row) => {
                delete row.dataset.place;
                delete row.dataset.pick;
                row.querySelector("[data-race-place]").textContent = "—";
                row.querySelector("i").removeAttribute("data-lane");
                row.querySelector("small").textContent = "";
            });
        }

        function celebrate(color) {
            if (reducedMotion.matches) return;
            const spread = track.clientWidth * 0.46;
            const colors = [color, "#ffe492", "#fff5db", "#ff927e", "#76dcff", "#b7f783", "#dda9ff"];
            for (let index = 0; index < 64; index++) {
                const piece = document.createElement("i");
                const theta = index * 2.39996;
                const radius = spread * (0.33 + ((index * 47) % 67) / 100);
                const x = Math.cos(theta) * radius;
                const arc = Math.sin(theta) * Math.min(radius, 155) * 0.72 - 34;
                const spin = index * 97 % 720 - 360;
                piece.style.backgroundColor = colors[index % colors.length];
                confetti.append(piece);
                const burst = piece.animate?.([
                    {opacity: 0, transform: "translate(0, 0) rotate(0deg) scale(0.35)"},
                    {opacity: 1, offset: 0.14},
                    {opacity: 0.96, offset: 0.48,
                        transform: `translate(${x * 0.78}px, ${arc}px) rotate(${spin * 0.55}deg)`},
                    {opacity: 0.86, offset: 0.75},
                    {opacity: 0, transform: `translate(${x}px, ${arc + 108}px) rotate(${spin}deg)`},
                ], {delay: (index % 8) * 23, duration: 1550 + (index % 9) * 65, easing: "cubic-bezier(.22,.56,.36,1)"});
                if (burst) burst.onfinish = () => piece.remove();
                else piece.remove();
            }
        }

        function reveal() {
            if (!root.isConnected) return;
            const {won, winner_color: winner, selected_color: pick, bet_coin: bet,
                payout_coin: prize, balance_coin: coins, finish_order: order} = race;
            revealed = true;
            banner.dataset.outcome = won ? "win" : "loss";
            banner.style.setProperty("--race-winner", laneById.get(winner).color);
            banner.querySelector("[data-race-outcome]").textContent = won ? "MENANG!" : "KALAH";
            const prizeNode = banner.querySelector("[data-race-prize]");
            prizeNode.hidden = !won;
            const formatPrize = (value) => "+" + coin.format(value) + " Coin (" + (prize / bet) + "×)";
            const rank = order.findIndex((lane) => lane.color === pick) + 1;
            colorBadge(banner.querySelector("[data-race-winner]"), winner, " (#1)");
            colorBadge(banner.querySelector("[data-race-pick]"), pick, " (#" + rank + ")");
            const cost = "Biaya " + coin.format(bet) + " Coin";
            const newBalance = "Saldo " + coin.format(coins) + " Coin";
            banner.querySelector("[data-race-cost]").textContent = cost;
            banner.querySelector("[data-race-new-balance]").textContent = newBalance;
            balance.textContent = coin.format(coins);
            order.forEach(({color}, index) => {
                const row = podiumRows[index];
                row.dataset.place = String(index + 1);
                if (color === pick) row.dataset.pick = "";
                row.querySelector("i").dataset.lane = color;
                row.querySelector("[data-race-place]").textContent = laneById.get(color).name;
                row.querySelector("small").textContent = index === 0
                    ? (color === pick ? "Juara · Pilihanmu" : "Juara") : color === pick ? "Pilihanmu" : "";
            });
            detail.textContent = "Keenam bola telah finis.";
            phase("finished", "Finis");
            announcement.textContent = [won ? "Menang! " + formatPrize(prize) : "Kalah.",
                "Pemenang " + laneById.get(winner).name + ".", "Pilihanmu " + laneById.get(pick).name + " di posisi " + rank + ".",
                cost + ".", newBalance + "."].join(" ");
            banner.hidden = false;
            draw();
            if (won) {
                celebrate(laneById.get(winner).color);
                prizeNode.textContent = formatPrize(reducedMotion.matches ? prize : 0);
                if (!reducedMotion.matches) {
                    const began = performance.now();
                    const count = (now) => {
                        if (!root.isConnected) return;
                        const part = reducedMotion.matches ? 1 : Math.min(1, (now - began) / 640);
                        prizeNode.textContent = formatPrize(Math.round(prize * (1 - (1 - part) ** 3)));
                        if (part < 1) prizeFrame = requestAnimationFrame(count);
                    };
                    prizeFrame = requestAnimationFrame(count);
                }
            }
            trigger("click", {});
        }

        function animate() {
            if (raceFrame) {
                cancelAnimationFrame(raceFrame);
                raceFrame = 0;
            }
            const duration = race.finish_order.at(-1).finish_ms + 320;
            const first = race.finish_order[0].finish_ms;
            const hold = 480;
            const shorten = reducedMotion.matches;
            phase("ready", "Siap", "Balapan dimulai.");
            draw();
            let previous = performance.now();
            let clock = 0;
            return new Promise((done) => {
                function frame(now) {
                    if (!root.isConnected) {
                        raceFrame = 0;
                        done();
                        return;
                    }
                    if (!resetClock) clock += Math.min(50, Math.max(0, now - previous));
                    resetClock = false;
                    previous = now;
                    const compact = shorten || reducedMotion.matches;
                    let next = compact ? duration * Math.min(1, Math.max(0, (clock - 160) / 560))
                        : Math.max(0, Math.min(clock - hold, duration));
                    if (next > 0 && elapsed === 0) phase("running", "Jalan!");
                    if (next > 800 && elapsed <= 800) phase("running", "Balapan");
                    if (!compact && next >= first && elapsed < first) {
                        // Render the first crossing even after a dropped frame.
                        clock = hold + first;
                        next = first;
                        track.dataset.flash = "";
                        flashEffect = flash.animate?.([{opacity: 0.84}, {opacity: 0}], {duration: 390, easing: "ease-out"});
                    }
                    if (next >= first + 390 || compact) delete track.dataset.flash;
                    elapsed = next;
                    draw();
                    if (elapsed < duration) {
                        raceFrame = requestAnimationFrame(frame);
                    } else {
                        raceFrame = 0;
                        done();
                    }
                }
                raceFrame = requestAnimationFrame(frame);
            });
        }

        form.addEventListener("change", () => {
            updatePayout();
            draw();
        });
        arenaSelect.addEventListener("change", () => {
            arena = arenaSelect.value;
            savePreference(arenaKey, arena);
            setView();
        });
        function chooseCamera(value) {
            camera = value;
            savePreference(cameraKey, camera);
            setView();
        }
        cameraSelect.addEventListener("change", () => chooseCamera(cameraSelect.value));
        flatButton.addEventListener("click", () => chooseCamera(camera === "2d" ? cameraSelect.value : "2d"));

        form.addEventListener("submit", async (event) => {
            event.preventDefault();
            if (busy || fields.disabled || !amount.value) return;
            const start = form.querySelector("button");
            const play = retry || {
                color: selection.value,
                amount: Number(amount.value),
                request_id: Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) =>
                    byte.toString(16).padStart(2, "0")).join(""),
            };
            busy = true;
            requestVersion++;
            if (stateAbortController) {
                stateAbortController.abort();
                stateAbortController = null;
            }
            fields.disabled = true;
            retry = null;
            start.textContent = "Mulai Balapan";
            const headerStats = document.getElementById("cw-worker-stats");
            if (headerStats) {
                headerStats.style.setProperty("--race-held-balance", JSON.stringify(balance.textContent + " Coin"));
                headerStats.setAttribute("data-race-running", "");
            }
            clearResult();
            race = null;
            runners.clear();
            elapsed = 0;
            phase("preparing", "Menyiapkan", "Menyiapkan balapan…");
            draw();
            try {
                prepare(await request("/start", play));
                await animate();
                reveal();
            } catch (error) {
                if (!error.status || error.status >= 500) {
                    retry = play;
                    start.textContent = "Coba Lagi";
                    phase("error", "Koneksi terputus", "Coba lagi untuk melanjutkan ronde yang sama.");
                } else {
                    phase("error", "Balapan ditolak", error.message);
                }
            } finally {
                if (headerStats) {
                    headerStats.removeAttribute("data-race-running");
                    headerStats.style.removeProperty("--race-held-balance");
                }
                busy = false;
                fields.disabled = false;
                for (const control of [...selection, amount]) control.disabled = Boolean(retry);
                if (!retry && root.isConnected) refresh();
            }
        });

        const resize = new ResizeObserver(setView);
        resize.observe(track);
        const visibility = () => {
            resetClock = true;
            if (!document.hidden) draw();
        };
        document.addEventListener("visibilitychange", visibility);
        refreshWhileVisible(refresh, () => {
            requestVersion++;
            if (stateAbortController) {
                stateAbortController.abort();
                stateAbortController = null;
            }
            resize.disconnect();
            document.removeEventListener("visibilitychange", visibility);
            cancelAnimationFrame(raceFrame);
            raceFrame = 0;
            cancelAnimationFrame(prizeFrame);
            prizeFrame = 0;
            renderer?.destroy();
        }, () => busy || Boolean(retry));
        setView();
    }

    function mountAdmin() {
        const list = root.querySelector(".cw-race-options");
        const indicator = root.querySelector(".cw-race-mode");
        const activeMode = root.querySelector("[data-race-mode]");
        const status = root.querySelector(".cw-race-admin-status");
        const poolBalance = root.querySelector("[data-race-pool-balance]");
        const mainPoolBalance = root.querySelector("[data-race-main-pool-balance]");
        const poolSummary = root.querySelector("[data-race-pool-summary]");
        const poolWarning = root.querySelector("[data-race-pool-warning]");
        const poolStatus = root.querySelector("[data-race-pool-status]");
        const poolForms = Array.from(root.querySelectorAll("[data-race-pool-form]"));
        const {mode, winner, multiplier, new_amount: amount} = form.elements;
        const add = form.querySelector("[data-race-add]");
        let committed = null;
        let options = [];
        let dirty = false;
        let pending = false;
        let poolBusy = false;
        let adminGen = 0;
        let adminAbortController = null;

        function bumpAdminGen() {
            adminGen += 1;
            if (adminAbortController) {
                adminAbortController.abort();
                adminAbortController = null;
            }
            return adminGen;
        }

        function setPoolFormsDisabled(disabled) {
            poolForms.forEach((poolForm) => {
                Array.from(poolForm.elements).forEach((el) => { el.disabled = disabled; });
            });
        }

        function renderPool(state) {
            if (poolBalance && typeof state.race_pool_balance === "number") {
                poolBalance.textContent = `${coin.format(state.race_pool_balance)} Coin`;
            }
            if (mainPoolBalance) {
                mainPoolBalance.textContent = typeof state.main_pool_balance === "number"
                    ? `${coin.format(state.main_pool_balance)} Coin`
                    : "Tidak tersedia";
            }
            if (poolSummary && state.pool_stats) {
                const st = state.pool_stats;
                const net = st.net_round_coin;
                const netText = `${net >= 0 ? "+" : ""}${coin.format(net)}`;
                poolSummary.textContent = `Masuk ${coin.format(st.total_bet_in_coin)} · Keluar ${coin.format(st.total_payout_out_coin)} · Bersih ${netText} Coin`;
            }
            if (poolWarning) {
                const low = Boolean(state.pool_low);
                poolWarning.hidden = !low;
                poolWarning.textContent = low
                    ? `Perhatian: saldo kas (${coin.format(state.race_pool_balance)} Coin) kurang dari hadiah maksimal aktif (${coin.format(state.max_active_denomination)} × ${state.payout_multiplier} = ${coin.format(state.max_active_payout)} Coin).`
                    : "";
            }
        }

        function setPoolStatus(message, kind = "") {
            if (!poolStatus) return;
            poolStatus.textContent = message;
            if (kind) poolStatus.dataset.kind = kind;
            else delete poolStatus.dataset.kind;
        }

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
            renderPool(state);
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
            if (busy || poolBusy) return {skipped: true};
            if (!reset && pending) return {skipped: true};
            if (reset) bumpAdminGen();
            pending = true;
            const reqGen = adminGen;
            if (adminAbortController) adminAbortController.abort();
            const ac = new AbortController();
            adminAbortController = ac;
            try {
                const state = await request("/admin/config", undefined, {signal: ac.signal});
                if (busy || poolBusy || reqGen !== adminGen) return {aborted: true};
                if (
                    !reset &&
                    committed &&
                    typeof state.revision === "number" &&
                    typeof committed.revision === "number" &&
                    state.revision < committed.revision
                ) {
                    return {aborted: true};
                }
                csrf = state.csrf;
                if (reset) {
                    dirty = false;
                    committed = null;
                    status.textContent = "Pengaturan aktif dimuat ulang.";
                }
                apply(state);
                fields.disabled = false;
                return {ok: true};
            } catch (error) {
                if (error?.aborted || error?.name === "AbortError" || reqGen !== adminGen) {
                    return {aborted: true};
                }
                status.textContent = error.message;
                return {ok: false, status: error.status};
            } finally {
                if (adminAbortController === ac) adminAbortController = null;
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
        poolForms.forEach((poolForm) => {
            poolForm.addEventListener("submit", async (event) => {
                event.preventDefault();
                if (poolBusy || !csrf) return;
                const action = poolForm.dataset.racePoolForm;
                const input = poolForm.elements.amount;
                const value = input.valueAsNumber;
                if (!Number.isInteger(value) || value < 1) {
                    setPoolStatus("Masukkan nominal bilangan bulat positif.", "error");
                    return;
                }
                const endpoint = action === "top_up" ? "/admin/pool/topup" : "/admin/pool/withdraw";
                const verb = action === "top_up" ? "Top-Up" : "Penarikan";
                bumpAdminGen();
                poolBusy = true;
                setPoolFormsDisabled(true);
                try {
                    const result = await request(endpoint, {amount: value});
                    renderPool(result);
                    input.value = "";
                    setPoolStatus(`${verb} ${coin.format(value)} Coin berhasil. Kas Balap Warna: ${coin.format(result.race_pool_balance)} Coin.`, "success");
                } catch (error) {
                    setPoolStatus(error.message, "error");
                } finally {
                    setPoolFormsDisabled(false);
                    poolBusy = false;
                }
            });
        });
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
            bumpAdminGen();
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
        refreshWhileVisible(
            refresh,
            () => {
                bumpAdminGen();
            },
            () => busy || poolBusy
        );
    }

    if (root.dataset.raceView === "worker") mountWorker();
    else mountAdmin();
})();

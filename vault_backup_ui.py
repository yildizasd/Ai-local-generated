"""Browser UI for the mounted Vault backup endpoints."""

BACKUP_HTML = """
<div class="cv-backup-grid">
  <form class="ci-card" data-export method="dialog" autocomplete="off">
    <h3>Export Backup</h3>
    <p>Simpan file terenkripsi <code>.cvault</code> di tempat aman. Password Backup tidak dapat direset.</p>
    <label>Master Password <small>(opsional dengan sesi aktif)</small>
      <span class="cv-backup-input"><input name="master" type="password" autocomplete="current-password"></span>
    </label>
    <label>Password Backup
      <span class="cv-backup-input"><input name="password" type="password" autocomplete="new-password" required></span>
    </label>
    <label>Konfirmasi Password Backup
      <span class="cv-backup-input"><input name="confirm" type="password" autocomplete="new-password" required></span>
    </label>
    <button type="submit" class="cv-backup-primary">Unduh Backup Terenkripsi</button>
    <p data-feedback role="status"></p>
  </form>

  <form class="ci-card" data-restore method="dialog" autocomplete="off">
    <h3>Restore Backup</h3>
    <label class="cv-backup-upload">Pilih file <code>.cvault</code>
      <input name="archive" type="file" accept=".cvault" aria-describedby="cv-backup-limit" required>
      <small id="cv-backup-limit">Ukuran maksimum 32 MiB.</small>
    </label>
    <label>Password Backup
      <span class="cv-backup-input"><input name="password" type="password" autocomplete="off" required></span>
    </label>
    <div class="cv-backup-actions">
      <button type="submit" class="cv-backup-primary">Validasi File</button>
      <button type="button" data-open-restore disabled>Pulihkan Data</button>
    </div>
    <p data-feedback role="status"></p>
    <div class="cv-backup-summary" data-summary hidden>
      <h4>Ringkasan Validasi</h4>
      <dl>
        <div><dt>Tanggal dibuat</dt><dd data-date></dd></div>
        <div><dt>Entri unik</dt><dd data-count></dd></div>
        <div><dt>Status</dt><dd>Valid</dd></div>
      </dl>
    </div>
  </form>
</div>

<dialog class="cv-backup-dialog" aria-labelledby="cv-backup-confirm-title" aria-describedby="cv-backup-warning">
  <h3 id="cv-backup-confirm-title">Konfirmasi Pulihkan Data</h3>
  <p id="cv-backup-warning">Restore akan mengganti kredensial, catatan, staging inbox, serta slot Master Password dan Recovery Key dengan isi backup. Semua sesi Vault aktif akan diputus. Setelah restore, masuk kembali dengan Master Password yang berlaku saat backup dibuat.</p>
  <div class="cv-backup-actions">
    <button type="button" data-cancel autofocus>Batal</button>
    <button type="button" class="cv-backup-danger" data-confirm>Pulihkan Sekarang</button>
  </div>
  <p data-feedback role="status"></p>
</dialog>
"""

BACKUP_CSS = """
#cv-backup .cv-backup-grid {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    align-items: start;
    gap: 16px;
}
#cv-backup form { display: grid; gap: 12px; min-width: 0; margin: 0; }
#cv-backup h3, #cv-backup h4, #cv-backup p, #cv-backup dl { margin: 0; }
#cv-backup p, #cv-backup small, #cv-backup dt { color: var(--ci-text-muted); }
#cv-backup label { display: grid; gap: 5px; color: var(--ci-text-heading); }
#cv-backup input { width: 100%; min-width: 0; box-sizing: border-box; color: var(--ci-text-heading); }
#cv-backup .cv-backup-input { display: block; }
#cv-backup .cv-backup-input input, #cv-backup .cv-backup-upload, #cv-backup .cv-backup-summary {
    padding: 9px 12px;
    border: 1px solid var(--border-color-primary);
    border-radius: 8px;
    background: var(--input-background-fill);
}
#cv-backup .cv-backup-upload { border-style: dashed; overflow-wrap: anywhere; }
#cv-backup .cv-backup-summary dl { display: flex; flex-wrap: wrap; gap: 8px 22px; margin-top: 6px; }
#cv-backup dd { margin: 0; font-weight: 600; color: var(--ci-text-heading); }
#cv-backup .cv-backup-actions { display: flex; flex-wrap: wrap; gap: 8px; }
#cv-backup button:not(.ci-pw-toggle) {
    padding: 8px 14px;
    border: 1px solid var(--border-color-primary);
    border-radius: 8px;
    background: var(--button-secondary-background-fill);
    color: var(--button-secondary-text-color);
    font-weight: 600;
    cursor: pointer;
}
#cv-backup button.cv-backup-primary {
    background: var(--button-primary-background-fill);
    color: var(--button-primary-text-color);
}
#cv-backup button.cv-backup-danger { background: #a5233b; color: #fff; border-color: #a5233b; }
#cv-backup button:disabled { opacity: .55; cursor: default; }
#cv-backup [data-feedback]:empty { display: none; }
#cv-backup [data-feedback][data-error] { color: var(--error-text-color, #d25870); }
#cv-backup .cv-backup-dialog {
    position: fixed;
    inset: 0;
    margin: auto;
    box-sizing: border-box;
    width: min(460px, calc(100% - 32px));
    max-height: calc(100dvh - 32px);
    overflow: auto;
    padding: 22px;
    border: 1px solid var(--border-color-primary);
    border-radius: 14px;
    background: var(--background-fill-primary);
    color: var(--ci-text-heading);
}
#cv-backup .cv-backup-dialog[open] { display: grid; gap: 14px; }
#cv-backup .cv-backup-dialog::backdrop { background: rgba(7, 10, 20, .68); }
@media (max-width: 760px) {
    #cv-backup .cv-backup-grid { grid-template-columns: minmax(0, 1fr); }
}
"""

BACKUP_JS = r"""
const exportForm = element.querySelector("[data-export]");
const restoreForm = element.querySelector("[data-restore]");
const dialog = element.querySelector("dialog");
const summary = restoreForm.querySelector("[data-summary]");
const openRestore = restoreForm.querySelector("[data-open-restore]");
const exportButton = exportForm.querySelector('[type="submit"]');
const previewButton = restoreForm.querySelector('[type="submit"]');
const cancelRestore = dialog.querySelector("[data-cancel]");
const confirmRestore = dialog.querySelector("[data-confirm]");
const archiveInput = restoreForm.elements.archive;
const restorePassword = restoreForm.elements.password;
const maxArchiveSize = 32 * 1024 * 1024;
let busy = false;
let validated = null;

function feedback(scope, message, error = false) {
    const status = scope.querySelector("[data-feedback]");
    status.textContent = message;
    status.toggleAttribute("data-error", error);
}

function updateControls() {
    for (const field of element.querySelectorAll("input, button")) {
        field.disabled = busy || !props.value;
    }
    openRestore.disabled ||= !hasPreview();
}

function hasPreview() {
    return validated && validated.file === archiveInput.files[0] && validated.password === restorePassword.value;
}

function invalidate() {
    validated = null;
    summary.hidden = true;
    feedback(restoreForm, "");
    updateControls();
}

function clearPasswords(form) {
    for (const field of form.querySelectorAll(".cv-backup-input input")) {
        field.value = "";
        if (field.type === "text") {
            const toggle = field.parentElement.querySelector(".ci-pw-toggle");
            if (toggle) {
                const disabled = toggle.disabled;
                toggle.disabled = false;
                toggle.click();
                toggle.disabled = disabled;
            } else {
                field.type = "password";
            }
        }
    }
}

function backToLogin() {
    clearPasswords(exportForm);
    clearPasswords(restoreForm);
    archiveInput.value = "";
    window.location.replace("/vault/");
}

function setBusy(scope, button, pending, label) {
    busy = pending;
    scope.setAttribute("aria-busy", String(pending));
    button.textContent = label;
    updateControls();
}

const archiveSizeMessage = "Ukuran file melebihi batas maksimal 32 MiB.";

function checkFile(file) {
    if (file && file.size > maxArchiveSize) return archiveSizeMessage;
    if (!file || !file.name.toLowerCase().endsWith(".cvault") || !file.size) {
        return "Pilih file backup .cvault yang valid.";
    }
    return "";
}

async function send(path, body, headers = {}) {
    return fetch("/vault/api/backup/" + path, {
        method: "POST", body, headers, cache: "no-store", mode: "same-origin",
    });
}

function showError(scope, response, fallback) {
    if (response.status === 413) return feedback(scope, archiveSizeMessage, true);
    if (response.status === 429) {
        const seconds = Number(response.headers.get("Retry-After"));
        const retry = Number.isSafeInteger(seconds) && seconds > 0
            ? `Coba lagi dalam ${seconds} detik.`
            : "Coba lagi dalam beberapa saat.";
        return feedback(scope, "Terlalu banyak percobaan gagal. " + retry, true);
    }
    feedback(scope, fallback, true);
}

function uploadBody() {
    const body = new FormData();
    body.set("file", archiveInput.files[0]);
    body.set("backup_password", restorePassword.value);
    return body;
}

exportForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (busy || !props.value) return;
    const { master, password, confirm } = exportForm.elements;
    if (password.value !== confirm.value) {
        feedback(exportForm, "Konfirmasi Password Backup belum cocok.", true);
        confirm.focus();
        return;
    }
    const headers = { "Content-Type": "application/json" };
    const body = { backup_password: password.value };
    if (master.value) body.master_password = master.value;
    else headers["X-Vault-Token"] = props.value;
    feedback(exportForm, "");
    setBusy(exportForm, exportButton, true, "Menyiapkan backup...");
    try {
        const response = await send("export", JSON.stringify(body), headers);
        if (response.status === 401) {
            if (!body.master_password) return backToLogin();
            return feedback(exportForm, "Master Password tidak dapat diverifikasi.", true);
        }
        if (!response.ok) return showError(exportForm, response, "Backup belum dapat diunduh. Coba lagi.");
        const url = URL.createObjectURL(await response.blob());
        const link = document.createElement("a");
        link.href = url;
        link.download = "celeste-vault.cvault";
        element.append(link);
        link.click();
        link.remove();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
        feedback(exportForm, "Backup terenkripsi siap diunduh.");
    } catch {
        feedback(exportForm, "Backup belum dapat diunduh. Coba lagi.", true);
    } finally {
        clearPasswords(exportForm);
        setBusy(exportForm, exportButton, false, "Unduh Backup Terenkripsi");
    }
});

archiveInput.addEventListener("change", () => {
    invalidate();
    if (archiveInput.files.length) {
        const error = checkFile(archiveInput.files[0]);
        if (error) feedback(restoreForm, error, true);
    }
});
restorePassword.addEventListener("input", invalidate);

restoreForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (busy || !props.value) return;
    invalidate();
    const error = checkFile(archiveInput.files[0]);
    if (error) return feedback(restoreForm, error, true);
    const body = uploadBody();
    setBusy(restoreForm, previewButton, true, "Memvalidasi...");
    try {
        const response = await send("restore/preview", body);
        if (!response.ok) {
            const message = response.status === 400
                ? "File backup atau password tidak dapat divalidasi. Periksa kembali keduanya."
                : "Validasi belum dapat dilakukan. Coba lagi.";
            return showError(restoreForm, response, message);
        }
        const result = await response.json();
        const date = new Date(result.created_at);
        if (result.valid !== true || !Number.isSafeInteger(result.entry_count)
            || result.entry_count < 0 || Number.isNaN(date.getTime())) throw new Error();
        summary.querySelector("[data-date]").textContent = date.toLocaleString("id-ID");
        summary.querySelector("[data-count]").textContent = result.entry_count.toLocaleString("id-ID");
        summary.hidden = false;
        validated = { file: archiveInput.files[0], password: restorePassword.value };
    } catch {
        feedback(restoreForm, "Validasi belum dapat dilakukan. Coba lagi.", true);
    } finally {
        setBusy(restoreForm, previewButton, false, "Validasi File");
    }
});

openRestore.addEventListener("click", () => {
    if (busy || !hasPreview() || !props.value) return;
    feedback(dialog, "");
    dialog.showModal();
});
cancelRestore.addEventListener("click", () => dialog.close());
dialog.addEventListener("cancel", (event) => {
    if (busy) event.preventDefault();
});
confirmRestore.addEventListener("click", async () => {
    if (busy || !hasPreview() || !props.value) return;
    const error = checkFile(archiveInput.files[0]);
    if (error) return feedback(dialog, error, true);
    const body = uploadBody();
    feedback(dialog, "");
    setBusy(dialog, confirmRestore, true, "Memulihkan...");
    try {
        const response = await send("restore/execute", body, {
            "X-Vault-Token": props.value,
            "X-Vault-Confirm-Restore": "true",
        });
        if (response.ok || response.status === 401) return backToLogin();
        showError(dialog, response, "Pemulihan belum dapat dikonfirmasi. Periksa status Vault sebelum mencoba lagi.");
    } catch {
        feedback(dialog, "Koneksi terputus. Periksa status Vault sebelum mencoba lagi.", true);
    } finally {
        setBusy(dialog, confirmRestore, false, "Pulihkan Sekarang");
    }
});

watch("value", () => {
    clearPasswords(exportForm);
    clearPasswords(restoreForm);
    archiveInput.value = "";
    feedback(exportForm, "");
    if (dialog.open) dialog.close();
    invalidate();
});
updateControls();
"""

# CelesteImperia — SYSTEM_MAP.md

> Peta ringkas arsitektur & aturan proyek untuk orientasi cepat di percakapan baru.
> Entrypoint: `python main.py` (FastAPI + Uvicorn + Gradio 6, port `7860`, data di `D:\CelesteImperia\data\`).

---

## 1. Ringkasan Modul (1 Baris / Modul)

| Route | Entrypoint & Backend | Fungsi Utama |
| :--- | :--- | :--- |
| **`/app`** | `ui.py`, `generator.py`, `auth.py`, `credit_system.py`, `billing.py`, `discount_engine.py`, `settings_store.py` | AI Image Studio (CPU), autentikasi, kredit 2 kantong (`daily`/`bonus`), checkout langganan & panel admin `/app`. |
| **`/bank`** | `bank_portal.py`, `bank_service.py`, `bank_tier_engine.py`, `bank_benefits_engine.py`, `bank_premium_features.py`, `bank_priority_features.py`, `bank_admin_features.py` | Celeste Bank (simulasi Rp, kartu debit virtual `9999...`, transfer P2P, OTP inbox, tier nasabah, kas/admin bank). |
| **`/work`** | `work_portal.py`, `work_service.py`, `shop_service.py` | Celeste Work Hub (portal kerja, login via kartu debit virtual `9999...`/`MM/YY`/`CVV`, mini-game slot, admin work hub). |
| **`/vault`** | `vault.py`, `dev_vault.py` | Celeste Personal Credential Vault (*localhost-only zero-knowledge* dual-slot envelope encryption + sesi & audit log). |

---

## 2. Peta File & Folder Penting

| Area | File Utama (`D:\CelesteImperia\Main_Python\`) | File Data (`D:\CelesteImperia\data\`) |
| :--- | :--- | :--- |
| **Server & Konfigurasi** | `main.py` (routing + middleware `/vault` + `blocked_paths=[DATA_FOLDER]`), `config.py` (`USERS_FOLDER`), `settings_store.py`, `numeric_input.py` (validasi angka/bulat ketat), `ui_theme.py` | `app_settings.json` |
| **Halaman Admin `/app`** | `ui.py` (tab Panel Admin), `settings_store.py`, `billing.py` (invoice read-only) | `users.json`, `credit_ledger.json`, `app_billing.json` |
| **Halaman Admin `/bank`** | `bank_portal.py`, `bank_admin_features.py` (5 tab: ringkasan, transaksi/kas, `Audit Transaksi`, `Override Tier`, `Pengaturan Tier`) | `bank_users.json`, `bank_ledger.json` (`treasury.totals_by_type`, `transfer_log`, `payments`, `tier_config`, `admin_audit_log`) |
| **Halaman Admin `/work`** | `work_portal.py` (Tab `Admin Work Hub`), `work_service.py` | `work_users.json`, `work_profiles.json`, `work_sessions.json`; config sumber `work_economy_v2.json` |
| **Customer Tier Engine** | `bank_tier_engine.py` (murni, deterministik `as_of`, avg saldo 30 hari, grace period, override manual, `DEFAULT_TIER_CONFIG`) | Disimpan di ledger `bank_service.py` (`tier_state`, `tier_config`) |
| **Tier Benefits Engine** | `bank_benefits_engine.py` (kuota transfer gratis, cashback, tipe kartu, feature flags, idempotensi `applied_benefits`) | `account["benefit_usage"]` |
| **Fitur Tier Lanjutan** | `bank_premium_features.py` (Analytics, Savings Goals, Statement export), `bank_priority_features.py` (Wealth, Multi-Currency FX, Investment Sim, Advisor, Reports) | `fx_transactions`, `STATEMENT_EXPORT_DIR` |
| **Sistem Diskon `/app`** | `discount_engine.py` (murni: 4 slot `pro_7d`/`pro_30d`/`ultra_7d`/`ultra_30d`, `pro_all`/`ultra_all`, `percent`/`fixed`, jadwal ISO inklusif, clamp `>= Rp 0`) | Disimpan via `settings_store.py` |
| **Sesi & Audit Log** | `auth.py` (sesi `/app`), `session_expiry.py` (TTL absolut 30 hari), `bank_service.py` (`admin_audit_log`, `get_admin_transaction_audit`), `dev_vault.py` (`list_active_sessions`, `revoke_*`, `list_vault_audit_logs`) | `sessions.json`, `bank_sessions.json`, `work_sessions.json`, `dev_vault_audit.jsonl` (append-only) |
| **Personal Vault** | `vault.py` (UI `/vault/` atau standalone `127.0.0.1:7861`, termasuk modal Hapus Permanen Akun), `dev_vault.py` (crypto stdlib murni + X25519 staging inbox + `fetch_credential_password_for_action` + `preview_permanent_account_deletion` / `execute_permanent_account_deletion`), `file_lock.py` (OS-level `.lock` & tulis atomik), `main.py` (`POST /vault/api/account-deletion/preview` & `/execute`) | `dev_vault.enc.json`, `dev_vault_inbox.enc.json`, `dev_vault_inbox.pub.json` (public key X25519; private key terenkripsi di `dev_vault.enc.json`) |
| **Asset Pendukung** | `gfpgan/weights/` (model restore wajah), `wildcards/*.txt`, `prompt_parser.py`, `model_loader.py`, `face_restore.py`, `history.py`, `recipe_io.py` | `OUTPUT_FOLDER` & `USERS_FOLDER` di `config.py` |

---

## 3. Aturan Bisnis & Keamanan Utama

### A. Sistem Tier Nasabah (`/bank`)
- **3 Tier**: `Regular` (kartu `STANDARD`, default `0` free transfer, `0%` cashback), `Premium` (kartu `PLATINUM`, default `>= Rp 20 jt`, `20` free transfer/bln, `1%` cashback), `Priority` (kartu `INFINITE`, default `> Rp 75 jt`, `100` free transfer/bln, `2%` cashback).
- **Evaluasi & Config**: Rata-rata saldo 30 hari, *downgrade grace period* 30 hari (forward-only, tidak memutus masa tenggang aktif), override manual admin (`lock` 1–365 hr / `until_eval` 30 hr). Sinkronisasi kartu hanya mengubah atribut visual tanpa menyentuh fingerprint login `/work`.
- **Parameter Dinamis (No-Code)**: Diatur lewat Tab `Pengaturan Tier` (forward-only: tidak mengubah transaksi/cashback/reversal historis).

### B. Pemisahan Pajak vs Biaya Admin & Anti Double-Cashback
- **Pajak vs Biaya Admin**: `PAJAK_TRANSFER` dan `BIAYA_TRANSFER` selalu dicatat terpisah. Kuota transfer gratis tier **hanya** membebaskan `BIAYA_TRANSFER` (tampil `Gratis - Kuota Tier` di audit); `PAJAK_TRANSFER` tetap dihitung dari nominal pokok.
- **Anti Double-Cashback & Idempotensi**: Cashback dihitung dari nominal pokok sebelum pajak (`base_amount_rp`) hanya untuk kategori `purchase`, `subscription`, `merchant_payment`. Setiap pemberian/pembalikan cashback dikunci dengan ID unik di `account["benefit_usage"]["applied_benefits"]` (maks `2500` entri) sehingga tidak pernah double-credit atau double-reversal saat refund.

### C. Keamanan `/vault` (*Localhost-Only Zero-Knowledge*)
- **Middleware `main.py`**: `_LocalhostOnlyVaultMiddleware` menggabungkan slash berurutan dan mencocokkan path tanpa membedakan huruf besar-kecil. HTTP/WebSocket ke `/vault` & `/vault/*` dibatasi ke `127.0.0.1`, `::1`, dan `::ffff:127.0.0.1` (`HTTP 403` / WS `1008`).
- **Isolasi Penuh**: `dev_vault.py` tidak mengimpor `auth`, `bank_service`, `billing`, `settings_store`, `credit_system`, `generator`, `ui`, `bank_portal`, atau `main`. Berada di luar otoritas admin modul lain.
- **Kriptografi**: Dual-Slot Envelope Encryption (`SHA256-CTR + HMAC-SHA256` Encrypt-then-MAC) — Slot 1 Master Password & Slot 2 Recovery Key (`CLST-XXXX-XXXX-XXXX-XXXX`, PBKDF2-SHA256 300.000 iterasi). DEK mentah & token sesi hanya di RAM (auto-lock 10 menit, tanpa `localStorage`/`BrowserState`).
- **Tanpa Password di DOM**: Tabel `/vault` tidak menyematkan password maupun `data-cv-pw-b64` di HTML; klik **Lihat/Salin** mengambil password *on-demand* lewat `fetch_credential_password_for_action` yang wajib mencatat `REVEAL_PASSWORD` / `COPY_PASSWORD` ke `dev_vault_audit.jsonl`.
- **Asymmetric Staging Inbox**: Modul `/app`, `/bank`, dan `/work` hanya memegang public key X25519 (`dev_vault_inbox.pub.json`, *write-only* / *sealed-box* ECIES stdlib murni); private key tersimpan terenkripsi di dalam payload `dev_vault.enc.json`. Inbox v1 legacy & `.dev_vault_inbox.key` diserap otomatis lalu dihapus bersih saat brankas dibuka.

- **Backup Vault `.cvault` v1** memakai AES-256-GCM dengan password backup terpisah. Arsip mencakup entri, catatan, staging inbox, dan slot Master Password serta Recovery Key saat ekspor. Timestamp UTC, versi skema, dan checksum SHA-256 ikut dienkripsi. Instal dependensi dengan `python -m pip install -r requirements-vault.txt`.
- **API backup localhost** berada di `/vault/api/backup`. `POST /export` menerima JSON `backup_password` serta `X-Vault-Token` atau `master_password`. `POST /restore/preview` dan `POST /restore/execute` menerima multipart `file` dan `backup_password` dengan batas arsip 32 MiB. Execute memerlukan `X-Vault-Confirm-Restore: true` dan token sesi tujuan jika Vault sudah ada.
- **Rate-limit validasi backup** berlaku bersama untuk preview dan eksekusi dalam satu proses server. Lima kegagalan validasi dalam 60 detik memicu cooldown 60 detik dengan HTTP `429` dan `Retry-After`. Validasi yang berhasil mereset hitungan. Audit mencatat setiap kegagalan validasi dan satu kejadian saat setiap cooldown dimulai. Panel memeriksa batas 32 MiB sebelum mengunggah dan menampilkan sisa cooldown.
- **Restore Vault** mencatat hasil ke `dev_vault_audit.jsonl` bersama ekspor dan preview. Lock Vault lalu inbox melindungi snapshot sementara, commit atomik, dan rollback saat proses terputus. Restore berhasil mencabut sesi Vault lintas proses.

- **Reset darurat** memakai token lokal sekali pakai yang berlaku 10 menit. Dari PowerShell pada mesin server, jalankan perintah berikut, lalu tempel baris konfirmasi yang muncul ke kolom reset. Jalankan hanya saat siap menghapus brankas.

```powershell
$vaultResetToken = [guid]::NewGuid().ToString('N')
Set-Content -LiteralPath 'D:\CelesteImperia\data\.vault-reset-token' -Value $vaultResetToken -Encoding ascii -NoNewline
"RESET BRANKAS $vaultResetToken"
```

### D. Kebijakan Hapus Akun Permanen (*Atomic All-or-Nothing*, Aktif di `/vault`)
- `/bank`: hapus kartu, batalkan intent pending, likuidasi saldo IDR + FX + Investasi ke Kas Admin `/bank`, hapus akun.
- `/work`: arsipkan kepemilikan hasil kerja & audit ke Admin `/work`, hapus profil user.
- `/app`: hapus akun, kredit, pending checkout, & folder gambar user (invoice historis dipertahankan).
- Sesi & `/vault`: putus paksa semua sesi aktif (`/app` disk+RAM, `/bank`, `/work`), hapus kredensial/inbox user di brankas, dan catat `ACCOUNT_PERMANENT_DELETE` ke Audit Log.

- **Pemulihan setelah proses terhenti** memakai jurnal `.dev_vault_account_deletion.json` di direktori data. Jurnal menyimpan snapshot sebelum perubahan file atau staging. Saat server mulai atau Vault diakses kembali, jurnal yang masih dalam tahap persiapan memicu rollback. Jurnal yang sudah di-commit memicu pembersihan staging dan file temporer. Semua tahap memakai urutan lock lintas modul yang sama.

### E. Sinkronisasi Sesi & Integritas Keuangan (Hardening)
- **TTL sesi `/bank` dan `/work`** berlaku 30 hari sejak login untuk nasabah, pekerja, dan admin. Sesi lama dihitung dari `created_at`. Validasi menghapus sesi kedaluwarsa atau bertanggal tidak valid dan membersihkan referensi akun browser bank.
- **Auto-Reload Sesi `/app`**: `auth.py` memantau tanda tangan `(st_mtime_ns, st_size)` file `sessions.json` dan memuat ulang otomatis jika berubah dari luar; `dev_vault.reset_account_password_and_save` ikut mencabut token `/app` di RAM.
- **Anti-Saldo-Minus Refund `/bank`**: `gateway_refund_payment` memvalidasi kecukupan saldo merchant, kas bank (pajak), dan proyeksi saldo pembayar (reversal cashback) sebelum memotong saldo; jika kurang, refund ditahan (`needs_reconciliation=True` + audit `REFUND_RECONCILIATION_REQUIRED`).
- **Transfer P2P `/bank`** memakai satu kunci per konfirmasi Gradio. Kunci dicatat bersama debit, kredit, biaya, dan pajak dalam satu penulisan ledger di bawah lock bank. Deposit dan transfer memvalidasi bilangan bulat positif dengan `numeric_input.py` sebelum mutasi.
- **Anti Double-Charge Checkout `/app`**: `billing.py` menerapkan per-user in-flight guard non-blocking (untuk `initiate_subscription_checkout` & `confirm_subscription_checkout`), `idempotency_key` opsional, dan deduplikasi cepat `3` detik untuk pembelian non-OTP paket identik.
- **Cross-Process File Lock & Atomic Temp File**: `file_lock.py` menyediakan OS-level re-entrant `.lock` (`msvcrt.locking` Windows, `fcntl.flock` POSIX, fallback `O_CREAT|O_EXCL`) dan penulisan atomik ber-sufiks acak (`<path>.<pid>.<hex>.tmp` + retry `os.replace`) di `dev_vault.py`, `bank_service.py`, `work_service.py`, dan `credit_system.py` dengan urutan DAG anti-deadlock: `.bank.lock` → `.work.lock` → `.credit_ledger.lock` → `.dev_vault.lock` → `.dev_vault_inbox.lock`.


### F. Shop Celeste Coin v2 (`/bank` dan `/work`)
- Tab **Shop** di `/work` memakai sesi pekerja aktif. Backend memvalidasi ulang masa berlaku sesi, binding kartu, blokir rekening, dan penangguhan pekerja. Saldo Bank dan Coin serta 10 transaksi terbaru ditampilkan lewat keluaran panel Shop sendiri. `transition_outputs` Tahap 2 tetap terpisah.
- Kurs, biaya, dan minimum dibaca dari `work_economy_v2.json`. Top-up mendebit Rp dalam kelipatan `idr_per_coin` (Rp 1.000) dan mengkredit Coin dengan kurs tersebut. Cashout mendebit minimal `min_cashout_coin` (100 Coin) dan mengkredit Bank dengan `kotor - potongan`. Rumus integer untuk potongan adalah `kotor * cashout_fee_pct // 100` (10% saat ini, dibulatkan ke bawah ke Rupiah utuh jika hasil pembagian tidak habis). Nilai kotor, potongan, dan bersih ditampilkan sebelum konfirmasi.
- Mutasi `SHOP_TOPUP` dan `SHOP_CASHOUT` langsung dicatat di buku besar Bank dan audit Work dengan ID transaksi yang sama. Keduanya berada di luar settlement pembelian dan kategori cashback tier. Shop memvalidasi kecukupan saldo kembali saat konfirmasi.
- Setiap pratinjau membuat satu kunci di `gr.State` untuk konfirmasi yang berlaku lima menit. Konfirmasi terikat pada sesi dan nominal pratinjau. Bank menyimpan tanda terima per rekening sehingga pengulangan konfirmasi yang sudah tercatat hanya mengembalikan hasil lama. Limit per proses adalah 30 permintaan per klien dan 6 konfirmasi baru per rekening per 60 detik. Server mencatat maksimal satu penolakan per kategori per 60 detik.
- Jurnal `.shop_transaction.json` menyimpan snapshot Bank dan Work pada status `pending` sebelum penulisan ledger. Kedua ledger dan jurnal ditulis atomik dengan urutan lock `.bank.lock` lalu `.work.lock`. Setelah kedua ledger tersimpan, status menjadi `committed` dan snapshot dibuang. Jika proses terhenti saat `pending`, akses berikutnya ke ledger Bank, profil Work, atau penghapusan lintas modul di Vault memulihkan kedua snapshot sebelum meneruskan akses, lalu menandai jurnal `rolled_back`. Pemulihan dapat diulang jika proses terhenti lagi saat rollback.

---

### G. PRO Trial dan Checkout (/app)

Harga reguler 7 hari default adalah Rp 190.000 untuk PRO dan Rp 270.000 untuk ULTRA. Konfigurasi lama tanpa blok Trial tetap bisa dibaca. Harga 7 hari yang masih memakai nilai default lama mengikuti default baru. Harga 7 hari khusus tetap berlaku. Harga, promo, dan bonus 30 hari tetap mengikuti konfigurasi reguler.

```json
{
  "trial_offer": {
    "enabled": true,
    "target_plan": "PRO",
    "duration_days": 7,
    "trial_price": 25000,
    "label": "Trial User Baru",
    "stack_with_promo": false
  }
}
```

- Pilihan Trial tampil pada checkout PRO untuk akun yang memenuhi syarat. Riwayat invoice LUNAS, masa aktif berjangka, tier lama yang tercatat kedaluwarsa, dan penanda pembelian akun ikut diperiksa. Logout tidak menghapus riwayat. Trial tidak menerima promo slot reguler seperti `pro_all` dan tidak memberikan bonus paket reguler 30 hari.
- Backend menghitung harga dari konfigurasi server saat checkout. Konfirmasi OTP Trial memeriksa kelayakan, harga, dan durasi lagi. Jika penawaran berubah, pengguna memulai checkout baru. Invoice menyimpan snapshot harga dan durasi transaksi. Perubahan pengaturan berlaku untuk checkout berikutnya.
- Guard dalam proses dan lock file `app_billing.json.checkout.lock` mencakup pengajuan, pembatalan, dan konfirmasi. Checkout langsung dapat memakai kunci idempotensi per akun. Aktivasi Trial menulis tier, masa aktif, `pro_trial_used`, dan `pro_trial_used_at` dalam satu penggantian atomik `users.json`. Penanda `has_paid_subscription` menyimpan riwayat untuk pembelian berikutnya.
- Sebelum debit Trial, `app_billing.json` mencatat `trial_settlements` dengan ID checkout. Invoice yang terbit atau refund yang berhasil melepaskan penanda. Jika proses terputus saat hasil debit belum diketahui, penanda menahan Trial berikutnya. Operator dapat mencocokkan ID checkout dengan transaksi Celeste Bank sebelum rekonsiliasi.
- Admin /app dapat mengubah status, harga, durasi, dan label Trial serta kedua harga reguler 7 hari di **Pengaturan Diskon Trial User Baru**. Backend memeriksa role, memvalidasi angka dengan `parse_whole_number`, dan menyimpan salinan byte konfigurasi lama di `app_settings.json.pre-trial-<waktu-UTC>-<id>.bak` sebelum penggantian atomik. Log server mencatat `APP_TRIAL_SETTINGS_UPDATED` beserta nama admin dan snapshot.
- Jalur penghapusan akun di Vault mengambil lock checkout sebelum lock Bank dan Work. Lock `users.json.lock` juga digunakan saat reset password /app untuk melindungi pembaruan akun.

---

## 4. Status Proyek Saat Ini

### Selesai & Terverifikasi
- **Core `/app` & `/bank`**: Entrypoint `main.py`, kredit 2 kantong (`credit_system.py` v3), `discount_engine.py`, `billing.py` (checkout 2 langkah CVV → OTP).
- **Celeste Work Hub (`/work`)**: Login kartu virtual, slot multi-spin, dan Admin Work Hub. Backend ekonomi Celeste Coin v2 tersedia pada Tahap 1.
- **Customer Tier `/bank` Tahap 1–4**:
  - Tahap 1: `bank_tier_engine.py` & `bank_benefits_engine.py` (tier, kuota, cashback idempotent).
  - Tahap 2: Visual badge & info benefit tier di `/bank`.
  - Tahap 3: Fitur khusus `Premium` (`bank_premium_features.py`: Analytics, Savings Goals, Statement).
  - Tahap 4: `Priority Lounge` (`bank_priority_features.py`: Wealth, Multi-Currency FX, Investment Sim, Advisor, Reports).
- **Admin `/bank` Tahap 5A & 5B**:
  - Tahap 5A: Distribusi tier, perbandingan Kas Admin vs Cashback, tab `Audit Transaksi` & `Override Tier` (`bank_admin_features.py`).
  - Tahap 5B: Tab `Pengaturan Tier` (*No-Code Config* forward-only, termasuk kurs FX dinamis & cashback checkout `/app`).
- **Vault (`/vault`)**: Zero-knowledge dual-slot, auto-sync staging inbox, `dev_vault_audit.jsonl` (append-only), daftar & *force logout* sesi aktif (`list_active_sessions`, `revoke_*`), serta backend & UI modal **Hapus Permanen Akun (*atomic*)** (`preview_permanent_account_deletion`, `execute_permanent_account_deletion`, `POST /vault/api/account-deletion/preview` & `/execute`, tombol per akun + modal peringatan dinamis + konfirmasi eksplisit di `vault.py`).
- **Audit Log Vault** menampilkan 25 entri aktif per halaman dengan filter, total aktif, navigasi Sebelumnya dan Berikutnya, serta badge Append-Only / Read-Only. Sebelum append yang akan melewati 5 MiB, log aktif dipindah secara atomik di bawah `.dev_vault_audit.lock` dan dikompresi ke arsip `dev_vault_audit.jsonl.<waktu UTC>.<id>.gz` lewat file temporer. Segmen `.pending` menyimpan data asli hingga gzip terbit. Arsip disimpan tanpa penghapusan otomatis dan UI menampilkan catatan saat arsip tersedia. Log server/error memakai konsol.
- **Backup & Restore Vault (Tahap 2)** tersedia setelah brankas dibuka di `/vault/`. Panel di `vault_backup_ui.py` menghubungkan ekspor `.cvault`, validasi dry-run dengan ringkasan, dan restore lewat modal konfirmasi. Setelah restore berhasil, dashboard memuat ulang layar login.
- **Polish UI/UX & Responsif Lintas 4 Portal**: Pembaruan besar `ui_theme.py` (+`ui.py`, `bank_portal.py`, `bank_priority_features.py`, `bank_admin_features.py`, `work_portal.py`, `vault.py`, & penyesuaian minor `prompt_parser.py`) — breakpoint responsif (`420px`–`1024px`), sinkronisasi *light/dark* & autofill, *password toggle*, *empty state*, utilitas copy/download, *scroll affordance* tab/tabel lebar, dan galeri riwayat responsif.
- **Hardening Akses File Gradio**: `main.py` memblokir `DATA_FOLDER` lewat `blocked_paths` pada semua 4 portal (`/app`, `/bank`, `/work`, `/vault`) serta mempersempit `allowed_paths` `/app` ke `USERS_FOLDER` (`config.py`).
- **Gelombang 4A selesai (#7–#9)**. Middleware brankas menormalisasi path dan mengenali loopback IPv4-mapped. Backend memverifikasi token sesi dan role admin untuk top-up, pengurangan dan reset kredit, diskon, harga, aturan tier, serta reset pengaturan. Input numerik yang divalidasi pada /app dan fitur Premium/Priority /bank menolak boolean, NaN, dan Infinity. Top-up admin dibatasi 1.000.000 kredit per operasi.
- **Audit Fondasi / Gelombang 4 selesai (4A dan 4B)**. Rincian kegagalan internal dicatat di log server (`logging` + pesan error umum di `billing.py`, `bank_service.py`, `recipe_io.py`, `main.py`, `vault.py`). UI/API mengirim pesan umum saat terjadi kegagalan internal, termasuk HTTP 500 penghapusan akun vault. TTL sesi bank/work (`session_expiry.py`) dan token lokal reset darurat sudah diterapkan.

- **Dropdown akun Gradio** memperbarui pilihan dan nilai terpilih bersamaan. Nilai lama hanya dipertahankan selama masih tersedia. Kiriman pilihan usang diperlakukan sebagai belum memilih akun, lalu validasi akun dan sesi tetap berjalan di backend.

- **Celeste Coin v2 Tahap 1** memakai saldo bulat, hadiah misi maksimum 50 Coin per hari, dan Slot Mini dengan RTP 85%-90%. Login pertama atau validasi sesi menjalankan migrasi idempoten dan menyimpan snapshot `work_profiles.json.pre-v2.bak` serta `work_sessions.json.pre-v2.bak`. Verifikasi dan binding kartu Bank tetap menjadi gerbang autentikasi.
- Lock lintas modul mengambil `.bank.lock` sebelum `.work.lock`, lalu `.credit_ledger.lock`, `.dev_vault.lock` dan `.dev_vault_inbox.lock` jika dibutuhkan. Vault memakai lock Work yang sama saat menulis sesi atau profil Work.
- **Celeste Coin v2 Tahap 2** memakai Coin di UI pekerja dan admin. Slot Mini mengirim `mode="coin"`, nominal bulat, dan ID paket stabil. Admin dapat mengubah upah misi lewat `work_settings.json` selama jumlah upah maksimum per tab masih memenuhi plafon 50 Coin. Nilai dasar dan kuota berasal dari `work_economy_v2.json`.
- Kuota dan cooldown misi dihitung di Work Service. Verifikasi Batch mengirim PNG saat Pillow tersedia dan memakai teks ter-escape jika Pillow tidak tersedia. Migrasi mengganti sesi server dan membersihkan token browser lama melalui `handle_boot`.
- **Celeste Coin v2 Tahap 3** menyediakan Shop dua arah dengan jurnal lintas ledger, konfirmasi idempoten, dan riwayat akun.

- **Celeste Coin v2 Tahap 4** menambahkan PRO Trial, harga reguler 7 hari, dan pengaturan Trial Admin /app.

### Sedang Berjalan / Berikutnya
- **Integrasi Audit/Sessions Lintas Modul** *(opsional/lanjutan)*: memperluas visibilitas sesi & audit terpusat di luar `/vault` dan `/bank` bila diperlukan.
- **Catatan**: `project_context_celesteimperia.md` memuat status lama (Tahap 3B `ui.py`); jadikan `SYSTEM_MAP.md` ini dan `walkthrough.md` sebagai acuan status terbaru.

---

## Standar Wajib Fitur Baru

1. Terapkan otorisasi dan validasi token sesi di backend untuk setiap operasi yang memerlukan akses.
2. Gunakan `numeric_input.py` untuk semua input angka. Tolak boolean, NaN, Infinity, dan pecahan pada input bilangan bulat.
3. Gunakan *cross-process file lock* dan *atomic temp file* untuk setiap penulisan state atau file penting.
4. Tampilkan pesan error generik di UI dan API. Catat detail exception dan traceback hanya di log server.
5. Gunakan `session_expiry.py` untuk masa berlaku sesi baru. Jauhkan password, token, dan kunci mentah dari log.
6. Terapkan *rate-limit* dan *log throttling* pada endpoint sensitif. Perbarui `SYSTEM_MAP.md` untuk setiap perubahan besar.

# Walkthrough — Celeste Work Hub (`/work/`) + Admin Work + Vault Sync

Portal Kerja telah dipisahkan dari `/bank/` menjadi halaman aplikasi mandiri **`Celeste Work Hub` (`/work/`)** mengikuti pola arsitektur 2-file milik **Celeste Vault** ([work_service.py](file:///d:/CelesteImperia/Main_Python/work_service.py) + [work_portal.py](file:///d:/CelesteImperia/Main_Python/work_portal.py)), lengkap dengan autentikasi Kartu Debit Virtual, **Admin Work Hub**, dan sinkronisasi otomatis ke **Celeste Vault (`/vault/`)**.

---

## 1. Ringkasan Perubahan File

| Status | File | Perubahan Utama |
| :--- | :--- | :--- |
| `[MODIFY]` | [bank_service.py](file:///d:/CelesteImperia/Main_Python/bank_service.py) | Menambah gateway kartu debit untuk `/work/`: `_card_fingerprint`, `gateway_verify_debit_card`, `gateway_check_card_binding`, `gateway_credit_work_reward`, dan `gateway_execute_slot_wager` (atomik). `WORK_JOBS` & `claim_work_job` tetap dipertahankan untuk kompatibilitas mundur. |
| `[NEW]` | [work_service.py](file:///d:/CelesteImperia/Main_Python/work_service.py) | Backend mandiri terisolasi (`work_users.json`, `work_sessions.json`, `work_profiles.json`, `work_settings.json`, `.work_browser_secret`), sesi pekerja kartu (`WRKS-`), sesi admin (`WADM-`), 6 pangkat karier + XP + streak + 8 badges, 5 aktivitas Hybrid, dan otoritas Admin Work (event multiplier, banner, kuota tiket, suspend pekerja, audit log). |
| `[MODIFY]` | [ui_theme.py](file:///d:/CelesteImperia/Main_Python/ui_theme.py) | Menambah `WORK_THEME` & `WORK_CSS` (palet Amber/Gold + Violet, adaptif Dark/Light Mode) untuk mesin slot 3-reel beranimasi, XP bar karier, event banner, kartu tugas cepat, kartu kuis/kurasi, tiket batch anti-copy (`user-select: none`), dan galeri badge. |
| `[NEW]` | [work_portal.py](file:///d:/CelesteImperia/Main_Python/work_portal.py) | Antarmuka Gradio `work_demo` (bisa dipasang di `/work/` maupun dijalankan standalone di port `7862`): layar masuk 2-tab (Pekerja via Kartu Debit dengan auto-format `WORK_JS` / Admin Work Hub), Dashboard Pekerja 6 tab, dan Dashboard Admin 2 tab. |
| `[MODIFY]` | [bank_portal.py](file:///d:/CelesteImperia/Main_Python/bank_portal.py) | Menambah tautan navigasi **Portal Kerja** (`/work/`) di topbar. Merapikan Tab 3 menjadi **`Deposit & Setor Tunai`** (menghapus daftar kerja lama, menambah tombol preset nominal `Rp 25.000` / `Rp 50.000` / `Rp 100.000`, serta info banner menuju `/work/`). `AUTH_OUTPUT_COUNT` tetap `35`. |
| `[MODIFY]` | [ui.py](file:///d:/CelesteImperia/Main_Python/ui.py) | Menambah tautan navigasi **Portal Kerja** (`/work/`) di topbar `/app/`. |
| `[MODIFY]` | [dev_vault.py](file:///d:/CelesteImperia/Main_Python/dev_vault.py) & [vault.py](file:///d:/CelesteImperia/Main_Python/vault.py) | Mendukung akun Admin Work Hub (`work:<username>`, PBKDF2 `150_000` iterasi): auto-sync dari *staging inbox*, filter **`Work Hub (/work)`**, badge amber `.cv-badge-work`, statistik akun `/work`, serta reset password + cabut sesi lama di `work_sessions.json`. |
| `[MODIFY]` | [main.py](file:///d:/CelesteImperia/Main_Python/main.py) | Queue & mount `work_demo` di `/work` (dengan redirect `/work` → `/work/`), memakai `WORK_THEME`, `WORK_CSS`, `WORK_JS`, `DARK_MODE_HEAD`. `/work/` **tidak** dimasukkan ke `_LocalhostOnlyVaultMiddleware` sehingga dapat diakses lewat LAN saat `ENABLE_LAN = True`. |

---

## 2. Fitur Utama yang Terpasang

### Untuk Pekerja (`/work/` — Masuk via Kartu Debit Virtual `9999...`, `MM/YY`, `CVV`)
- **Keamanan & Isolasi**: Nomor kartu 16 digit & CVV tidak pernah disimpan di browser maupun file `/work/`. Sesi hanya menyimpan token opaque `WRKS-...` di `gr.BrowserState` dan terikat `card_fingerprint` (otomatis invalid jika kartu diganti di `/bank/` atau akun diblokir Otoritas Bank).
- **Sistem Karier**: 6 pangkat (`Intern` `1.00×` s/d `Imperia Director` `1.75×`), progres XP bar, streak harian, 8 *Achievement Badges*, dan 30 riwayat aktivitas terbaru.
- **5 Aktivitas Hybrid (Real-Time Sync ke Saldo & Mutasi `/bank/`)**:
  1. **Slot Mini (3-Reel Angka Acak)** — **Mode Tiket Gratis** (`5/hari` + `+1 tiket` dari misi interaktif) & **Mode Taruhan Simulasi (`Rp 2.000` / `Rp 5.000` / `Rp 10.000`)**.
  2. **Tugas Cepat (1-Klik)** — 4 pekerjaan `WORK_JOBS` dengan multiplier pangkat × event.
  3. **Kurasi Prompt AI** — 12 skenario brief klien dengan 3 opsi acak + penjelasan edukatif (`+1 tiket` saat benar).
  4. **Kuis Kreatif** — 15 soal seputar AI Image Generation, fotografi, warna, & komposisi (`+1 tiket` saat benar).
  5. **Verifikasi Kode Batch** — kode tiket operator acak `CLST-XXXX-XXX` anti-copy (`+1 tiket` saat cocok).

### Untuk Admin Work Hub (`/work/` → Tab `Admin Work Hub`)
- Setup admin pertama kali & login (`work_users.json`), otomatis tersinkronisasi ke **Celeste Vault (`/vault/`)**.
- **Pengaturan Ekonomi & Event**: Event Multiplier Global (`0.5×`–`5.0×`), Banner Pengumuman Event, kuota tiket harian & maks simpan tiket, toggle aktif/nonaktif Mode Taruhan Rp, serta tarif upah & XP dasar seluruh tugas/misi.
- **Monitoring & Audit**: 4 KPI ekonomi (`Total Pekerja`, `Total Gaji & Misi Keluar`, `Slot Mini Taruhan vs Payout`, `Aktivitas Slot Global`), tabel pekerja, tombol **Tangguhkan / Aktifkan Kembali** khusus akses `/work/` (tidak memblokir rekening `/bank/`), dan log audit filterable (200 terbaru).

---

## 3. Hasil Verifikasi Otomatis

1. **Syntax check (`py_compile`)**:
   - Command: `D:\Python\python.exe -m py_compile ui_theme.py bank_service.py work_service.py bank_portal.py work_portal.py ui.py dev_vault.py vault.py main.py`
   - Hasil: **`PY_COMPILE_OK`** (exit code `0`)
2. **Import check seluruh modul (`python 3.10.6` environment)**:
   - Command: `D:\Tools\pyenv-win\versions\3.10.6\python.exe -c "import ui_theme, bank_service, work_service, bank_portal, work_portal, ui, dev_vault, vault, main; print('ALL_IMPORTS_OK')"`
   - Hasil: **`ALL_IMPORTS_OK`** (exit code `0`)
3. **Isolated E2E Verification Script** ([verify_work_hub.py](file:///C:/Users/hp/.gemini/antigravity/brain/4544576f-af4d-48d9-8a51-ccd45d05d574/scratch/verify_work_hub.py) — berjalan pada `TemporaryDirectory` sehingga data produksi di `D:\CelesteImperia\data\` tidak tersentuh):
   - Hasil: **`ALL_E2E_CHECKS_PASSED`** (exit code `0`)
   - Output:
     ```text
     ALL_E2E_CHECKS_PASSED
     Final bank balance: Rp 51.000
     Bank tx types: ['GAJI', 'MISI_KERJA', 'SLOT_BET', 'SLOT_WIN']
     Vault work_count: 1, absorbed: 0
     Routes verified: ['/api/bank/health', '/api/bank/tax-info', '/app', '/bank', '/vault', '/work']
     ```
   - Skenario yang lolos:
     - Verifikasi kartu debit (valid lolos; non-9999, CVV salah, expiry salah, dan rekening diblokir ditolak).
     - Login kartu → `WRKS-` token tanpa kebocoran nomor kartu/CVV di `work_*.json`.
     - Kelima aktivitas Hybrid (Slot Tiket, Slot Taruhan saldo cukup/kurang, Tugas Cepat, Kurasi Prompt, Kuis Kreatif, Verifikasi Kode Batch) sinkron langsung ke saldo & mutasi `/bank/`.
     - Admin Work: Event Multiplier `2.0×`, penonaktifan Mode Taruhan Rp, serta suspend/unsuspend pekerja tanpa memblokir akun `/bank/`.
     - Rotasi kartu debit di `/bank/` otomatis menginvalidasi sesi `/work/` sebelumnya.
     - Integrasi Celeste Vault: auto-sync akun `work:workadmin`, masking password default di tabel, filter `portal_filter="work"`, dan reset password dari Vault sekaligus mencabut sesi admin lama.
     - Middleware `_LocalhostOnlyVaultMiddleware`: mengizinkan akses non-localhost ke `/work/` dan tetap menolak akses non-localhost ke `/vault/` (HTTP `403`).

---

## 4. Uji Manual di Browser (Disarankan)
Jalankan server lokal dari `D:\CelesteImperia\Main_Python`:
```powershell
python main.py
```
1. Buka `http://127.0.0.1:7860/bank/`, login nasabah, pastikan Tab 3 tampil sebagai **Deposit & Setor Tunai**, lalu lihat Nomor Kartu 16 digit, Expiry, dan CVV pada Tab **Kartu & Ringkasan**.
2. Klik tautan **Portal Kerja** di topbar → `http://127.0.0.1:7860/work/`:
   - Masuk sebagai **Pekerja** dengan kartu debit virtual tersebut, coba refresh halaman (sesi tetap bertahan via `BrowserState`).
   - Uji toggle Dark/Light Mode serta kelima aktivitas (Slot Mini, Tugas Cepat, Kurasi Prompt AI, Kuis Kreatif, Verifikasi Kode Batch).
   - Coba tab **Admin Work Hub** untuk membuat admin pertama, aktifkan Event Multiplier / Banner, dan pantau tab Monitoring & Audit.
3. Kembali ke `/bank/` → klik **Sinkronkan Data** → pastikan saldo & mutasi (`GAJI`, `MISI_KERJA`, `SLOT_BET`, `SLOT_WIN`) langsung muncul.
4. Buka `http://127.0.0.1:7860/vault/` → filter **`Work Hub (/work)`** → pastikan akun Admin Work muncul otomatis.

---

## 5. Pembaruan Lanjutan — Animasi Slot Mini 3D Realistis & Panel Admin 4 Tab

### Perubahan Tambahan
1. **[work_service.py](file:///d:/CelesteImperia/Main_Python/work_service.py)**:
   - Menambah pengaturan dinamis visual & branding (`portal_title`, `portal_tagline`, `slot_title`, `slot_button_text`, `slot_skin`, `slot_custom_accent` tervalidasi HEX, `slot_reel_style`, `slot_spin_speed`, `slot_confetti_enabled`, `slot_near_miss_enabled`, `slot_sound_default`).
   - Menambah logika penuh Slot Mini: Maintenance Mode + pesan, 3 nominal taruhan kustom (`slot_bet_options`), hadiah tiket (`slot_ticket_*_rp`), multiplier taruhan (`slot_bet_*_mult`), **Fair RNG vs Custom Win-Rate (%)** dengan clamping total ≤ `100%`, 4 preset (`SLOT_RNG_PRESETS`), generator digit konsisten `_draw_digits_for_tier()`, **Kalkulator RTP & House Edge** (`compute_slot_rtp_stats()`), Cooldown antar spin, Batas Spin Harian, serta **Pity System** anti-zonk beruntun (`slot_pity_threshold`, `slot_pity_min_tier`, `bet_miss_streak`).
2. **[ui_theme.py](file:///d:/CelesteImperia/Main_Python/ui_theme.py)**:
   - Menambah 4 skin kabinet (`.cw-skin-imperial_gold`, `.cw-skin-cyber_neon`, `.cw-skin-emerald_royale`, `.cw-skin-midnight_obsidian`) + override `--cw-cab-accent`.
   - Menambah 3D vertical reel viewport (`.cw-reel-window` dengan top/bottom drum shadow mask & `.cw-payline`), 3 gaya angka reel (`.cw-rstyle-classic`, `.cw-rstyle-metallic_gold`, `.cw-rstyle-neon_glow`), animasi `cwSuspensePulse` & `cwConfettiFall`, panel hasil anti-spoiler (`.cw-slot-result-panel`), `.cw-rtp-box`, dan `.cw-maint-box`.
3. **[work_portal.py](file:///d:/CelesteImperia/Main_Python/work_portal.py)**:
   - Mengganti topbar statis dengan `work_topbar_html` dinamis.
   - Menambah engine animasi JS (`WORK_EXTRA_JS` IIFE) dengan `MutationObserver` pada `data-spin-nonce`: mengukur tinggi cell reel secara dinamis (kompatibel desktop `112px` & mobile `88px`), gulungan berhenti berurutan **Reel 1 → Reel 2 → Reel 3**, *Near-Miss Suspense*, confetti burst, efek suara sintetis **Web Audio API** (dengan tombol Mute/Unmute tersimpan di `localStorage`), penguncian tombol `#cw-slot-spin-btn` selama animasi, dan pengungkapan panel hasil tepat setelah Reel 3 berhenti.
   - Memperkaya Panel Admin menjadi **4 Tab**: **Ekonomi Misi & Event**, **Visual & Branding** (+ Live Preview Kabinet), **Logika & Probabilitas Slot** (+ 4 Preset RNG, Kalkulator RTP Real-Time, Pity & Proteksi), dan **Monitoring Pekerja & Audit**.

### Hasil Verifikasi Lanjutan
- `D:\Python\python.exe -m py_compile ui_theme.py work_service.py work_portal.py main.py` → **`PY_COMPILE_OK`**
- `D:\Tools\pyenv-win\versions\3.10.6\python.exe -c "import ..."` → **`ALL_IMPORTS_OK`**
- `D:\Tools\pyenv-win\versions\3.10.6\python.exe ...\scratch\verify_work_hub.py` → **`ALL_SLOT_AND_ADMIN_E2E_CHECKS_PASSED`**
  ```text
  ALL_SLOT_AND_ADMIN_E2E_CHECKS_PASSED
  Transition outputs parity: 95
  Fair RNG RTP: 67.5% | House Edge: 32.5% | Win Rate: 29.6%
  Final bank balance: Rp 152.000
  ```
  *(Mencakup verifikasi parity 95 output Gradio, matematika RTP/House Edge, sanitasi HEX kustom, markup 3D reel & anti-spoiler panel, `_draw_digits_for_tier` & clamping peluang `≤ 100%`, Pity System anti-zonk, Cooldown, Batas Spin Harian, Maintenance Mode, 3 nominal taruhan kustom, suspend tanpa memblokir `/bank/`, rotasi kartu, sinkronisasi & reset Vault, serta route/middleware FastAPI.)*

---

## 6. Pembaruan Lanjutan — Audio Dramatis, Multi-Spin Dinamis (`5×`/`10×`) & HUD Hasil Minimalis

### Perubahan Tambahan
1. **[work_service.py](file:///d:/CelesteImperia/Main_Python/work_service.py)**:
   - Menambah 6 pengaturan dinamis Paket Multi-Spin (`slot_multi_1_enabled`, `slot_multi_1_count=5`, `slot_multi_1_price_rp=9_000`, `slot_multi_2_enabled`, `slot_multi_2_count=10`, `slot_multi_2_price_rp=17_000`).
   - Memperluas `spin_mini_slot(..., multi_pkg=0)` untuk mendukung `1×` (`multi_pkg=0`), Paket #1 (`multi_pkg=1`), dan Paket #2 (`multi_pkg=2`) secara atomik:
     - **Mode Taruhan**: potong harga paket 1 kali di Celeste Bank, hitung payout tiap ronde dari basis `bundle_price_rp / spin_count`.
     - **Mode Tiket**: potong `spin_count` tiket sekaligus jika mencukupi dan jumlahkan seluruh hadiah menjadi 1 kredit atomik.
     - Menjalankan **Pity System** akurat di tengah paket & memilih **ronde terbaik** (`_TIER_PRIORITY`) untuk animasi klimaks 3D reel.
     - Memastikan validasi batas harian mengecek `spins_today + spin_count <= daily_limit`.
2. **[ui_theme.py](file:///d:/CelesteImperia/Main_Python/ui_theme.py)**:
   - Mengganti kotak hasil lama yang lebar dengan **HUD Metric Strip 3-Kolom Minimalis** (`.cw-result-hud`, `.cw-hud-cell`, `max-width: 390px`) bergaya *glassmorphism* tipis sejajar stage reel.
   - Menambah gaya chip ronde ringkas khusus Multi-Spin (`.cw-round-chips`, `.cw-rchip`, `.cw-rchip-win`, `.cw-rchip-jp`).
3. **[work_portal.py](file:///d:/CelesteImperia/Main_Python/work_portal.py)**:
   - **Audio Web Audio API**: menambah `DynamicsCompressorNode` master chain agar suara lebih lantang & padat tanpa *clipping*, noise-burst mekanis untuk `playTick(intensity)` dengan **perlambatan bertahap (`55ms → 165ms`)**, `playReelStop` lebih berat, `playSuspense` menegangkan, serta `playWin` dramatis (**sub-bass drop**, fanfare brass/bell harmonis, `playCoinShower` `14–22` koin, dan grand finale chord untuk `jackpot`/`mega_jackpot`).
   - **HUD Minimalis**: menghapus pengulangan teks `"Kombinasi X-X-X"` & label tier di bawah banner; hanya menampilkan 3 metrik bersih (`HADIAH / HASIL BERSIH`, `XP`, `SALDO BANK`) + baris chip ronde saat Multi-Spin.
   - **3 Tombol Aksi Sejajar**: `1×`, Paket #1 (`5×`), Paket #2 (`10×`) dengan label dinamis (`Rp` atau `Tiket`) yang otomatis dikunci/dibuka bersama selama animasi berlangsung.
   - **Tab Admin 3 (`Logika & Probabilitas Slot`)**: menambah kontrol dinamis **"Paket Multi-Spin (Jumlah Putaran & Harga)"** untuk mengaktifkan/menonaktifkan, mengubah jumlah putaran, dan mengatur harga Rp Paket #1 & #2 secara real-time.

### Hasil Verifikasi Lanjutan
- `D:\Python\python.exe -m py_compile ui_theme.py work_service.py work_portal.py main.py` → **`PY_COMPILE_OK`**
- `D:\Tools\pyenv-win\versions\3.10.6\python.exe -c "import ..."` → **`ALL_IMPORTS_OK`**
- `D:\Tools\pyenv-win\versions\3.10.6\python.exe ...\scratch\verify_work_hub.py` → **`ALL_SLOT_AND_ADMIN_E2E_CHECKS_PASSED`**
  ```text
  ALL_SLOT_AND_ADMIN_E2E_CHECKS_PASSED
  Transition outputs parity: 103
  Fair RNG RTP: 67.5% | House Edge: 32.5% | Win Rate: 29.6%
  Final bank balance: Rp 178.300
  ```
  *(Seluruh pengujian sebelumnya + Multi-Spin `5×`/`10×` mode Tiket & Taruhan, update dinamis Admin `3× / Rp 4.500` & penonaktifan Paket #2, batas harian Multi-Spin, markup HUD 3-kolom tanpa teks redundan `"Kombinasi "`, serta keberadaan `createDynamicsCompressor` & `playCoinShower` lolos tanpa error.)*

---

## 7. Pembaruan Lanjutan — Mode Putar Otomatis/Instan, Tata Letak 2 Panel & CRUD Dinamis Admin

### Perubahan Tambahan
1. **[work_service.py](file:///d:/CelesteImperia/Main_Python/work_service.py)**:
   - Memperluas `slot_bet_options` menjadi daftar dinamis **1–12 nominal unik terurut** (`Rp 100` s/d `Rp 10.000.000`).
   - Memperkenalkan `slot_multi_packages` (daftar dinamis **0–8 paket tombol persegi panjang**, dengan auto-migrasi mundur dari `slot_multi_1_*` / `slot_multi_2_*`).
   - Menambah 5 fungsi CRUD Admin atomik: `admin_add_bet_option`, `admin_remove_bet_option`, `admin_add_multi_package`, `admin_update_multi_package`, dan `admin_remove_multi_package`.
   - Memperluas `spin_mini_slot(..., multi_pkg=0)` untuk mendukung indeks paket `1..len(slot_multi_packages)`.
2. **[ui_theme.py](file:///d:/CelesteImperia/Main_Python/ui_theme.py)**:
   - Menambah gaya **2 Panel Kartu Berdampingan** (`.cw-ctrl-card`, `.cw-ctrl-single` beraksen oranye, `.cw-ctrl-multi` beraksen violet), grid tombol persegi panjang dinamis (`.cw-multi-btn-grid`, `.cw-multi-pkg-btn`), tombol **Lewati ke Hasil** (`.cw-skip-btn`), animasi pop-in chip ronde (`@keyframes cwChipPop`), dan chip pratinjau nominal Admin (`.cw-admin-chips`).
3. **[work_portal.py](file:///d:/CelesteImperia/Main_Python/work_portal.py)**:
   - **Tata Letak 2 Panel Anti-Bingung**:
     - Panel Kiri (`Putar Tunggal 1×`, aksen oranye): `slot_bet_radio` tepat di atas tombol oranye `slot_spin_btn` yang labelnya ikut berubah otomatis sesuai nominal aktif (mis. `PUTAR SLOT SEKARANG — Rp 100.000` atau `— 1 Tiket`).
     - Panel Kanan (`Paket Multi-Spin`, aksen violet): pemilih **`Putar Otomatis`** vs **`Instan`** + grid tombol persegi panjang dinamis hingga **8 paket** (`slot_multi_btns[0..7]`) dengan keterangan tegas bahwa harga paket terpisah dari nominal `1×`.
   - **Engine `Putar Otomatis` vs `Instan` (`WORK_EXTRA_JS`)**:
     - `runAutoSpinSequence(cab)` memutar gulungan 3D berurutan dari `#1` s/d `#N` (~`0,9–1,0s/ronde`, melambat dramatis + *Near-Miss* + *Jackpot Fanfare* + *Coin Shower* + *Confetti* khusus saat Jackpot), menampilkan progres HUD & chip ronde satu per satu, dan dilengkapi tombol **`Lewati ke Hasil ⏭`** yang menghentikan semua timer secara aman lalu menampilkan hasil terbaik + seluruh chip.
     - `getSpinBtns()` mengunci seluruh tombol dinamis (`#cw-slot-spin-btn, [id^="cw-slot-multi-"]`) selama animasi berlangsung.
   - **Admin Tab 3 (`Logika & Probabilitas Slot`)**: menambah UI penuh **"Kelola Nominal Taruhan 1×"** (`+ Tambah Nominal` / `Hapus Nominal`) dan **"Kelola Tombol Paket Multi-Spin"** (`+ Tambah Paket Multi-Spin`, `Perbarui Paket`, `Hapus Paket`) yang langsung menyinkronkan tampilan pekerja tanpa restart.

### Hasil Verifikasi Lanjutan
- `D:\Python\python.exe -m py_compile ui_theme.py work_service.py work_portal.py main.py` → **`PY_COMPILE_OK`**
- `D:\Tools\pyenv-win\versions\3.10.6\python.exe -c "import ..."` → **`ALL_IMPORTS_OK`**
- `D:\Tools\pyenv-win\versions\3.10.6\python.exe ...\scratch\verify_work_hub.py` → **`ALL_SLOT_AND_ADMIN_E2E_CHECKS_PASSED`**
  ```text
  ALL_SLOT_AND_ADMIN_E2E_CHECKS_PASSED
  Transition outputs parity: 106
  Fair RNG RTP: 67.5% | House Edge: 32.5% | Win Rate: 29.6%
  Final bank balance: Rp 326.900
  ```
  *(Mencakup parity 106 output Gradio, CRUD nominal dinamis `Rp 100.000` & proteksi minimal 1 nominal, CRUD paket Multi-Spin dinamis `#3: 25× / Rp 40.000`, edit & hapus paket, markup `data-multi-exec="auto"` / `data-rounds-b64` / `data-cw-skip-auto` / `data-multi-exec="instant"`, label dinamis tombol oranye, serta keberadaan `runAutoSpinSequence` di `WORK_JS`.)*

---

## 8. Pembaruan Lanjutan — Perbaikan Bug Tombol Spin, Tiket Universal & Kelola Tiket Admin

### Perubahan Tambahan
1. **[work_service.py](file:///d:/CelesteImperia/Main_Python/work_service.py)**:
   - Menambah konstanta `ALL_WORKERS_TARGET = "__ALL__"` serta 4 saklar pengaturan fleksibel (default `False`): `ticket_req_quick`, `ticket_req_curate`, `ticket_req_quiz`, dan `ticket_req_batch`.
   - Memperbarui `claim_quick_job` dan `_complete_interactive_mission` (`submit_curate_answer`, `submit_quiz_answer`, `submit_batch_code`): jika saklar wajib tiket aktif, memblokir saat `free_tickets < 1`, memotong `-1` tiket saat selesai, dan tidak memberi `+1` tiket balik untuk mencegah *infinite loop*. Jika nonaktif, perilaku gratis & `+1` tiket tetap berjalan seperti semula.
   - Menambah API `admin_adjust_worker_tickets(admin_token, target_worker, action, amount, reason)` yang mendukung target **individu** maupun **massal (`__ALL__`)**, aksi `add` / `subtract` / `set` (`add` & `set` dapat melewati `max_stored_tickets`, `subtract` dibatasi minimal `0`), menyinkronkan *daily refill* terlebih dahulu, dan mencatat setiap perubahan ke `recent_activity` & `audit_log` dengan kategori `"Admin Tiket"`.
   - Memperluas `get_admin_dashboard_data` dengan `ticket_target_choices` yang memuat opsi `Semua Pekerja (Massal)` dan jumlah tiket masing-masing pekerja.
2. **[ui_theme.py](file:///d:/CelesteImperia/Main_Python/ui_theme.py)**:
   - Menambah kelas `.cw-btn-spinning` (animasi *pulse* lembut + `cursor: wait; pointer-events: none;`) agar tombol spin terkunci secara non-destruktif tanpa memodifikasi `el.textContent` milik Svelte/Gradio 6.0.
   - Menambah pil `.cw-ticket-cost-pill` (`Biaya: 1 Tiket`) untuk kartu mini game saat saklar tiket diaktifkan Admin.
3. **[work_portal.py](file:///d:/CelesteImperia/Main_Python/work_portal.py)**:
   - **Perbaikan Bug #1 (Tombol macet di nominal lama setelah ditekan)**: menghapus seluruh mutasi `el.textContent` dan `data-cw-orig-lbl` dari `lockSpinBtns()`/`unlockSpinBtns()` pada `WORK_EXTRA_JS` (diganti `el.disabled = true` + class `.cw-btn-spinning`). Selain itu, `_make_spin_handler` sekarang mengembalikan pembaruan `slot_spin_btn` & `slot_multi_btns` (`spin_outputs` = `23` item), dan `handle_boot`/`handle_refresh_all` meneruskan `slot_bet_radio` agar nominal pilihan pengguna tidak ter-reset.
   - **Perbaikan Bug #2 (Nominal masih muncul saat Mode Tiket Gratis)**: `_single_spin_btn_update` dan teks awal `slot_spin_btn` kini mengembalikan `slot_button_text` bersih (mis. `PUTAR SLOT SEKARANG`, tanpa `Rp` maupun `— 1 Tiket`) saat mode tiket aktif, sementara tombol Multi-Spin menampilkan jumlah tiket (`Putar 5× — 5 Tiket`) dan mode taruhan menampilkan nominal aktif (`PUTAR SLOT SEKARANG — Rp 10.000`).
   - **Tiket Universal UI**: label KPI berubah menjadi **Tiket Mini Game**; kartu Tugas Cepat, Kurasi Prompt, Kuis Kreatif, dan Kode Batch menampilkan indikator **`Biaya: 1 Tiket`** vs **`+1 Tiket`** secara dinamis.
   - **Admin Tab 1 (`Ekonomi Misi & Event`)**: menambah 4 checkbox aturan wajib tiket (`adm_treq_quick`, `adm_treq_curate`, `adm_treq_quiz`, `adm_treq_batch`).
   - **Admin Tab 4 (`Monitoring Pekerja & Audit`)**: menambah kolom **`Tiket`** pada tabel pekerja (9 kolom) dan kartu **Kelola Tiket Mini Game Pekerja** (dropdown individu/massal, input jumlah tiket, catatan opsional, tombol `+ Tambah Tiket`, `- Kurangi Tiket`, `Setel ke Angka`, serta sinkronisasi otomatis ke dropdown & log audit).

### Hasil Verifikasi Lanjutan
- `D:\Python\python.exe -m py_compile ui_theme.py work_service.py work_portal.py main.py` → **`PY_COMPILE_OK`**
- `D:\Tools\pyenv-win\versions\3.10.6\python.exe -c "import ui_theme, bank_service, work_service, bank_portal, work_portal, ui, dev_vault, vault, main; print('ALL_IMPORTS_OK')"` → **`ALL_IMPORTS_OK`**
- `D:\Tools\pyenv-win\versions\3.10.6\python.exe "C:\Users\hp\.gemini\antigravity\brain\4544576f-af4d-48d9-8a51-ccd45d05d574\scratch\verify_work_hub.py"` → **`ALL_SLOT_AND_ADMIN_E2E_CHECKS_PASSED`**
  ```text
  ALL_SLOT_AND_ADMIN_E2E_CHECKS_PASSED
  Transition outputs parity: 112
  Fair RNG RTP: 67.5% | House Edge: 32.5% | Win Rate: 29.6%
  Final bank balance: Rp 306.400
  ```
  *(Memverifikasi parity 112 output Gradio, `WORK_EXTRA_JS` bebas `data-cw-orig-lbl` & `el.textContent =`, label tombol spin bersih saat Mode Tiket Gratis dan sinkron saat Mode Taruhan, `spin_outputs` 23 item menjaga nominal terpilih, `admin_adjust_worker_tickets` untuk `add` bypass cap / `subtract` clamp `0` / `set` bypass cap / massal `"__ALL__"` / audit `"Admin Tiket"`, 4 saklar `ticket_req_*` memotong tiket & memblokir saat `0`, serta kolom tabel Admin 9 kolom.)*

---

## 9. Pembaruan Lanjutan — Customer Banking Tier (`/bank`) Tahap 1

### Perubahan File
1. **`[NEW]` [bank_tier_engine.py](file:///d:/CelesteImperia/Main_Python/bank_tier_engine.py)** — *Customer Tier Engine* modular murni (mendukung `as_of: date` deterministik):
   - Definisi 3 tier berdasarkan saldo rata-rata 30 hari: **Regular** (`< Rp 20.000.000`, kartu `STANDARD`), **Premium** (`>= Rp 20.000.000` & `<= Rp 75.000.000`, kartu `PLATINUM`), dan **Priority** (`> Rp 75.000.000`, kartu `INFINITE`).
   - *Snapshot* saldo harian otomatis (`daily_balance_snapshots`, retensi `90` hari) dengan *fallback* sementara ke saldo saat ini bila riwayat belum mencapai `30` hari.
   - Upgrade otomatis & masa tenggang (*grace period*) downgrade **30 hari** (batal otomatis jika saldo pulih sebelum hari ke-30; turun resmi pada hari ke-30).
   - Sinkronisasi visual tipe kartu **non-destruktif** (`card_type` & `card_tier` saja tanpa menyentuh `last4`, `expiry`, `cvv_hash`, atau `created_at` sehingga *fingerprint* sesi `/work/` tetap valid).
2. **`[NEW]` [bank_benefits_engine.py](file:///d:/CelesteImperia/Main_Python/bank_benefits_engine.py)** — *Tier Benefits Engine* modular murni:
   - Kuota transfer gratis bulanan (**Regular `0`**, **Premium `20/bln`**, **Priority `100/bln`**) yang hanya membebaskan biaya admin (`BIAYA_TRANSFER`), bukan pajak (`PAJAK_TRANSFER`).
   - Cashback pembelian/langganan (**Regular `0%`**, **Premium `1%`**, **Priority `2%`**) dihitung dari `base_amount_rp` sebelum pajak.
   - 8 *feature flags* hak akses fitur lanjutan (`financial_analytics`, `savings_goals`, `monthly_statement`, `wealth_dashboard`, `multi_currency_wallet`, `investment_simulator`, `personal_banking_advisor`, `advanced_financial_reports`) — UI fitur besar belum dibangun di Tahap 1.
   - Seluruh operasi kuota, cashback, dan *reversal* bersifat **idempotent** (`applied_benefits`).
3. **`[MODIFY]` [bank_service.py](file:///d:/CelesteImperia/Main_Python/bank_service.py)**:
   - Migrasi otomatis `tier_state`, `daily_balance_snapshots`, `benefit_usage`, `promo_cashback_total_rp`, dan `transfer_idempotency` di `bank_ledger.json` secara atomik (akun `bank_admin` dikecualikan dari tier nasabah).
   - Evaluasi tier & pencatatan snapshot terintegrasi pada `get_bank_snapshot`, `deposit_wallet`, `claim_work_job`, `transfer_between_users`, `_execute_three_way_settlement_unlocked`, `gateway_refund_payment`, `gateway_credit_work_reward`, `gateway_execute_slot_wager`, `create_demo_card`, dan `link_dummy_card`.
   - `transfer_between_users` mendukung `idempotency_key` opsional dan memisahkan mutasi pengirim secara eksplisit: **`TRANSFER_OUT`** (pokok), **`BIAYA_TRANSFER`** (admin, jika `> 0`), dan **`PAJAK_TRANSFER`** (pajak, jika `> 0`).
   - `_execute_three_way_settlement_unlocked` mengkredit mutasi **`CASHBACK`** terpisah (dicatat pada beban promo `promo_cashback_total_rp`, tidak memotong saldo pajak Kas Bank); `gateway_refund_payment` otomatis membalikkan cashback (**`CASHBACK_REVERSAL`**) secara *idempotent*.
   - API publik baru: `get_customer_tier_profile`, `check_customer_feature_access`, plus field `"tier"` pada `get_bank_snapshot` & `"tier_label"` pada `list_bank_accounts_for_authority`.
4. **`[MODIFY]` [ui_theme.py](file:///d:/CelesteImperia/Main_Python/ui_theme.py) & [bank_portal.py](file:///d:/CelesteImperia/Main_Python/bank_portal.py)** *(UI Ringan Tahap 1, `AUTH_OUTPUT_COUNT = 35` tetap terjaga)*:
   - Visual kartu otomatis: **Standard**, **Platinum** (`.cb-debit-card-platinum`), dan **Infinite** (`.cb-debit-card-infinite`).
   - Banner ringkas Status Tier + indikator *fallback* `< 30` hari + sisa kuota transfer gratis + *feature flag* aktif + peringatan *grace period* downgrade.
   - Informasi sisa kuota bebas biaya admin di tab **Transfer Antar Nasabah**.
   - Kolom **`Tier`** di tabel nasabah Admin Bank (7 kolom) & baris beban promo cashback di ringkasan Kas Bank.

### Hasil Verifikasi Otomatis Tahap 1
- `D:\Python\python.exe -m py_compile bank_tier_engine.py bank_benefits_engine.py bank_service.py bank_portal.py ui_theme.py main.py` → **`PY_COMPILE_OK`**
- `D:\Tools\pyenv-win\versions\3.10.6\python.exe -c "import bank_tier_engine, bank_benefits_engine, bank_service, bank_portal, billing, work_service, work_portal, dev_vault, vault, main; print('ALL_IMPORTS_OK')"` → **`ALL_IMPORTS_OK`**
- Suite E2E baru [verify_bank_tiers.py](file:///C:/Users/hp/.gemini/antigravity/brain/4544576f-af4d-48d9-8a51-ccd45d05d574/scratch/verify_bank_tiers.py) (terisolasi di `TemporaryDirectory`): **`ALL_BANK_TIER_PHASE1_CHECKS_PASSED`**
  ```text
  ALL_BANK_TIER_PHASE1_CHECKS_PASSED
  Alice final tier: Priority | Card: INFINITE
  Priority promo cashback recorded: Rp 4.000
  Admin table columns: 7 | AUTH_OUTPUT_COUNT: 35
  ```
  *(Menguji batas saldo persis, fallback `< 30` hari vs rata-rata rolling `30` hari & pruning `> 90` hari, masa tenggang downgrade `30` hari + pemulihan + downgrade akhir, upgrade `STANDARD → PLATINUM → INFINITE` tanpa memutus sesi `/work/`, pemisahan `TRANSFER_OUT`/`BIAYA_TRANSFER`/`PAJAK_TRANSFER`, kuota `20/bln` & `100/bln`, reset bulan baru, idempotency transfer/kuota/cashback/reversal, cashback `1%`/`2%` sebelum pajak tanpa memotong Kas Bank, matriks 8 feature flags, serta parity UI `AUTH_OUTPUT_COUNT = 35`.)*
- Regresi `/work/` [verify_work_hub.py](file:///C:/Users/hp/.gemini/antigravity/brain/4544576f-af4d-48d9-8a51-ccd45d05d574/scratch/verify_work_hub.py): **`ALL_SLOT_AND_ADMIN_E2E_CHECKS_PASSED`**
  ```text
  ALL_SLOT_AND_ADMIN_E2E_CHECKS_PASSED
  Transition outputs parity: 112
  Fair RNG RTP: 67.5% | House Edge: 32.5% | Win Rate: 29.6%
  Final bank balance: Rp 478.400
  ```

---

## 10. Pembaruan Lanjutan — Customer Banking Tier (`/bank`) Tahap 2 (Visual & Info Benefit)

Seluruh perubahan Tahap 2 menggunakan `bank_tier_engine.py` dan `bank_benefits_engine.py` dari Tahap 1 **tanpa mengubah logika inti engine**.

### Perubahan File
1. **[ui_theme.py](file:///d:/CelesteImperia/Main_Python/ui_theme.py)**:
   - Penyempurnaan desain kartu debit dinamis: **Platinum** (`.cb-debit-card-platinum` — *brushed silver/metallic* minimalis dengan kilau diagonal & chip perak) dan **Infinite** (`.cb-debit-card-infinite` — *obsidian dark-gold* elegan dengan garis tepi & chip emas metalik), plus sub-label `.cb-card-tier-sub`.
   - Gaya widget status & progres tier: `.cb-tier-progress-wrap`, `.cb-tier-progress-track`, `.cb-tier-progress-fill` (Regular / Premium / Priority), grid ringkas benefit `.cb-tier-benefits-row` / `.cb-tier-benefit-item`, dan *countdown bar* masa tenggang `.cb-grace-bar-track` / `.cb-grace-bar-fill`.
   - Gaya estimasi transfer *real-time* (`.cb-trf-preview`, `.cb-trf-row`, `.cb-trf-total`, `.cb-trf-free-badge`, `.cb-trf-strike`) serta highlight cashback di invoice `/app` (`.ci-invoice-cashback`).
2. **[bank_portal.py](file:///d:/CelesteImperia/Main_Python/bank_portal.py)** *(paritas `AUTH_OUTPUT_COUNT = 36`, index `0..34` tetap utuh)*:
   - **Kartu Debit Dinamis (`_render_debit_card_html`)**: menampilkan skin, sub-label varian (`Standard Debit` / `Celeste Platinum` / `Celeste Infinite`), dan badge tier otomatis, dengan fitur *show/hide* nomor kartu 16 digit & CVV (`handle_toggle_card_details`) berfungsi identik di seluruh 3 varian.
   - **Widget Status & Progres Tier (`_render_tier_banner_html`)**: menampilkan tier saat ini, saldo rata-rata 30 hari (dengan keterangan *fallback* `< 30` hari), *progress bar* menuju tier berikutnya + sisa nominal yang dibutuhkan (Priority `100% — Tier Tertinggi Tercapai`), strip 3 kolom benefit aktif (`Kuota Transfer Gratis`, `Cashback Pembelian` + akumulasi terkumpul, `Varian Kartu Debit`), chip *feature flags* aktif, serta kotak & *countdown bar* masa tenggang (*grace period*) `X / 30 hari`.
   - **Estimasi Rincian Transfer *Real-Time* (`Tab 2: Transfer Antar Nasabah`)**: komponen `bank_transfer_preview_html` (index `#35`) yang diperbarui langsung saat nominal diketik (`handle_transfer_amount_preview`) dan disinkronkan saat refresh, deposit, transfer, maupun perubahan kebijakan bank. Memisahkan **Nominal Transfer**, **Biaya Admin** (badge **`GRATIS`** + sisa kuota atau nominal normal), **Pajak Transfer**, dan **Total Debit Rekening**.
3. **[bank_service.py](file:///d:/CelesteImperia/Main_Python/bank_service.py)** *(metadata read-only saja)*:
   - Menambah helper read-only `preview_transfer_quote(session_token, amount_raw)`.
   - Menambahkan `payer_tier`, `payer_tier_label`, `estimated_cashback_rate_pct`, dan `estimated_cashback_rp` ke `intent` & `_public_intent`, serta mencantumkan estimasi cashback pada teks pesan **OTP Kotak Masuk `/bank`**.
4. **[billing.py](file:///d:/CelesteImperia/Main_Python/billing.py) & [ui.py](file:///d:/CelesteImperia/Main_Python/ui.py)**:
   - Meneruskan metadata estimasi & cashback aktual pada `pending` checkout, pesan sukses pembayaran, dan `invoice`.
   - **`_render_checkout_summary_md`**: menampilkan estimasi cashback **Premium `1%`** dan **Priority `2%`** dari harga pokok sebelum pajak.
   - **`_render_pending_md`**: menampilkan tier aktual terverifikasi & estimasi cashback pasti.
   - **`_render_invoice_html`**: menampilkan baris highlight **`.ci-invoice-cashback`** (`Cashback Tier (...) +Rp ...`) pada Bukti Pembayaran Digital.

### Hasil Verifikasi Otomatis Tahap 2
- `D:\Python\python.exe -m py_compile bank_tier_engine.py bank_benefits_engine.py bank_service.py bank_portal.py billing.py ui.py ui_theme.py main.py` → **`PY_COMPILE_OK`**
- `D:\Tools\pyenv-win\versions\3.10.6\python.exe -c "import bank_tier_engine, bank_benefits_engine, bank_service, bank_portal, billing, ui, work_service, work_portal, dev_vault, vault, main; print('ALL_IMPORTS_OK')"` → **`ALL_IMPORTS_OK`**
- Suite E2E [verify_bank_tiers.py](file:///C:/Users/hp/.gemini/antigravity/brain/4544576f-af4d-48d9-8a51-ccd45d05d574/scratch/verify_bank_tiers.py) (diperluas mencakup pengujian visual-HTML & fungsional Regular, Premium, Priority): **`ALL_BANK_TIER_PHASE1_AND_PHASE2_CHECKS_PASSED`**
  ```text
  ALL_BANK_TIER_PHASE1_AND_PHASE2_CHECKS_PASSED
  Alice final tier: Priority | Card: INFINITE
  Priority promo cashback recorded: Rp 4.000
  Admin table columns: 7 | AUTH_OUTPUT_COUNT: 36
  ```
  *(Catatan verifikasi: ketika Alice naik dari Premium ke Priority di bulan yang sama setelah memakai 20 kuota gratis, sisa kuota Priority tercatat akurat `80 / 100 tersisa`. Menguji show/hide nomor & CVV pada Regular/Platinum/Infinite, progress bar & grace period countdown bar, estimasi transfer real-time, info cashback di Ringkasan Pesanan / Pending OTP / Pesan OTP `/bank` / Invoice, serta parity `AUTH_OUTPUT_COUNT = 36`.)*
- Regresi `/work/` [verify_work_hub.py](file:///C:/Users/hp/.gemini/antigravity/brain/4544576f-af4d-48d9-8a51-ccd45d05d574/scratch/verify_work_hub.py): **`ALL_SLOT_AND_ADMIN_E2E_CHECKS_PASSED`** (`Transition outputs parity: 112`, `Final bank balance: Rp 525.700`).

---

## 11. Pembaruan Lanjutan — Customer Banking Tier (`/bank`) Tahap 3 (Fitur Khusus Premium & Priority)

Seluruh fitur dikontrol secara ganda (*double-layer gating*) menggunakan *feature flags* dari [bank_benefits_engine.py](file:///d:/CelesteImperia/Main_Python/bank_benefits_engine.py) (`financial_analytics`, `savings_goals`, `monthly_statement`): ditolak di backend dan menampilkan **Locked State** informatif di UI bagi nasabah **Regular**, serta terbuka penuh bagi **Premium** dan **Priority**.

### Perubahan File
1. **`[NEW]` [bank_premium_features.py](file:///d:/CelesteImperia/Main_Python/bank_premium_features.py)** — modul layanan terpisah:
   - **Financial Analytics (`financial_analytics`)**: ringkasan arus kas bulanan (`YYYY-MM` atau `Semua Bulan`), tren hingga 6 bulan, distribusi kategori pemasukan & pengeluaran, serta **pemisahan tegas antara Pajak** (`PAJAK_TRANSFER` + pajak `PAYMENT` dari ID `BPAY-...`) vs **Biaya Administrasi Transfer** (`BIAYA_TRANSFER`) vs **Cashback**.
   - **Savings Goals (`savings_goals`)**: CRUD lengkap (maks. `20` target, nama, nominal target, tenggat `YYYY-MM-DD`, catatan) dengan model **Earmark Virtual Non-Destruktif** — **tidak pernah** mengubah `balance_rp` utama maupun `daily_balance_snapshots` (saldo rata-rata 30 hari tetap 100% utuh). Validasi batas alokasi (`<= balance_rp`) & batas penarikan (`<= allocated_rp`), serta peringatan otomatis bila saldo utama turun di bawah total alokasi.
   - **Monthly Statement (`monthly_statement`)**: rekonsiliasi saldo akurat per bulan (`opening + inflow - outflow == closing`), menampilkan saldo awal, total masuk, total keluar, total pajak (terpisah transfer vs pembelian), total biaya admin, total cashback diterima, dan saldo akhir. Menghasilkan 2 format unduhan ke `STATEMENT_EXPORT_DIR`: **e-Statement HTML siap cetak / Save-as-PDF** (`@media print`) dan **CSV (UTF-8 BOM)**.
2. **`[MODIFY]` [bank_service.py](file:///d:/CelesteImperia/Main_Python/bank_service.py)**: menambah inisialisasi aman `savings_goals: []` pada `_new_account` & `_ensure_account_unlocked` untuk kompatibilitas database lama.
3. **`[MODIFY]` [main.py](file:///d:/CelesteImperia/Main_Python/main.py)**: mendaftarkan `STATEMENT_EXPORT_DIR` ke `_bank_mount_kwargs["allowed_paths"]` agar unduhan HTML & CSV di `/bank` berjalan lancar.
4. **`[MODIFY]` [ui_theme.py](file:///d:/CelesteImperia/Main_Python/ui_theme.py)**: menambah gaya Dark/Light adaptif untuk `.cb-locked-card`, grafik & callout analitik (`.cb-analytics-*`, `.cb-bar-*`, `.cb-split-callout`), kartu target tabungan (`.cb-goal-*`), dan ringkasan laporan bulanan (`.cb-stmt-*`).
5. **`[MODIFY]` [bank_portal.py](file:///d:/CelesteImperia/Main_Python/bank_portal.py)** *(paritas `AUTH_OUTPUT_COUNT = 55`, index `0..35` tetap utuh)*:
   - Menambah **3 tab baru** di dashboard nasabah: **Tab 6 `Analitik Keuangan`**, **Tab 7 `Target Tabungan`**, dan **Tab 8 `Laporan Bulanan`** (`gr.DownloadButton` untuk HTML & CSV).
   - Otomatis menampilkan **Locked State** untuk Regular dan langsung terbuka saat nasabah naik ke Premium/Priority via deposit, refresh, atau transaksi.

### Hasil Verifikasi Otomatis Tahap 3
- `D:\Python\python.exe -m py_compile bank_tier_engine.py bank_benefits_engine.py bank_premium_features.py bank_service.py bank_portal.py ui_theme.py main.py` → **`PY_COMPILE_OK`**
- `D:\Tools\pyenv-win\versions\3.10.6\python.exe -c "import ..."` → **`ALL_IMPORTS_OK`**
- Suite E2E baru [verify_bank_premium_features.py](file:///C:/Users/hp/.gemini/antigravity/brain/4544576f-af4d-48d9-8a51-ccd45d05d574/scratch/verify_bank_premium_features.py): **`ALL_BANK_PREMIUM_PHASE3_CHECKS_PASSED`**
  ```text
  ALL_BANK_PREMIUM_PHASE3_CHECKS_PASSED
  Analytics — Tax: Rp 131.000 | Admin Fee: Rp 2.500 | Cashback: Rp 10.000
  Statement check — Opening: 0 + In: 30010000 - Out: 3233500 == Closing: 26776500
  AUTH_OUTPUT_COUNT: 55
  ```
  *(Menguji penolakan backend & Locked State UI untuk Regular dan `bank_admin`, akses penuh Premium & Priority, kompatibilitas DB legacy tanpa field `savings_goals`/`tier_state`/`daily_balance_snapshots`/`benefit_usage`, pemisahan tegas Pajak vs Biaya Admin vs Cashback di analitik, CRUD & earmark non-destruktif Savings Goals menjaga `balance_rp` & `avg_balance_30d_rp` identik, rekonsiliasi Monthly Statement, serta isi file ekspor HTML & CSV.)*
- Regresi [verify_bank_tiers.py](file:///C:/Users/hp/.gemini/antigravity/brain/4544576f-af4d-48d9-8a51-ccd45d05d574/scratch/verify_bank_tiers.py): **`ALL_BANK_TIER_PHASE1_AND_PHASE2_CHECKS_PASSED`** (`AUTH_OUTPUT_COUNT: 55`).
- Regresi `/work/` [verify_work_hub.py](file:///C:/Users/hp/.gemini/antigravity/brain/4544576f-af4d-48d9-8a51-ccd45d05d574/scratch/verify_work_hub.py): **`ALL_SLOT_AND_ADMIN_E2E_CHECKS_PASSED`** (`Transition outputs parity: 112`, `Final bank balance: Rp 499.900`).

---

## 12. Pembaruan Lanjutan — Customer Banking Tier (`/bank`) Tahap 4 (`Priority Lounge`)

Seluruh 5 fitur eksklusif Tier **Priority** dikemas rapi dalam modul terpisah [bank_priority_features.py](file:///d:/CelesteImperia/Main_Python/bank_priority_features.py) dan 1 tab utama **`Priority Lounge`** (dengan 5 sub-tab) di `/bank`, dikontrol ganda oleh *feature flags* [bank_benefits_engine.py](file:///d:/CelesteImperia/Main_Python/bank_benefits_engine.py) (`wealth_dashboard`, `multi_currency_wallet`, `investment_simulator`, `personal_banking_advisor`, `advanced_financial_reports`).

### Perubahan File
1. **`[NEW]` [bank_priority_features.py](file:///d:/CelesteImperia/Main_Python/bank_priority_features.py)**:
   - **Wealth Dashboard (`wealth_dashboard`)**: menampilkan **Total Aset Virtual (AUM)** dalam 1 layar dengan pemecahan tanpa *double-counting* (`Kas IDR Bebas + Savings Goals Earmark + Dompet FX eq. IDR + Portofolio Investasi == Total AUM`), grafik persentase alokasi aset, serta grafik pertumbuhan kekayaan dari *snapshot* harian.
   - **Multi-Currency Wallet Virtual (`multi_currency_wallet`)**: 4 dompet valas kurs referensi statis (**USD** `Rp 16.000`, **SGD** `Rp 11.900`, **EUR** `Rp 17.300`, **JPY** `Rp 106`), konversi 2 arah (`IDR → Valas` / `Valas → IDR`), `idempotency_key` anti-duplikasi, riwayat `fx_transactions` terpisah, serta mutasi `FX_CONVERT_OUT` / `FX_CONVERT_IN`.
   - **Investment Simulator (`investment_simulator`)**: 4 instrumen virtual (**RDPU**, **SBN**, **EQ_BLUE**, **GOLD**) dengan harga NAV harian deterministik (SHA-256), beli/jual unit/jual semua dengan `idempotency_key`, pelacakan **P/L Harian**, **Unrealized P/L**, **Realized P/L**, serta tombol **`Simulasikan Hari Pasar Berikutnya (+1)`** dan **`Reset Hari Pasar`**.
   - **Personal Banking Advisor (`personal_banking_advisor`)**: mesin rekomendasi *rule-based* 5 pilar (arus kas, buffer AUM / *grace period*, *Savings Goals*, diversifikasi & risiko portofolio, optimalisasi cashback 2%) lengkap dengan **Skor Kesehatan Finansial (`0–100`)**.
   - **Advanced Financial Reports (`advanced_financial_reports`)**: rentang tanggal kustom (`YYYY-MM-DD`), menggabungkan arus kas, **efisiensi benefit (cashback + penghematan biaya admin transfer gratis) vs pajak & biaya admin terpisah**, performa lintas valas/investasi, serta ekspor **HTML siap cetak / PDF** dan **CSV (UTF-8 BOM)**.
2. **`[MODIFY]` [bank_tier_engine.py](file:///d:/CelesteImperia/Main_Python/bank_tier_engine.py) & [bank_service.py](file:///d:/CelesteImperia/Main_Python/bank_service.py)**:
   - Menambah parameter opsional backward-compatible `effective_balance_rp` pada `record_daily_balance_snapshot`, `compute_30d_average_balance`, dan `evaluate_customer_tier`.
   - `_eval_customer_tier` menghitung **Total Aset (AUM = Saldo IDR + FX eq. IDR + Investasi)** secara *lazy* (tanpa *circular import*), sehingga menukar valas atau membeli investasi tidak memicu downgrade tier.
3. **`[MODIFY]` [ui_theme.py](file:///d:/CelesteImperia/Main_Python/ui_theme.py) & [bank_portal.py](file:///d:/CelesteImperia/Main_Python/bank_portal.py)** *(paritas `AUTH_OUTPUT_COUNT = 71`, index `0..54` tetap utuh)*:
   - Gaya *obsidian-gold* untuk **Locked State Priority** (`.cb-locked-card-priority`), Wealth Hero, kartu dompet FX & investasi, indikator P/L, kartu skor advisor, dan ringkasan laporan lanjutan.
   - Menambah **Tab 9 `Priority Lounge`** (5 sub-tab) yang otomatis terkunci untuk **Regular** & **Premium** dan terbuka penuh bagi **Priority**, dengan sinkronisasi *real-time* ke statistik utama, kartu, dan mutasi setiap kali transaksi FX/investasi dilakukan.

### Hasil Verifikasi Akhir (Menyeluruh)
- `D:\Python\python.exe -m py_compile bank_tier_engine.py bank_benefits_engine.py bank_premium_features.py bank_priority_features.py bank_service.py bank_portal.py ui_theme.py main.py` → **`PY_COMPILE_OK`**
- `D:\Tools\pyenv-win\versions\3.10.6\python.exe -c "import ..."` → **`ALL_IMPORTS_OK`**
- **Tahap 4 — Priority Lounge** ([verify_bank_priority_features.py](file:///C:/Users/hp/.gemini/antigravity/brain/4544576f-af4d-48d9-8a51-ccd45d05d574/scratch/verify_bank_priority_features.py)): **`ALL_BANK_PRIORITY_PHASE4_CHECKS_PASSED`**
  ```text
  ALL_BANK_PRIORITY_PHASE4_CHECKS_PASSED
  Total AUM: Rp 89.778.747 | FX: Rp 8.000.000 | Invest: Rp 2.500.765
  Advisor Score: 100/100 (Prima) | Recs: 5
  Advanced Report Benefit: Rp 12.500 vs Charges: Rp 60.000
  AUTH_OUTPUT_COUNT: 71
  ```
- **Regresi Tahap 3** ([verify_bank_premium_features.py](file:///C:/Users/hp/.gemini/antigravity/brain/4544576f-af4d-48d9-8a51-ccd45d05d574/scratch/verify_bank_premium_features.py)): **`ALL_BANK_PREMIUM_PHASE3_CHECKS_PASSED`** (`AUTH_OUTPUT_COUNT: 71`).
- **Regresi Tahap 1 & 2** ([verify_bank_tiers.py](file:///C:/Users/hp/.gemini/antigravity/brain/4544576f-af4d-48d9-8a51-ccd45d05d574/scratch/verify_bank_tiers.py)): **`ALL_BANK_TIER_PHASE1_AND_PHASE2_CHECKS_PASSED`** (`AUTH_OUTPUT_COUNT: 71`).
- **Regresi `/work/`** ([verify_work_hub.py](file:///C:/Users/hp/.gemini/antigravity/brain/4544576f-af4d-48d9-8a51-ccd45d05d574/scratch/verify_work_hub.py)): **`ALL_SLOT_AND_ADMIN_E2E_CHECKS_PASSED`** (`Transition outputs parity: 112`, `Final bank balance: Rp 482.100`).


---

## 13. Pembaruan Lanjutan — Admin `/bank` Tahap 5A (Visibilitas, Audit & Override Tier)

Fitur admin lama (cek transaksi/Kas Bank, persentase pajak & biaya admin, blokir kartu) **tidak dibuat ulang**; Tahap 5A hanya menambah lapisan di atasnya. `AUTH_OUTPUT_COUNT = 71` dan tabel nasabah admin (7 kolom) tetap utuh.

### Perubahan File
1. **`[MODIFY]` [bank_tier_engine.py](file:///d:/CelesteImperia/Main_Python/bank_tier_engine.py)** — field `tier_state.manual_override` (migrasi otomatis), `apply_manual_tier_override()` & `release_manual_tier_override()`; `evaluate_customer_tier()` menahan tier selama override aktif (snapshot & `eligible_tier` tetap dicatat) dan saat berakhir langsung kembali ke hasil evaluasi otomatis (event `OVERRIDE_EXPIRED`, tanpa grace tambahan).
   - **Kunci tier sementara**: default `90` hari (1–365), tidak tertimpa upgrade/downgrade otomatis.
   - **Sampai evaluasi berikutnya**: berlaku 1 siklus evaluasi `30` hari, lalu kembali otomatis.
2. **`[MODIFY]` [bank_service.py](file:///d:/CelesteImperia/Main_Python/bank_service.py)**:
   - `override_customer_tier()`, `release_customer_tier_override()`, `list_admin_audit_log()` (`ledger["admin_audit_log"]`: waktu, admin, nasabah, aksi, tier lama, tier baru, mode, berlaku s/d, alasan — alasan wajib ≥ 3 karakter; hanya override yang sukses yang tercatat).
   - `get_admin_transaction_audit()` — sumber `transfer_log` (baru, dicatat tiap transfer P2P) + `payments`; memisahkan **pajak**, **biaya admin** (`Gratis - Kuota Tier` bila kuota tier dipakai) dan **cashback**; `totals` hanya menghitung transaksi non-refund agar bisa direkonsiliasi dengan Kas Bank.
   - `get_bank_treasury_report()` ditambah `tier_counts`, `grace_customers_count`, `override_customers_count`, `tax_and_fee_income_total_rp`, `cashback_paid_total_rp`, `net_after_cashback_rp`. Total pendapatan kini memakai akumulator `treasury.totals_by_type` sehingga tidak ikut terpangkas batas `1000` mutasi kas.
   - `list_bank_accounts_for_authority()` menambah info grace period & override.
3. **`[NEW]` [bank_admin_features.py](file:///d:/CelesteImperia/Main_Python/bank_admin_features.py)** — renderer murni: kartu distribusi tier, perbandingan Kas Admin vs Cashback, sel Tier (`[Masa Tenggang N hr -> Tier]`, `[Override Terkunci s/d ...]`), baris Audit Transaksi & Log Override.
4. **`[MODIFY]` [bank_portal.py](file:///d:/CelesteImperia/Main_Python/bank_portal.py) & [ui_theme.py](file:///d:/CelesteImperia/Main_Python/ui_theme.py)** — kartu statistik baru di header admin, kolom **Tier** menampilkan badge grace/override, serta 2 tab admin baru **`Audit Transaksi`** dan **`Override Tier`** (komponen mandiri dengan event `select`, tidak menambah output transisi auth).

### Hasil Verifikasi
- `py_compile` modul terkait → OK; import seluruh modul → `ALL_IMPORTS_OK`.
- Suite baru [verify_bank_admin_phase5a.py](file:///C:/Users/hp/.gemini/antigravity/brain/0c784da6-d3f3-48b5-b8ba-c294729c41ff/scratch/verify_bank_admin_phase5a.py): **`ALL_BANK_ADMIN_PHASE5A_CHECKS_PASSED`**
  ```text
  Tier counts: {'regular': 2, 'premium': 2, 'priority': 1} | grace: 0 | overrides: 3
  Kas Admin income (pajak+biaya admin): Rp 47.100 | Cashback: Rp 6.000 | Net: Rp 41.100
  Audit rows: 9 | Admin audit log entries: 7
  ```
- Regresi: `verify_bank_tiers.py`, `verify_bank_premium_features.py`, `verify_bank_priority_features.py`, `verify_work_hub.py` → seluruhnya **PASSED** (`AUTH_OUTPUT_COUNT: 71`, parity `/work/` `112`).

---

## 14. Pembaruan Lanjutan — Admin `/bank` Tahap 5B (Pengaturan Parameter Tier Dinamis / *No-Code Config*)

Admin bank kini dapat mengubah seluruh aturan inti tier langsung dari tab **`Pengaturan Tier`** tanpa mengubah kode, dengan jaminan **forward-only** (tidak mengubah riwayat transaksi lama, cashback lama, refund reversal historis, maupun tanggal kedaluwarsa masa tenggang yang sedang berjalan). `AUTH_OUTPUT_COUNT = 71` tetap terjaga.

### Perubahan File
1. **`[MODIFY]` [bank_tier_engine.py](file:///d:/CelesteImperia/Main_Python/bank_tier_engine.py)**:
   - Menambah `DEFAULT_TIER_CONFIG`, `sanitize_tier_config()`, dan `validate_tier_config()` (validasi ketat: menolak bool/NaN/string kosong/non-numerik, `premium_min_balance_rp >= 1`, `priority_min_balance_rp > premium_min_balance_rp`, `downgrade_grace_days 1..365`, kuota `0..10.000`, cashback `0..50%`, kurs FX `USD/SGD/EUR/JPY >= 1`).
   - Menambah parameter opsional `tier_config` pada `determine_eligible_tier()`, `evaluate_customer_tier()`, dan `build_tier_public_summary()`.
   - Menyimpan `downgrade_grace_days` pada `tier_state` saat masa tenggang baru dimulai agar grace period yang sedang aktif tetap memakai durasi & tanggal kedaluwarsa awalnya (*forward-only*).
2. **`[MODIFY]` [bank_benefits_engine.py](file:///d:/CelesteImperia/Main_Python/bank_benefits_engine.py)**:
   - Menambah parameter opsional `tier_config` pada `get_tier_benefits()`, `get_monthly_transfer_quota()`, `quote_transfer_charges()`, `calculate_purchase_cashback()`, `apply_purchase_cashback()`, dan `build_benefits_public_summary()`.
   - `reverse_purchase_cashback()` tetap membalikkan nominal `cashback_rp` historis dari `applied_benefits`.
3. **`[MODIFY]` [bank_service.py](file:///d:/CelesteImperia/Main_Python/bank_service.py)**:
   - Migrasi otomatis `ledger["tier_config"]` di `_empty_ledger_store()` & `_load_ledger_unlocked()`.
   - API baru: `get_tier_config()`, `update_tier_config()` (admin-only, validasi penuh, tercatat di `admin_audit_log` sebagai `TIER_CONFIG_UPDATE`), dan `reset_tier_config_to_default()`.
   - Meneruskan `tier_config=ledger["tier_config"]` di seluruh titik evaluasi tier, kuota, cashback, dan AUM, serta menambah `cashback_rate_pct` ke `gateway_get_tax_info()`.
4. **`[MODIFY]` [bank_priority_features.py](file:///d:/CelesteImperia/Main_Python/bank_priority_features.py), [bank_premium_features.py](file:///d:/CelesteImperia/Main_Python/bank_premium_features.py), [billing.py](file:///d:/CelesteImperia/Main_Python/billing.py), & [ui.py](file:///d:/CelesteImperia/Main_Python/ui.py)**:
   - Menambah `get_fx_reference_rates(tier_config=None)` agar konversi baru & valuasi Wealth Dashboard membaca kurs FX dinamis sementara riwayat `fx_transactions` lama tetap menyimpan `rate_idr` historis.
   - Menghapus angka *hardcode* pada pesan *locked state* Premium & Priority, rekomendasi Personal Banking Advisor, dan ringkasan estimasi cashback checkout `/app`.
5. **`[MODIFY]` [bank_admin_features.py](file:///d:/CelesteImperia/Main_Python/bank_admin_features.py) & [bank_portal.py](file:///d:/CelesteImperia/Main_Python/bank_portal.py)**:
   - Menambah label `TIER_CONFIG_UPDATE` & `render_tier_config_summary_md()`.
   - Menghapus angka *hardcode* pada banner tier, kebijakan transfer, kartu *locked state*, Advanced Report, dan dropdown kurs FX.
   - Menambah **Tab Admin 5: `Pengaturan Tier`** (ambang saldo, grace period, kuota & cashback per tier, kurs FX, tombol Simpan / Muat Ulang / Reset Default). Menggunakan `DEFAULT_TIER_CONFIG` saat build UI agar tidak ada efek samping file saat import.

### Hasil Verifikasi
- `py_compile` seluruh 10 modul terkait → OK (`exit=0`); import seluruh modul → `ALL_IMPORTS_OK`.
- Suite baru [verify_bank_admin_phase5b.py](file:///C:/Users/hp/.gemini/antigravity/brain/0c784da6-d3f3-48b5-b8ba-c294729c41ff/scratch/verify_bank_admin_phase5b.py): **`ALL_BANK_ADMIN_PHASE5B_CHECKS_PASSED`**
  ```text
  Final cashback promo total: Rp 7.000 | Audit rows: 8
  Config audit log entries: 3 | AUTH_OUTPUT_COUNT: 71
  ```
- Regresi penuh (`exit=0`):
  - `verify_bank_admin_phase5a.py` → **`ALL_BANK_ADMIN_PHASE5A_CHECKS_PASSED`**
  - `verify_bank_tiers.py` → **`ALL_BANK_TIER_PHASE1_AND_PHASE2_CHECKS_PASSED`** (`AUTH_OUTPUT_COUNT: 71`)
  - `verify_bank_premium_features.py` → **`ALL_BANK_PREMIUM_PHASE3_CHECKS_PASSED`** (`AUTH_OUTPUT_COUNT: 71`)
  - `verify_bank_priority_features.py` → **`ALL_BANK_PRIORITY_PHASE4_CHECKS_PASSED`** (`AUTH_OUTPUT_COUNT: 71`)
  - `verify_work_hub.py` → **`ALL_SLOT_AND_ADMIN_E2E_CHECKS_PASSED`** (parity `/work/` `112`)

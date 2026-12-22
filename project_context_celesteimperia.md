# CelesteImperia — Project Context & AI Coding Guidelines

> **Catatan untuk AI Assistant (VS Code / Antigravity):**
> Baca dokumen ini sebelum memodifikasi kode apa pun. Pertahankan arsitektur, nama variabel, dan aturan bisnis yang sudah disepakati di bawah ini agar perubahan tidak merusak integrasi antar modul.

## 1. Gambaran Umum Proyek
**CelesteImperia** adalah aplikasi lokal **AI Image Generator** berbasis CPU dengan sistem autentikasi terpadu, sistem kredit 2 kantong, langganan berdurasi (`Pro` / `Ultra`), serta portal keuangan simulasi terpisah bernama **Celeste Bank**.

- **Folder Proyek:** `D:\CelesteImperia\Main_Python\`
- **Folder Data:** `D:\CelesteImperia\data\`
- **Stack:** Python, FastAPI + Uvicorn, Gradio 6.0 (Catatan: `UserWarning` mengenai parameter `theme`/`css` yang dipindahkan ke `launch()` pada Gradio 6.0 bersifat non-fatal; server tetap berjalan normal).
- **Perintah Menjalankan Server:** `python main.py` (satu server untuk semua layanan):
  - `GET /` → redirect ke `/app/`
  - `/app/` → Antarmuka utama **AI Image Generator** (`ui.py`)
  - `/bank/` → Antarmuka **Celeste Bank & Portal Kerja** (`bank_portal.py`)

---

## 2. Arsitektur File Utama

| File | Peran & Status |
| :--- | :--- |
| `main.py` | **Selesai.** Entrypoint FastAPI + Uvicorn yang me-mount `ui.demo` di `/app` dan `bank_demo` di `/bank`. |
| `config.py` | **Selesai.** Konfigurasi path, daftar model, dan `DEFAULT_SETTINGS` (termasuk harga paket dummy 7/30 hari & bonus 20%). |
| `settings_store.py` | **Selesai.** Manajemen `app_settings.json`, aturan tier, harga paket (`price_7d`, `price_30d`), dan persentase bonus 30 hari (`subscription_30d_bonus_pct`). |
| `auth.py` | **Selesai.** Autentikasi terpadu (`users.json`) untuk `/app/` & `/bank/`, manajemen sesi, `tier_expires_at`, dan auto-downgrade ke `free` saat masa aktif berakhir. |
| `credit_system.py` | **Selesai (v3).** Sistem kredit 2 kantong (`credit_ledger.json`) dengan auto-migrasi dari v2. |
| `generator.py` | **Selesai.** Sudah diselaraskan dengan `credit_system.py` v3 (`get_balances`, `charge_credits`, `refund_credits`, `record_gen_time`, `record_unlimited_usage`). |
| `billing.py` | **Selesai.** Backend simulasi keuangan (`billing.json`): kartu debit fiktif, saldo `Rp`, misi kerja klik singkat, deposit bebas, mutasi, kotak masuk OTP 6 digit, checkout 2 langkah, dan invoice. |
| `bank_portal.py` | **Selesai.** Antarmuka web khusus **Celeste Bank & Portal Kerja** (login pakai akun `users.json` yang sama). |
| `ui.py` | **Sedang Diselesaikan (Tahap 3B).** Antarmuka utama `/app/` termasuk tab `Paket & Pembayaran` dan `Panel Admin`. |

---

## 3. Aturan Bisnis & Keputusan Desain (WAJIB DIPATUHI)

### A. Sistem Kredit 2 Kantong (`credit_system.py` v3)
- **`daily_balance`**: Kuota harian sesuai tier aktif, otomatis direset ke `daily_quota` setiap pergantian hari.
- **`bonus_balance`**: Menyimpan bonus sekali pakai (+20% dari kuota harian untuk pembelian paket 30 hari) dan top-up Admin. **Tidak hangus** saat pergantian hari maupun saat downgrade/expired.
- **Urutan Potong**: Selalu potong `daily_balance` terlebih dahulu, baru `bonus_balance` jika kurang.
- **Refund**: Jika proses generate atau simpan PNG gagal, kredit dikembalikan secara presisi ke kantong asalnya (`charged_daily` & `charged_bonus`).

### B. Sistem Keuangan Simulasi (`Celeste Bank`)
- **Mode Simulasi Lokal**: Mata uang memakai Rupiah (`Rp`) fiktif. **Jangan** pernah meminta atau menyimpan nomor kartu asli atau CVV asli.
- **Keamanan Kartu Demo**: Nomor fiktif wajib diawali `9999` (16 digit). Yang disimpan di `billing.json` hanya `last4` dan hash PBKDF2-SHA256 dari CVV simulasi.
- **Misi Kerja & Deposit**: Untuk saat ini berupa klik singkat (`WORK_JOBS`) + form deposit bebas `Rp` agar user mudah mengisi saldo simulasi.
- **Batasan Panel Admin**: Tab Admin **tidak** mengelola saldo `Rp` milik user. Admin hanya mengatur aturan tier, harga paket 7/30 hari, persentase bonus 30 hari, dan melihat laporan invoice secara *read-only*.

### C. Langganan & Checkout 2 Langkah (CVV → OTP)
- **Harga Dummy Awal** (dapat diubah di Panel Admin):
  - **PRO**: 7 Hari `Rp 15.000` | 30 Hari `Rp 49.000` (**+20% bonus kuota harian**)
  - **ULTRA**: 7 Hari `Rp 35.000` | 30 Hari `Rp 99.000` (**+20% bonus kuota harian**)
- **Alur Checkout**:
  1. Validasi hak pembelian (downgrade ditolak selama tier lebih tinggi masih aktif), verifikasi CVV simulasi, dan cek kecukupan saldo `Rp` (belum dipotong).
  2. Kirim kode **OTP 6 digit** ke `otp_inbox` di **Celeste Bank** milik user terkait (berlaku 5 menit, maksimal 3 kali salah, sekali pakai).
  3. Setelah OTP valid: potong saldo `Rp` secara atomik, catat mutasi `LANGGANAN`, aktifkan/perpanjang `tier_expires_at`, sesuaikan `daily_balance`, tambahkan bonus 20% (khusus 30 hari) ke `bonus_balance`, dan terbitkan **Invoice `LUNAS`**.
- **Auto-Downgrade**: Saat `require_session()` mendeteksi `tier_expires_at` sudah lewat, akun otomatis turun ke `free`, `daily_balance` menyesuaikan kuota `free`, dan `bonus_balance` tetap aman.

---

## 4. Status Terakhir & Tugas yang Tersisa (`ui.py`)

Bagian yang **sudah terpasang** di `ui.py`:
- Seluruh `import` baru (`auth`, `billing`, `credit_system`, `settings_store`).
- Helper & handler Tahap 3B-1 (termasuk `do_sync_billing_on_session` dan `do_sync_admin_billing_on_session`).
- State `pending_checkout_state = gr.State(None)`.
- Tabel user Admin 5 kolom (`admin_users_table`), dropdown `admin_tier_duration`, dan wiring `save_user_tier_btn.click`.
- Dua Accordion baru di Panel Admin: `Harga Paket Langganan & Bonus 30 Hari` dan `Laporan Transaksi / Invoice (Read-Only)`.

Tugas yang **masih perlu diselesaikan** di `ui.py`:
1. **Perbaiki indentasi Tab `💳 Paket & Pembayaran`**: Saat ini menjorok 4 spasi terlalu ke kanan (masuk ke dalam `tab_img2img`). Harus digeser mundur 4 spasi agar sejajar dengan tab utama lainnya (12 spasi).
2. **Pasang event handler Tahap 3B-3** di bagian bawah `with gr.Blocks(...)`:
   - `checkout_plan_tier.change`, `checkout_duration.change` → `do_preview_checkout`
   - `billing_refresh_btn.click` → `do_refresh_billing_tab`
   - `checkout_start_btn.click` → `do_initiate_checkout`
   - `checkout_cancel_btn.click` → `do_cancel_checkout`
   - `checkout_confirm_btn.click` → `do_confirm_checkout`
   - `admin_save_sub_btn.click` → `do_save_subscription_settings`
   - `admin_invoices_refresh_btn.click` → `do_refresh_admin_invoices`
3. **Tambahkan `.then(...)` sinkronisasi** (`do_sync_billing_on_session` dan `do_sync_admin_billing_on_session`) pada `setup_btn.click`, `login_btn.click`, dan `logout_btn.click`.
4. **(Opsional)** Kirim argumen `user.get("tier_expires_at")` pada pemanggilan `_format_header(...)` di `do_toggle_unlimited` dan `_build_enter_app_updates`.

### Nama Variabel Asli Penting di `ui.py`
Gunakan nama asli ini (jangan pakai placeholder):
- State sesi: `session_token_state`
- State checkout: `pending_checkout_state`
- Header user: `user_header_md`
- Saldo kredit: `balance_display`
- Tombol auth: `setup_btn`, `login_btn`, `logout_btn`

---

## 5. Cara Verifikasi
Jalankan di dalam folder `D:\CelesteImperia\Main_Python`:
```bash
# 1. Cek tidak ada error import / sintaks
python -c "import ui, bank_portal, main; print('OK')"

# 2. Jalankan server lokal
python main.py
```
Lalu uji alur end-to-end:
1. Buka `http://127.0.0.1:7860/bank/`, login akun non-admin, buat kartu demo, dan ambil misi kerja / deposit Rp.
2. Buka `http://127.0.0.1:7860/`, login akun yang sama, masuk ke tab `💳 Paket & Pembayaran`, pilih paket, masukkan CVV, dan kirim OTP.
3. Cek kode OTP 6 digit di `/bank/` → `📩 Kotak Masuk OTP`.
4. Konfirmasi OTP di `/app/` hingga muncul Struk Pembayaran Digital (`LUNAS`) dan saldo kredit/masa aktif terbarui.
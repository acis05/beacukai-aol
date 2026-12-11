# BeaBridge.id v4.0.4
- Sinkron master, transaksi dan opname berjalan di thread server; browser menerima redirect segera. Riwayat dan checkpoint batch tersimpan di database. Progress batch dan jumlah respons API diperbarui tiap 4 detik.
- Transaksi dibagi per modul dan tujuh hari (kecuali mode tanpa filter). Resume manual mengulang batch gagal, bukan batch yang sudah selesai. Master dan opname masing-masing satu batch atomik; jika terputus harus dibaca ulang. Tidak ada batas jumlah record tetap, tetapi RAM dan batas API tetap berlaku.
- Retry GET untuk gangguan jaringan, HTTP 429/500/502/503/504 (maksimum 4 percobaan). PostgreSQL advisory lock mencegah pekerjaan ganda dan perubahan koneksi saat sinkron. SQLite hanya untuk pengujian satu proses.
- Favicon, access log Uvicorn dinonaktifkan agar query OAuth tidak tercatat oleh Uvicorn (log proxy Railway terpisah).
- Mapping dan laporan lama dipertahankan; item adjustment tetap membutuhkan validasi arah mutasi. Tidak mengubah Accurate.
## Deploy
Backup PostgreSQL, hentikan sinkron lama, replace seluruh file source dengan ZIP ini, commit/push dan redeploy Railway. Pertahankan DATABASE_URL, SESSION_SECRET, ADMIN_PASSWORD, variabel OAuth dan PUBLIC_ORIGIN. Tabel baru dibuat otomatis. Jangan reset database. Jalankan satu replica. Buka Dashboard > Sinkron master barang, lalu Riwayat sinkronisasi. Jika redeploy saat pekerjaan berjalan, buka status dan klik Lanjutkan.
## Pengujian
python -m unittest test_sync_jobs test_bc_mapping. Uji lokal SQLite dengan respons mock; belum diuji API Accurate asli atau PostgreSQL Railway. Progress master/opname tidak memiliki persentase per barang. Data master/opname masih dikumpulkan di memori sebelum commit. Riwayat menampilkan 100 pekerjaan dan 30 hasil batch terakhir. Tidak ada worker terpisah atau auto-resume setelah restart.

# BeaBridge.id v4.0
Update dari v3.9. Upload seluruh isi ZIP ke root repository yang sama. Jangan mengganti DATABASE_URL atau SESSION_SECRET. Backup PostgreSQL dahulu.

- PUBLIC_ORIGIN=https://app.beabridge.id (HTTPS valid wajib), HTTPS_ONLY=true. Origin dinormalisasi; Referer dipakai hanya bila Origin tidak dikirim. Origin asing/null tetap ditolak. Tidak mempercayai X-Forwarded-Host dari klien.
- ACCURATE_REDIRECT_URI=https://app.beabridge.id/oauth/callback harus sama dengan Accurate Developer.
- Login baru: username admin, password ADMIN_PASSWORD Railway. User lama tetap ada. Session disimpan di database, berlaku 12 jam; logout mencabut session tanpa memutus Accurate. Admin dapat membuat/reset password dan role dengan menyimpan username yang sama, menonaktifkan atau menghapus user. Role EXIM lama tetap dipertahankan: laporan dan dokumen BC; Operator: sinkron dan laporan; Viewer: laporan saja.
- Tidak menghapus mutasi, master atau dokumen BC. Tabel login_sessions dan disabled_users dibuat otomatis. Putuskan Accurate tetap menghapus token lokal saja, bukan transaksi atau pilihan database tersimpan.
- Uji lokal SQLite: login admin/viewer, logout, akses terlarang, Origin asing, disconnect lokal. Belum diuji di Railway/PostgreSQL atau API Accurate live. Gunakan rate limiting pada proxy untuk login sebelum membuka akses publik. Laporan tetap draft.

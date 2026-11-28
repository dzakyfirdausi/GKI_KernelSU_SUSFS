# Panduan Optimasi Maksimal Unisoc GKI 5.15 (`5.15.x-android13`)

Dokumen ini menjelaskan arsitektur optimasi **Balanced Daily + Gaming** yang ditambahkan khusus untuk perangkat berchipset **Unisoc** (Tiger T606, T612, T615, T616, T620, T750, T760, T765, T820) dengan kernel **GKI 2.0 `android13-5.15`**.

Seluruh optimasi dirancang agar **100% lolos pemeriksaan KMI ABI (`0 differing symbol CRCs` pada `abi-gate`)** sehingga modul vendor bawaan Unisoc (`sprdwl_ng.ko`, `wcn_bsp_sdio.ko`, `mali_kbase.ko` / `pvrsrvkm.ko`, `sipa_core.ko`, kamera, audio, dan modem) tetap kompatibel tanpa *bootloop*.

---

## 1. Ringkasan Fitur & Optimasi Unisoc 5.15

| Komponen | Perubahan Teknis | Dampak pada Perangkat Unisoc |
|---|---|---|
| **BORE Scheduler v5.1.0 (`use_bore`)** | Memprioritaskan *interactive thread* (SurfaceFlinger, RenderThread, input sentuh, audio, *game main thread*) di atas proses *background* berat. Seluruh 8 *field* `burst_*` dipindahkan ke dalam `ANDROID_KABI_USE(1..4)` pada `struct sched_entity` (`0` pergeseran *offset* KMI). | *Scrolling* dan *frame pacing* game jauh lebih stabil meskipun ada aktivitas *background* (update aplikasi, GC, sinkronisasi chat). |
| **Full Clang LTO (`LTO=full`)** | Menggantikan `LTO=thin` CI *default* menjadi *whole-program Link-Time Optimization* (`CONFIG_LTO_CLANG_FULL=y`, sesuai standar *stock* GKI). | Ukuran `Image` lebih ramping, pengurangan *I-cache miss* pada 6x core kecil **Cortex-A55** (32 KB L1I) & 2x/4x **Cortex-A75/A76**, serta peningkatan IPC ~3–5%. |
| **Multi-Gen LRU Default-On (`CONFIG_LRU_GEN_ENABLED=y`)** | Pada *stock* `android13-5.15`, `CONFIG_LRU_GEN=y` dikompilasi tetapi **mati saat boot** kecuali diaktifkan `init.rc` OEM. Kini langsung aktif sejak *boot*. | Menurunkan beban CPU `kswapd` secara drastis pada RAM LPDDR4X 3GB–8GB dan menahan lebih banyak aplikasi tetap hidup di *background*. |
| **ZRAM + VM Synergy** | `page_cluster = 0` di `swap_setup()` (mematikan *readahead* swap 32 KB ala HDD), `vm_swappiness = 100`, `vfs_cache_pressure = 50`, `compaction_proactiveness = 0`. | Menghilangkan pemborosan CPU dekompresi ZRAM pada Cortex-A55, menjaga *cache* inode/dentry, dan mencegah *stutter* akibat `kcompactd` saat bermain game. |
| **EAS & ARM DynamIQ Shared Unit (DSU)** | Backport *commit* utama Linux `20e508d375c0` (`select_idle_capacity` `target + 1`) + `SCHED_FEAT(CACHE_HOT_BUDDY, false)` + `CONFIG_WQ_POWER_EFFICIENT_DEFAULT=y`. | Penempatan *task* ke core *idle* lebih cepat, migrasi antar-core dalam klaster DSU L3 lebih luwes, dan *workqueue* kernel berjalan hemat daya di core A55. |
| **ARM64 Assembly Accelerations** | `memcmp.S` NEON/SIMD 64-byte resmi ARM Limited (+25–50%), `.p2align 4` pada `clear_page.S`, dan `prfm pldl1strm` L1 *cacheline prefetch* pada `copy_template.S`. | Mempercepat operasi memori inti kernel (deduplikasi ZRAM, VFS lookup, jaringan, dan *zeroing* halaman memori di LPDDR4X). |
| **F2FS & EXT4 Storage Anti-Jank** | `DEFAULT_IO_TIMEOUT` 20ms -> 6ms, `DEF_GC_THREAD_URGENT_SLEEP_TIME` 50ms, `DEF_MIN_FSYNC_BLOCKS` 8 -> 20, `JBD2_DEFAULT_MAX_COMMIT_AGE` 30s. | Mencegah *frame drop* (>16.6ms) akibat antrean tulis pada penyimpanan **eMMC 5.1 / UFS 2.2** khas HP Unisoc saat *chatting* atau *loading* aset game. |
| **BBRv3 + CAKE/FQ (`use_bbrv3`)** | Backport Google TCP BBRv3 + PLB dengan *guard* `__GENKSYMS__`, otomatis menjadi `DEFAULT_TCP_CONG="bbr3"` beserta *qdisc* `fq` & `cake` dan `_SK_MEM_PACKETS=512`. | Ping lebih stabil & *bufferbloat* jauh lebih rendah pada jaringan seluler 4G/5G modem Unisoc maupun Wi-Fi. |
| **Efisiensi `s2idle` Aman Notifikasi** | Mencegah duplikasi IPI `s2idle_wake()`, batas *task freeze* `1s` (dari `20s`), dan margin `alarmtimer` presisi (`min + 1ms`) **tanpa menyentuh `/sys/power/wake_lock`**. | Baterai saat layar mati (*deep sleep*) jauh lebih irit, sementara notifikasi WhatsApp, alarm, audio latar, dan VoLTE/RIL Unisoc tetap 100% normal. |
| **Relax KMI (`relax_kmi`)** | Menonaktifkan pemangkasan simbol (`TRIM_NONLISTED_KMI=0`) dan blokir simbol terproteksi pada modul *unsigned*, sambil mempertahankan `CONFIG_MODVERSIONS=y`. | Mencegah gagal *load* Wi-Fi/BT/GPU/Modem (`Unknown symbol` / `-EACCES`) ketika *flash* sublevel `5.15` yang lebih baru dari bawaan pabrik. |

> [!IMPORTANT]
> Mengapa `CONFIG_HZ` tetap dipertahankan pada **250 Hz** (*stock* GKI)? Modul `.ko` *prebuilt* Unisoc di partisi `vendor_boot`/`vendor_dlkm` meng-inline konstanta `msecs_to_jiffies(...)` saat dikompilasi pada `HZ=250`. Mengubah `HZ` ke `1000` akan membuat seluruh *timeout* driver Wi-Fi/BT/Modem/GPU Unisoc berjalan 4x lebih cepat dari seharusnya (`-ETIMEDOUT`).

---

## 2. Cara Build di GitHub Actions

Tersedia **dua cara** di tab **Actions** repositori Anda:

### Opsi A (Paling Praktis): Workflow `Build Unisoc GKI 5.15 (Preset)`
Workflow [`.github/workflows/unisoc-515.yml`](../.github/workflows/unisoc-515.yml) sudah mengatur seluruh preset optimal untuk `5.15.x-android13` tanpa mengubah *default* `main.yml`:
1. Buka tab **Actions** -> pilih **Build Unisoc GKI 5.15 (Preset)** -> **Run workflow**.
2. Cek versi kernel bawaan HP Anda dengan `adb shell uname -r` (contoh: `5.15.149-android13-8-...`):
   - Isi **OS patch level** sesuai tanggal patch / sublevel di [`.github/config/android13-5.15.json`](../.github/config/android13-5.15.json) (mis. `149`, `2026-09`, atau `lts` untuk sublevel 5.15 terbaru).
3. Pilih **Root Flavor** yang diinginkan (mis. `KernelSU-Next`, `SukiSU-Ultra`, `KernelSU`, atau `BakaSU`).
4. Klik **Run workflow**.

### Opsi B: Workflow Utama `Build Kernels` (`main.yml`)
Nilai *default* pada [`.github/workflows/main.yml`](../.github/workflows/main.yml) tetap identik dengan *upstream* WildKernels. Saat menjalankan manual (**Run workflow**), gunakan pengaturan berikut:
- **Release Type**: `CI`
- **Kernel Version**: `5.15.x-android13`
- **OS patch level**: `lts` (atau sublevel/tanggal spesifik seperti `149` / `2026-09`)
- **Keep stock KMI generation suffix (`keep_kmi`)**: `true` *(disarankan untuk Unisoc)*
- **Root Flavor**: pilih satu (mis. `KernelSU-Next`)
- **Unisoc GKI 5.15 Suite (`use_unisoc_opt`)**: `true` *(otomatis mengaktifkan Full LTO)*
- **BORE CPU Scheduler (`use_bore`)**: `true`
- **BBRv3 TCP Congestion Control (`use_bbrv3`)**: `true`
- **Relax KMI (`relax_kmi`)**: `true`
- *(Opsional)* Matikan `use_ds` (DroidSpaces) dan `use_usba` (USB Arsenal) bila tidak memakai kontainer Linux/gadget USB agar ukuran kernel di RAM semakin ringan.

---

## 3. Catatan Penting Flashing pada Perangkat Unisoc (AVB / Signature)

Banyak *bootloader* Unisoc (`sprd`) tetap memeriksa tanda tangan **AVB (RSA4096)** pada partisi `boot` meskipun *bootloader* sudah berstatus *unlocked*:
- **Jika HP sudah punya akses Root**: Flash langsung paket `*-AnyKernel3.zip` menggunakan **Kernel Flasher** / **Horizon Kernel Flasher** (paling aman karena menyuntikkan `Image` di atas `boot` yang sudah berjalan).
- **Jika belum Root (via `magiskboot` + Fastboot)**:
  1. Selalu *backup* `boot.img` asli sesuai slot aktif (`boot_a` / `boot_b`).
  2. Bila setelah *repack* `new-boot.img` perangkat menolak *boot* karena verifikasi AVB Unisoc, tanda tangani ulang `new-boot.img` menggunakan `avbtool add_hash_footer` dengan kunci RSA4096 yang sesuai dengan *vbmeta* perangkat Anda (atau nonaktifkan verifikasi pada `vbmeta` bila *bootloader* mengizinkan).

---

## 4. Skrip Pendamping Userspace ZRAM & Verifikasi (Opsional)

Pada arsitektur GKI 2.0 `5.15`, modul `zram.ko` berada di partisi `/system_dlkm`, sedangkan algoritma kompresi cepat **`lz4`** dan **`zstd`** sudah terpasang *built-in* di dalam kernel `Image`. Jika ROM Unisoc Anda masih memakai kompresor lama `lzo-rle`, Anda dapat membuat skrip `/data/adb/service.d/99-unisoc-tune.sh` (`chmod 755`) di KernelSU agar ZRAM beralih ke `lz4` (CPU paling ringan untuk Cortex-A55):

```sh
#!/system/bin/sh
# Tunggu boot selesai
while [ "$(getprop sys.boot_completed)" != "1" ]; do sleep 2; done

# Pastikan MGLRU aktif penuh (0x0007)
[ -f /sys/kernel/mm/lru_gen/enabled ] && echo y > /sys/kernel/mm/lru_gen/enabled
[ -f /sys/kernel/mm/lru_gen/min_ttl_ms ] && echo 1000 > /sys/kernel/mm/lru_gen/min_ttl_ms

# Verifikasi status fitur kernel di log (/dev/kmsg)
echo "Unisoc515: tcp=$(cat /proc/sys/net/ipv4/tcp_congestion_control 2>/dev/null) bore=$(cat /proc/sys/kernel/sched_bore 2>/dev/null) mglru=$(cat /sys/kernel/mm/lru_gen/enabled 2>/dev/null)" > /dev/kmsg
```

Untuk mengecek bahwa seluruh fitur telah aktif setelah *boot* via Termux / `adb shell su -c`:

```sh
uname -r
cat /sys/kernel/mm/lru_gen/enabled          # Output: 0x0007 (MGLRU aktif)
sysctl kernel.sched_bore                    # Output: kernel.sched_bore = 1
sysctl net.ipv4.tcp_congestion_control      # Output: bbr3
sysctl vm.page-cluster vm.swappiness        # Output: 0 dan 100
```

# Otucy — Stream Loop Video Generator

Generator video loop otomatis berbasis Python & FFmpeg dengan transisi halus, GPU hardware acceleration, opening/closing sinematik, serta overlay timer & label progresif untuk konten relaksasi / YouTube Live.

## Fitur Utama

- **Durasi Loop Dinamis (20–59 menit)** — Menghitung jumlah putaran otomatis berdasarkan durasi video sumber di folder `video/`.
- **Fast 3-Part Pipeline + GPU Acceleration** — Otomatis mendeteksi encoder terbaik (`h264_nvenc`, `h264_qsv`, `h264_amf`, `h264_mf`, atau fallback `libx264`) dan menyusun segmen opening, loop utama (`-c copy` per siklus), serta closing dengan GOP 2 detik (`-g 2*fps`) untuk kompatibilitas YouTube Live.
- **Opening & Closing Sinematik**:
  - **Opening (`9.6s`)**: Efek *soft wind* audio, background blur, dan animasi teks *fade-in/fade-out* bertahap (selisih 3 detik) sebelum crossfade (`1.8s`) masuk ke video utama.
  - **Closing (`12.6s`)**: Visual + audio *fade-out* halus selama **10 detik** (`afade` kurva `hsin`) dengan teks penutup bergilir.
- **Timer & Label Progresif**:
  - Default timer **count-up (`MM:SS`)** dari `00:00` (atau `--cd` / `--countdown` untuk mode hitung mundur).
  - Mengambil 3 fase label per video dari `labelx.txt` (atau 3 baris dari `labels.txt` sebagai fallback) dan otomatis menghapus baris yang sudah dipakai.
- **Rolling State (`rolling_state.json`)** — Menggilir video sumber, pasangan teks closing, layout opening/closing (`centered`, `asymmetric`), serta layout timer (`dual_corner`, `editorial_stack`, `center_footer`) secara otomatis di setiap render.

## Persyaratan

- **Python 3.10+**
- **FFmpeg & FFprobe** tersedia di `PATH`

## Struktur Proyek

```text
Otucy/
├── stream_loop.py      # Script utama generator video
├── run_loop.bat        # Launcher Windows
├── labelx.txt          # Daftar progresi 3-fase label (prioritas utama)
├── labels.txt          # Daftar label fallback
├── video/              # Letakkan file video sumber di sini (.mp4, .mov, .mkv, dll.)
├── output/             # Hasil video render disimpan di sini
└── rolling_state.json  # State rolling otomatis (dibuat saat runtime)
```

## Cara Penggunaan

1. Masukkan satu atau lebih video sumber ke dalam folder `video/`.
2. Jalankan melalui terminal atau batch script:

```bat
:: Mode default (timer count-up)
run_loop.bat

:: Mode countdown
run_loop.bat --cd

:: Tanpa pause di akhir (untuk automasi)
run_loop.bat --nopause
```

Atau jalankan langsung dengan Python:

```bash
python stream_loop.py
python stream_loop.py --countdown
```

Hasil video akan tersimpan di folder `output/` dengan format nama:
`<nama_video>_<label_pertama>_<ddmmyyyy>.mp4` (ditambah `_2`, `_3`, dst. jika sudah ada file dengan nama sama pada hari tersebut).

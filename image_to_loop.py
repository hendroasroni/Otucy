import argparse
import json
import math
import random
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from PIL import Image, ImageFilter

BASE_DIR = Path(__file__).resolve().parent
IMAGES_DIR = BASE_DIR / "images"
AUDIO_DIR = BASE_DIR / "audio"
OUTPUT_DIR = BASE_DIR / "output"
STATE_FILE = BASE_DIR / "rolling_state.json"
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
AUDIO_EXTENSIONS = {".mp3", ".wav", ".aac", ".m4a", ".flac", ".ogg", ".opus"}

WIDTH = 1920
HEIGHT = 1080


@dataclass
class SnowParticle:
    x0: float
    y0: float
    vy_cycles: int
    vx_cycles: int
    flutter_amp: float
    flutter_freq: int
    flutter_phase: float
    sprite_idx: int


def detect_encoder(preset_override: str | None = None) -> tuple[str, list[str], str]:
    """Pick hardware h264_qsv if available, otherwise libx264."""
    try:
        res = subprocess.run(
            ["ffmpeg", "-hide_banner", "-encoders"],
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        )
        if "h264_qsv" in res.stdout:
            test = subprocess.run(
                [
                    "ffmpeg", "-y", "-f", "lavfi", "-i", "color=black:s=128x128:d=0.1",
                    "-c:v", "h264_qsv", "-f", "null", "-",
                ],
                capture_output=True,
                timeout=10,
            )
            if test.returncode == 0:
                return "h264_qsv", ["-preset", "medium", "-global_quality", "19"], "nv12"
    except Exception:
        pass
    preset = preset_override or "medium"
    return "libx264", ["-preset", preset, "-crf", "18"], "yuv420p"


def build_snow_sprites() -> list[Image.Image]:
    """Create pure white/warm-glow radial snow sprites with zero dark halo."""
    # (diameter, radius_sigma, peak_alpha) - large canvas prevents box clipping
    specs = [
        (16, 1.8, 125),  # tiny crisp distant flake
        (24, 3.0, 145),  # small soft flake
        (36, 4.8, 110),  # medium soft bokeh flake
        (52, 7.2, 75),   # large airy out-of-focus snow glow
    ]
    sprites: list[Image.Image] = []
    for size, sigma, peak_alpha in specs:
        center = (size - 1) / 2.0
        alpha_mask = Image.new("L", (size, size), 0)
        px = alpha_mask.load()
        assert px is not None
        two_sigma2 = 2.0 * sigma * sigma
        for y in range(size):
            dy = y - center
            for x in range(size):
                dx = x - center
                r2 = dx * dx + dy * dy
                val = peak_alpha * math.exp(-r2 / two_sigma2)
                # Smoothly fade to 0 before sprite edge so there is never a box edge
                edge_dist = math.sqrt(r2) / (size / 2.0)
                if edge_dist >= 1.0:
                    val = 0.0
                elif edge_dist > 0.7:
                    val *= max(0.0, (1.0 - edge_dist) / 0.3)
                px[x, y] = int(round(val))

        # Pure warm-white RGB everywhere (never black!) so blurred edges stay bright
        r = Image.new("L", (size, size), 255)
        g = Image.new("L", (size, size), 252)
        b = Image.new("L", (size, size), 244)
        sprites.append(Image.merge("RGBA", (r, g, b, alpha_mask)))
    return sprites


def generate_particles(count: int, seed: int = 42) -> list[SnowParticle]:
    """Generate seamless-looping snow particles over 1 full cycle."""
    rng = random.Random(seed)
    particles: list[SnowParticle] = []
    for _ in range(count):
        particles.append(
            SnowParticle(
                x0=rng.uniform(0, WIDTH),
                y0=rng.uniform(0, HEIGHT),
                vy_cycles=rng.choice([1, 1, 1, 2]),
                vx_cycles=rng.choice([0, 0, 1]),
                flutter_amp=rng.uniform(8.0, 26.0),
                flutter_freq=rng.choice([1, 2]),
                flutter_phase=rng.uniform(0, 2 * math.pi),
                sprite_idx=rng.choices([0, 1, 2, 3], weights=[40, 35, 18, 7])[0],
            )
        )
    return particles


def prepare_cover_image(src_path: Path, target_w: int = 2160, target_h: int = 1215) -> Image.Image:
    """Resize/crop source image cleanly above 1080p so sway has zero black borders."""
    img = Image.open(src_path).convert("RGB")
    src_w, src_h = img.size
    low_res = src_w < WIDTH or src_h < HEIGHT
    if low_res:
        print(
            f"[WARN] Resolusi gambar ({src_w}x{src_h}) di bawah 1080p; "
            "menerapkan auto-sharpen ringan setelah upscale (disarankan >= 1920x1080)."
        )
    scale = max(target_w / src_w, target_h / src_h)
    new_w = int(round(src_w * scale))
    new_h = int(round(src_h * scale))
    resized = img.resize((new_w, new_h), Image.Resampling.LANCZOS)
    if low_res:
        resized = resized.filter(ImageFilter.UnsharpMask(radius=1.2, percent=95, threshold=3))
    left = (new_w - target_w) // 2
    top = (new_h - target_h) // 2
    return resized.crop((left, top, left + target_w, top + target_h))


def render_sway_snow_video(
    image_path: Path,
    output_path: Path,
    duration_sec: float = 15.0,
    fps: int = 25,
    snow_count: int = 110,
    sway_strength: float = 1.0,
    with_audio: bool = True,
    preset: str | None = None,
) -> None:
    """Render seamless-looping 1080p video from a still image with gentle sway + falling snow."""
    total_frames = int(round(duration_sec * fps))
    base_img = prepare_cover_image(image_path)
    base_w, base_h = base_img.size
    sprites = build_snow_sprites() if snow_count > 0 else []
    particles = generate_particles(snow_count) if snow_count > 0 else []

    enc_name, enc_args, pix_fmt = detect_encoder(preset_override=preset)
    print(f"[INFO] Gambar sumber : {image_path.name}")
    print(f"[INFO] Output        : {output_path}")
    print(f"[INFO] Durasi / FPS  : {duration_sec:.1f}s ({total_frames} frame @ {fps} fps)")
    print(f"[INFO] Encoder       : {enc_name} | Salju: {snow_count} partikel | Audio: {'soft wind' if with_audio else 'tanpa audio'}")

    output_path.parent.mkdir(parents=True, exist_ok=True)

    cmd = [
        "ffmpeg", "-y",
        "-f", "rawvideo",
        "-vcodec", "rawvideo",
        "-pix_fmt", "rgb24",
        "-s", f"{WIDTH}x{HEIGHT}",
        "-r", str(fps),
        "-i", "-",
    ]

    if with_audio:
        # Seamless 15s ambient wind: generate 18s and crossfade tail->head for 3s
        cmd.extend([
            "-f", "lavfi",
            "-i", (
                f"anoisesrc=color=pink:r=44100:d={duration_sec + 3.0:.3f},"
                "aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo,"
                "lowpass=f=320,highpass=f=55,volume=0.055,"
                f"atrim=0:{duration_sec + 3.0:.3f},asetpts=PTS-STARTPTS"
            ),
            "-filter_complex",
            (
                f"[1:a]asplit=2[a_head][a_tail];"
                f"[a_head]atrim=0:{duration_sec:.3f},asetpts=PTS-STARTPTS[a_main];"
                f"[a_tail]atrim={duration_sec:.3f}:{duration_sec + 3.0:.3f},asetpts=PTS-STARTPTS,"
                f"afade=t=out:st=0:d=3.0[a_wrap];"
                f"[a_main]afade=t=in:st=0:d=3.0[a_main_in];"
                f"[a_main_in][a_wrap]amix=inputs=2:duration=first:normalize=0[aout]"
            ),
            "-map", "0:v",
            "-map", "[aout]",
            "-c:a", "aac",
            "-b:a", "192k",
        ])
    else:
        cmd.extend(["-map", "0:v", "-an"])

    cmd.extend([
        "-c:v", enc_name,
        *enc_args,
        "-pix_fmt", pix_fmt,
        "-g", str(fps * 2),
        "-movflags", "+faststart",
        "-t", f"{duration_sec:.3f}",
        str(output_path),
    ])

    t0 = time.perf_counter()
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    assert proc.stdin is not None

    cx_base = base_w / 2.0
    cy_base = base_h / 2.0
    cx_out = WIDTH / 2.0
    cy_out = HEIGHT / 2.0

    static_crop = base_img.crop((
        (base_w - WIDTH) // 2,
        (base_h - HEIGHT) // 2,
        (base_w - WIDTH) // 2 + WIDTH,
        (base_h - HEIGHT) // 2 + HEIGHT,
    ))

    try:
        for i in range(total_frames):
            t_norm = i / total_frames  # 0.0 -> <1.0 (exact 1.0 at loop boundary)
            phase = 2.0 * math.pi * t_norm

            if sway_strength > 0:
                dx = 24.0 * sway_strength * math.sin(phase)
                dy = 10.0 * sway_strength * math.sin(2.0 * phase)
                zoom = 1.02 + 0.012 * sway_strength * (0.5 - 0.5 * math.cos(phase))
                inv_scale = 1.0 / zoom
                a = inv_scale
                b = 0.0
                c = (cx_base + dx) - cx_out * inv_scale
                d = 0.0
                e = inv_scale
                f = (cy_base + dy) - cy_out * inv_scale
                frame_rgb = base_img.transform(
                    (WIDTH, HEIGHT),
                    Image.Transform.AFFINE,
                    (a, b, c, d, e, f),
                    resample=Image.Resampling.BILINEAR,
                )
            else:
                frame_rgb = static_crop

            if particles:
                frame = frame_rgb.convert("RGBA")
                overlay = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
                for p in particles:
                    px = (
                        p.x0
                        + p.vx_cycles * WIDTH * t_norm
                        + p.flutter_amp * math.sin(p.flutter_freq * phase + p.flutter_phase)
                    ) % WIDTH
                    py = (p.y0 + p.vy_cycles * HEIGHT * t_norm) % HEIGHT
                    sprite = sprites[p.sprite_idx]
                    half_w = sprite.width / 2.0
                    half_h = sprite.height / 2.0
                    base_ix = int(round(px - half_w))
                    base_iy = int(round(py - half_h))

                    x_offsets = [0]
                    if base_ix < 0:
                        x_offsets.append(WIDTH)
                    elif base_ix + sprite.width > WIDTH:
                        x_offsets.append(-WIDTH)

                    y_offsets = [0]
                    if base_iy < 0:
                        y_offsets.append(HEIGHT)
                    elif base_iy + sprite.height > HEIGHT:
                        y_offsets.append(-HEIGHT)

                    for ox in x_offsets:
                        for oy in y_offsets:
                            overlay.alpha_composite(sprite, (base_ix + ox, base_iy + oy))

                composed = Image.alpha_composite(frame, overlay).convert("RGB")
            else:
                composed = frame_rgb

            proc.stdin.write(composed.tobytes())

            if (i + 1) % 75 == 0 or i + 1 == total_frames:
                print(f"[PROGRESS] {i + 1}/{total_frames} frame ({(i + 1) * 100 // total_frames}%)")

        proc.stdin.close()
        stderr_out = proc.stderr.read().decode("utf-8", errors="replace") if proc.stderr else ""
        ret = proc.wait()
        if ret != 0:
            raise RuntimeError(f"FFmpeg error ({ret}): {stderr_out[-800:]}")
    except Exception:
        proc.kill()
        raise

    elapsed = time.perf_counter() - t0
    size_mb = output_path.stat().st_size / (1024 * 1024)
    print(f"[OK] Selesai dalam {elapsed:.1f} detik -> {output_path} ({size_mb:.2f} MB)")


def pick_rolling_audios(audio_dir: Path, state_file: Path, count: int) -> tuple[int, list[Path]]:
    """Pick `count` audio files in rolling round-robin order from audio_dir."""
    if not audio_dir.exists():
        return -1, []
    audios = sorted(
        (p for p in audio_dir.iterdir() if p.is_file() and p.suffix.lower() in AUDIO_EXTENSIONS),
        key=lambda p: p.name.lower(),
    )
    if not audios:
        return -1, []

    last_idx = -1
    if state_file.exists():
        try:
            data = json.loads(state_file.read_text(encoding="utf-8"))
            val = data.get("last_audio_index")
            if isinstance(val, int):
                last_idx = val
        except (json.JSONDecodeError, OSError):
            last_idx = -1

    picked: list[Path] = []
    idx = last_idx
    for _ in range(min(count, len(audios))):
        idx = (idx + 1) % len(audios)
        picked.append(audios[idx])
    return idx, picked


def save_audio_rolling_state(state_file: Path, audio_index: int) -> None:
    """Update last_audio_index in rolling_state.json without overwriting other keys."""
    data: dict[str, object] = {}
    if state_file.exists():
        try:
            loaded = json.loads(state_file.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except (json.JSONDecodeError, OSError):
            data = {}
    data["last_audio_index"] = audio_index
    state_file.write_text(json.dumps(data, indent=2), encoding="utf-8")


def probe_duration(path: Path) -> float:
    """Return media duration in seconds using ffprobe."""
    res = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration",
            "-of", "csv=p=0", str(path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return float(res.stdout.strip())


def combine_loop_with_rolling_audio(
    loop_clip: Path,
    audio_tracks: list[Path],
    output_path: Path,
) -> None:
    """Crossfade & normalize audio_tracks, then -c:v copy loop_clip to match full audio duration."""
    print(f"[INFO] Menggabungkan {len(audio_tracks)} audio rolling: {', '.join(a.name for a in audio_tracks)}")
    with tempfile.TemporaryDirectory(prefix="img_audio_") as td:
        mixed_wav = Path(td) / "mixed.wav"
        cmd_mix = ["ffmpeg", "-y"]
        for track in audio_tracks:
            cmd_mix.extend(["-i", str(track)])

        fc = [
            f"[{i}:a]aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo,asetpts=PTS-STARTPTS[a{i}]"
            for i in range(len(audio_tracks))
        ]
        if len(audio_tracks) == 1:
            fc.append("[a0]loudnorm=I=-16:TP=-1.5:LRA=11[anorm]")
        else:
            prev = "[a0]"
            for i in range(1, len(audio_tracks)):
                nxt = f"[ax{i}]" if i < len(audio_tracks) - 1 else "[amix]"
                fc.append(f"{prev}[a{i}]acrossfade=d=3.0:c1=tri:c2=tri{nxt}")
                prev = nxt
            fc.append("[amix]loudnorm=I=-16:TP=-1.5:LRA=11[anorm]")

        cmd_mix.extend([
            "-filter_complex", ";".join(fc),
            "-map", "[anorm]", "-ar", "44100", "-c:a", "pcm_s16le", str(mixed_wav),
        ])
        subprocess.run(cmd_mix, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        audio_dur = probe_duration(mixed_wav)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [
                "ffmpeg", "-y",
                "-stream_loop", "-1", "-i", str(loop_clip),
                "-i", str(mixed_wav),
                "-map", "0:v", "-map", "1:a",
                "-t", f"{audio_dur:.3f}",
                "-c:v", "copy",
                "-c:a", "aac", "-b:a", "192k",
                "-movflags", "+faststart",
                str(output_path),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        size_mb = output_path.stat().st_size / (1024 * 1024)
        print(f"[OK] Bahan mentah siap ({audio_dur/60.0:.2f} menit, {size_mb:.2f} MB) -> {output_path}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Ubah gambar menjadi video loop 15s dengan sway lembut & salju.")
    parser.add_argument("--input", type=Path, default=None, help="Path gambar input (default: gambar pertama di images/).")
    parser.add_argument("--output", type=Path, default=None, help="Path video output.")
    parser.add_argument("--duration", type=float, default=15.0, help="Durasi loop visual dalam detik (default: 15.0).")
    parser.add_argument("--fps", type=int, default=25, help="Frame rate (default: 25).")
    parser.add_argument("--snow", type=int, default=110, help="Jumlah partikel salju (default: 110).")
    parser.add_argument("--sway", type=float, default=1.0, help="Intensitas sway (default: 1.0).")
    parser.add_argument("--no-audio", action="store_true", help="Tanpa audio ambient.")
    parser.add_argument("--preset", type=str, default=None, help="Override preset libx264 (mis. veryfast).")
    parser.add_argument("--rolling-audio", type=int, default=0, help="Opsi A: gabungkan dengan N audio rolling dari audio/ (mis. 3).")
    parser.add_argument("--audio-files", type=Path, nargs="*", default=None, help="Daftar file audio spesifik untuk digabung.")
    parser.add_argument("--video-clip", type=Path, default=None, help="Pakai klip 15s yang sudah ada (skip render ulang gambar).")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.input is not None:
        src = args.input.resolve()
    else:
        imgs = sorted(
            p for p in IMAGES_DIR.iterdir()
            if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS
        ) if IMAGES_DIR.exists() else []
        if not imgs and args.video_clip is None:
            print(f"[ERROR] Tidak ada gambar di {IMAGES_DIR}")
            return 1
        src = imgs[0] if imgs else args.video_clip.resolve()

    explicit_tracks = [p.resolve() for p in (args.audio_files or []) if p.exists()]
    if explicit_tracks or args.rolling_audio > 0:
        if explicit_tracks:
            tracks = explicit_tracks
            audio_idx = -1
        else:
            audio_idx, tracks = pick_rolling_audios(AUDIO_DIR, STATE_FILE, args.rolling_audio)
            if not tracks:
                print(f"[ERROR] Tidak ada file audio di {AUDIO_DIR}")
                return 1
        out = args.output.resolve() if args.output else (OUTPUT_DIR / f"{src.stem}_raw_audio{len(tracks)}x.mp4")

        if args.video_clip is not None and args.video_clip.exists():
            combine_loop_with_rolling_audio(args.video_clip.resolve(), tracks, out)
        else:
            with tempfile.TemporaryDirectory(prefix="img_loop_") as td:
                tmp_clip = Path(td) / "loop_15s.mp4"
                render_sway_snow_video(
                    image_path=src,
                    output_path=tmp_clip,
                    duration_sec=args.duration,
                    fps=args.fps,
                    snow_count=args.snow,
                    sway_strength=args.sway,
                    with_audio=False,
                    preset=args.preset,
                )
                combine_loop_with_rolling_audio(tmp_clip, tracks, out)

        if audio_idx >= 0:
            save_audio_rolling_state(STATE_FILE, audio_idx)
        return 0

    out = args.output.resolve() if args.output else (OUTPUT_DIR / f"{src.stem}_sway_snow_{int(round(args.duration))}s.mp4")
    render_sway_snow_video(
        image_path=src,
        output_path=out,
        duration_sec=args.duration,
        fps=args.fps,
        snow_count=args.snow,
        sway_strength=args.sway,
        with_audio=not args.no_audio,
        preset=args.preset,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

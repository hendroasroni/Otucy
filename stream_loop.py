import argparse
import json
import math
import random
import re
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
VIDEO_DIR = BASE_DIR / "video"
AUDIO_DIR = BASE_DIR / "audio"
OUTPUT_DIR = BASE_DIR / "output"
FONTS_DIR = BASE_DIR / "fonts"
STATE_FILE = BASE_DIR / "rolling_state.json"
LABELS_FILE = BASE_DIR / "labels.txt"
LABELX_FILE = BASE_DIR / "labelx.txt"

VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".flv", ".m4v"}
AUDIO_EXTENSIONS = {".mp3", ".wav", ".aac", ".m4a", ".flac", ".ogg", ".opus"}
MIN_DURATION_SEC = 10 * 60  # 10 minutes
MAX_DURATION_SEC = 15 * 60  # 15 minutes
FADE_DURATION_SEC = 3.0
INTRO_DURATION_SEC = 9.6
OUTRO_DURATION_SEC = 12.6
XFADE_DURATION_SEC = 1.8
INTRO_OFFSET_SEC = INTRO_DURATION_SEC - XFADE_DURATION_SEC  # 7.8

CLOSING_PAIRS: list[tuple[str, str]] = [
    ("May Peace Remain in Your Heart", "ALHAMDULILLAH  •  SESSION COMPLETE"),
    ("Thank You for Listening", "SUBSCRIBE FOR DAILY PEACEFUL DHIKR"),
    ("Rest Easy in Allah’s Care", "UNTIL WE MEET AGAIN"),
]
LAYOUT_MODES: tuple[str, ...] = ("centered", "asymmetric")
TIMER_LAYOUT_MODES: tuple[str, ...] = ("dual_corner", "editorial_stack", "center_footer")


@dataclass
class VideoInfo:
    duration: float
    width: int
    height: int
    video_codec: str
    r_frame_rate: str
    timescale: int | None
    has_audio: bool
    audio_sample_rate: str | None
    audio_channels: int | None


@dataclass
class EncoderConfig:
    name: str
    label: str
    extra_args: list[str]
    pix_fmt: str


ENCODER_CANDIDATES: dict[str, list[EncoderConfig]] = {
    "h264": [
        EncoderConfig("h264_nvenc", "NVIDIA NVENC (GPU)", ["-preset", "p4", "-cq", "20"], "yuv420p"),
        EncoderConfig("h264_qsv", "Intel QSV (GPU)", ["-preset", "medium", "-global_quality", "20"], "nv12"),
        EncoderConfig("h264_amf", "AMD AMF (GPU)", ["-quality", "balanced", "-rc", "cqp", "-qp_i", "20", "-qp_p", "20"], "yuv420p"),
        EncoderConfig("h264_mf", "Windows MediaFoundation (GPU/HW)", [], "nv12"),
        EncoderConfig("libx264", "CPU (libx264)", ["-preset", "medium", "-crf", "20"], "yuv420p"),
    ],
    "hevc": [
        EncoderConfig("hevc_nvenc", "NVIDIA NVENC HEVC (GPU)", ["-preset", "p4", "-cq", "22"], "yuv420p"),
        EncoderConfig("hevc_qsv", "Intel QSV HEVC (GPU)", ["-preset", "medium", "-global_quality", "22"], "nv12"),
        EncoderConfig("hevc_amf", "AMD AMF HEVC (GPU)", ["-quality", "balanced", "-rc", "cqp", "-qp_i", "22", "-qp_p", "22"], "yuv420p"),
        EncoderConfig("libx265", "CPU (libx265)", ["-preset", "medium", "-crf", "22"], "yuv420p"),
    ],
}


def get_video_files(video_dir: Path) -> list[Path]:
    """Return sorted list of supported video files in video_dir."""
    if not video_dir.exists():
        return []
    files = [
        p for p in video_dir.iterdir()
        if p.is_file() and p.suffix.lower() in VIDEO_EXTENSIONS
    ]
    return sorted(files, key=lambda p: p.name.lower())


def pick_rolling_video(videos: list[Path], state_file: Path) -> Path:
    """Pick the next video in rolling (round-robin) order based on saved state."""
    last_name = None
    if state_file.exists():
        try:
            data = json.loads(state_file.read_text(encoding="utf-8"))
            last_name = data.get("last_video")
        except (json.JSONDecodeError, OSError):
            last_name = None

    names = [v.name for v in videos]
    if last_name in names:
        next_idx = (names.index(last_name) + 1) % len(videos)
    else:
        next_idx = 0

    return videos[next_idx]


def pick_rolling_closing(state_file: Path) -> tuple[int, tuple[str, str]]:
    """Pick the next closing text pair in rolling order based on saved state."""
    last_idx = -1
    if state_file.exists():
        try:
            data = json.loads(state_file.read_text(encoding="utf-8"))
            val = data.get("last_closing_index")
            if isinstance(val, int):
                last_idx = val
        except (json.JSONDecodeError, OSError):
            last_idx = -1

    next_idx = (last_idx + 1) % len(CLOSING_PAIRS)
    return next_idx, CLOSING_PAIRS[next_idx]


def pick_rolling_layout(state_file: Path) -> tuple[int, str]:
    """Pick the next opening/closing layout mode in rolling order."""
    last_idx = -1
    if state_file.exists():
        try:
            data = json.loads(state_file.read_text(encoding="utf-8"))
            val = data.get("last_layout_index")
            if isinstance(val, int):
                last_idx = val
        except (json.JSONDecodeError, OSError):
            last_idx = -1

    next_idx = (last_idx + 1) % len(LAYOUT_MODES)
    return next_idx, LAYOUT_MODES[next_idx]


def pick_rolling_timer_layout(state_file: Path) -> tuple[int, str]:
    """Pick the next timer/footer layout mode in rolling order."""
    last_idx = -1
    if state_file.exists():
        try:
            data = json.loads(state_file.read_text(encoding="utf-8"))
            val = data.get("last_timer_layout_index")
            if isinstance(val, int):
                last_idx = val
        except (json.JSONDecodeError, OSError):
            last_idx = -1

    next_idx = (last_idx + 1) % len(TIMER_LAYOUT_MODES)
    return next_idx, TIMER_LAYOUT_MODES[next_idx]


def get_audio_files(audio_dir: Path) -> list[Path]:
    """Return sorted list of supported audio files in audio_dir."""
    if not audio_dir.exists():
        return []
    files = [
        p for p in audio_dir.iterdir()
        if p.is_file() and p.suffix.lower() in AUDIO_EXTENSIONS
    ]
    return sorted(files, key=lambda p: p.name.lower())


def pick_rolling_audios(audios: list[Path], state_file: Path, count: int = 3) -> tuple[int, list[Path]]:
    """Pick `count` audio files in rolling round-robin order based on saved state."""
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
    take = min(count, len(audios))
    for _ in range(take):
        idx = (idx + 1) % len(audios)
        picked.append(audios[idx])
    return idx, picked


def save_rolling_state(
    state_file: Path,
    video_name: str,
    closing_index: int | None = None,
    layout_index: int | None = None,
    timer_layout_index: int | None = None,
    audio_index: int | None = None,
) -> None:
    """Persist the last processed video name, closing index, audio index, and layout indices."""
    payload: dict[str, object] = {
        "last_video": video_name,
        "updated_at": datetime.now().isoformat(timespec="seconds"),
    }
    if closing_index is not None:
        payload["last_closing_index"] = closing_index
    if layout_index is not None:
        payload["last_layout_index"] = layout_index
    if timer_layout_index is not None:
        payload["last_timer_layout_index"] = timer_layout_index
    if audio_index is not None:
        payload["last_audio_index"] = audio_index
    state_file.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def peek_next_labels(labels_file: Path, count: int = 3) -> list[str]:
    """Return up to `count` non-empty label lines from labels_file."""
    if not labels_file.exists():
        return []
    result: list[str] = []
    for line in labels_file.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped:
            result.append(stripped)
            if len(result) >= count:
                break
    return result


def consume_labels(labels_file: Path, used_labels: list[str]) -> None:
    """Remove each label in used_labels (one occurrence each) from labels_file."""
    if not labels_file.exists() or not used_labels:
        return
    to_remove = list(used_labels)
    remaining: list[str] = []
    for line in labels_file.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped in to_remove:
            to_remove.remove(stripped)
            continue
        remaining.append(stripped)
    content = "\n".join(remaining) + ("\n" if remaining else "")
    labels_file.write_text(content, encoding="utf-8")


def peek_label_batch(
    labelx_file: Path,
    labels_file: Path,
) -> tuple[list[str], Path | None, str | None]:
    """Read 3-part progression from labelx.txt first, falling back to 3 lines from labels.txt."""
    if labelx_file.exists():
        for line in labelx_file.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            parts = [p.strip() for p in stripped.split("|") if p.strip()]
            if parts:
                return parts[:3], labelx_file, stripped

    fallback = peek_next_labels(labels_file, count=3)
    if fallback:
        return fallback, labels_file, None
    return [], None, None


def probe_video(video_path: Path) -> VideoInfo:
    """Probe duration, video codec/fps/timescale, and audio stream details."""
    cmd = [
        "ffprobe",
        "-v", "error",
        "-show_entries",
        "format=duration:stream=codec_type,codec_name,width,height,r_frame_rate,time_base,sample_rate,channels",
        "-of", "json",
        str(video_path),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, check=True)
    info = json.loads(result.stdout)

    duration = float(info["format"]["duration"])
    video_stream = next(
        (s for s in info.get("streams", []) if s.get("codec_type") == "video"),
        None,
    )
    if not video_stream:
        raise ValueError("Tidak ada stream video ditemukan.")

    audio_stream = next(
        (s for s in info.get("streams", []) if s.get("codec_type") == "audio"),
        None,
    )

    timescale = None
    tb = video_stream.get("time_base", "")
    if tb.startswith("1/"):
        try:
            timescale = int(tb.split("/", 1)[1])
        except ValueError:
            timescale = None

    return VideoInfo(
        duration=duration,
        width=int(video_stream.get("width", 1920)),
        height=int(video_stream.get("height", 1080)),
        video_codec=video_stream.get("codec_name", "h264"),
        r_frame_rate=video_stream.get("r_frame_rate", "25/1"),
        timescale=timescale,
        has_audio=audio_stream is not None,
        audio_sample_rate=audio_stream.get("sample_rate") if audio_stream else None,
        audio_channels=audio_stream.get("channels") if audio_stream else None,
    )


def detect_best_encoder(target_codec: str) -> EncoderConfig:
    """Auto-detect the fastest working GPU (or fallback CPU) encoder."""
    codec_family = "hevc" if target_codec == "hevc" else "h264"
    candidates = ENCODER_CANDIDATES[codec_family]

    for enc in candidates:
        test_cmd = [
            "ffmpeg", "-y",
            "-f", "lavfi", "-i", "color=c=black:s=256x256:d=0.1",
            "-c:v", enc.name,
            "-f", "null", "-",
        ]
        try:
            res = subprocess.run(
                test_cmd,
                capture_output=True,
                text=True,
                timeout=10,
            )
            if res.returncode == 0:
                return enc
        except (subprocess.SubprocessError, OSError):
            continue

    return candidates[-1]


def compute_loop_plan(src_duration: float) -> tuple[int, float, bool]:
    """Compute (plays, total_duration, is_exact_multiple) for 30-59 minutes."""
    if src_duration <= 0:
        raise ValueError(f"Invalid source video duration: {src_duration}")

    min_plays = math.ceil(MIN_DURATION_SEC / src_duration)
    max_plays = math.floor(MAX_DURATION_SEC / src_duration)

    if min_plays <= max_plays:
        plays = random.randint(min_plays, max_plays)
        total_duration = plays * src_duration
        return plays, total_duration, True

    target = random.uniform(MIN_DURATION_SEC, MAX_DURATION_SEC)
    plays = max(1, math.ceil(target / src_duration))
    return plays, target, False


def build_segment_encode_cmd(
    input_path: Path,
    output_path: Path,
    info: VideoInfo,
    encoder: EncoderConfig,
    vf: str,
    af: str | None,
) -> list[str]:
    """Build ffmpeg command to re-encode a single loop segment matching source params."""
    cmd = [
        "ffmpeg", "-y",
        "-i", str(input_path),
        "-vf", vf,
        "-c:v", encoder.name,
        *encoder.extra_args,
        "-pix_fmt", encoder.pix_fmt,
        "-r", info.r_frame_rate,
    ]
    if info.timescale:
        cmd.extend(["-video_track_timescale", str(info.timescale)])

    if info.has_audio and af:
        cmd.extend(["-af", af, "-c:a", "aac", "-b:a", "192k"])
        if info.audio_sample_rate:
            cmd.extend(["-ar", str(info.audio_sample_rate)])
        if info.audio_channels:
            cmd.extend(["-ac", str(info.audio_channels)])
    else:
        cmd.append("-an")

    cmd.append(str(output_path))
    return cmd


def run_hybrid_loop(
    input_path: Path,
    output_path: Path,
    info: VideoInfo,
    encoder: EncoderConfig,
    plays: int,
    fade_sec: float = FADE_DURATION_SEC,
) -> None:
    """Re-encode only first (fade-in) & last (fade-out) loops; -c copy middle loops."""
    fade_out_start = max(0.0, info.duration - fade_sec)

    with tempfile.TemporaryDirectory(prefix="stream_loop_") as tmp_dir:
        tmp = Path(tmp_dir)
        fade_in_path = tmp / "01_fade_in.mp4"
        fade_out_path = tmp / "03_fade_out.mp4"
        concat_list = tmp / "concat_list.txt"

        print(f"[INFO] Encode segmen awal (fade-in {fade_sec:.0f}s) dengan {encoder.label}...")
        cmd_in = build_segment_encode_cmd(
            input_path=input_path,
            output_path=fade_in_path,
            info=info,
            encoder=encoder,
            vf=f"fade=t=in:st=0:d={fade_sec}",
            af=f"afade=t=in:st=0:d={fade_sec}" if info.has_audio else None,
        )
        subprocess.run(cmd_in, check=True)

        print(f"[INFO] Encode segmen akhir (fade-out {fade_sec:.0f}s) dengan {encoder.label}...")
        cmd_out = build_segment_encode_cmd(
            input_path=input_path,
            output_path=fade_out_path,
            info=info,
            encoder=encoder,
            vf=f"fade=t=out:st={fade_out_start:.3f}:d={fade_sec}",
            af=f"afade=t=out:st={fade_out_start:.3f}:d={fade_sec}" if info.has_audio else None,
        )
        subprocess.run(cmd_out, check=True)

        middle_count = max(0, plays - 2)
        lines = [f"file '{fade_in_path.as_posix()}'"]
        for _ in range(middle_count):
            lines.append(f"file '{input_path.as_posix()}'")
        lines.append(f"file '{fade_out_path.as_posix()}'")
        concat_list.write_text("\n".join(lines), encoding="utf-8")

        print(f"[INFO] Menggabungkan {plays}x loop ({middle_count}x middle via -c copy)...")
        concat_cmd = [
            "ffmpeg", "-y",
            "-f", "concat",
            "-safe", "0",
            "-i", str(concat_list),
            "-c", "copy",
            "-movflags", "+faststart",
            str(output_path),
        ]
        subprocess.run(concat_cmd, check=True)


def resolve_font_option() -> str:
    """Resolve custom font from fonts/ folder first, then Windows/Linux system fonts."""
    custom_fonts = []
    if FONTS_DIR.exists():
        custom_fonts = sorted(
            p for p in FONTS_DIR.iterdir()
            if p.is_file() and p.suffix.lower() in {".ttf", ".otf"}
        )

    font_candidates = [
        *custom_fonts,
        Path("C:/Windows/Fonts/consolab.ttf"),
        Path("C:/Windows/Fonts/consola.ttf"),
        Path("C:/Windows/Fonts/arial.ttf"),
        Path("/usr/share/fonts/truetype/noto/NotoMono-Regular.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        Path("/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
    ]
    font_file = next((p for p in font_candidates if p.exists()), None)
    if font_file is None:
        return ""
    escaped_font = font_file.as_posix().replace(":", "\\:")
    return f"fontfile='{escaped_font}':"


def resolve_title_font_option() -> str:
    """Resolve serif/display font for the opening title, falling back to default font."""
    for p in (
        Path("C:/Windows/Fonts/georgiab.ttf"),
        Path("C:/Windows/Fonts/timesbd.ttf"),
        Path("/usr/share/fonts/truetype/liberation/LiberationSerif-Bold.ttf"),
        Path("/usr/share/fonts/truetype/liberation/LiberationSerif-Regular.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf"),
    ):
        if p.exists():
            escaped = p.as_posix().replace(":", "\\:")
            return f"fontfile='{escaped}':"
    return resolve_font_option()


def resolve_sans_font_option() -> str:
    """Resolve clean sans-serif font for labels, falling back to default font."""
    for p in (
        Path("C:/Windows/Fonts/segoeui.ttf"),
        Path("C:/Windows/Fonts/arial.ttf"),
        Path("/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
        Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    ):
        if p.exists():
            escaped = p.as_posix().replace(":", "\\:")
            return f"fontfile='{escaped}':"
    return resolve_font_option()


def escape_drawtext(text: str) -> str:
    """Escape special characters for FFmpeg drawtext text= values."""
    # Replace ASCII apostrophe with typographic apostrophe so single-quoted drawtext never breaks
    return text.replace("\\", "\\\\").replace(":", "\\:").replace("'", "\u2019")


def build_timer_digit_filter(
    main_end: float,
    mode: str,
    styled: bool = False,
    start_offset: float = 0.0,
    time_shift: float = 0.0,
    timer_layout: str = "dual_corner",
) -> str:
    """Build continuous MM:SS timer filter that only fades in once at start_offset."""
    font_opt = resolve_font_option()
    gt = f"(t+{time_shift:.3f})" if time_shift > 0 else "t"

    if mode == "countdown":
        time_expr = f"max(0\\,{main_end:.3f}-{gt})"
    elif mode == "countup":
        time_expr = f"min({max(0.0, main_end - start_offset):.3f}\\,max(0\\,{gt}-{start_offset:.3f}))"
    else:
        raise ValueError(f"Unsupported timer mode: {mode}")

    enable_opt = f":enable='gte({gt}\\,{start_offset:.3f})'" if start_offset > 0 else ""
    fade_in = f"min(1\\,max(0\\,({gt}-{start_offset:.3f})/1.2))"
    mmss_expr = (
        f"%{{eif\\:trunc(({time_expr})/60)\\:d\\:2}}\\:"
        f"%{{eif\\:mod(trunc({time_expr})\\,60)\\:d\\:2}}"
    )

    if timer_layout == "editorial_stack":
        y_expr = f"h*0.920+10*(1-{fade_in})"
        return (
            f"drawtext={font_opt}text='{mmss_expr}':"
            f"fontsize=h*0.040:fontcolor=white@0.90:"
            f"shadowcolor=black@0.5:shadowx=2:shadowy=2:"
            f"x=w*0.042:y='{y_expr}':alpha='{fade_in}'{enable_opt}"
        )

    if timer_layout == "center_footer":
        y_expr = f"h-th/2-h*0.042+8*(1-{fade_in})"
        return (
            f"drawtext={font_opt}text='{mmss_expr}  •':"
            f"fontsize=h*0.025:fontcolor=white@0.72:"
            f"shadowcolor=black@0.55:shadowx=2:shadowy=2:"
            f"x=w*0.385:y='{y_expr}':alpha='{fade_in}'{enable_opt}"
        )

    # Default: dual_corner (MM:SS bottom-left, clean shadow)
    y_expr = f"h-th/2-h*0.055+10*(1-{fade_in})"
    return (
        f"drawtext={font_opt}text='{mmss_expr}':"
        f"fontsize=h*0.038:fontcolor=white@0.85:"
        f"shadowcolor=black@0.5:shadowx=2:shadowy=2:"
        f"x=w*0.03:y='{y_expr}':alpha='{fade_in}'{enable_opt}"
    )


def build_label_filter(
    label: str,
    styled: bool,
    seg_start: float,
    seg_end: float | None,
    fade_out_at_seg_end: bool,
    time_shift: float = 0.0,
    timer_layout: str = "dual_corner",
) -> str:
    """Build animated label drawtext (only label fades/drifts when switching)."""
    font_sans = resolve_sans_font_option()
    gt = f"(t+{time_shift:.3f})" if time_shift > 0 else "t"
    raw = label.strip().upper() if timer_layout == "editorial_stack" else label.strip()
    escaped_label = escape_drawtext(raw)

    if seg_end is not None:
        enable_opt = f":enable='gte({gt}\\,{seg_start:.3f})*lt({gt}\\,{seg_end:.3f})'"
    elif seg_start > 0:
        enable_opt = f":enable='gte({gt}\\,{seg_start:.3f})'"
    else:
        enable_opt = ""

    fade_in = f"min(1\\,max(0\\,({gt}-{seg_start:.3f})/1.2))"
    if fade_out_at_seg_end and seg_end is not None:
        fade_out = f"min(1\\,max(0\\,({seg_end:.3f}-{gt})/1.0))"
        alpha_val = f"min({fade_in}\\,{fade_out})"
    else:
        alpha_val = fade_in

    if timer_layout == "editorial_stack":
        y_expr = f"h*0.892+8*(1-{fade_in})"
        return (
            f"drawtext={font_sans}text='{escaped_label}':"
            f"fontsize=h*0.020:fontcolor=white@0.68:"
            f"shadowcolor=black@0.45:shadowx=1:shadowy=1:"
            f"x=w*0.042:y='{y_expr}':alpha='{alpha_val}'{enable_opt}"
        )

    if timer_layout == "center_footer":
        y_expr = f"h-th/2-h*0.042+8*(1-{fade_in})"
        return (
            f"drawtext={font_sans}text='{escaped_label}':"
            f"fontsize=h*0.025:fontcolor=white@0.72:"
            f"shadowcolor=black@0.55:shadowx=2:shadowy=2:"
            f"x=w*0.385+h*0.128:y='{y_expr}':alpha='{alpha_val}'{enable_opt}"
        )

    # Default: dual_corner (label bottom-right, right-aligned)
    y_expr = f"h-th/2-h*0.055+10*(1-{fade_in})"
    return (
        f"drawtext={font_sans}text='{escaped_label}':"
        f"fontsize=h*0.030:fontcolor=white@0.78:"
        f"shadowcolor=black@0.5:shadowx=2:shadowy=2:"
        f"x=w-tw-w*0.03:y='{y_expr}':alpha='{alpha_val}'{enable_opt}"
    )


def build_rotating_timer_filters(
    main_end: float,
    mode: str,
    styled: bool,
    labels: list[str],
    start_offset: float,
    plays: int = 1,
    src_duration: float = 0.0,
    time_shift: float = 0.0,
    window_end: float | None = None,
    timer_layout: str = "dual_corner",
) -> list[str]:
    """Emit vertical accent (if editorial_stack), continuous MM:SS timer, and rotating labels."""
    gt = f"(t+{time_shift:.3f})" if time_shift > 0 else "t"
    filters: list[str] = []
    if timer_layout == "editorial_stack":
        enable_line = f":enable='gte({gt}\\,{start_offset:.3f})'" if start_offset > 0 else ""
        filters.append(
            f"drawbox=x=iw*0.03:y=ih*0.892:w=2:h=ih*0.068:color=white@0.55:t=fill{enable_line}"
        )

    filters.append(
        build_timer_digit_filter(
            main_end,
            mode,
            styled=styled,
            start_offset=start_offset,
            time_shift=time_shift,
            timer_layout=timer_layout,
        )
    )

    effective_labels = [l.strip() for l in labels if l.strip()]
    if not effective_labels and styled:
        effective_labels = ["FOCUS" if mode == "countdown" else "SESSION"]
    if not effective_labels:
        return filters

    n = len(effective_labels)
    main_dur = max(1.0, main_end - start_offset)

    # Align label transitions to integer loop boundaries when plays >= n
    if plays >= n and src_duration > 0:
        base_loops, rem = divmod(plays, n)
        loop_counts = [base_loops + (1 if i < rem else 0) for i in range(n)]
        boundaries = [start_offset]
        acc = start_offset
        for count in loop_counts:
            acc += count * src_duration
            boundaries.append(acc)
        boundaries[-1] = main_end
    else:
        boundaries = [start_offset + (i * main_dur) / n for i in range(n + 1)]

    for idx, lbl in enumerate(effective_labels):
        seg_start = boundaries[idx]
        seg_end = boundaries[idx + 1]
        is_last = idx == n - 1
        if window_end is not None and seg_start >= window_end:
            continue
        if not is_last and seg_end <= time_shift:
            continue
        filters.append(
            build_label_filter(
                label=lbl,
                styled=styled,
                seg_start=seg_start,
                seg_end=None if is_last else seg_end,
                fade_out_at_seg_end=not is_last,
                time_shift=time_shift,
                timer_layout=timer_layout,
            )
        )
    return filters


def build_bookend_scene(
    bg_label: str,
    out_label: str,
    line_tag: str,
    title: str,
    subtitle: str,
    duration: float,
    is_opening: bool,
    layout: str,
    fps: str,
    video_height: int,
    font_title: str,
    font_mono: str,
) -> list[str]:
    """Build filtergraph parts for an opening or closing scene with 3s staggered text/blur fades."""
    if is_opening:
        t_in, t_hold, t_end = 0.0, 5.4, 6.6
        bg_fade = "fade=t=in:st=3.0:d=1.8"
        title_size = "h*0.056"
    else:
        t_in, t_hold, t_end = 0.8, 5.4, 6.6
        fade_out_d = min(10.0, duration - 2.6)
        bg_fade = f"fade=t=out:st={max(0.0, duration - fade_out_d):.3f}:d={fade_out_d:.3f}"
        title_size = "h*0.052"

    t_line_in = max(0.0, t_in - 0.2)
    a_title = f"if(lt(t\\,{t_in})\\,0\\,if(lt(t\\,{t_in+1.4})\\,(t-{t_in})/1.4\\,if(lt(t\\,{t_hold})\\,1\\,if(lt(t\\,{t_end})\\,({t_end}-t)/1.2\\,0))))"
    a_sub = f"if(lt(t\\,{t_in+0.5})\\,0\\,if(lt(t\\,{t_in+1.7})\\,(t-{t_in+0.5})/1.2\\,if(lt(t\\,{t_hold-0.1})\\,1\\,if(lt(t\\,{t_end-0.1})\\,({t_end-0.1}-t)/1.2\\,0))))"

    if layout == "asymmetric":
        bar_w, bar_h = 3, max(48, (int(video_height * 0.14) // 2) * 2)
        bar_alpha = (
            f"if(lt(T\\,{t_line_in})\\,0\\,"
            f"if(lt(T\\,{t_hold})\\,if(lte(abs(Y-H/2)\\,(H/2)*min(1\\,(T-{t_line_in})/1.1))\\,185\\,0)\\,"
            f"if(lt(T\\,{t_end})\\,185*({t_end}-T)/1.2\\,0)))"
        )
        y_title = f"h*0.41-16*min(1\\,max(0\\,(t-{t_in})/1.3))"
        y_sub = f"h*0.50-10*min(1\\,max(0\\,(t-{t_in+0.5})/1.2))"
        x_expr = "w*0.10"
        overlay_pos = "x=W*0.08:y=H*0.39"
    else:
        bar_w, bar_h = 460, 2
        bar_alpha = (
            f"if(lt(T\\,{t_line_in})\\,0\\,"
            f"if(lt(T\\,{t_hold})\\,if(lte(abs(X-W/2)\\,(W/2)*min(1\\,(T-{t_line_in})/1.2))\\,160\\,0)\\,"
            f"if(lt(T\\,{t_end})\\,160*({t_end}-T)/1.2\\,0)))"
        )
        y_title = f"h*0.42-18*min(1\\,max(0\\,(t-{t_in})/1.4))"
        y_sub = f"h*0.52-10*min(1\\,max(0\\,(t-{t_in+0.5})/1.2))"
        x_expr = "(w-text_w)/2"
        overlay_pos = "x=(W-w)/2:y=H*0.49"

    bg_faded = f"{bg_label}_faded"
    return [
        f"[{bg_label}]{bg_fade}[{bg_faded}]",
        (
            f"color=c=white:s={bar_w}x{bar_h}:r={fps}:d={duration},format=rgba,"
            f"geq=r=255:g=255:b=255:a='{bar_alpha}'[{line_tag}]"
        ),
        (
            f"[{bg_faded}][{line_tag}]overlay={overlay_pos}:shortest=1,"
            f"drawtext={font_title}text='{title}':"
            f"fontsize={title_size}:fontcolor=white@0.95:x={x_expr}:y='{y_title}':alpha='{a_title}',"
            f"drawtext={font_mono}text='{subtitle}':"
            f"fontsize=h*0.022:fontcolor=white@0.72:x={x_expr}:y='{y_sub}':alpha='{a_sub}'[{out_label}]"
        ),
    ]


def compute_gop_size(r_frame_rate: str, seconds: int = 2) -> int:
    """Compute keyframe interval (GOP) for YouTube Live (2s recommended)."""
    try:
        if "/" in r_frame_rate:
            num, den = r_frame_rate.split("/", 1)
            fps = float(num) / float(den)
        else:
            fps = float(r_frame_rate)
    except (ValueError, ZeroDivisionError):
        fps = 25.0
    return max(1, int(round(fps * seconds)))


def _append_encode_flags(cmd: list[str], info: VideoInfo, encoder: EncoderConfig) -> None:
    """Append consistent video/audio encoding flags (including 2s GOP for YouTube Live)."""
    gop = compute_gop_size(info.r_frame_rate, seconds=2)
    cmd.extend([
        "-c:v", encoder.name,
        *encoder.extra_args,
        "-g", str(gop),
        "-pix_fmt", encoder.pix_fmt,
        "-r", info.r_frame_rate,
    ])
    if info.timescale:
        cmd.extend(["-video_track_timescale", str(info.timescale)])

    if info.has_audio:
        cmd.extend(["-c:a", "aac", "-b:a", "192k"])
        if info.audio_sample_rate:
            cmd.extend(["-ar", str(info.audio_sample_rate)])
        if info.audio_channels:
            cmd.extend(["-ac", str(info.audio_channels)])
    else:
        cmd.append("-an")


def build_rolling_audio_master(
    audio_tracks: list[Path],
    target_duration: float,
    out_wav: Path,
    sr: str = "44100",
    ch_layout: str = "stereo",
) -> None:
    """Crossfade & loudness-normalize rolling audio tracks and loop to exact target_duration."""
    playlist_wav = out_wav.parent / "playlist_raw.wav"
    cmd_mix = ["ffmpeg", "-y"]
    for track in audio_tracks:
        cmd_mix.extend(["-i", str(track)])

    fc: list[str] = []
    for idx in range(len(audio_tracks)):
        fc.append(
            f"[{idx}:a]aformat=sample_fmts=fltp:sample_rates={sr}:channel_layouts={ch_layout},"
            f"asetpts=PTS-STARTPTS[a{idx}]"
        )

    if len(audio_tracks) == 1:
        fc.append("[a0]loudnorm=I=-16:TP=-1.5:LRA=11[anorm]")
    else:
        prev = "[a0]"
        for idx in range(1, len(audio_tracks)):
            nxt = f"[ax{idx}]" if idx < len(audio_tracks) - 1 else "[amixed]"
            fc.append(f"{prev}[a{idx}]acrossfade=d=3.0:c1=tri:c2=tri{nxt}")
            prev = nxt
        fc.append("[amixed]loudnorm=I=-16:TP=-1.5:LRA=11[anorm]")

    cmd_mix.extend([
        "-filter_complex", ";".join(fc),
        "-map", "[anorm]", "-ar", sr, "-c:a", "pcm_s16le", str(playlist_wav),
    ])
    subprocess.run(cmd_mix, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    subprocess.run(
        [
            "ffmpeg", "-y", "-stream_loop", "-1", "-i", str(playlist_wav),
            "-af", f"atrim=0:{target_duration:.3f},asetpts=PTS-STARTPTS",
            "-c:a", "pcm_s16le", str(out_wav),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _run_fast_three_part_loop(
    input_path: Path,
    output_path: Path,
    info: VideoInfo,
    encoder: EncoderConfig,
    plays: int,
    loop_duration: float,
    timer_mode: str | None,
    styled: bool,
    labels_list: list[str],
    closing_pair: tuple[str, str],
    layout: str,
    timer_layout: str = "dual_corner",
    audio_tracks: list[Path] | None = None,
) -> None:
    """Render opening, main loop (no xfade overhead), and closing separately, then concat -c copy."""
    head_main = 3.6
    tail_main = 10.2
    mid_dur = loop_duration - head_main - tail_main
    main_end = INTRO_OFFSET_SEC + loop_duration

    font_mono = resolve_font_option()
    font_title = resolve_title_font_option()
    opening_title = escape_drawtext(labels_list[0] if labels_list else "Peaceful Dhikr Session")
    final_duration = INTRO_OFFSET_SEC + loop_duration + OUTRO_DURATION_SEC - XFADE_DURATION_SEC
    sub_minutes = max(1, int(round(final_duration / 60.0)))
    opening_sub = f"{sub_minutes} MINUTES  •  MINDFUL REMEMBRANCE"
    closing_title = escape_drawtext(closing_pair[0])
    closing_sub = escape_drawtext(closing_pair[1])

    blur_chain = f"scale=480:270,gblur=sigma=9,scale={info.width}:{info.height},eq=brightness=-0.16:saturation=0.75"
    sr = info.audio_sample_rate or "44100"
    ch_layout = "mono" if info.audio_channels == 1 else "stereo"

    def build_ui_chain(in_pad: str, out_pad: str, seg_dur: float, time_shift: float) -> list[str]:
        ui = []
        if timer_mode:
            ui.extend(
                build_rotating_timer_filters(
                    main_end,
                    timer_mode,
                    styled=styled,
                    labels=labels_list,
                    start_offset=INTRO_OFFSET_SEC,
                    plays=plays,
                    src_duration=info.duration,
                    time_shift=time_shift,
                    window_end=time_shift + seg_dur,
                    timer_layout=timer_layout,
                )
            )
        if not styled:
            if ui:
                return [f"{in_pad}{','.join(ui)}{out_pad}"]
            return [f"{in_pad}null{out_pad}"]

        gt = f"(t+{time_shift:.3f})" if time_shift > 0 else "t"
        bar_x = f"-({gt}/{main_end:.3f})*w" if timer_mode == "countdown" else f"-w+({gt}/{main_end:.3f})*w"
        suffix = f",{','.join(ui)}" if ui else ""
        return [
            f"{in_pad}drawbox=x=0:y=ih-4:w=iw:h=4:color=white@0.15:t=fill[bg]",
            f"color=c=white@0.65:s={info.width}x4:r={info.r_frame_rate}:d={seg_dur:.3f}[bar]",
            f"[bg][bar]overlay=x='{bar_x}':y=H-h:shortest=1{suffix}{out_pad}",
        ]

    with tempfile.TemporaryDirectory(prefix="stream_fast_") as tmp_dir:
        tmp = Path(tmp_dir)
        p_open = tmp / "01_opening.mp4"
        p_main = tmp / "02_main.mp4"
        p_close = tmp / "03_closing.mp4"
        concat_list = tmp / "concat.txt"

        tracks = [t for t in (audio_tracks or []) if t.exists()]
        master_audio: Path | None = None
        if tracks:
            master_audio = tmp / "master_audio.wav"
            print(f"[INFO] Menyiapkan 3 audio rolling ({len(tracks)} track) + acrossfade & normalisasi...")
            build_rolling_audio_master(tracks, loop_duration, master_audio, sr=sr, ch_layout=ch_layout)
        has_any_audio = info.has_audio or master_audio is not None

        # 1. Opening + first 3.5s of main
        open_seg_dur = INTRO_OFFSET_SEC + head_main
        fc_open = [
            f"[0:v]{blur_chain}[intro_bg]",
            *build_bookend_scene(
                "intro_bg", "intro_v", "line_in", opening_title, opening_sub,
                INTRO_DURATION_SEC, True, layout, info.r_frame_rate, info.height, font_title, font_mono,
            ),
            f"[intro_v][1:v]xfade=transition=fade:duration={XFADE_DURATION_SEC}:offset={INTRO_OFFSET_SEC}[joined_in]",
            *build_ui_chain("[joined_in]", "[vout]", open_seg_dur, time_shift=0.0),
        ]
        cmd_open = [
            "ffmpeg", "-y",
            "-stream_loop", "-1", "-t", f"{INTRO_DURATION_SEC:.3f}", "-i", str(input_path),
            "-stream_loop", str(max(0, plays - 1)), "-t", f"{head_main:.3f}", "-i", str(input_path),
        ]
        if master_audio is not None:
            cmd_open.extend(["-i", str(master_audio)])
        if has_any_audio:
            src_audio_expr = (
                f"[2:a]atrim=start=0:duration={head_main:.3f},asetpts=PTS-STARTPTS[a_head_src]"
                if master_audio is not None
                else "[1:a]anull[a_head_src]"
            )
            fc_open.extend([
                (
                    f"anoisesrc=r={sr}:color=pink:amplitude=0.18:d={INTRO_DURATION_SEC},"
                    f"aformat=channel_layouts={ch_layout},highpass=f=120,lowpass=f=750,"
                    f"tremolo=f=0.22:d=0.45,afade=t=in:st=0:d=1.8[wind_in]"
                ),
                src_audio_expr,
                f"[wind_in][a_head_src]acrossfade=d={XFADE_DURATION_SEC}[aout]",
            ])
            cmd_open.extend(["-filter_complex", ";".join(fc_open), "-map", "[vout]", "-map", "[aout]"])
        else:
            cmd_open.extend(["-filter_complex", ";".join(fc_open), "-map", "[vout]"])
        _append_encode_flags(cmd_open, info, encoder)
        cmd_open.append(str(p_open))
        print("[INFO] 1/3 Encode opening + transisi masuk...")
        subprocess.run(cmd_open, check=True)

        # 2. Main loop (fast path: no xfade, no gblur, exact trim without dup frame drift)
        mid_shift = open_seg_dur
        head_mod = head_main % info.duration
        fc_main = [
            f"[0:v]trim=start={head_mod:.3f}:duration={mid_dur:.3f},setpts=PTS-STARTPTS[m_in]",
            *build_ui_chain("[m_in]", "[vout]", mid_dur, time_shift=mid_shift),
        ]
        cmd_main = [
            "ffmpeg", "-y",
            "-stream_loop", str(max(0, plays - 1)), "-i", str(input_path),
        ]
        if master_audio is not None:
            cmd_main.extend(["-i", str(master_audio)])
        if has_any_audio:
            if master_audio is not None:
                fc_main.append(f"[1:a]atrim=start={head_main:.3f}:duration={mid_dur:.3f},asetpts=PTS-STARTPTS[aout]")
            else:
                fc_main.append(f"[0:a]atrim=start={head_mod:.3f}:duration={mid_dur:.3f},asetpts=PTS-STARTPTS[aout]")
            cmd_main.extend(["-filter_complex", ";".join(fc_main), "-map", "[vout]", "-map", "[aout]"])
        else:
            cmd_main.extend(["-filter_complex", ";".join(fc_main), "-map", "[vout]"])
        _append_encode_flags(cmd_main, info, encoder)
        cmd_main.append(str(p_main))
        print(f"[INFO] 2/3 Encode loop utama ({mid_dur/60.0:.1f} menit, fast QSV)...")
        subprocess.run(cmd_main, check=True)

        # 3. Last 3.6s of main (sample-accurate trim) + Closing (smooth audio fade-out to silence)
        tail_ss = loop_duration - tail_main
        tail_mod = tail_ss % info.duration
        tail_shift = INTRO_OFFSET_SEC + tail_ss
        close_xfade_offset = max(0.0, tail_main - XFADE_DURATION_SEC)
        close_total = close_xfade_offset + OUTRO_DURATION_SEC
        fc_close = [
            f"[0:v]trim=start={tail_mod:.3f}:duration={tail_main:.3f},setpts=PTS-STARTPTS[tail_in]",
            *build_ui_chain("[tail_in]", "[tail_ui]", tail_main, time_shift=tail_shift),
            f"[1:v]{blur_chain}[outro_bg]",
            *build_bookend_scene(
                "outro_bg", "outro_v", "line_out", closing_title, closing_sub,
                OUTRO_DURATION_SEC, False, layout, info.r_frame_rate, info.height, font_title, font_mono,
            ),
            f"[tail_ui][outro_v]xfade=transition=fade:duration={XFADE_DURATION_SEC}:offset={close_xfade_offset:.3f}[vout]",
        ]
        cmd_close = [
            "ffmpeg", "-y",
            "-stream_loop", "1", "-i", str(input_path),
            "-stream_loop", "-1", "-t", f"{OUTRO_DURATION_SEC:.3f}", "-i", str(input_path),
        ]
        if master_audio is not None:
            cmd_close.extend(["-i", str(master_audio)])
        if has_any_audio:
            fade_dur = max(0.5, tail_main - 0.2)
            audio_trim = (
                f"[2:a]atrim=start={tail_ss:.3f}:duration={tail_main:.3f},asetpts=PTS-STARTPTS,"
                if master_audio is not None
                else f"[0:a]atrim=start={tail_mod:.3f}:duration={tail_main:.3f},asetpts=PTS-STARTPTS,"
            )
            fc_close.append(
                f"{audio_trim}"
                f"afade=t=out:st=0.200:d={fade_dur:.3f}:curve=hsin,"
                f"apad=whole_dur={close_total:.3f}[aout]"
            )
            cmd_close.extend(["-filter_complex", ";".join(fc_close), "-map", "[vout]", "-map", "[aout]"])
        else:
            cmd_close.extend(["-filter_complex", ";".join(fc_close), "-map", "[vout]"])
        _append_encode_flags(cmd_close, info, encoder)
        cmd_close.append(str(p_close))
        print("[INFO] 3/3 Encode transisi keluar + closing...")
        subprocess.run(cmd_close, check=True)

        # 4. Concat -c copy
        concat_list.write_text(
            f"file '{p_open.as_posix()}'\nfile '{p_main.as_posix()}'\nfile '{p_close.as_posix()}'\n",
            encoding="utf-8",
        )
        print("[INFO] Menggabungkan 3 segmen (-c copy)...")
        subprocess.run([
            "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_list),
            "-c", "copy", "-movflags", "+faststart", str(output_path),
        ], check=True)


def run_full_loop(
    input_path: Path,
    output_path: Path,
    info: VideoInfo,
    encoder: EncoderConfig,
    plays: int,
    loop_duration: float,
    fade_sec: float = FADE_DURATION_SEC,
    timer_mode: str | None = None,
    styled: bool = False,
    timer_labels: list[str] | None = None,
    closing_pair: tuple[str, str] | None = None,
    layout: str = "centered",
    timer_layout: str = "dual_corner",
    audio_tracks: list[Path] | None = None,
) -> None:
    """Render video using fast 3-part pipeline (or single-pass fallback for very short clips)."""
    labels_list = [l.strip() for l in (timer_labels or []) if l.strip()]
    pair = closing_pair or CLOSING_PAIRS[0]
    if loop_duration > 16.0:
        _run_fast_three_part_loop(
            input_path=input_path,
            output_path=output_path,
            info=info,
            encoder=encoder,
            plays=plays,
            loop_duration=loop_duration,
            timer_mode=timer_mode,
            styled=styled,
            labels_list=labels_list,
            closing_pair=pair,
            layout=layout,
            timer_layout=timer_layout,
            audio_tracks=audio_tracks,
        )
        return

    main_end = INTRO_OFFSET_SEC + loop_duration
    outro_offset = max(INTRO_OFFSET_SEC, main_end - XFADE_DURATION_SEC)
    final_duration = outro_offset + OUTRO_DURATION_SEC

    labels_list = [l.strip() for l in (timer_labels or []) if l.strip()]
    font_mono = resolve_font_option()
    font_title = resolve_title_font_option()
    opening_title = escape_drawtext(labels_list[0] if labels_list else "Peaceful Dhikr Session")
    sub_minutes = max(1, int(round(final_duration / 60.0)))
    opening_sub = f"{sub_minutes} MINUTES  •  MINDFUL REMEMBRANCE"

    closing_main_raw, closing_sub_raw = closing_pair or CLOSING_PAIRS[0]
    closing_title = escape_drawtext(closing_main_raw)
    closing_sub = escape_drawtext(closing_sub_raw)

    ui_filters = []
    if timer_mode:
        ui_filters.extend(
            build_rotating_timer_filters(
                main_end,
                timer_mode,
                styled=styled,
                labels=labels_list,
                start_offset=INTRO_OFFSET_SEC,
                plays=plays,
                src_duration=info.duration,
                timer_layout=timer_layout,
            )
        )

    fc_parts = [
        f"[0:v]split[v0_in][v0_out]",
        f"[v0_in]gblur=sigma=36,eq=brightness=-0.16:saturation=0.75[intro_bg]",
        *build_bookend_scene(
            bg_label="intro_bg",
            out_label="intro_v",
            line_tag="line_in",
            title=opening_title,
            subtitle=opening_sub,
            duration=INTRO_DURATION_SEC,
            is_opening=True,
            layout=layout,
            fps=info.r_frame_rate,
            video_height=info.height,
            font_title=font_title,
            font_mono=font_mono,
        ),
        f"[intro_v][1:v]xfade=transition=fade:duration={XFADE_DURATION_SEC}:offset={INTRO_OFFSET_SEC}[joined_v]",
    ]

    if styled:
        bar_x = (
            f"-(t/{main_end:.3f})*w"
            if timer_mode == "countdown"
            else f"-w+(t/{main_end:.3f})*w"
        )
        ui_suffix = f",{','.join(ui_filters)}" if ui_filters else ""
        fc_parts.extend([
            f"[joined_v]drawbox=x=0:y=ih-4:w=iw:h=4:color=white@0.15:t=fill[bg]",
            f"color=c=white@0.65:s=16x4:d={main_end:.3f}[bar_raw]",
            f"[bar_raw][bg]scale2ref=w=iw:h=4[bar][bg2]",
            f"[bg2][bar]overlay=x='{bar_x}':y=H-h:shortest=1{ui_suffix}[main_ui]",
        ])
    elif ui_filters:
        fc_parts.append(f"[joined_v]{','.join(ui_filters)}[main_ui]")
    else:
        fc_parts.append(f"[joined_v]null[main_ui]")

    fc_parts.extend([
        f"[v0_out]trim=0:{OUTRO_DURATION_SEC:.3f},setpts=PTS-STARTPTS,gblur=sigma=36,eq=brightness=-0.16:saturation=0.75[outro_bg]",
        *build_bookend_scene(
            bg_label="outro_bg",
            out_label="outro_v",
            line_tag="line_out",
            title=closing_title,
            subtitle=closing_sub,
            duration=OUTRO_DURATION_SEC,
            is_opening=False,
            layout=layout,
            fps=info.r_frame_rate,
            video_height=info.height,
            font_title=font_title,
            font_mono=font_mono,
        ),
        f"[main_ui][outro_v]xfade=transition=fade:duration={XFADE_DURATION_SEC}:offset={outro_offset:.3f}[vout]",
    ])

    cmd = [
        "ffmpeg", "-y",
        "-stream_loop", "-1", "-t", f"{INTRO_DURATION_SEC:.3f}", "-i", str(input_path),
        "-stream_loop", str(max(0, plays - 1)), "-t", f"{loop_duration:.3f}", "-i", str(input_path),
    ]

    if info.has_audio:
        sr = info.audio_sample_rate or "44100"
        ch_layout = "mono" if info.audio_channels == 1 else "stereo"
        fc_parts.extend([
            (
                f"anoisesrc=r={sr}:color=pink:amplitude=0.18:d={INTRO_DURATION_SEC},"
                f"aformat=channel_layouts={ch_layout},"
                f"highpass=f=120,lowpass=f=750,"
                f"tremolo=f=0.22:d=0.45,"
                f"afade=t=in:st=0:d=1.8[wind_in]"
            ),
            f"[wind_in][1:a]acrossfade=d={XFADE_DURATION_SEC},"
            f"afade=t=out:st={max(0.0, outro_offset - 1.6):.3f}:d=3.4:curve=hsin,"
            f"apad=whole_dur={final_duration:.3f}[aout]",
        ])
        cmd.extend(["-filter_complex", ";".join(fc_parts), "-map", "[vout]", "-map", "[aout]"])
    else:
        cmd.extend(["-filter_complex", ";".join(fc_parts), "-map", "[vout]"])

    gop = compute_gop_size(info.r_frame_rate, seconds=2)
    cmd.extend([
        "-c:v", encoder.name,
        *encoder.extra_args,
        "-g", str(gop),
        "-pix_fmt", encoder.pix_fmt,
    ])
    if info.has_audio:
        cmd.extend(["-c:a", "aac", "-b:a", "192k"])
    else:
        cmd.append("-an")

    cmd.extend(["-movflags", "+faststart", str(output_path)])
    print(f"[INFO] Menjalankan encode (opening + loop + closing) dengan {encoder.label}...")
    subprocess.run(cmd, check=True)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Stream-loop video dinamis dengan fade in/out 3 detik, timer, progress bar & label otomatis."
    )
    parser.add_argument(
        "--countdown", "--cd",
        dest="countdown",
        action="store_true",
        help="Gunakan timer countdown MM:SS (default: count-up dari 00:00).",
    )
    parser.add_argument("--input", dest="input_path", type=Path, default=None, help="Path video sumber langsung.")
    parser.add_argument("--output", dest="output_path", type=Path, default=None, help="Path file output langsung.")
    parser.add_argument("--target-minutes", dest="target_minutes", type=float, default=None, help="Target durasi loop (menit).")
    parser.add_argument("--labels", dest="labels_raw", type=str, default=None, help="3 label dipisah '|'.")
    parser.add_argument("--layout", dest="layout", choices=["auto", "centered", "asymmetric"], default="auto")
    parser.add_argument(
        "--timer-layout",
        dest="timer_layout",
        choices=["auto", "dual_corner", "editorial_stack", "center_footer"],
        default="auto",
    )
    parser.add_argument("--closing-title", dest="closing_title", type=str, default=None)
    parser.add_argument("--closing-subtitle", dest="closing_subtitle", type=str, default=None)
    parser.add_argument("--preset", dest="preset", type=str, default=None, help="Override preset libx264 (mis. veryfast).")
    return parser.parse_args(argv)


def format_elapsed(seconds: float) -> str:
    """Format elapsed seconds into a human-readable duration string."""
    total_sec = max(0.0, seconds)
    hours, rem = divmod(total_sec, 3600)
    minutes, secs = divmod(rem, 60)
    if hours >= 1:
        return f"{int(hours)}j {int(minutes):02d}m {secs:04.1f}d"
    if minutes >= 1:
        return f"{int(minutes)}m {secs:04.1f}d"
    return f"{secs:.2f} detik"


def sanitize_filename_part(text: str) -> str:
    """Strip Windows-invalid filename characters and normalize whitespace."""
    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", text)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    return cleaned or "default"


def build_output_path(
    output_dir: Path,
    source_stem: str,
    labels: list[str],
    now: datetime | None = None,
) -> Path:
    """Build unique output path: <source>_<first_label>_<ddmmyyyy>[_N].mp4."""
    current = now or datetime.now()
    date_str = current.strftime("%d%m%Y")
    first_label = labels[0] if labels else "default"
    safe_source = sanitize_filename_part(source_stem)
    safe_label = sanitize_filename_part(first_label)
    base_name = f"{safe_source}_{safe_label}_{date_str}"

    candidate = output_dir / f"{base_name}.mp4"
    counter = 2
    while candidate.exists():
        candidate = output_dir / f"{base_name}_{counter}.mp4"
        counter += 1
    return candidate


def main() -> int:
    task_start = time.perf_counter()
    args = parse_args()
    timer_mode = "countdown" if args.countdown else "countup"
    direct_mode = args.input_path is not None

    if direct_mode:
        selected_video = args.input_path.resolve()
        if not selected_video.exists():
            print(f"[ERROR] File input tidak ditemukan: {selected_video}")
            return 1
        print(f"[INFO] Video input langsung: {selected_video.name}")
    else:
        VIDEO_DIR.mkdir(parents=True, exist_ok=True)
        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

        videos = get_video_files(VIDEO_DIR)
        if not videos:
            print(f"[ERROR] Tidak ada file video di folder: {VIDEO_DIR}")
            return 1

        selected_video = pick_rolling_video(videos, STATE_FILE)
        print(f"[INFO] Video terpilih (rolling): {selected_video.name}")

    try:
        info = probe_video(selected_video)
    except Exception as exc:
        print(f"[ERROR] Gagal membaca metadata video '{selected_video.name}': {exc}")
        return 1

    if args.target_minutes is not None and args.target_minutes > 0:
        plays = max(1, round((args.target_minutes * 60.0) / info.duration))
        loop_duration = plays * info.duration
    else:
        plays, loop_duration, _ = compute_loop_plan(info.duration)

    total_duration = loop_duration + INTRO_OFFSET_SEC + OUTRO_DURATION_SEC - XFADE_DURATION_SEC
    duration_min = total_duration / 60.0

    encoder = detect_best_encoder(info.video_codec)
    if args.preset and encoder.name == "libx264":
        extra = list(encoder.extra_args)
        if "-preset" in extra:
            idx = extra.index("-preset")
            if idx + 1 < len(extra):
                extra[idx + 1] = args.preset
        else:
            extra = ["-preset", args.preset, *extra]
        encoder = EncoderConfig(encoder.name, encoder.label, extra, encoder.pix_fmt)

    if args.labels_raw is not None:
        labels_from_file = [p.strip() for p in args.labels_raw.split("|") if p.strip()][:3]
        label_source_file, raw_labelx_line = None, None
    else:
        labels_from_file, label_source_file, raw_labelx_line = peek_label_batch(LABELX_FILE, LABELS_FILE)

    if args.output_path is not None:
        output_path = args.output_path.resolve()
        output_path.parent.mkdir(parents=True, exist_ok=True)
    else:
        output_path = build_output_path(OUTPUT_DIR, selected_video.stem, labels_from_file)

    closing_idx, closing_pair = pick_rolling_closing(STATE_FILE)
    if args.closing_title or args.closing_subtitle:
        closing_pair = (
            args.closing_title or closing_pair[0],
            args.closing_subtitle or closing_pair[1],
        )

    layout_idx, layout_mode = pick_rolling_layout(STATE_FILE)
    if args.layout != "auto":
        layout_mode = args.layout

    timer_layout_idx, timer_layout_mode = pick_rolling_timer_layout(STATE_FILE)
    if args.timer_layout != "auto":
        timer_layout_mode = args.timer_layout

    audio_files = [] if direct_mode else get_audio_files(AUDIO_DIR)
    audio_idx, selected_audios = pick_rolling_audios(audio_files, STATE_FILE, count=3)

    label_src_name = label_source_file.name if label_source_file else "default"
    print(f"[INFO] Codec sumber  : {info.video_codec} ({info.r_frame_rate} fps)")
    print(f"[INFO] Encoder aktif : {encoder.label} [{encoder.name}]")
    print(f"[INFO] Durasi sumber : {info.duration:.2f} detik")
    if selected_audios:
        print(f"[INFO] Audio (3x)    : {', '.join(a.name for a in selected_audios)}")
    print(f"[INFO] Opening       : {INTRO_DURATION_SEC:.1f}s (soft wind + crossfade {XFADE_DURATION_SEC:.1f}s)")
    print(f"[INFO] Closing       : {OUTRO_DURATION_SEC:.1f}s ({closing_pair[0]})")
    print(f"[INFO] Layout        : {layout_mode} | Timer layout: {timer_layout_mode}")
    print(f"[INFO] Total putar   : {plays}x")
    print(f"[INFO] Durasi final  : {total_duration:.2f} detik ({duration_min:.2f} menit)")
    print(f"[INFO] Timer         : {timer_mode} (MM:SS, {timer_layout_mode})")
    print(f"[INFO] Label ({label_src_name}) : {' -> '.join(labels_from_file) if labels_from_file else 'default'}")
    print(f"[INFO] Output        : {output_path}")

    encode_start = time.perf_counter()
    try:
        run_full_loop(
            selected_video,
            output_path,
            info,
            encoder,
            plays,
            loop_duration,
            timer_mode=timer_mode,
            styled=True,
            timer_labels=labels_from_file,
            closing_pair=closing_pair,
            layout=layout_mode,
            timer_layout=timer_layout_mode,
            audio_tracks=selected_audios or None,
        )
    except subprocess.CalledProcessError as exc:
        print(f"[ERROR] FFmpeg gagal dengan exit code {exc.returncode}")
        return exc.returncode or 1

    encode_elapsed = time.perf_counter() - encode_start
    total_elapsed = time.perf_counter() - task_start
    speed_x = total_duration / encode_elapsed if encode_elapsed > 0 else 0.0
    size_mb = output_path.stat().st_size / (1024 * 1024) if output_path.exists() else 0.0

    if not direct_mode:
        save_rolling_state(
            STATE_FILE,
            selected_video.name,
            closing_index=closing_idx,
            layout_index=layout_idx,
            timer_layout_index=timer_layout_idx,
            audio_index=audio_idx if selected_audios else None,
        )
    if label_source_file == LABELX_FILE and raw_labelx_line:
        consume_labels(LABELX_FILE, [raw_labelx_line])
    elif label_source_file == LABELS_FILE and labels_from_file:
        consume_labels(LABELS_FILE, labels_from_file)

    print("-" * 44)
    print(f"[OK] Selesai! State rolling: {selected_video.name}")
    if label_source_file is not None:
        print(f"[OK] Label dipakai & dihapus dari {label_source_file.name}")
    print(f"[RINGKASAN] Waktu proses FFmpeg : {format_elapsed(encode_elapsed)} ({speed_x:.2f}x realtime)")
    print(f"[RINGKASAN] Total waktu task    : {format_elapsed(total_elapsed)}")
    print(f"[RINGKASAN] Ukuran output       : {size_mb:.2f} MB")
    print("-" * 44)
    return 0


if __name__ == "__main__":
    sys.exit(main())

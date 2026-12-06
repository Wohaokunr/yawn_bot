"""Exercise both required system encoders without a Bot, credentials, or I/O files."""

import json
import subprocess

# Two generated, separately timed 1x1 pixels. No external media is loaded.
GIF = bytes.fromhex(
    "47494638396101000100800000000000ffffff"
    "21f904000a0000002c0000000001000100000202440100"
    "21f90400140000002c00000000010001000002024c0100"
    "3b"
)


def run_pipe(command: str, args: list[str], data: bytes) -> bytes:
    result = subprocess.run(
        [command, "-v", "error", *args],
        input=data,
        capture_output=True,
        check=True,
        timeout=15,
    )
    return result.stdout


def streams(data: bytes) -> list[dict[str, str]]:
    raw = run_pipe(
        "ffprobe",
        [
            "-protocol_whitelist",
            "pipe",
            "-count_frames",
            "-show_entries",
            "stream=codec_name,codec_type,pix_fmt,nb_read_frames",
            "-of",
            "json",
            "-i",
            "pipe:0",
        ],
        data,
    )
    return json.loads(raw)["streams"]


def main() -> None:
    opus = run_pipe(
        "ffmpeg",
        [
            "-nostdin",
            "-protocol_whitelist",
            "pipe",
            "-f",
            "s16le",
            "-ar",
            "16000",
            "-ac",
            "1",
            "-i",
            "pipe:0",
            "-c:a",
            "libopus",
            "-f",
            "ogg",
            "pipe:1",
        ],
        bytes(4000),
    )
    audio = streams(opus)
    if (
        len(audio) != 1
        or audio[0]["codec_name"] != "opus"
        or int(audio[0].get("nb_read_frames", "0")) < 1
    ):
        msg = "Expected a decodable Opus audio stream"
        raise RuntimeError(msg)
    video = run_pipe(
        "ffmpeg",
        [
            "-nostdin",
            "-protocol_whitelist",
            "pipe",
            "-f",
            "gif",
            "-ignore_loop",
            "1",
            "-i",
            "pipe:0",
            "-an",
            "-vf",
            "pad=ceil(iw/2)*2:ceil(ih/2)*2",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-fps_mode",
            "vfr",
            "-movflags",
            "frag_keyframe+empty_moov+default_base_moof",
            "-f",
            "mp4",
            "pipe:1",
        ],
        GIF,
    )
    if streams(video) != [
        {
            "codec_type": "video",
            "codec_name": "h264",
            "pix_fmt": "yuv420p",
            "nb_read_frames": "2",
        }
    ]:
        msg = "Expected a silent, decodable two-frame H.264 MP4"
        raise RuntimeError(msg)
    print("Telegram media codecs OK: Opus and two-frame silent H.264")  # noqa: T201


if __name__ == "__main__":
    main()

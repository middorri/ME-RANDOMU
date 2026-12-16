import argparse
import hashlib
import hmac
import io
import json
import re
import secrets
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

import requests
from PIL import Image
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

API = "https://api.openeye.cam/v1/catalog/featured"

MAX_FRAMES = 10
MIN_FRAMES = 1

OUTPUT = Path("camera_snapshots")
OUTPUT.mkdir(exist_ok=True)

STREAM_TIMEOUT = 60
YTDLP_TIMEOUT = 90

LIVE_STATUSES_OK = {"is_live"}

# Set from --debug in main(). Gates pixel dump + URL/IP printing.
DEBUG = False

PROGRESS_EVERY = 500_000

session = requests.Session()
retry = Retry(
    total=3, connect=3, read=2, backoff_factor=1,
    status_forcelist=[429, 500, 502, 503, 504],
    allowed_methods=["GET"],
)
session.mount("https://", HTTPAdapter(max_retries=retry))
session.headers.update({
    "User-Agent": "Chrome/2.4",
    "Accept": "application/json",
})


# ---------------------------------------------------------------------------
# Tee: write to multiple streams
# ---------------------------------------------------------------------------

class Tee:
    def __init__(self, *streams):
        self.streams = streams

    def write(self, data):
        for s in self.streams:
            s.write(data)

    def flush(self):
        for s in self.streams:
            s.flush()


# ---------------------------------------------------------------------------
# Directory
# ---------------------------------------------------------------------------

def get_cameras():
    print("[*] Requesting camera directory...")
    r = session.get(API, timeout=30)
    r.raise_for_status()
    items = r.json().get("items", [])
    print(f"[+] Directory returned {len(items)} candidates.")
    if DEBUG:
        from collections import Counter
        print(f"[d] feed kinds: "
              f"{dict(Counter(c.get('feed_kind') for c in items))}")
    return items


# ---------------------------------------------------------------------------
# URL + DNS printing (debug only)
# ---------------------------------------------------------------------------

def describe_url(label, url):
    print(f"    {label}: {url}")

    try:
        parsed = urlparse(url)
        host = parsed.hostname
        port = parsed.port
    except Exception as e:
        print(f"      (could not parse URL: {e})")
        return

    if not host:
        print("      (no hostname)")
        return

    port = port or (443 if parsed.scheme == "https" else 80)
    print(f"      host: {host}  port: {port}")

    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as e:
        print(f"      DNS failed: {e}")
        return

    seen = []
    for family, _, _, _, sockaddr in infos:
        ip = sockaddr[0]
        if ip in seen:
            continue
        seen.append(ip)
        family_name = "IPv4" if family == socket.AF_INET else "IPv6"
        print(f"      → {ip}  ({family_name})")

    if not seen:
        print("      (no IPs returned)")


# ---------------------------------------------------------------------------
# Resolve attribution_url → (stream_url, live_status)
# ---------------------------------------------------------------------------

def resolve_stream_url(attribution_url, cache):
    if attribution_url in cache:
        return cache[attribution_url]

    u = attribution_url.lower()
    if any(x in u for x in [".m3u8", "rtsp://", "rtmp://", "srt://"]):
        cache[attribution_url] = (attribution_url, "unknown")
        return cache[attribution_url]

    if shutil.which("yt-dlp") is None:
        print("[!] yt-dlp not installed.  pip install yt-dlp")
        return None, None

    try:
        result = subprocess.run(
            [
                "yt-dlp",
                "-f", "best[height<=720]/best[height<=1080]/best",
                "--print", "%(live_status)s|%(url)s",
                "--no-warnings",
                "--no-playlist",
                "--socket-timeout", "30",
                attribution_url,
            ],
            capture_output=True,
            timeout=YTDLP_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        print(f"[!] yt-dlp timed out after {YTDLP_TIMEOUT}s.")
        return None, None
    except Exception as e:
        print(f"[!] yt-dlp error: {e}")
        return None, None

    if result.returncode != 0:
        err = result.stderr.decode(errors="ignore").strip()[:300]
        print(f"[!] yt-dlp failed: {err}")
        return None, None

    lines = [l for l in result.stdout.decode().strip().split("\n") if l]
    if not lines:
        print("[!] yt-dlp returned no output.")
        return None, None

    try:
        live_status, stream_url = lines[0].split("|", 1)
    except ValueError:
        print(f"[!] Unexpected yt-dlp line: {lines[0][:120]}")
        return None, None

    cache[attribution_url] = (stream_url, live_status)
    return stream_url, live_status


# ---------------------------------------------------------------------------
# HLS liveness probe
# ---------------------------------------------------------------------------

def is_hls_stream_live(playlist_url, timeout=10):
    try:
        r1 = session.get(playlist_url, timeout=timeout)
        r1.raise_for_status()
        text1 = r1.text

        if "#EXT-X-ENDLIST" in text1:
            return False
        if "#EXT-X-PLAYLIST-TYPE:VOD" in text1:
            return False

        m1 = re.search(r"#EXT-X-MEDIA-SEQUENCE:(\d+)", text1)
        seq1 = int(m1.group(1)) if m1 else None
        segs1 = re.findall(r"https?://\S+\.ts", text1)

        time.sleep(5)

        r2 = session.get(playlist_url, timeout=timeout)
        r2.raise_for_status()
        text2 = r2.text

        if "#EXT-X-ENDLIST" in text2:
            return False

        m2 = re.search(r"#EXT-X-MEDIA-SEQUENCE:(\d+)", text2)
        seq2 = int(m2.group(1)) if m2 else None
        segs2 = re.findall(r"https?://\S+\.ts", text2)

        if seq1 is not None and seq2 is not None and seq2 > seq1:
            return True
        if segs1 and segs2 and segs1[-1] != segs2[-1]:
            return True
        return None
    except Exception as e:
        print(f"[!] HLS probe failed: {e}")
        return None


# ---------------------------------------------------------------------------
# FFmpeg frame grab
# ---------------------------------------------------------------------------

def grab_frame_via_ffmpeg(stream_url, timeout=STREAM_TIMEOUT):
    is_rtsp = stream_url.lower().startswith("rtsp://")
    command = [
        "ffmpeg", "-loglevel", "error", "-nostdin",
        "-user_agent", "Chrome/2.4",
    ]
    if is_rtsp:
        command += ["-rtsp_transport", "tcp"]
    command += [
        "-analyzeduration", "10000000",
        "-probesize", "10000000",
        "-i", stream_url,
        "-frames:v", "1",
        "-f", "image2pipe", "-vcodec", "png", "pipe:1",
    ]
    try:
        p = subprocess.run(command, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        print(f"[!] FFmpeg timed out after {timeout}s.")
        return None
    except FileNotFoundError:
        print("[!] FFmpeg not found on PATH.")
        return None
    if p.returncode != 0 or not p.stdout:
        err = p.stderr.decode(errors="ignore").strip()[:300]
        print(f"[!] FFmpeg failed: {err}")
        return None
    try:
        image = Image.open(io.BytesIO(p.stdout))
        image.load()
        return image.convert("RGB")
    except Exception as e:
        print(f"[!] Failed to decode FFmpeg output: {e}")
        return None


# ---------------------------------------------------------------------------
# Pixel dump (only with --debug)
# ---------------------------------------------------------------------------

def dump_pixels(image, camera_id, title):
    if not DEBUG:
        return
    width, height = image.size
    total = width * height
    data = image.tobytes()

    print(f"\n=== PIXEL DUMP: {title} ({camera_id}) "
          f"{width}x{height} ({total:,} pixels) ===")

    for i in range(total):
        b = i * 3
        print(f"px[{i}] = R:{data[b]:3d} G:{data[b+1]:3d} B:{data[b+2]:3d}")
        if PROGRESS_EVERY and i and i % PROGRESS_EVERY == 0:
            print(f"[..] {camera_id}: {i:,}/{total:,} pixels",
                  file=sys.stderr, flush=True)


# ---------------------------------------------------------------------------
# Capture one live_video camera
# ---------------------------------------------------------------------------

def capture_live_video(camera, cache):
    camera_id = camera.get("id", "unknown")
    title = camera.get("title", camera_id)

    if camera.get("feed_kind") != "live_video":
        print(f"[-] Not live_video: {title}")
        return None

    permissions = camera.get("redistribution") or {}
    if permissions.get("preview_embed") is False:
        print(f"[-] Preview not permitted: {title}")
        return None

    attribution_url = camera.get("attribution_url")
    if not attribution_url:
        print(f"[-] No attribution URL: {title}")
        return None

    print(f"[*] Resolving: {title}")
    if DEBUG:
        describe_url("source", attribution_url)

    stream_url, live_status = resolve_stream_url(attribution_url, cache)
    if not stream_url:
        print(f"[-] Could not resolve: {title}")
        return None

    print(f"    live_status: {live_status}")
    if DEBUG:
        describe_url("stream", stream_url)

    if live_status != "unknown" and live_status not in LIVE_STATUSES_OK:
        print(f"[-] Not currently live (live_status={live_status}): {title}")
        return None

    if live_status == "unknown" and ".m3u8" in stream_url.lower():
        verdict = is_hls_stream_live(stream_url)
        print(f"    hls_liveness: {verdict}")
        if verdict is not True:
            print(f"[-] HLS manifest not advancing: {title}")
            return None

    print(f"[*] Grabbing frame: {title}")
    image = grab_frame_via_ffmpeg(stream_url)
    if image is None:
        return None

    if image.width < 32 or image.height < 32:
        print(f"[-] Too small: {title}")
        return None

    pixels = image.tobytes()
    filename = OUTPUT / f"{camera_id}.png"
    image.save(filename, format="PNG")

    print(f"[+] {title} | {image.width}x{image.height} | "
          f"{len(pixels):,} bytes | live_status={live_status}")

    if DEBUG:
        try:
            stream_host = urlparse(stream_url).hostname
        except Exception:
            stream_host = "?"
        print(f"    (frame pulled from host: {stream_host})")

    dump_pixels(image, camera_id, title)

    return {
        "id": camera_id,
        "title": title,
        "pixels": pixels,
        "filename": str(filename),
        "width": image.width,
        "height": image.height,
        "live_status": live_status,
        "attribution": camera.get("attribution_name"),
        "attribution_url": attribution_url,
    }


# ---------------------------------------------------------------------------
# Collection
# ---------------------------------------------------------------------------

def collect_frames():
    candidates = get_cameras()
    live_cameras = [c for c in candidates if c.get("feed_kind") == "live_video"]
    print(f"[+] {len(live_cameras)} live_video cameras of "
          f"{len(candidates)} total.")

    if len(live_cameras) < MIN_FRAMES:
        raise RuntimeError(
            f"Only {len(live_cameras)} live_video cameras available; "
            f"need at least {MIN_FRAMES}."
        )

    secrets.SystemRandom().shuffle(live_cameras)

    frames = []
    used = set()
    cache = {}

    for cam in live_cameras:
        if len(frames) >= MAX_FRAMES:
            break
        cid = cam.get("id")
        if not cid or cid in used:
            continue
        used.add(cid)

        result = capture_live_video(cam, cache)
        if result is not None:
            frames.append(result)
        time.sleep(0.5)

    if len(frames) < MIN_FRAMES:
        raise RuntimeError(
            f"Collected only {len(frames)} frames from "
            f"{len(live_cameras)} live_video cameras. "
            f"Check yt-dlp/FFmpeg and stream accessibility."
        )

    print(f"[+] Collected {len(frames)} live frames.")
    return frames


# ---------------------------------------------------------------------------
# Key + encryption
# ---------------------------------------------------------------------------

def generate_key(frames):
    h = hashlib.sha256()
    for f in frames:
        h.update(f["pixels"])
    digest = h.digest()
    secret = secrets.token_bytes(32)
    return hmac.new(secret, b"ME-RANDOMU-v3:" + digest,
                    hashlib.sha256).digest()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def parse_args():
    p = argparse.ArgumentParser(
        description="ME-RANDOMU Encryptor — live-stream key derivation",
    )
    p.add_argument(
        "--debug", "-d",
        action="store_true",
        help="Print every pixel value AND source/stream URLs + resolved IPs.",
    )
    p.add_argument(
        "--log", "-l",
        metavar="FILE",
        default=None,
        help="Tee all stdout/stderr output to FILE (appended).",
    )
    return p.parse_args()


def run_encrypt():

    if DEBUG:
        print("[!] DEBUG mode: URLs, IPs, and every pixel will be printed.")

    if shutil.which("ffmpeg") is None:
        print("[!] FFmpeg is required. Install and re-run.")
        return
    if shutil.which("yt-dlp") is None:
        print("[!] yt-dlp is required.  pip install yt-dlp")
        return

    plaintext = input("\nEnter text to encrypt: ")
    if not plaintext:
        print("[!] Empty input.")
        return

    print("\n[*] Capturing from live video streams...")
    frames = collect_frames()

    print("[*] Deriving encryption key...")
    key = generate_key(frames)

    cipher = ChaCha20Poly1305(key)
    nonce = secrets.token_bytes(12)
    ciphertext = cipher.encrypt(nonce, plaintext.encode("utf-8"), None)

    Path("encrypted").mkdir(exist_ok=True)
    Path("encrypted/key.bin").write_bytes(key)
    Path("encrypted/message.json").write_text(json.dumps(
        {"nonce": nonce.hex(), "ciphertext": ciphertext.hex()},
        indent=4,
    ))

    print("\n[+] Encryption successful.")
    print("[+] Key: encrypted/key.bin")
    print("[+] Message: encrypted/message.json")


def main():
    args = parse_args()

    global DEBUG
    DEBUG = args.debug

    log_file = None
    orig_stdout, orig_stderr = sys.stdout, sys.stderr

    if args.log:
        log_file = open(args.log, "a", encoding="utf-8")
        sys.stdout = Tee(orig_stdout, log_file)
        sys.stderr = Tee(orig_stderr, log_file)
        print(f"[d] Logging all output to {args.log}")

    try:
        run_encrypt()
    finally:
        if log_file is not None:
            sys.stdout.flush()
            sys.stderr.flush()
            sys.stdout = orig_stdout
            sys.stderr = orig_stderr
            log_file.close()


if __name__ == "__main__":
    main()
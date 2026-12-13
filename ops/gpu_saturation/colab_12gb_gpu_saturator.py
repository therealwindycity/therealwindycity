#!/usr/bin/env python3
"""
RWC REAL CHEYENNE GPU SATURATION RUNNER (v8.0.0)
================================================
Processes ONLY real Cheyenne public-record media and PDFs across concurrent OS
processes on Tesla T4 (15GB), L4 (24GB), or A100 (40GB+) GPUs.

Strict integrity guarantees:
  - ZERO synthetic/probe audio, ZERO fake OCR images, ZERO lavfi color-bar videos.
  - Every `Path` check uses `.is_file()` (never `Path("").exists()`).
  - Every `ffmpeg` invocation passes `-nostdin` and `stdin=subprocess.DEVNULL`.
  - A job is marked `completed` ONLY when a real, non-empty output artifact
    (transcript JSON+TXT, OCR JSON+TXT, or NVENC MP4 clip) is verified on disk
    with its SHA-256 digest.
  - Real Archive.org `cochwy` metadata resolution prevents 404 filename guessing.
"""

import argparse
import concurrent.futures
import hashlib
import json
import multiprocessing as mp
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

GPU_SAT_VERSION = "8.0.0"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def safe_slug(val: str, max_len: int = 80) -> str:
    s = re.sub(r"[^A-Za-z0-9._-]+", "_", str(val or "item")).strip("._-")
    return (s or "item")[:max_len]


def query_vram_mb() -> tuple:
    try:
        out = subprocess.check_output(
            [
                "nvidia-smi",
                "--query-gpu=name,memory.used,memory.total,utilization.gpu,utilization.memory",
                "--format=csv,noheader,nounits",
            ],
            stdin=subprocess.DEVNULL,
            text=True,
            timeout=5,
        ).strip()
        if out:
            parts = [x.strip() for x in out.splitlines()[0].split(",")]
            return (
                parts[0],
                int(float(parts[1])),
                int(float(parts[2])),
                int(float(parts[3])) if len(parts) > 3 else 0,
                int(float(parts[4])) if len(parts) > 4 else 0,
            )
    except Exception:
        pass
    return "unknown", 0, 12288, 0, 0


def recommended_gpu_slots(total_vram_mb: int) -> dict:
    gb = max(4, total_vram_mb // 1024)
    if gb >= 22:
        return {"asr_procs": 3, "ocr_procs": 3, "nvenc_procs": 3, "asr_batch": 24}
    if gb >= 14:
        return {"asr_procs": 2, "ocr_procs": 2, "nvenc_procs": 2, "asr_batch": 16}
    if gb >= 11:
        return {"asr_procs": 1, "ocr_procs": 2, "nvenc_procs": 2, "asr_batch": 12}
    return {"asr_procs": 1, "ocr_procs": 1, "nvenc_procs": 1, "asr_batch": 8}


def resolve_archive_media_url(url_or_id: str) -> tuple:
    """Resolve an Internet Archive item URL or identifier to its real downloadable MP4/audio URL.
    Returns (resolved_url, status) where status is 'ok', 'source_404', or 'error'."""
    raw = str(url_or_id or "").strip()
    if not raw:
        return "", "missing_url"

    # Extract Archive.org identifier if URL is archive.org/details/<id> or archive.org/download/<id>/...
    m = re.match(r"https?://archive\.org/(?:details|download)/([^/?#]+)", raw)
    if not m and raw.startswith("cochwy-"):
        ident = raw
    elif m:
        ident = m.group(1)
    else:
        return raw, "ok"

    # If it is already a direct /download/<id>/<file> URL, verify via HEAD first
    if "/download/" in raw and re.search(r"\.(mp4|m4a|mp3|ogg|ogv|wav|mkv|webm)(\?|$)", raw, re.I):
        try:
            req = urllib.request.Request(raw, headers={"User-Agent": UA}, method="HEAD")
            with urllib.request.urlopen(req, timeout=20) as r:
                if 200 <= r.status < 400:
                    return raw, "ok"
        except urllib.error.HTTPError as e:
            if e.code != 404:
                return raw, "ok"
        except Exception:
            pass

    # Query official Archive.org metadata API to get the exact real filename (no guessing)
    meta_url = f"https://archive.org/metadata/{urllib.parse.quote(ident)}"
    try:
        req = urllib.request.Request(meta_url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=25) as r:
            meta = json.loads(r.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return "", "source_404"
        return "", f"meta_http_{e.code}"
    except Exception as e:
        return "", f"meta_err:{str(e)[:80]}"

    files = meta.get("files") or []
    if not files:
        return "", "source_404"

    # Prefer real audio/MP4 derivatives (smaller audio first for ASR if requested, or MP4 for video/ASR)
    preferred = []
    for f in files:
        name = str(f.get("name") or "")
        low = name.lower()
        size = int(f.get("size") or 0)
        if size < 4096:
            continue
        if low.endswith(".mp4") and not low.endswith(".ia.mp4"):
            preferred.append((1, size, name))
        elif low.endswith(".mp4"):
            preferred.append((2, size, name))
        elif low.endswith((".m4a", ".mp3", ".ogg", ".wav")):
            preferred.append((3, size, name))
        elif low.endswith((".ogv", ".mkv", ".webm")):
            preferred.append((4, size, name))

    if not preferred:
        return "", "source_404"

    preferred.sort(key=lambda x: (x[0], -x[1]))
    chosen = preferred[0][2]
    resolved = f"https://archive.org/download/{urllib.parse.quote(ident)}/{urllib.parse.quote(chosen)}"
    return resolved, "ok"


def download_binary(url: str, dest: Path, timeout_sec: int = 180) -> tuple:
    """Stream-download a real URL to disk. Returns (ok: bool, status: str, content_type: str)."""
    if dest.is_file() and dest.stat().st_size > 4096:
        return True, "cached", ""

    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=timeout_sec) as r:
                ctype = str(r.headers.get("Content-Type") or "")
                with tmp.open("wb") as fh:
                    shutil.copyfileobj(r, fh, length=256 * 1024)
            if tmp.is_file() and tmp.stat().st_size > 512:
                tmp.replace(dest)
                return True, "downloaded", ctype
            tmp.unlink(missing_ok=True)
            return False, "empty_download", ctype
        except urllib.error.HTTPError as e:
            tmp.unlink(missing_ok=True)
            if e.code in (404, 410):
                return False, "source_404", ""
            if attempt == 2:
                return False, f"http_{e.code}", ""
            time.sleep(2.0 * (attempt + 1))
        except Exception as e:
            tmp.unlink(missing_ok=True)
            if attempt == 2:
                return False, f"dl_err:{str(e)[:100]}", ""
            time.sleep(2.0 * (attempt + 1))
    return False, "dl_failed", ""


def download_youtube_audio(url: str, dest_base: Path) -> tuple:
    """Download real audio from YouTube using yt-dlp with Node JS runtime if installed."""
    existing = list(dest_base.parent.glob(dest_base.name + ".*"))
    for p in existing:
        if p.is_file() and p.suffix.lower() in (".m4a", ".mp3", ".opus", ".webm", ".mp4", ".wav") and p.stat().st_size > 4096:
            return p, "cached"

    yt_dlp = shutil.which("yt-dlp")
    if not yt_dlp:
        return None, "missing_yt_dlp"

    cmd = [
        yt_dlp,
        "--no-playlist",
        "--no-warnings",
        "--no-progress",
        "-f", "bestaudio[ext=m4a]/bestaudio/best",
        "-o", str(dest_base) + ".%(ext)s",
    ]
    if shutil.which("node"):
        cmd += ["--js-runtimes", "node"]
    cmd.append(url)

    res = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=240)
    for p in dest_base.parent.glob(dest_base.name + ".*"):
        if p.is_file() and not p.name.endswith(".part") and p.stat().st_size > 4096:
            return p, "downloaded"
    err = (res.stderr or res.stdout or "").strip().splitlines()
    last = err[-1][:120] if err else f"rc={res.returncode}"
    return None, f"yt_blocked:{last}"


def extract_16k_wav(media_path: Path, wav_path: Path) -> bool:
    if wav_path.is_file() and wav_path.stat().st_size > 4096:
        return True
    cmd = [
        "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(media_path),
        "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
        str(wav_path),
    ]
    res = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=300)
    return res.returncode == 0 and wav_path.is_file() and wav_path.stat().st_size > 4096


def _whisperx_proc_worker(proc_idx: int, batch_items: list, out_dir_str: str, model_name: str, batch_size: int) -> dict:
    """Dedicated GPU child process running faster-whisper large-v3-turbo FP16 on REAL Cheyenne audio."""
    out_dir = Path(out_dir_str)
    dl_dir = out_dir / "media_cache"
    tx_dir = out_dir / "transcripts"
    dl_dir.mkdir(parents=True, exist_ok=True)
    tx_dir.mkdir(parents=True, exist_ok=True)

    engine_used = "unavailable"
    model = None
    batched = None
    try:
        import torch
        from faster_whisper import WhisperModel
        device = "cuda" if torch.cuda.is_available() else "cpu"
        ctype = "float16" if device == "cuda" else "int8"
        model = WhisperModel(model_name, device=device, compute_type=ctype)
        try:
            from faster_whisper import BatchedInferencePipeline
            batched = BatchedInferencePipeline(model=model)
            engine_used = f"faster_whisper_batched:{model_name}:{device}:{ctype}"
        except Exception:
            engine_used = f"faster_whisper:{model_name}:{device}:{ctype}"
    except Exception as e:
        engine_used = f"whisper_init_failed:{str(e)[:120]}"

    item_results = []
    local_peak_mb = 0

    for item in batch_items:
        iid = str(item.get("item_id") or f"asr_{proc_idx}")
        lane = str(item.get("lane") or "gpu_whisperx_asr_2026")
        slug = safe_slug(item.get("slug") or iid)
        tx_json = tx_dir / f"{slug}.transcript.json"
        tx_txt = tx_dir / f"{slug}.transcript.txt"

        # Skip if already verified on disk
        if tx_json.is_file() and tx_txt.is_file() and tx_txt.stat().st_size > 64:
            item_results.append({
                "item_id": iid,
                "lane": lane,
                "status": "completed",
                "output_path": str(tx_json),
                "sha256": sha256_file(tx_json),
                "chars": tx_txt.stat().st_size,
                "cached": True,
            })
            continue

        if model is None:
            item_results.append({"item_id": iid, "lane": lane, "status": "failed", "error": engine_used})
            continue

        # 1. Resolve real local file OR real URL (NEVER synthetic probe!)
        raw_local = str(item.get("audio_path") or "").strip()
        media_file = Path(raw_local) if raw_local else None
        if not (media_file and media_file.is_file() and media_file.stat().st_size > 4096):
            media_file = None
            raw_url = str(item.get("media_url") or item.get("video_url") or item.get("archive_id") or "").strip()
            if not raw_url:
                item_results.append({"item_id": iid, "lane": lane, "status": "failed", "error": "no_media_url"})
                continue

            if "youtube.com" in raw_url or "youtu.be" in raw_url:
                media_file, dl_status = download_youtube_audio(raw_url, dl_dir / slug)
                if not media_file:
                    item_results.append({"item_id": iid, "lane": lane, "status": "source_404" if "unavailable" in dl_status.lower() else "failed", "error": dl_status})
                    continue
            else:
                resolved_url, r_status = resolve_archive_media_url(raw_url)
                if r_status != "ok" or not resolved_url:
                    item_results.append({"item_id": iid, "lane": lane, "status": "source_404" if r_status == "source_404" else "failed", "error": r_status})
                    continue
                ext = Path(urllib.parse.urlparse(resolved_url).path).suffix or ".mp4"
                media_file = dl_dir / f"{slug}{ext}"
                ok_dl, dl_status, _ = download_binary(resolved_url, media_file, timeout_sec=240)
                if not ok_dl:
                    item_results.append({"item_id": iid, "lane": lane, "status": "source_404" if dl_status == "source_404" else "failed", "error": dl_status})
                    continue

        # 2. Extract clean 16kHz mono WAV so ffmpeg never touches stdin and Whisper decodes fast
        wav_path = dl_dir / f"{slug}.16k.wav"
        if not extract_16k_wav(media_file, wav_path):
            item_results.append({"item_id": iid, "lane": lane, "status": "failed", "error": "ffmpeg_wav_extract_failed"})
            continue

        # 3. Run GPU Whisper transcription
        try:
            t0 = time.time()
            if batched is not None:
                seg_iter, info = batched.transcribe(str(wav_path), batch_size=max(1, int(batch_size)), language="en")
            else:
                seg_iter, info = model.transcribe(str(wav_path), beam_size=5, vad_filter=True, language="en")

            segments = []
            lines = []
            for s in seg_iter:
                txt = (s.text or "").strip()
                if not txt:
                    continue
                segments.append({"start": round(float(s.start), 2), "end": round(float(s.end), 2), "text": txt})
                lines.append(f"[{s.start:07.2f} -> {s.end:07.2f}] {txt}")
                if len(segments) % 25 == 0:
                    _, u_now, _, _, _ = query_vram_mb()
                    local_peak_mb = max(local_peak_mb, u_now)

            full_text = "\n".join(lines).strip()
            if not segments or len(full_text) < 20:
                item_results.append({"item_id": iid, "lane": lane, "status": "failed", "error": "empty_transcript"})
                continue

            payload = {
                "item_id": iid,
                "slug": slug,
                "title": item.get("title", ""),
                "date": item.get("date", ""),
                "source_url": item.get("media_url") or item.get("video_url") or item.get("archive_id", ""),
                "engine": engine_used,
                "duration_sec": round(float(getattr(info, "duration", 0.0) or 0.0), 2),
                "elapsed_sec": round(time.time() - t0, 2),
                "segment_count": len(segments),
                "segments": segments,
            }
            tx_json.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
            tx_txt.write_text(full_text + "\n", encoding="utf-8")

            # Clean up large temporary WAV (keep MP4 only if needed or remove cache if disk > 80%)
            wav_path.unlink(missing_ok=True)

            _, u_now, _, _, _ = query_vram_mb()
            local_peak_mb = max(local_peak_mb, u_now)

            item_results.append({
                "item_id": iid,
                "lane": lane,
                "status": "completed",
                "output_path": str(tx_json),
                "sha256": sha256_file(tx_json),
                "segments": len(segments),
                "chars": len(full_text),
            })
        except RuntimeError as e:
            if "out of memory" in str(e).lower():
                try:
                    import torch
                    torch.cuda.empty_cache()
                except Exception:
                    pass
            item_results.append({"item_id": iid, "lane": lane, "status": "failed", "error": f"cuda_err:{str(e)[:120]}"})
        except Exception as e:
            item_results.append({"item_id": iid, "lane": lane, "status": "failed", "error": f"asr_err:{str(e)[:120]}"})

    name, used, total, g_util, m_util = query_vram_mb()
    completed_n = sum(1 for r in item_results if r["status"] == "completed")
    return {
        "worker": f"whisperx_proc_{proc_idx}",
        "engine": engine_used,
        "processed": len(item_results),
        "completed": completed_n,
        "item_results": item_results,
        "vram_used_mb": max(used, local_peak_mb),
        "vram_total_mb": total,
        "gpu_util_pct": g_util,
        "mem_util_pct": m_util,
    }


def _strip_html(html_text: str) -> str:
    txt = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", html_text)
    txt = re.sub(r"(?s)<[^>]+>", " ", txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt


def _rapidocr_proc_worker(proc_idx: int, batch_items: list, out_dir_str: str, max_pages: int = 80) -> dict:
    """Dedicated child process running real Cheyenne PDF extraction (pypdf + pypdfium2 + RapidOCR)."""
    out_dir = Path(out_dir_str)
    dl_dir = out_dir / "pdf_cache"
    txt_dir = out_dir / "ocr_outputs"
    dl_dir.mkdir(parents=True, exist_ok=True)
    txt_dir.mkdir(parents=True, exist_ok=True)

    ocr = None
    engine_used = "pypdf_only"
    try:
        from rapidocr_onnxruntime import RapidOCR
        ocr = RapidOCR()
        engine_used = "pypdfium2+rapidocr_onnxruntime"
    except Exception as e:
        engine_used = f"pypdf_fallback({str(e)[:80]})"

    item_results = []
    local_peak_mb = 0

    for item in batch_items:
        iid = str(item.get("item_id") or f"ocr_{proc_idx}")
        lane = str(item.get("lane") or "gpu_pdf_ocr_and_zoom_crops")
        slug = safe_slug(item.get("doc_id") or iid)
        out_json = txt_dir / f"{slug}.ocr.json"
        out_txt = txt_dir / f"{slug}.ocr.txt"

        if out_json.is_file() and out_txt.is_file() and out_txt.stat().st_size > 32:
            item_results.append({
                "item_id": iid,
                "lane": lane,
                "status": "completed",
                "output_path": str(out_json),
                "sha256": sha256_file(out_json),
                "chars": out_txt.stat().st_size,
                "cached": True,
            })
            continue

        raw_local = str(item.get("pdf_path") or item.get("image_path") or "").strip()
        src_file = Path(raw_local) if raw_local else None
        ctype = ""
        if not (src_file and src_file.is_file() and src_file.stat().st_size > 256):
            raw_url = str(item.get("doc_url") or item.get("url") or "").strip()
            if not raw_url:
                item_results.append({"item_id": iid, "lane": lane, "status": "failed", "error": "no_doc_url"})
                continue
            src_file = dl_dir / f"{slug}.bin"
            ok_dl, dl_status, ctype = download_binary(raw_url, src_file, timeout_sec=90)
            if not ok_dl:
                item_results.append({"item_id": iid, "lane": lane, "status": "source_404" if dl_status == "source_404" else "failed", "error": dl_status})
                continue

        # Inspect file header magic bytes (%PDF vs HTML agenda page)
        head = src_file.read_bytes()[:16]
        is_pdf = head.startswith(b"%PDF")
        pages_out = []
        method = ""

        try:
            if is_pdf:
                native_texts = []
                try:
                    from pypdf import PdfReader
                    reader = PdfReader(str(src_file))
                    for pg in reader.pages[:max_pages]:
                        native_texts.append((pg.extract_text() or "").strip())
                except Exception:
                    native_texts = []

                import pypdfium2 as pdfium
                import numpy as np

                pdf = pdfium.PdfDocument(str(src_file))
                n_pages = min(len(pdf), max_pages)
                ocr_pages_count = 0
                for p_idx in range(n_pages):
                    nat = native_texts[p_idx] if p_idx < len(native_texts) else ""
                    if len(nat) >= 80 or ocr is None:
                        pages_out.append({"page": p_idx + 1, "method": "pdf_text", "text": nat})
                    else:
                        bitmap = pdf[p_idx].render(scale=2.0)
                        pil_img = bitmap.to_pil()
                        ocr_res, _ = ocr(np.array(pil_img))
                        lines = [r[1] for r in (ocr_res or []) if len(r) >= 2 and r[1]]
                        pages_out.append({"page": p_idx + 1, "method": "rapidocr", "text": "\n".join(lines).strip()})
                        ocr_pages_count += 1
                pdf.close()
                method = f"pdf(total={n_pages},ocr_pages={ocr_pages_count})"
            else:
                # Granicus GeneratedAgendaViewer HTML page — extract clean structured text
                raw_html = src_file.read_text(encoding="utf-8", errors="replace")
                clean_txt = _strip_html(raw_html)
                if len(clean_txt) < 40:
                    item_results.append({"item_id": iid, "lane": lane, "status": "failed", "error": f"non_pdf_empty({ctype})"})
                    continue
                pages_out.append({"page": 1, "method": "html_extract", "text": clean_txt})
                method = "html_extract"

            combined = "\n\n".join(f"--- PAGE {p['page']} ({p['method']}) ---\n{p['text']}" for p in pages_out if p["text"]).strip()
            if len(combined) < 20:
                item_results.append({"item_id": iid, "lane": lane, "status": "failed", "error": "empty_ocr_text"})
                continue

            payload = {
                "item_id": iid,
                "doc_id": item.get("doc_id", slug),
                "title": item.get("title", ""),
                "date": item.get("date", ""),
                "meeting": item.get("meeting", ""),
                "source_url": item.get("doc_url") or item.get("url", ""),
                "engine": engine_used,
                "method": method,
                "pages_processed": len(pages_out),
                "chars": len(combined),
                "pages": pages_out,
            }
            out_json.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
            out_txt.write_text(combined + "\n", encoding="utf-8")

            _, u_now, _, _, _ = query_vram_mb()
            local_peak_mb = max(local_peak_mb, u_now)

            item_results.append({
                "item_id": iid,
                "lane": lane,
                "status": "completed",
                "output_path": str(out_json),
                "sha256": sha256_file(out_json),
                "pages": len(pages_out),
                "chars": len(combined),
            })
        except Exception as e:
            item_results.append({"item_id": iid, "lane": lane, "status": "failed", "error": f"ocr_err:{str(e)[:120]}"})

    name, used, total, g_util, m_util = query_vram_mb()
    completed_n = sum(1 for r in item_results if r["status"] == "completed")
    return {
        "worker": f"rapidocr_proc_{proc_idx}",
        "engine": engine_used,
        "processed": len(item_results),
        "completed": completed_n,
        "item_results": item_results,
        "vram_used_mb": max(used, local_peak_mb),
        "vram_total_mb": total,
        "gpu_util_pct": g_util,
        "mem_util_pct": m_util,
    }


def _nvenc_proc_worker(proc_idx: int, batch_items: list, out_dir_str: str, bitrate: str = "6M") -> dict:
    """Dedicated child process cutting REAL Cheyenne video clips using ffmpeg -nostdin + h264_nvenc."""
    out_dir = Path(out_dir_str)
    dl_dir = out_dir / "src_cache"
    clip_dir = out_dir / "clips"
    dl_dir.mkdir(parents=True, exist_ok=True)
    clip_dir.mkdir(parents=True, exist_ok=True)

    item_results = []
    local_peak_mb = 0

    for item in batch_items:
        iid = str(item.get("item_id") or f"clip_{proc_idx}")
        lane = str(item.get("lane") or "gpu_cinema_blitz_speaker_clips")
        slug = safe_slug(item.get("slug") or iid)
        out_mp4 = clip_dir / f"{slug}.mp4"

        if out_mp4.is_file() and out_mp4.stat().st_size > 20000:
            item_results.append({
                "item_id": iid,
                "lane": lane,
                "status": "completed",
                "output_path": str(out_mp4),
                "sha256": sha256_file(out_mp4),
                "bytes": out_mp4.stat().st_size,
                "cached": True,
            })
            continue

        raw_local = str(item.get("src_mp4") or "").strip()
        src_mp4 = Path(raw_local) if raw_local else None
        if not (src_mp4 and src_mp4.is_file() and src_mp4.stat().st_size > 20000):
            raw_url = str(item.get("media_url") or item.get("video_url") or item.get("archive_id") or "").strip()
            if not raw_url:
                item_results.append({"item_id": iid, "lane": lane, "status": "failed", "error": "no_video_url"})
                continue
            resolved_url, r_status = resolve_archive_media_url(raw_url)
            if r_status != "ok" or not resolved_url:
                item_results.append({"item_id": iid, "lane": lane, "status": "source_404" if r_status == "source_404" else "failed", "error": r_status})
                continue
            src_mp4 = dl_dir / f"{safe_slug(item.get('meeting') or slug)}.mp4"
            ok_dl, dl_status, _ = download_binary(resolved_url, src_mp4, timeout_sec=240)
            if not ok_dl:
                item_results.append({"item_id": iid, "lane": lane, "status": "source_404" if dl_status == "source_404" else "failed", "error": dl_status})
                continue

        start_sec = max(0.0, float(item.get("start_sec") or 0.0))
        duration = max(5.0, min(180.0, float(item.get("duration") or 30.0)))

        cmd = [
            "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
            "-ss", f"{start_sec:.2f}",
            "-i", str(src_mp4),
            "-t", f"{duration:.2f}",
            "-vf", "scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2,format=yuv420p",
            "-c:v", "h264_nvenc", "-preset", "p5", "-tune", "hq", "-b:v", bitrate,
            "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart",
            str(out_mp4),
        ]
        res = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=240)
        engine = "h264_nvenc"
        if res.returncode != 0 or not (out_mp4.is_file() and out_mp4.stat().st_size > 20000):
            # Fallback to libx264 ONLY on the real Cheyenne source video (never synthetic)
            cmd_cpu = [
                "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
                "-ss", f"{start_sec:.2f}",
                "-i", str(src_mp4),
                "-t", f"{duration:.2f}",
                "-vf", "scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2,format=yuv420p",
                "-c:v", "libx264", "-preset", "fast", "-crf", "23",
                "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart",
                str(out_mp4),
            ]
            res2 = subprocess.run(cmd_cpu, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=240)
            engine = "libx264_fallback"
            if res2.returncode != 0 or not (out_mp4.is_file() and out_mp4.stat().st_size > 20000):
                item_results.append({"item_id": iid, "lane": lane, "status": "failed", "error": (res2.stderr or res.stderr or "ffmpeg_failed")[:120]})
                continue

        _, u_now, _, _, _ = query_vram_mb()
        local_peak_mb = max(local_peak_mb, u_now)
        item_results.append({
            "item_id": iid,
            "lane": lane,
            "status": "completed",
            "engine": engine,
            "output_path": str(out_mp4),
            "sha256": sha256_file(out_mp4),
            "bytes": out_mp4.stat().st_size,
        })

    name, used, total, g_util, m_util = query_vram_mb()
    completed_n = sum(1 for r in item_results if r["status"] == "completed")
    return {
        "worker": f"nvenc_proc_{proc_idx}",
        "engine": "h264_nvenc",
        "processed": len(item_results),
        "completed": completed_n,
        "item_results": item_results,
        "vram_used_mb": max(used, local_peak_mb),
        "vram_total_mb": total,
        "gpu_util_pct": g_util,
        "mem_util_pct": m_util,
    }


def _chunk_list(items: list, n_chunks: int) -> list:
    if not items:
        return []
    n_chunks = max(1, min(n_chunks, len(items)))
    chunks = [[] for _ in range(n_chunks)]
    for i, it in enumerate(items):
        chunks[i % n_chunks].append(it)
    return [c for c in chunks if c]


class MultiProcessGpuBatchRunner:
    """Runs concurrent OS worker processes over REAL Cheyenne ASR, PDF OCR, and NVENC jobs."""

    def __init__(
        self,
        out_dir: Path,
        asr_procs: int = 2,
        ocr_procs: int = 2,
        nvenc_procs: int = 2,
        asr_model: str = "large-v3-turbo",
        asr_batch: int = 16,
        nvenc_bitrate: str = "6M",
    ):
        self.out_dir = Path(out_dir)
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.asr_procs = max(1, int(asr_procs))
        self.ocr_procs = max(1, int(ocr_procs))
        self.nvenc_procs = max(1, int(nvenc_procs))
        self.asr_model = asr_model
        self.asr_batch = int(asr_batch)
        self.nvenc_bitrate = nvenc_bitrate

    def run_batches(
        self,
        asr_items: list = None,
        ocr_items: list = None,
        nvenc_items: list = None,
        telemetry_interval_sec: int = 5,
    ) -> dict:
        asr_items = list(asr_items or [])
        ocr_items = list(ocr_items or [])
        nvenc_items = list(nvenc_items or [])

        if not (asr_items or ocr_items or nvenc_items):
            return {
                "gpu_sat_version": GPU_SAT_VERSION,
                "gpu": "none",
                "vram_total_mb": 0,
                "initial_vram_mb": 0,
                "peak_observed_vram_mb": 0,
                "final_vram_mb": 0,
                "peak_vram_pct": 0.0,
                "item_results": [],
                "worker_reports": [],
            }

        name0, used0, tot0, gu0, mu0 = query_vram_mb()
        print(
            f"[MP-GPU-RUNNER v{GPU_SAT_VERSION}] REAL BATCH | Start VRAM={used0}/{tot0}MB | "
            f"items=(asr={len(asr_items)}, ocr={len(ocr_items)}, nvenc={len(nvenc_items)}) | "
            f"procs=(asr={self.asr_procs}, ocr={self.ocr_procs}, nvenc={self.nvenc_procs})",
            flush=True,
        )

        stop_evt = threading.Event()
        peak_lock = threading.Lock()
        peak_state = {"mb": used0}

        def _record_peak(val_mb: int):
            with peak_lock:
                if val_mb > peak_state["mb"]:
                    peak_state["mb"] = val_mb

        def _monitor():
            while not stop_evt.is_set():
                n, u, t, gu, mu = query_vram_mb()
                _record_peak(u)
                print(
                    f"[LIVE-VRAM] {n}: {u}/{t} MB ({round(u/max(1,t)*100,1)}%) | GPU={gu}% MEM={mu}%",
                    flush=True,
                )
                stop_evt.wait(telemetry_interval_sec)

        mon_t = threading.Thread(target=_monitor, daemon=True)
        mon_t.start()

        ctx = mp.get_context("spawn")
        worker_reports = []
        all_item_results = []
        max_workers = max(1, self.asr_procs + self.ocr_procs + self.nvenc_procs)

        try:
            with concurrent.futures.ProcessPoolExecutor(max_workers=max_workers, mp_context=ctx) as pool:
                futs = []
                for i, ch in enumerate(_chunk_list(asr_items, self.asr_procs)):
                    futs.append(pool.submit(_whisperx_proc_worker, i, ch, str(self.out_dir / "asr"), self.asr_model, self.asr_batch))
                for i, ch in enumerate(_chunk_list(ocr_items, self.ocr_procs)):
                    futs.append(pool.submit(_rapidocr_proc_worker, i, ch, str(self.out_dir / "ocr")))
                for i, ch in enumerate(_chunk_list(nvenc_items, self.nvenc_procs)):
                    futs.append(pool.submit(_nvenc_proc_worker, i, ch, str(self.out_dir / "nvenc"), self.nvenc_bitrate))

                for fut in concurrent.futures.as_completed(futs):
                    res = fut.result()
                    worker_reports.append({k: v for k, v in res.items() if k != "item_results"})
                    all_item_results.extend(res.get("item_results") or [])
                    _record_peak(int(res.get("vram_used_mb", 0)))
                    print(
                        f"[PROC-DONE] {res.get('worker')} completed={res.get('completed')}/{res.get('processed')} "
                        f"vram={res.get('vram_used_mb')}/{res.get('vram_total_mb')}MB gpu={res.get('gpu_util_pct')}% "
                        f"engine={res.get('engine')}",
                        flush=True,
                    )
        finally:
            stop_evt.set()
            mon_t.join(timeout=2.0)

        name_end, used_end, tot_end, gu_end, mu_end = query_vram_mb()
        _record_peak(used_end)
        peak_used_mb = peak_state["mb"]

        summary = {
            "gpu_sat_version": GPU_SAT_VERSION,
            "gpu": name_end,
            "vram_total_mb": tot_end,
            "initial_vram_mb": used0,
            "peak_observed_vram_mb": peak_used_mb,
            "final_vram_mb": used_end,
            "peak_vram_pct": round((peak_used_mb / max(1, tot_end)) * 100, 1),
            "completed_count": sum(1 for r in all_item_results if r.get("status") == "completed"),
            "source_404_count": sum(1 for r in all_item_results if r.get("status") == "source_404"),
            "failed_count": sum(1 for r in all_item_results if r.get("status") == "failed"),
            "worker_reports": worker_reports,
            "item_results": all_item_results,
        }
        (self.out_dir / "mp_gpu_saturation_report.json").write_text(
            json.dumps({k: v for k, v in summary.items() if k != "item_results"}, indent=2),
            encoding="utf-8",
        )
        return summary

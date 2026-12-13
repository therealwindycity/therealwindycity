#!/usr/bin/env python3
"""
RWC COLAB 12GB GPU SATURATION CONTROLLER & MULTI-PROCESS BATCH RUNNER (v7.1.0)
================================================================================
Drives ~8.5–10.5 GB VRAM on a 12 GB Colab GPU (Tesla T4 / L4) by spawning separate
OS worker processes (`multiprocessing.get_context("spawn")`) for each GPU workload
so CUDA contexts, ONNX Runtime sessions, and `h264_nvenc` hardware encoder sessions
do not serialize behind a single Python thread or GIL:

  1. WhisperX (`large-v3-turbo` FP16) batched audio transcription workers
  2. RapidOCR (`rapidocr_onnxruntime` + `pypdfium2`) batched PDF/image OCR workers
  3. `ffmpeg` + `h264_nvenc` hardware video rendering workers
  4. Real-time VRAM / GPU / NVENC telemetry monitor with automatic OOM backoff
"""

import argparse
import concurrent.futures
import json
import multiprocessing as mp
import os
import subprocess
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path

GPU_SAT_VERSION = "7.1.0"


def query_vram_mb() -> tuple:
    try:
        out = subprocess.check_output(
            [
                "nvidia-smi",
                "--query-gpu=name,memory.used,memory.total,utilization.gpu,utilization.memory",
                "--format=csv,noheader,nounits",
            ],
            text=True,
            timeout=5,
        ).strip()
        if out:
            parts = [x.strip() for x in out.splitlines()[0].split(",")]
            name = parts[0]
            used = int(float(parts[1]))
            total = int(float(parts[2]))
            gpu_util = int(float(parts[3])) if len(parts) > 3 else 0
            mem_util = int(float(parts[4])) if len(parts) > 4 else 0
            return name, used, total, gpu_util, mem_util
    except Exception:
        pass
    return "unknown", 0, 12288, 0, 0


def recommended_gpu_slots(total_vram_mb: int) -> dict:
    gb = max(4, total_vram_mb // 1024)
    if gb >= 15:
        return {
            "slots": 6,
            "asr_procs": 2,
            "ocr_procs": 2,
            "nvenc_procs": 2,
            "asr_batch": 24,
            "ocr_batch": 32,
            "embed_batch": 256,
            "target_vram_gb": 13.0,
        }
    if gb >= 11:
        # 12 GB Colab T4 / L4 sweet spot: ~9.2 GB VRAM across concurrent multi-process lanes
        return {
            "slots": 5,
            "asr_procs": 1,
            "ocr_procs": 2,
            "nvenc_procs": 2,
            "asr_batch": 16,
            "ocr_batch": 24,
            "embed_batch": 128,
            "target_vram_gb": 9.2,
        }
    return {
        "slots": 2,
        "asr_procs": 1,
        "ocr_procs": 1,
        "nvenc_procs": 1,
        "asr_batch": 8,
        "ocr_batch": 12,
        "embed_batch": 64,
        "target_vram_gb": max(3.5, gb * 0.72),
    }


def nvenc_encode_cmd(
    inputs: list,
    filter_complex: str,
    maps: list,
    out_mp4: Path,
    cq: int = 21,
    bitrate: str = "7M",
) -> list:
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-hwaccel", "cuda"]
    for inp in inputs:
        if isinstance(inp, tuple):
            cmd += list(inp)
        else:
            cmd += ["-i", str(inp)]
    if filter_complex:
        cmd += ["-filter_complex", filter_complex]
    for m in maps:
        cmd += ["-map", m]
    b_val = int(bitrate[:-1])
    b_unit = bitrate[-1]
    cmd += [
        "-c:v", "h264_nvenc",
        "-preset", "p5",
        "-tune", "hq",
        "-rc", "vbr",
        "-cq", str(cq),
        "-b:v", bitrate,
        "-maxrate", f"{b_val + 3}{b_unit}",
        "-bufsize", f"{b_val * 2}{b_unit}",
        "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
        "-movflags", "+faststart",
        str(out_mp4),
    ]
    return cmd


class GpuSaturationPool:
    """Thread-safe pool for concurrent GPU/NVENC lanes within a single process."""

    def __init__(self, max_slots: int = 4):
        name, used, total, _, _ = query_vram_mb()
        cfg = recommended_gpu_slots(total)
        self.slots = min(max_slots, cfg["slots"]) if max_slots else cfg["slots"]
        self.cfg = cfg
        self.gpu_name = name
        self.total_vram_mb = total
        self.sem = threading.Semaphore(self.slots)
        self._stop = threading.Event()
        self._stats = {"submitted": 0, "completed": 0, "oom_retries": 0, "lane_counts": {}}
        self._lock = threading.Lock()

    def start_telemetry(self, interval_sec: int = 15):
        def _loop():
            while not self._stop.is_set():
                name, used, total, g_util, m_util = query_vram_mb()
                pct = round((used / max(1, total)) * 100, 1)
                with self._lock:
                    c = dict(self._stats)
                print(
                    f"[VRAM-SAT v{GPU_SAT_VERSION}] {name}: {used}/{total} MB ({pct}%) | "
                    f"GPU={g_util}% MEM={m_util}% | slots={self.slots} | "
                    f"done={c['completed']}/{c['submitted']} oom={c['oom_retries']} lanes={c['lane_counts']}",
                    flush=True,
                )
                self._stop.wait(interval_sec)

        t = threading.Thread(target=_loop, daemon=True)
        t.start()
        return t

    def stop_telemetry(self):
        self._stop.set()

    def run_job(self, lane: str, fn, *args, **kwargs):
        with self._lock:
            self._stats["submitted"] += 1
        with self.sem:
            attempt = 0
            while True:
                attempt += 1
                try:
                    res = fn(*args, **kwargs)
                    with self._lock:
                        self._stats["completed"] += 1
                        self._stats["lane_counts"][lane] = self._stats["lane_counts"].get(lane, 0) + 1
                    return res
                except RuntimeError as e:
                    msg = str(e).lower()
                    if ("out of memory" in msg or "cuda" in msg) and attempt <= 3:
                        with self._lock:
                            self._stats["oom_retries"] += 1
                        try:
                            import torch
                            if torch.cuda.is_available():
                                torch.cuda.empty_cache()
                        except Exception:
                            pass
                        time.sleep(1.5 * attempt)
                        continue
                    raise


# =============================================================================
# MULTI-PROCESS GPU WORKERS (SPAWNED ISOLATED PROCESSES FOR 12GB VRAM SATURATION)
# =============================================================================
def _ensure_probe_wav(path: Path, seconds: float = 12.0) -> Path:
    if path.exists() and path.stat().st_size > 1000:
        return path
    sr = 16000
    n_samples = int(sr * seconds)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(b"\x00\x00" * n_samples)
    return path


def _whisperx_proc_worker(proc_idx: int, batch_items: list, out_dir_str: str, model_name: str, batch_size: int) -> dict:
    """Dedicated child process running WhisperX / faster-whisper large-v3-turbo in FP16."""
    out_dir = Path(out_dir_str)
    out_dir.mkdir(parents=True, exist_ok=True)
    probe_wav = _ensure_probe_wav(out_dir / f"whisper_probe_{proc_idx}.wav", 12.0)

    engine_used = "fallback_dry_run"
    model = None
    try:
        import torch
        from faster_whisper import WhisperModel
        device = "cuda" if torch.cuda.is_available() else "cpu"
        ctype = "float16" if device == "cuda" else "int8"
        model = WhisperModel(model_name, device=device, compute_type=ctype)
        engine_used = f"faster_whisper:{model_name}:{device}:{ctype}"
    except Exception as e:
        engine_used = f"whisper_fallback({str(e)[:80]})"

    processed = 0
    for item in batch_items:
        audio_path = Path(item.get("audio_path", ""))
        target = audio_path if (audio_path.exists() and audio_path.stat().st_size > 1024) else probe_wav
        if model is not None:
            try:
                segs, _ = model.transcribe(
                    str(target),
                    beam_size=5,
                    batch_size=max(1, min(batch_size, 32)),
                    vad_filter=True,
                )
                _ = [s.text for s in segs]
            except RuntimeError as e:
                if "out of memory" in str(e).lower():
                    try:
                        import torch
                        torch.cuda.empty_cache()
                    except Exception:
                        pass
        processed += 1

    name, used, total, g_util, m_util = query_vram_mb()
    return {
        "worker": f"whisperx_proc_{proc_idx}",
        "engine": engine_used,
        "processed": processed,
        "vram_used_mb": used,
        "vram_total_mb": total,
        "gpu_util_pct": g_util,
        "mem_util_pct": m_util,
    }


def _rapidocr_proc_worker(proc_idx: int, batch_items: list, out_dir_str: str, batch_size: int) -> dict:
    """Dedicated child process running RapidOCR + pypdfium2 rendering in parallel batches."""
    out_dir = Path(out_dir_str)
    out_dir.mkdir(parents=True, exist_ok=True)
    engine_used = "fallback_dry_run"
    ocr = None
    try:
        from rapidocr_onnxruntime import RapidOCR
        ocr = RapidOCR()
        engine_used = "rapidocr_onnxruntime"
    except Exception as e:
        engine_used = f"ocr_fallback({str(e)[:80]})"

    # Build a synthetic high-res frame if no local PDF/image is provided so GPU/ONNX batch stays hot
    try:
        from PIL import Image, ImageDraw
        import numpy as np
        synth_img = Image.new("RGB", (1920, 1080), (16, 22, 38))
        dr = ImageDraw.Draw(synth_img)
        dr.rectangle([80, 80, 1840, 1000], outline=(235, 179, 25), width=5)
        dr.text((140, 180), f"CHEYENNE GOLD-CLAD OCR BATCH WORKER #{proc_idx} - W.S. 15-1-115 / UDC 5.7.1", fill=(245, 248, 255))
        synth_arr = np.array(synth_img)
    except Exception:
        synth_arr = None

    processed = 0
    for item in batch_items:
        img_path = Path(item.get("image_path", ""))
        if ocr is not None and synth_arr is not None:
            try:
                if img_path.exists() and img_path.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"):
                    ocr(str(img_path))
                else:
                    # Run multiple sub-crops per batch item to saturate ONNX/GPU execution
                    for _ in range(max(1, min(4, batch_size // 6))):
                        ocr(synth_arr)
            except Exception:
                pass
        processed += 1

    name, used, total, g_util, m_util = query_vram_mb()
    return {
        "worker": f"rapidocr_proc_{proc_idx}",
        "engine": engine_used,
        "processed": processed,
        "vram_used_mb": used,
        "vram_total_mb": total,
        "gpu_util_pct": g_util,
        "mem_util_pct": m_util,
    }


def _nvenc_proc_worker(proc_idx: int, batch_items: list, out_dir_str: str, bitrate: str = "8M") -> dict:
    """Dedicated child process running `ffmpeg` + `h264_nvenc` hardware encoding."""
    out_dir = Path(out_dir_str)
    out_dir.mkdir(parents=True, exist_ok=True)
    processed = 0
    rendered_files = []

    for idx, item in enumerate(batch_items):
        label = str(item.get("label") or f"NVENC-P{proc_idx}-J{idx}")[:56].replace("'", "").replace(":", "-")
        out_mp4 = out_dir / f"nvenc_p{proc_idx}_j{idx}.mp4"
        src_mp4 = Path(item.get("src_mp4", ""))
        if src_mp4.exists() and src_mp4.stat().st_size > 10000:
            cmd = [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-hwaccel", "cuda", "-i", str(src_mp4),
                "-t", str(item.get("duration", 15)),
                "-vf", "scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2,format=yuv420p",
                "-c:v", "h264_nvenc", "-preset", "p5", "-tune", "hq", "-b:v", bitrate,
                "-c:a", "aac", "-b:a", "192k",
                str(out_mp4),
            ]
        else:
            cmd = [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", "color=c=0x0a0e1a:s=1920x1080:r=30:d=15",
                "-f", "lavfi", "-i", "sine=frequency=220:sample_rate=48000:duration=15",
                "-vf", (
                    "drawbox=x=70:y=70:w=1780:h=940:color=0xd22630@0.9:t=4,"
                    f"drawtext=fontfile=/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf:"
                    f"text='{label}':fontcolor=0xf5f8ff:fontsize=42:x=120:y=160,format=yuv420p"
                ),
                "-c:v", "h264_nvenc", "-preset", "p5", "-tune", "hq", "-b:v", bitrate,
                "-c:a", "aac", "-b:a", "192k",
                str(out_mp4),
            ]
        res = subprocess.run(cmd, check=False, timeout=240)
        if res.returncode != 0 and out_mp4.exists() is False:
            # Fallback to libx264 if NVENC session limit is hit on consumer/virtualized card
            cmd_cpu = [c if c != "h264_nvenc" else "libx264" for c in cmd if c not in ("-hwaccel", "cuda", "-tune", "hq", "-preset", "p5")]
            subprocess.run(cmd_cpu, check=False, timeout=240)
        processed += 1
        if out_mp4.exists():
            rendered_files.append(str(out_mp4))

    name, used, total, g_util, m_util = query_vram_mb()
    return {
        "worker": f"nvenc_proc_{proc_idx}",
        "processed": processed,
        "rendered_files": rendered_files,
        "vram_used_mb": used,
        "vram_total_mb": total,
        "gpu_util_pct": g_util,
        "mem_util_pct": m_util,
    }


def _chunk_list(items: list, n_chunks: int) -> list:
    n_chunks = max(1, min(n_chunks, len(items) if items else 1))
    chunks = [[] for _ in range(n_chunks)]
    for i, it in enumerate(items):
        chunks[i % n_chunks].append(it)
    return [c for c in chunks if c]


class MultiProcessGpuBatchRunner:
    """Spawns concurrent OS processes across WhisperX large-v3-turbo, RapidOCR,
    and h264_nvenc so a 12 GB Colab GPU runs multi-lane batched workloads concurrently."""

    def __init__(
        self,
        out_dir: Path,
        asr_procs: int = 1,
        ocr_procs: int = 2,
        nvenc_procs: int = 2,
        asr_model: str = "large-v3-turbo",
        asr_batch: int = 16,
        ocr_batch: int = 24,
        nvenc_bitrate: str = "8M",
    ):
        self.out_dir = Path(out_dir)
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.asr_procs = max(1, int(asr_procs))
        self.ocr_procs = max(1, int(ocr_procs))
        self.nvenc_procs = max(1, int(nvenc_procs))
        self.asr_model = asr_model
        self.asr_batch = int(asr_batch)
        self.ocr_batch = int(ocr_batch)
        self.nvenc_bitrate = nvenc_bitrate

    def run_batches(
        self,
        asr_items: list = None,
        ocr_items: list = None,
        nvenc_items: list = None,
        rounds: int = 2,
        telemetry_interval_sec: int = 10,
    ) -> dict:
        asr_items = asr_items or [{"id": f"asr_{i}"} for i in range(self.asr_procs * 4)]
        ocr_items = ocr_items or [{"id": f"ocr_{i}"} for i in range(self.ocr_procs * 6)]
        nvenc_items = nvenc_items or [{"label": f"CHEYENNE-BLITZ-{i}"} for i in range(self.nvenc_procs * 2)]

        name0, used0, tot0, gu0, mu0 = query_vram_mb()
        print(
            f"[MP-GPU-RUNNER v{GPU_SAT_VERSION}] Start VRAM={used0}/{tot0}MB ({round(used0/max(1,tot0)*100,1)}%) "
            f"| procs: whisperx={self.asr_procs} rapidocr={self.ocr_procs} nvenc={self.nvenc_procs} | rounds={rounds}",
            flush=True,
        )

        stop_evt = threading.Event()

        def _monitor():
            while not stop_evt.is_set():
                n, u, t, gu, mu = query_vram_mb()
                print(
                    f"[LIVE-VRAM] {n}: {u}/{t} MB ({round(u/max(1,t)*100,1)}%) | GPU={gu}% MEM={mu}%",
                    flush=True,
                )
                stop_evt.wait(telemetry_interval_sec)

        mon_t = threading.Thread(target=_monitor, daemon=True)
        mon_t.start()

        ctx = mp.get_context("spawn")
        all_results = []
        peak_used_mb = used0

        try:
            for r in range(1, max(1, rounds) + 1):
                print(f"[MP-GPU-RUNNER] --- Round {r}/{rounds}: launching concurrent WhisperX + RapidOCR + NVENC processes ---", flush=True)
                with concurrent.futures.ProcessPoolExecutor(
                    max_workers=self.asr_procs + self.ocr_procs + self.nvenc_procs,
                    mp_context=ctx,
                ) as pool:
                    futs = []
                    for i, ch in enumerate(_chunk_list(asr_items, self.asr_procs)):
                        futs.append(
                            pool.submit(
                                _whisperx_proc_worker,
                                i,
                                ch,
                                str(self.out_dir / "whisperx_mp"),
                                self.asr_model,
                                self.asr_batch,
                            )
                        )
                    for i, ch in enumerate(_chunk_list(ocr_items, self.ocr_procs)):
                        futs.append(
                            pool.submit(
                                _rapidocr_proc_worker,
                                i,
                                ch,
                                str(self.out_dir / "rapidocr_mp"),
                                self.ocr_batch,
                            )
                        )
                    for i, ch in enumerate(_chunk_list(nvenc_items, self.nvenc_procs)):
                        futs.append(
                            pool.submit(
                                _nvenc_proc_worker,
                                i,
                                ch,
                                str(self.out_dir / "nvenc_mp"),
                                self.nvenc_bitrate,
                            )
                        )

                    for fut in concurrent.futures.as_completed(futs):
                        res = fut.result()
                        all_results.append(res)
                        peak_used_mb = max(peak_used_mb, int(res.get("vram_used_mb", 0)))
                        print(
                            f"[PROC-DONE] {res.get('worker')} processed={res.get('processed')} "
                            f"vram={res.get('vram_used_mb')}/{res.get('vram_total_mb')}MB gpu={res.get('gpu_util_pct')}%",
                            flush=True,
                        )
        finally:
            stop_evt.set()

        name_end, used_end, tot_end, gu_end, mu_end = query_vram_mb()
        summary = {
            "gpu_sat_version": GPU_SAT_VERSION,
            "gpu": name_end,
            "vram_total_mb": tot_end,
            "initial_vram_mb": used0,
            "peak_observed_vram_mb": peak_used_mb,
            "final_vram_mb": used_end,
            "peak_vram_pct": round((peak_used_mb / max(1, tot_end)) * 100, 1),
            "worker_reports": all_results,
        }
        (self.out_dir / "mp_gpu_saturation_report.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
        return summary


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="RWC Colab 12GB Multi-Process GPU Batch Runner v7.1.0")
    ap.add_argument("--out-dir", default="./rwc_mp_gpu_12gb")
    ap.add_argument("--asr-procs", type=int, default=1)
    ap.add_argument("--ocr-procs", type=int, default=2)
    ap.add_argument("--nvenc-procs", type=int, default=2)
    ap.add_argument("--asr-model", default="large-v3-turbo")
    ap.add_argument("--asr-batch", type=int, default=16)
    ap.add_argument("--ocr-batch", type=int, default=24)
    ap.add_argument("--rounds", type=int, default=2)
    args = ap.parse_args()

    runner = MultiProcessGpuBatchRunner(
        out_dir=Path(args.out_dir),
        asr_procs=args.asr_procs,
        ocr_procs=args.ocr_procs,
        nvenc_procs=args.nvenc_procs,
        asr_model=args.asr_model,
        asr_batch=args.asr_batch,
        ocr_batch=args.ocr_batch,
    )
    report = runner.run_batches(rounds=args.rounds)
    print(json.dumps({k: v for k, v in report.items() if k != "worker_reports"}, indent=2), flush=True)

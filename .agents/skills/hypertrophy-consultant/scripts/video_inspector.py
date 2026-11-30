#!/usr/bin/env python
r"""
video_inspector.py — Herramienta de desglose técnico de video para el Agente Consultor de Hipertrofia y Fisicoculturismo.
Utiliza ffmpeg/ffprobe para extraer metadatos, una tira de contacto con timestamps (contact sheet) y fotogramas clave
de alta resolución para auditar:
  1) Ejecución biomecánica, ROM, tempo real (excéntrica/pausa/concéntrica) y RIR por pérdida de velocidad.
  2) Chequeo físico, simetría, puntos débiles (weak points) y posing de fisicoculturismo (criterio 3DMJ).
"""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys


def _find_binary(name: str) -> str:
    found = shutil.which(name)
    if found:
        return found
    winget_link = Path(r"C:\Users\matis\AppData\Local\Microsoft\WinGet\Links") / f"{name}.exe"
    if winget_link.exists():
        return str(winget_link)
    raise FileNotFoundError(f"No se encontró {name}.exe en el sistema.")


def probe_video(video_path: Path) -> dict:
    ffprobe = _find_binary("ffprobe")
    cmd = [
        ffprobe,
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=width,height,r_frame_rate,nb_frames:format=duration,size",
        "-of",
        "json",
        str(video_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=True)
    data = json.loads(proc.stdout)
    stream = (data.get("streams") or [{}])[0]
    fmt = data.get("format") or {}

    fps_raw = stream.get("r_frame_rate", "30/1")
    if "/" in fps_raw:
        num, den = fps_raw.split("/", 1)
        fps = round(float(num) / max(1.0, float(den)), 2)
    else:
        fps = round(float(fps_raw), 2)

    duration = float(fmt.get("duration") or 0.0)
    return {
        "file": str(video_path.resolve()),
        "width": int(stream.get("width") or 0),
        "height": int(stream.get("height") or 0),
        "fps": fps,
        "duration_seconds": round(duration, 2),
        "size_mb": round(int(fmt.get("size") or 0) / (1024 * 1024), 2),
    }


def extract_frames(video_path: Path, out_dir: Path, num_frames: int = 16, cols: int = 4) -> dict:
    ffmpeg = _find_binary("ffmpeg")
    meta = probe_video(video_path)
    duration = max(0.5, meta["duration_seconds"])

    out_dir.mkdir(parents=True, exist_ok=True)
    for old_file in out_dir.glob("*.jpg"):
        old_file.unlink()

    num_frames = max(4, min(36, num_frames))
    interval = duration / num_frames

    extracted = []
    for idx in range(num_frames):
        ts = round(min(duration - 0.05, (idx + 0.5) * interval), 2)
        frame_name = f"frame_{idx + 1:02d}_t{ts:05.2f}s.jpg"
        frame_path = out_dir / frame_name
        cmd = [
            ffmpeg,
            "-y",
            "-ss",
            f"{ts:.3f}",
            "-i",
            str(video_path),
            "-frames:v",
            "1",
            "-vf",
            "scale='min(960,iw)':-2",
            "-q:v",
            "3",
            str(frame_path),
        ]
        subprocess.run(cmd, capture_output=True, check=True)
        if frame_path.exists():
            extracted.append({"index": idx + 1, "timestamp_s": ts, "path": str(frame_path.resolve())})

    # Generar además un mosaico (grid) de vista rápida
    rows = (num_frames + cols - 1) // cols
    grid_path = out_dir / "contact_sheet.jpg"
    fps_filter = num_frames / duration
    grid_cmd = [
        ffmpeg,
        "-y",
        "-i",
        str(video_path),
        "-vf",
        f"fps={fps_filter:.4f},scale=360:-2,tile={cols}x{rows}",
        "-frames:v",
        "1",
        "-q:v",
        "3",
        str(grid_path),
    ]
    subprocess.run(grid_cmd, capture_output=True)

    return {
        "metadata": meta,
        "output_directory": str(out_dir.resolve()),
        "contact_sheet": str(grid_path.resolve()) if grid_path.exists() else None,
        "interval_seconds": round(interval, 2),
        "frames_count": len(extracted),
        "frames": extracted,
    }


def main():
    parser = argparse.ArgumentParser(description="Inspector de video para análisis biomecánico y de posing")
    parser.add_argument("--video", required=True, help="Ruta al archivo de video (.mp4, .mov, .webm)")
    parser.add_argument("--frames", type=int, default=16, help="Cantidad de fotogramas clave a extraer (4-36)")
    parser.add_argument("--out-dir", default=None, help="Directorio de salida (opcional)")
    args = parser.parse_args()

    vpath = Path(args.video)
    if not vpath.exists():
        print(json.dumps({"error": f"No existe el archivo de video: {vpath}"}, ensure_ascii=False))
        sys.exit(1)

    default_out = (Path("/app/videos/analisis") if Path("/app").exists() else Path(r"c:\agentes\videos\analisis")) / vpath.stem
    out_dir = Path(args.out_dir) if args.out_dir else default_out
    result = extract_frames(vpath, out_dir, num_frames=args.frames)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

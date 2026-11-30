#!/usr/bin/env python
r"""
coach_brain.py — Motor del Agente Consultor de Hipertrofia y Fisicoculturismo para WhatsApp.
Usa la API gratuita de Google Gemini (Google AI Studio) mediante urllib estándar (sin ensuciar C:\sisgym),
inyecta la metodología del Consejo (Ibon Suberbiola, Álvaro Guzmán, Eneko Baz, 3DMJ & Carlos Mejías),
analiza videos con video_inspector.py, procesa notas de voz/imágenes y ejecuta consultas/cambios en sisgym_cli.py.
"""
import argparse
import base64
import json
import mimetypes
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

BASE_DIR = Path(__file__).resolve().parent.parent
BOT_DIR = BASE_DIR / "whatsapp_bot"
MEMORY_DIR = BOT_DIR / "memory"
SKILL_DIR = BASE_DIR / ".agents" / "skills" / "hypertrophy-consultant"
SISGYM_CLI = SKILL_DIR / "scripts" / "sisgym_cli.py"
VIDEO_INSPECTOR = SKILL_DIR / "scripts" / "video_inspector.py"
PYTHON_EXE = Path(sys.executable)


def _load_env():
    env_file = BOT_DIR / ".env"
    if not env_file.exists():
        return
    for raw in env_file.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def _build_system_instruction() -> str:
    parts = [
        "Eres el Agente Consultor de Hipertrofia y Fisicoculturismo del usuario respondiendo por WhatsApp.",
        "Tu tono es directo, técnico, claro y adaptado a lectura rápida en el celular (usa viñetas y negritas de WhatsApp con *texto*).",
        "Siempre basa tus diagnósticos en el Consejo Técnico: Ibon Suberbiola, Álvaro Guzmán (Trainologym), Eneko Baz (Bazman Science) y 3DMJ (Alberto Núñez & Eric Helms) + Carlos Mejías.",
        "Tienes herramientas conectadas en vivo a la base de datos de sisgym del usuario. Úsalas siempre que pregunte por su rutina, cargas, historial o pida modificaciones.",
        "Cuando reciba un análisis de video, aplica estrictamente las 5 secciones de la Rúbrica A (si es ejecución de ejercicio) o las 3 secciones de la Rúbrica B (si es posing/chequeo físico).",
    ]
    for doc_path in (
        BASE_DIR / "AGENTS.md",
        SKILL_DIR / "references" / "metodologia_consejo.md",
        SKILL_DIR / "references" / "protocolo_analisis_video.md",
    ):
        if doc_path.exists():
            parts.append(f"\n--- DOCUMENTO: {doc_path.name} ---\n" + doc_path.read_text(encoding="utf-8"))
    return "\n\n".join(parts)


TOOLS_DECLARATION = [
    {
        "functionDeclarations": [
            {
                "name": "sisgym_overview",
                "description": "Obtiene el resumen general de entrenadores, atletas, plantillas y planes de entrenamiento activos en sisgym.",
                "parameters": {"type": "OBJECT", "properties": {}},
            },
            {
                "name": "sisgym_plan_detail",
                "description": "Obtiene todas las sesiones, ejercicios, series, RIR, descansos y resumen de volumen por músculo de un plan de entrenamiento en sisgym.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "plan_id": {"type": "STRING", "description": "UUID del plan de entrenamiento."}
                    },
                    "required": ["plan_id"],
                },
            },
            {
                "name": "sisgym_template_detail",
                "description": "Obtiene todas las sesiones, ejercicios, series y volumen muscular de una plantilla (RoutineTemplate) en sisgym.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "template_id": {"type": "STRING", "description": "UUID de la plantilla."}
                    },
                    "required": ["template_id"],
                },
            },
            {
                "name": "sisgym_workout_history",
                "description": "Consulta el historial real de sesiones entrenadas, cargas, repeticiones, RIR real, check-ins de sueño/energía y reportes de molestias.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "limit": {"type": "INTEGER", "description": "Cantidad de sesiones recientes a consultar (ej. 10)."}
                    },
                },
            },
            {
                "name": "sisgym_search_exercises",
                "description": "Busca ejercicios en el catálogo biomecánico de sisgym (1893 ejercicios) por nombre, músculo o equipamiento.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "query": {"type": "STRING", "description": "Texto a buscar en el nombre o descripción (ej. 'remo', 'prensa')."},
                        "muscle": {"type": "STRING", "description": "Filtro por grupo muscular (ej. 'pectoral', 'espalda', 'hombros')."},
                        "equipment": {"type": "STRING", "description": "Filtro por equipamiento (ej. 'polea', 'máquina', 'mancuerna')."},
                    },
                },
            },
            {
                "name": "sisgym_create_draft_revision",
                "description": "Crea o recupera una revisión en borrador (draft) de un plan activo para poder editar sus sesiones sin romper la inmutabilidad.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "plan_id": {"type": "STRING", "description": "UUID del plan."},
                        "reason": {"type": "STRING", "description": "Motivo técnico de la nueva revisión."},
                    },
                    "required": ["plan_id"],
                },
            },
            {
                "name": "sisgym_apply_spec",
                "description": "Aplica una modificación en sisgym (update_planned_session, update_template_session, create_or_update_plan, create_template, record_coach_review) pasando el objeto JSON de especificación.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "spec_json": {
                            "type": "STRING",
                            "description": "Cadena JSON válida con el objeto de especificación (action, session_id/plan_id, exercises, etc.).",
                        }
                    },
                    "required": ["spec_json"],
                },
            },
            {
                "name": "sisgym_publish_revision",
                "description": "Publica y activa una revisión en borrador (draft) en sisgym una vez que el usuario lo confirma.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "revision_id": {"type": "STRING", "description": "UUID de la revisión en borrador a publicar."}
                    },
                    "required": ["revision_id"],
                },
            },
        ]
    }
]


def _run_sisgym_cli(args_list: list[str]) -> dict:
    cmd = [str(PYTHON_EXE), str(SISGYM_CLI), *args_list]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        return {"error": proc.stderr.strip() or proc.stdout.strip() or f"Exit code {proc.returncode}"}
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError:
        return {"raw_output": proc.stdout.strip()}


def _execute_tool(name: str, args: dict) -> dict:
    if name == "sisgym_overview":
        return _run_sisgym_cli(["overview"])
    if name == "sisgym_plan_detail":
        return _run_sisgym_cli(["plan-detail", "--plan-id", str(args["plan_id"])])
    if name == "sisgym_template_detail":
        return _run_sisgym_cli(["template-detail", "--template-id", str(args["template_id"])])
    if name == "sisgym_workout_history":
        limit = str(args.get("limit") or 10)
        return _run_sisgym_cli(["workout-history", "--limit", limit])
    if name == "sisgym_search_exercises":
        cli_args = ["search-exercises", "--limit", "15"]
        if args.get("query"):
            cli_args.extend(["--query", str(args["query"])])
        if args.get("muscle"):
            cli_args.extend(["--muscle", str(args["muscle"])])
        if args.get("equipment"):
            cli_args.extend(["--equipment", str(args["equipment"])])
        return _run_sisgym_cli(cli_args)
    if name == "sisgym_create_draft_revision":
        reason = str(args.get("reason") or "Ajuste solicitado desde WhatsApp (Coach IA)")
        return _run_sisgym_cli(["create-draft-revision", "--plan-id", str(args["plan_id"]), "--reason", reason])
    if name == "sisgym_apply_spec":
        raw_spec = args["spec_json"]
        if isinstance(raw_spec, dict):
            raw_spec = json.dumps(raw_spec, ensure_ascii=False)
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as tf:
            tf.write(raw_spec)
            tmp_path = tf.name
        try:
            return _run_sisgym_cli(["apply-spec", "--spec-file", tmp_path])
        finally:
            Path(tmp_path).unlink(missing_ok=True)
    if name == "sisgym_publish_revision":
        return _run_sisgym_cli(["publish-revision", "--revision-id", str(args["revision_id"])])
    return {"error": f"Herramienta desconocida: {name}"}


def _file_to_inline_part(path: Path, mime_override: str | None = None) -> dict:
    mime = mime_override or mimetypes.guess_type(str(path))[0] or "application/octet-stream"
    b64 = base64.b64encode(path.read_bytes()).decode("ascii")
    return {"inlineData": {"mimeType": mime, "data": b64}}


def _prepare_media_parts(media_path: Path, media_type: str) -> tuple[list[dict], str]:
    """Convierte video (vía video_inspector.py), audio o imagen en partes multimodales para Gemini."""
    parts = []
    extra_context = ""
    if not media_path or not media_path.exists():
        return parts, extra_context

    if media_type == "video" or media_path.suffix.lower() in (".mp4", ".mov", ".webm", ".mkv"):
        cmd = [str(PYTHON_EXE), str(VIDEO_INSPECTOR), "--video", str(media_path), "--frames", "12"]
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if proc.returncode == 0:
            info = json.loads(proc.stdout)
            meta = info.get("metadata", {})
            extra_context = (
                f"\n[VIDEO ADJUNTO PROCESADO CON VIDEO_INSPECTOR]\n"
                f"Archivo: {media_path.name} | Duración: {meta.get('duration_seconds')}s | "
                f"Resolución: {meta.get('width')}x{meta.get('height')} | Intervalo entre cuadros: {info.get('interval_seconds')}s.\n"
                f"A continuación se adjunta el mosaico completo (contact_sheet.jpg) y una selección de fotogramas clave con su timestamp exacto:\n"
            )
            cs_path = info.get("contact_sheet")
            if cs_path and Path(cs_path).exists():
                parts.append(_file_to_inline_part(Path(cs_path), "image/jpeg"))
            frames = info.get("frames", [])
            # Seleccionar hasta 6 fotogramas representativos distribuidos de principio a fin
            step = max(1, len(frames) // 6)
            selected = frames[::step][:6]
            if frames and frames[-1] not in selected:
                selected[-1] = frames[-1]
            for fr in selected:
                fp = Path(fr["path"])
                if fp.exists():
                    extra_context += f"- Cuadro #{fr['index']} en t={fr['timestamp_s']}s\n"
                    parts.append(_file_to_inline_part(fp, "image/jpeg"))
        else:
            extra_context = f"\n[Aviso: no se pudo desglosar el video con ffmpeg: {proc.stderr}]"
    elif media_type == "audio" or media_path.suffix.lower() in (".ogg", ".oga", ".mp3", ".wav", ".m4a"):
        mime = "audio/ogg" if media_path.suffix.lower() in (".ogg", ".oga") else None
        parts.append(_file_to_inline_part(media_path, mime))
        extra_context = "\n[NOTA DE VOZ DE WHATSAPP ADJUNTA: Transcribe e interpreta lo que pide el atleta y respóndele.]"
    elif media_type == "image" or media_path.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp"):
        parts.append(_file_to_inline_part(media_path))
        extra_context = "\n[IMAGEN ADJUNTA POR EL ATLETA]"

    return parts, extra_context


def _load_chat_history(chat_id: str) -> list[dict]:
    MEMORY_DIR.mkdir(parents=True, exist_ok=True)
    safe_id = "".join(c if c.isalnum() else "_" for c in chat_id)
    hfile = MEMORY_DIR / f"{safe_id}.json"
    if not hfile.exists():
        return []
    try:
        data = json.loads(hfile.read_text(encoding="utf-8"))
        return data[-12:] if isinstance(data, list) else []
    except Exception:
        return []


def _save_chat_history(chat_id: str, history: list[dict]):
    MEMORY_DIR.mkdir(parents=True, exist_ok=True)
    safe_id = "".join(c if c.isalnum() else "_" for c in chat_id)
    hfile = MEMORY_DIR / f"{safe_id}.json"
    # Guardar solo partes de texto para que el archivo de historial sea liviano
    clean_history = []
    for turn in history[-12:]:
        text_parts = [p for p in turn.get("parts", []) if "text" in p]
        if text_parts:
            clean_history.append({"role": turn["role"], "parts": text_parts})
    hfile.write_text(json.dumps(clean_history, ensure_ascii=False, indent=2), encoding="utf-8")


def _list_available_gemini_models(api_key: str) -> list[str]:
    """Obtiene dinámicamente los modelos Gemini disponibles para la API key que soportan generateContent."""
    url = f"https://generativelanguage.googleapis.com/v1beta/models?key={api_key}"
    try:
        with urllib.request.urlopen(url, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        models = []
        for m in data.get("models", []):
            name = (m.get("name") or "").replace("models/", "")
            methods = m.get("supportedGenerationMethods") or []
            if "generateContent" in methods and name.startswith("gemini-") and "tts" not in name and "image" not in name:
                models.append(name)
        return models
    except Exception:
        return []


def _call_gemini_api(api_key: str, model: str, system_text: str, contents: list[dict]) -> dict:
    payload_bytes = json.dumps(
        {
            "systemInstruction": {"parts": [{"text": system_text}]},
            "contents": contents,
            "tools": TOOLS_DECLARATION,
            "generationConfig": {"temperature": 0.25},
        }
    ).encode("utf-8")

    # Lista de candidatos en cascada para tolerar picos de demanda (HTTP 503 / 429)
    candidates = [
        model,
        "gemini-3.8-flash",
        "gemini-3.8-flash-lite",
        "gemini-3.8-pro",
        "gemini-3.0-flash",
    ]
    seen = []
    for c in candidates:
        if c and c not in seen:
            seen.append(c)

    dynamic_loaded = False
    last_error = None
    idx = 0
    while idx < len(seen):
        curr_model = seen[idx]
        idx += 1
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{curr_model}:generateContent?key={api_key}"
        for attempt in range(2):
            try:
                req = urllib.request.Request(
                    url,
                    data=payload_bytes,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=90) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                err_body = e.read().decode("utf-8", errors="replace")
                last_error = (e.code, curr_model, err_body)
                if e.code in (503, 429) and attempt == 0:
                    time.sleep(2.5)
                    continue
                if e.code in (404, 503, 429) and not dynamic_loaded:
                    dynamic_loaded = True
                    for dm in _list_available_gemini_models(api_key):
                        if dm not in seen:
                            seen.append(dm)
                break
    if last_error:
        code, m_name, body = last_error
        raise RuntimeError(f"Gemini API (HTTP {code} en {m_name}): {body[:300]}")
    raise RuntimeError("No se pudo conectar con ningún modelo de Gemini.")


def process_message(chat_id: str, user_text: str, media_path: str | None = None, media_type: str = "") -> str:
    _load_env()
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key or api_key == "PEGAR_TU_CLAVE_AQUI":
        return (
            "⚠️ *Falta configurar tu GEMINI_API_KEY gratuita.*\n\n"
            "1. Entrá a https://aistudio.google.com/apikey y creá una clave gratis.\n"
            "2. Pegala en `c:\\agentes\\whatsapp_bot\\.env` donde dice `GEMINI_API_KEY=...`.\n"
            "3. Volvé a mandarme tu mensaje (no hace falta re-escanear el QR)."
        )

    model = os.environ.get("GEMINI_MODEL", "gemini-3.8-flash").strip() or "gemini-3.8-flash"
    if model in ("gemini-2.5-flash", "gemini-1.5-flash", "gemini-2.0-flash"):
        model = "gemini-3.8-flash"
    system_text = _build_system_instruction()
    history = _load_chat_history(chat_id)

    user_parts = []
    media_context = ""
    if media_path:
        m_parts, media_context = _prepare_media_parts(Path(media_path), media_type)
        user_parts.extend(m_parts)

    prompt_text = (user_text or "").strip()
    if not prompt_text and media_context:
        prompt_text = "Analiza el archivo multimedia adjunto según el protocolo del Consejo de Hipertrofia y Fisicoculturismo."
    full_user_text = f"{prompt_text}\n{media_context}".strip()
    user_parts.append({"text": full_user_text})

    contents = [*history, {"role": "user", "parts": user_parts}]

    try:
        for _ in range(5):
            resp_data = _call_gemini_api(api_key, model, system_text, contents)
            candidates = resp_data.get("candidates") or []
            if not candidates:
                return "⚠️ No recibí respuesta del modelo de IA."
            model_content = candidates[0].get("content") or {}
            model_parts = model_content.get("parts") or []
            contents.append({"role": "model", "parts": model_parts})

            func_calls = [p["functionCall"] for p in model_parts if "functionCall" in p]
            if not func_calls:
                final_text = "\n".join(p.get("text", "") for p in model_parts if "text" in p).strip()
                _save_chat_history(chat_id, contents)
                return final_text or "✅ Listo."

            tool_responses = []
            for fc in func_calls:
                fn_name = fc.get("name", "")
                fn_args = fc.get("args") or {}
                tool_result = _execute_tool(fn_name, fn_args)
                tool_responses.append(
                    {
                        "functionResponse": {
                            "name": fn_name,
                            "response": {"result": tool_result},
                        }
                    }
                )
            contents.append({"role": "user", "parts": tool_responses})

        return "⚠️ Se alcanzó el límite de consultas internas para esta pregunta."
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="replace")
        return f"⚠️ Error de Gemini API (HTTP {e.code}): {err_body[:350]}"
    except Exception as e:
        return f"⚠️ Error al procesar tu consulta: {e}"


def main():
    parser = argparse.ArgumentParser(description="Cerebro del Coach IA para WhatsApp")
    parser.add_argument("--chat-id", default="local_test")
    parser.add_argument("--text", default="")
    parser.add_argument("--media-path", default="")
    parser.add_argument("--media-type", default="")
    args = parser.parse_args()

    reply = process_message(
        chat_id=args.chat_id,
        user_text=args.text,
        media_path=args.media_path if args.media_path else None,
        media_type=args.media_type,
    )
    sys.stdout.buffer.write(reply.encode("utf-8"))


if __name__ == "__main__":
    main()

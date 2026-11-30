#!/usr/bin/env python
r"""
sync_auth_db.py — Persiste y restaura la carpeta auth_info de Baileys (WhatsApp QR) en Supabase PostgreSQL.
Esto evita que Render Free pierda la sesión vinculada de WhatsApp cuando el contenedor se reinicia.
"""
import base64
import os
from pathlib import Path
import sys

import psycopg


def _get_db_url() -> str:
    url = os.environ.get("DATABASE_URL", "").strip()
    if url:
        return url
    env_path = Path(__file__).resolve().parent / ".env"
    if env_path.exists():
        for raw in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw.strip()
            if line.startswith("DATABASE_URL="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    raise RuntimeError("DATABASE_URL no configurada.")


def _ensure_table(conn):
    with conn.cursor() as cur:
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS public.agent_whatsapp_auth_files (
                filename VARCHAR(255) PRIMARY KEY,
                content_b64 TEXT NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            """
        )
    conn.commit()


def pull_auth(auth_dir: Path):
    url = _get_db_url()
    auth_dir.mkdir(parents=True, exist_ok=True)
    with psycopg.connect(url, connect_timeout=10) as conn:
        _ensure_table(conn)
        with conn.cursor() as cur:
            cur.execute("SELECT filename, content_b64 FROM public.agent_whatsapp_auth_files;")
            rows = cur.fetchall()
            for fname, b64 in rows:
                target = auth_dir / fname
                target.write_bytes(base64.b64decode(b64))
            print(f"[sync_auth_db] Restaurados {len(rows)} archivos de sesión desde Supabase.")


def push_auth(auth_dir: Path):
    if not auth_dir.exists():
        return
    url = _get_db_url()
    files = [f for f in auth_dir.iterdir() if f.is_file()]
    with psycopg.connect(url, connect_timeout=10) as conn:
        _ensure_table(conn)
        with conn.cursor() as cur:
            for f in files:
                b64 = base64.b64encode(f.read_bytes()).decode("ascii")
                cur.execute(
                    """
                    INSERT INTO public.agent_whatsapp_auth_files (filename, content_b64, updated_at)
                    VALUES (%s, %s, NOW())
                    ON CONFLICT (filename) DO UPDATE
                    SET content_b64 = EXCLUDED.content_b64,
                        updated_at = NOW();
                    """,
                    (f.name, b64),
                )
        conn.commit()
        print(f"[sync_auth_db] Guardados {len(files)} archivos de sesión en Supabase.")


def clear_auth(auth_dir: Path):
    url = _get_db_url()
    with psycopg.connect(url, connect_timeout=10) as conn:
        _ensure_table(conn)
        with conn.cursor() as cur:
            cur.execute("TRUNCATE TABLE public.agent_whatsapp_auth_files;")
        conn.commit()
    if auth_dir.exists():
        for f in auth_dir.iterdir():
            if f.is_file():
                f.unlink()
    print("[sync_auth_db] Sesión de WhatsApp limpiada en Supabase y disco.")


def main():
    action = sys.argv[1] if len(sys.argv) > 1 else "pull"
    auth_dir = Path(sys.argv[2]) if len(sys.argv) > 2 else (Path(__file__).resolve().parent / "auth_info")
    if action == "pull":
        pull_auth(auth_dir)
    elif action == "push":
        push_auth(auth_dir)
    elif action == "clear":
        clear_auth(auth_dir)
    else:
        raise ValueError(f"Acción inválida: {action}")


if __name__ == "__main__":
    main()

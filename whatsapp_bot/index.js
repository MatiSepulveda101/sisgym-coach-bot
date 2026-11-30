import makeWASocket, {
  DisconnectReason,
  downloadMediaMessage,
  fetchLatestBaileysVersion,
  useMultiFileAuthState,
} from "@whiskeysockets/baileys";
import { spawn, spawnSync } from "child_process";
import fs from "fs";
import http from "http";
import path from "path";
import pino from "pino";
import qrcode from "qrcode-terminal";
import { fileURLToPath } from "url";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);

const AUTH_DIR = path.join(__dirname, "auth_info");
const VIDEOS_DIR = path.resolve(__dirname, "..", "videos");
const BRAIN_SCRIPT = path.join(__dirname, "coach_brain.py");
const SYNC_SCRIPT = path.join(__dirname, "sync_auth_db.py");
const WIN_PYTHON = "C:\\sisgym\\venv\\Scripts\\python.exe";
const PYTHON_EXE = fs.existsSync(WIN_PYTHON) ? WIN_PYTHON : "python3";
const BOT_SIGNATURE = "🏋️ *Coach IA:*";

fs.mkdirSync(VIDEOS_DIR, { recursive: true });
fs.mkdirSync(AUTH_DIR, { recursive: true });

let currentQR = "";
let connectionStatus = "starting";
let syncTimeout = null;

function syncAuthWithSupabase(action) {
  try {
    spawnSync(PYTHON_EXE, [SYNC_SCRIPT, action, AUTH_DIR], {
      cwd: __dirname,
      stdio: "inherit",
    });
  } catch (err) {
    console.error(`[syncAuthWithSupabase:${action}] Error:`, err.message);
  }
}

function schedulePushAuth() {
  if (syncTimeout) clearTimeout(syncTimeout);
  syncTimeout = setTimeout(() => {
    spawn(PYTHON_EXE, [SYNC_SCRIPT, "push", AUTH_DIR], {
      cwd: __dirname,
      stdio: "inherit",
    });
  }, 2500);
}

// Servidor HTTP para Render Free (healthcheck + visor web del Código QR)
const PORT = process.env.PORT || 10000;
const server = http.createServer((req, res) => {
  if (req.url === "/health") {
    res.writeHead(200, { "Content-Type": "application/json" });
    res.end(JSON.stringify({ status: "ok", whatsapp: connectionStatus }));
    return;
  }
  res.writeHead(200, { "Content-Type": "text/html; charset=utf-8" });
  if (connectionStatus === "open") {
    res.end(`<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>Coach IA WhatsApp</title>
<style>body{font-family:system-ui,sans-serif;background:#0f172a;color:#f8fafc;display:flex;align-items:center;justify-content:center;height:100vh;margin:0}
.card{background:#1e293b;padding:32px;border-radius:16px;max-width:460px;text-align:center;box-shadow:0 10px 25px rgba(0,0,0,.4)}
.badge{display:inline-block;background:#16a34a;color:#fff;padding:8px 16px;border-radius:999px;font-weight:700;margin-bottom:16px}</style></head>
<body><div class="card"><div class="badge">✅ CONECTADO 24/7</div>
<h2>Agente Consultor de Hipertrofia</h2>
<p>Tu sesión de WhatsApp está activa y respaldada en Supabase.</p>
<p style="color:#94a3b8;font-size:14px">Escribí en tu grupo <b>Coach IA</b> o empezá un mensaje con <b>/coach</b>.</p>
</div></body></html>`);
  } else if (currentQR) {
    const encodedQR = encodeURIComponent(currentQR);
    res.end(`<!DOCTYPE html>
<html><head><meta charset="utf-8"><meta http-equiv="refresh" content="8"><title>Vincular WhatsApp · Coach IA</title>
<style>body{font-family:system-ui,sans-serif;background:#0f172a;color:#f8fafc;display:flex;align-items:center;justify-content:center;height:100vh;margin:0}
.card{background:#1e293b;padding:32px;border-radius:16px;max-width:460px;text-align:center;box-shadow:0 10px 25px rgba(0,0,0,.4)}
img{background:#fff;padding:16px;border-radius:12px;margin:16px 0}</style></head>
<body><div class="card">
<h2>📱 Escaneá este QR con tu WhatsApp</h2>
<p style="color:#94a3b8;font-size:14px">WhatsApp → Dispositivos vinculados → Vincular un dispositivo</p>
<img src="https://api.qrserver.com/v1/create-qr-code/?size=260x260&data=${encodedQR}" width="260" height="260" alt="QR WhatsApp" />
<p style="color:#64748b;font-size:12px">Esta página se actualiza sola cada 8 segundos.</p>
</div></body></html>`);
  } else {
    res.end(`<!DOCTYPE html>
<html><head><meta charset="utf-8"><meta http-equiv="refresh" content="4"><title>Iniciando Coach IA...</title>
<style>body{font-family:system-ui,sans-serif;background:#0f172a;color:#f8fafc;display:flex;align-items:center;justify-content:center;height:100vh;margin:0}</style></head>
<body><h3>⏳ Iniciando conexión con WhatsApp (${connectionStatus})...</h3></body></html>`);
  }
});

server.listen(PORT, "0.0.0.0", () => {
  console.log(`🌐 Visor web / Healthcheck activo en http://localhost:${PORT}`);
});

function runCoachBrain({ chatId, text, mediaPath = "", mediaType = "" }) {
  return new Promise((resolve) => {
    const args = [
      BRAIN_SCRIPT,
      "--chat-id",
      chatId,
      "--text",
      text || "",
      "--media-path",
      mediaPath,
      "--media-type",
      mediaType,
    ];
    const proc = spawn(PYTHON_EXE, args, {
      cwd: path.resolve(__dirname, ".."),
      windowsHide: true,
    });
    let stdout = "";
    let stderr = "";
    proc.stdout.on("data", (chunk) => {
      stdout += chunk.toString("utf-8");
    });
    proc.stderr.on("data", (chunk) => {
      stderr += chunk.toString("utf-8");
    });
    proc.on("close", (code) => {
      if (code !== 0 && !stdout.trim()) {
        resolve(`⚠️ Error interno del motor Python: ${stderr.slice(0, 300)}`);
      } else {
        resolve(stdout.trim() || "✅ Listo.");
      }
    });
  });
}

function unwrapMessage(message) {
  if (!message) return null;
  if (message.ephemeralMessage?.message) return unwrapMessage(message.ephemeralMessage.message);
  if (message.viewOnceMessage?.message) return unwrapMessage(message.viewOnceMessage.message);
  if (message.viewOnceMessageV2?.message) return unwrapMessage(message.viewOnceMessageV2.message);
  return message;
}

function extractText(msgContent) {
  if (!msgContent) return "";
  return (
    msgContent.conversation ||
    msgContent.extendedTextMessage?.text ||
    msgContent.videoMessage?.caption ||
    msgContent.imageMessage?.caption ||
    msgContent.documentMessage?.caption ||
    ""
  ).trim();
}

// Restaurar sesión desde Supabase antes de arrancar
syncAuthWithSupabase("pull");

async function startBot() {
  const { state, saveCreds } = await useMultiFileAuthState(AUTH_DIR);
  const { version } = await fetchLatestBaileysVersion();

  const sock = makeWASocket({
    version,
    auth: state,
    logger: pino({ level: "silent" }),
    printQRInTerminal: false,
    browser: ["Coach Hipertrofia IA", "Chrome", "1.0.0"],
  });

  sock.ev.on("creds.update", async () => {
    await saveCreds();
    schedulePushAuth();
  });

  sock.ev.on("connection.update", (update) => {
    const { connection, lastDisconnect, qr } = update;
    if (qr) {
      currentQR = qr;
      connectionStatus = "awaiting_qr";
      console.log("\n========================================================");
      console.log(`📱 ESCANEÁ EL QR EN LA TERMINAL O ABRÍ http://localhost:${PORT}`);
      console.log("========================================================\n");
      qrcode.generate(qr, { small: true });
    }
    if (connection === "open") {
      currentQR = "";
      connectionStatus = "open";
      schedulePushAuth();
      console.log("\n✅ CONECTADO A WHATSAPP Y SESIÓN GUARDADA EN SUPABASE.");
    }
    if (connection === "close") {
      const statusCode = lastDisconnect?.error?.output?.statusCode;
      const shouldReconnect = statusCode !== DisconnectReason.loggedOut;
      connectionStatus = "closed";
      console.log("⚠️ Conexión cerrada. Reconectando:", shouldReconnect);
      if (shouldReconnect) {
        setTimeout(startBot, 3000);
      } else {
        console.log("❌ Sesión cerrada desde el celular. Limpiando credenciales en Supabase...");
        syncAuthWithSupabase("clear");
        setTimeout(startBot, 3000);
      }
    }
  });

  const groupSubjectCache = new Map();

  sock.ev.on("messages.upsert", async ({ messages, type }) => {
    if (type !== "notify") return;

    for (const msg of messages) {
      try {
        const remoteJid = msg.key.remoteJid;
        if (!remoteJid || remoteJid === "status@broadcast" || remoteJid.endsWith("@newsletter")) {
          continue;
        }

        const content = unwrapMessage(msg.message);
        if (!content) continue;

        let rawText = extractText(content);
        if (rawText.startsWith(BOT_SIGNATURE)) {
          continue;
        }

        const isGroup = remoteJid.endsWith("@g.us");
        const myNumber = sock.user?.id?.split(":")[0];
        const myLid = sock.user?.lid?.split(":")[0];
        const isSelfChat =
          (myNumber && remoteJid.startsWith(myNumber)) ||
          (myLid && remoteJid.startsWith(myLid));

        let isDedicatedCoachGroup = false;
        if (isGroup) {
          let subject = groupSubjectCache.get(remoteJid);
          if (!subject) {
            try {
              const meta = await sock.groupMetadata(remoteJid);
              subject = meta?.subject || "";
              groupSubjectCache.set(remoteJid, subject);
            } catch {
              subject = "";
            }
          }
          if (/coach|entrenador|sisgym|hipertrofia/i.test(subject)) {
            isDedicatedCoachGroup = true;
          }
        }

        const hasPrefix = /^(\/coach|!coach)\b/i.test(rawText);
        if (!isDedicatedCoachGroup && !isSelfChat && !(msg.key.fromMe && hasPrefix)) {
          continue;
        }

        if (hasPrefix) {
          rawText = rawText.replace(/^(\/coach|!coach)\s*/i, "").trim();
        }

        let mediaPath = "";
        let mediaType = "";

        if (content.videoMessage) {
          mediaType = "video";
          const buffer = await downloadMediaMessage(msg, "buffer", {});
          mediaPath = path.join(VIDEOS_DIR, `wsp_video_${Date.now()}.mp4`);
          fs.writeFileSync(mediaPath, buffer);
        } else if (content.audioMessage) {
          mediaType = "audio";
          const buffer = await downloadMediaMessage(msg, "buffer", {});
          mediaPath = path.join(VIDEOS_DIR, `wsp_audio_${Date.now()}.ogg`);
          fs.writeFileSync(mediaPath, buffer);
        } else if (content.imageMessage) {
          mediaType = "image";
          const buffer = await downloadMediaMessage(msg, "buffer", {});
          mediaPath = path.join(VIDEOS_DIR, `wsp_image_${Date.now()}.jpg`);
          fs.writeFileSync(mediaPath, buffer);
        }

        if (!rawText && !mediaPath) continue;

        await sock.sendPresenceUpdate("composing", remoteJid);

        const reply = await runCoachBrain({
          chatId: remoteJid,
          text: rawText,
          mediaPath,
          mediaType,
        });

        await sock.sendMessage(
          remoteJid,
          { text: `${BOT_SIGNATURE}\n${reply}` },
          { quoted: msg }
        );
      } catch (err) {
        console.error("Error procesando mensaje:", err);
      }
    }
  });
}

startBot();

import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import makeWASocket, {
  Browsers,
  DisconnectReason,
  fetchLatestBaileysVersion,
  useMultiFileAuthState
} from '@whiskeysockets/baileys';
import pino from 'pino';
import QRCode from 'qrcode';
import qrcodeTerminal from 'qrcode-terminal';
import {
  autoSetupChannels,
  loadChannelState,
  publishToWhatsAppChannel
} from './channels.mjs';
import {
  getHealthPayload,
  initLogDb,
  logLine,
  sendCentralHeartbeat,
  writeCentralManifest
} from './telemetry.mjs';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const ROOT_DIR = path.resolve(__dirname, '..');

function loadDotEnv(envFilePath) {
  if (!fs.existsSync(envFilePath)) {
    return;
  }
  const lines = fs.readFileSync(envFilePath, 'utf-8').split(/\r?\n/);
  for (const rawLine of lines) {
    const line = rawLine.trim();
    if (!line || line.startsWith('#') || !line.includes('=')) {
      continue;
    }
    const idx = line.indexOf('=');
    const key = line.slice(0, idx).trim();
    const val = line.slice(idx + 1).trim();
    if (key && !(key in process.env)) {
      process.env[key] = val;
    }
  }
}

loadDotEnv(path.join(ROOT_DIR, '.env'));

const parseBool = (val, fallback = true) => {
  const s = String(val ?? '').trim().toLowerCase();
  if (!s) return fallback;
  return ['1', 'true', 'yes', 'sim', 'on'].includes(s);
};

const cfg = {
  rootDir: ROOT_DIR,
  bridgeDir: __dirname,
  avatarsDir: path.join(ROOT_DIR, 'assets', 'channel_avatars'),
  authDir: path.resolve(
    process.env.WHATSAPP_AUTH_DIR || path.join(__dirname, 'auth_info')
  ),
  stateFile: path.resolve(
    process.env.WHATSAPP_STATE_FILE || path.join(ROOT_DIR, 'data', 'whatsapp_channels.json')
  ),
  host: (process.env.WHATSAPP_BRIDGE_HOST || '127.0.0.1').trim() || '127.0.0.1',
  port: parseInt(process.env.WHATSAPP_BRIDGE_PORT || '8101', 10) || 8101,
  bridgeSecret: (process.env.WHATSAPP_BRIDGE_SECRET || '').trim(),
  channelMode: (process.env.WHATSAPP_CHANNEL_MODE || 'single_channel').trim().toLowerCase(),
  autoSetup: parseBool(process.env.WHATSAPP_AUTO_SETUP, true),
  pairingPhone: (process.env.WHATSAPP_PAIRING_PHONE || '').replace(/\D+/g, ''),
  createDelayMs: Math.max(2500, parseInt(process.env.WHATSAPP_CREATE_DELAY_MS || '4500', 10) || 4500),
  appName: (process.env.WHATSAPP_APP_NAME || 'offerflow-whatsapp').trim(),
  appVersion: (process.env.APP_VERSION || '2.3.2').trim(),
  appRuntime: (process.env.APP_RUNTIME || 'local').trim(),
  appServiceName: (process.env.WHATSAPP_SERVICE_NAME || 'offerflow-whatsapp').trim(),
  appOwnerUser: (process.env.APP_OWNER_USER || '').trim(),
  appEnvironment: (process.env.APP_ENVIRONMENT || 'producao').trim(),
  appProtected: parseBool(process.env.APP_PROTECTED, true),
  healthUrl: (process.env.WHATSAPP_HEALTH_URL || '').trim(),
  logDbPath: (process.env.WHATSAPP_LOG_DB_PATH || '').trim(),
  manifestPath: (process.env.WHATSAPP_CENTRAL_MANIFEST_PATH || '').trim(),
  centralApiUrl: (process.env.CENTRAL_API_URL || '').trim(),
  centralAppToken: (process.env.WHATSAPP_CENTRAL_APP_TOKEN || process.env.CENTRAL_APP_TOKEN || '').trim()
};

initLogDb(cfg.logDbPath);

let sock = null;
let connectionState = 'starting';
let currentQrRaw = '';
let currentQrPngBase64 = '';
let currentPairingCode = '';
let autoSetupRunning = false;
let lastSetupSummary = null;
let reconnectAttempt = 0;
let pairingRequestedInSession = false;
const pendingAckWaiters = new Map();

function waitForMessageAck(msgId, timeoutMs = 8000) {
  return new Promise((resolve) => {
    const timer = setTimeout(() => {
      pendingAckWaiters.delete(msgId);
      resolve(null);
    }, timeoutMs);
    pendingAckWaiters.set(msgId, (attrs) => {
      clearTimeout(timer);
      pendingAckWaiters.delete(msgId);
      resolve(attrs);
    });
  });
}

async function runAutoSetupSafe(force = false) {
  if (!sock || connectionState !== 'open') {
    return { ok: false, error: 'WhatsApp ainda não está conectado.' };
  }
  if (autoSetupRunning) {
    return { ok: false, error: 'Auto-configuração já está em execução.' };
  }
  autoSetupRunning = true;
  try {
    const result = await autoSetupChannels(sock, cfg, { force });
    lastSetupSummary = {
      ...result.summary,
      finished_at: new Date().toISOString()
    };
    return { ok: true, summary: lastSetupSummary, channels: result.channels };
  } catch (err) {
    logLine('ERROR', 'whatsapp.bridge', `Erro na auto-configuração: ${err.message}`);
    return { ok: false, error: err.message };
  } finally {
    autoSetupRunning = false;
  }
}

async function startWhatsAppSocket() {
  fs.mkdirSync(cfg.authDir, { recursive: true });
  const { state, saveCreds } = await useMultiFileAuthState(cfg.authDir);
  let version;
  try {
    const latest = await fetchLatestBaileysVersion();
    version = latest.version;
  } catch {
    version = undefined;
  }

  pairingRequestedInSession = false;
  const waLogger = pino({ level: 'silent' });
  sock = makeWASocket({
    version,
    auth: state,
    logger: waLogger,
    browser: Browsers.ubuntu('OfferFlow'),
    syncFullHistory: false,
    markOnlineOnConnect: false
  });

  sock.ev.on('creds.update', saveCreds);

  sock.ws.on('CB:ack,class:message', (node) => {
    const attrs = node?.attrs || {};
    const id = attrs.id;
    if (attrs.error) {
      logLine(
        'WARNING',
        'whatsapp.ack',
        `ACK com erro do WhatsApp (id=${id || '?'}, from=${attrs.from || '?'}, error=${attrs.error}).`
      );
    }
    if (id && pendingAckWaiters.has(id)) {
      const resolver = pendingAckWaiters.get(id);
      if (resolver) resolver(attrs);
    }
  });

  sock.ev.on('connection.update', async (update) => {
    const { connection, lastDisconnect, qr } = update;

    if (qr) {
      connectionState = 'awaiting_auth';
      currentQrRaw = qr;
      try {
        const dataUrl = await QRCode.toDataURL(qr, { width: 420, margin: 2 });
        currentQrPngBase64 = dataUrl.replace(/^data:image\/png;base64,/, '');
      } catch {
        currentQrPngBase64 = '';
      }
      logLine('INFO', 'whatsapp.bridge', 'QR Code gerado! Escaneie pelo WhatsApp ou use /whatsapp no Telegram.');
      qrcodeTerminal.generate(qr, { small: true });

      if (cfg.pairingPhone && !pairingRequestedInSession && !state.creds.registered) {
        pairingRequestedInSession = true;
        try {
          const code = await sock.requestPairingCode(cfg.pairingPhone);
          currentPairingCode = code;
          logLine('INFO', 'whatsapp.bridge', `Código de pareamento WhatsApp gerado para o número configurado: ${code}`);
        } catch (pairErr) {
          logLine('WARNING', 'whatsapp.bridge', `Não foi possível gerar Pairing Code automático: ${pairErr.message}`);
        }
      }
    }

    if (connection === 'open') {
      connectionState = 'open';
      reconnectAttempt = 0;
      currentQrRaw = '';
      currentQrPngBase64 = '';
      currentPairingCode = '';
      logLine('INFO', 'whatsapp.bridge', 'WhatsApp conectado com sucesso! Iniciando verificação automática de canais...');
      if (cfg.autoSetup) {
        setTimeout(() => {
          runAutoSetupSafe(false).catch(() => {});
        }, 3000);
      }
    } else if (connection === 'close') {
      const statusCode = lastDisconnect?.error?.output?.statusCode;
      const loggedOut = statusCode === DisconnectReason.loggedOut;
      connectionState = loggedOut ? 'logged_out' : 'reconnecting';
      logLine(
        'WARNING',
        'whatsapp.bridge',
        `Conexão WhatsApp encerrada (status=${statusCode || 'unknown'}, loggedOut=${loggedOut}).`
      );
      if (!loggedOut) {
        reconnectAttempt += 1;
        const waitMs = Math.min(30000, 3000 * reconnectAttempt);
        setTimeout(() => {
          startWhatsAppSocket().catch((err) => {
            logLine('ERROR', 'whatsapp.bridge', `Falha ao reconectar socket WhatsApp: ${err.message}`);
          });
        }, waitMs);
      }
    }
  });
}

function readJsonBody(req) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    let total = 0;
    req.on('data', (chunk) => {
      total += chunk.length;
      if (total > 2 * 1024 * 1024) {
        reject(new Error('Payload excede o limite permitido.'));
        req.destroy();
        return;
      }
      chunks.push(chunk);
    });
    req.on('end', () => {
      if (chunks.length === 0) {
        resolve({});
        return;
      }
      try {
        resolve(JSON.parse(Buffer.concat(chunks).toString('utf-8')));
      } catch {
        reject(new Error('JSON inválido.'));
      }
    });
    req.on('error', reject);
  });
}

function sendJson(res, statusCode, data) {
  const body = Buffer.from(JSON.stringify(data), 'utf-8');
  res.writeHead(statusCode, {
    'Content-Type': 'application/json; charset=utf-8',
    'Content-Length': body.length
  });
  res.end(body);
}

function isAuthorized(req) {
  if (!cfg.bridgeSecret) {
    return true;
  }
  const provided = String(req.headers['x-bridge-token'] || '').trim();
  return provided === cfg.bridgeSecret;
}

const server = http.createServer(async (req, res) => {
  const urlObj = new URL(req.url || '/', `http://${cfg.host}:${cfg.port}`);
  const pathname = urlObj.pathname;

  if (req.method === 'GET' && pathname === '/health') {
    const stateObj = loadChannelState(cfg.stateFile);
    const configuredCount = Object.values(stateObj.channels || {}).filter((c) => c && c.jid).length;
    sendJson(
      res,
      200,
      getHealthPayload(cfg, {
        whatsapp_connected: connectionState === 'open',
        whatsapp_state: connectionState,
        channels_configured: configuredCount
      })
    );
    return;
  }

  if (!isAuthorized(req)) {
    sendJson(res, 401, { ok: false, error: 'Unauthorized' });
    return;
  }

  try {
    if (req.method === 'GET' && pathname === '/status') {
      const stateObj = loadChannelState(cfg.stateFile);
      sendJson(res, 200, {
        ok: true,
        connected: connectionState === 'open',
        state: connectionState,
        user_name: sock?.user?.name || '',
        has_qr: Boolean(currentQrPngBase64),
        qr_png_base64: currentQrPngBase64,
        pairing_code: currentPairingCode,
        mode: cfg.channelMode,
        auto_setup: cfg.autoSetup,
        auto_setup_running: autoSetupRunning,
        last_setup_summary: lastSetupSummary,
        channels: stateObj.channels || {}
      });
      return;
    }

    if (req.method === 'POST' && pathname === '/pair') {
      const body = await readJsonBody(req);
      const phone = String(body.phone || '').replace(/\D+/g, '');
      if (phone.length < 10 || phone.length > 15) {
        sendJson(res, 400, { ok: false, error: 'Informe o número com DDI+DDD (ex: 5511999999999).' });
        return;
      }
      if (!sock) {
        sendJson(res, 503, { ok: false, error: 'Socket WhatsApp ainda inicializando.' });
        return;
      }
      if (connectionState === 'open') {
        sendJson(res, 200, { ok: true, already_connected: true });
        return;
      }
      const code = await sock.requestPairingCode(phone);
      currentPairingCode = code;
      sendJson(res, 200, { ok: true, pairing_code: code });
      return;
    }

    if (req.method === 'POST' && pathname === '/channels/auto-setup') {
      const body = await readJsonBody(req);
      const result = await runAutoSetupSafe(Boolean(body.force));
      sendJson(res, result.ok ? 200 : 409, result);
      return;
    }

    if (req.method === 'POST' && (pathname === '/publish' || pathname === '/publish-text')) {
      if (!sock || connectionState !== 'open') {
        sendJson(res, 503, { ok: false, error: 'WhatsApp desconectado.' });
        return;
      }
      const body = await readJsonBody(req);
      const result = await publishToWhatsAppChannel(
        sock,
        cfg,
        {
          category_key: body.category_key || 'hub',
          text: body.text || '',
          image_url: pathname === '/publish-text' ? '' : (body.image_url || '')
        },
        waitForMessageAck
      );
      sendJson(res, result.ok ? 200 : 400, result);
      return;
    }

    sendJson(res, 404, { ok: false, error: 'Not found' });
  } catch (err) {
    logLine('ERROR', 'whatsapp.http', `Erro na rota ${pathname}: ${err.message}`);
    sendJson(res, 500, { ok: false, error: err.message });
  }
});

server.listen(cfg.port, cfg.host, () => {
  logLine(
    'INFO',
    'whatsapp.bridge',
    `OfferFlow WhatsApp Bridge v${cfg.appVersion} ativo em http://${cfg.host}:${cfg.port} (modo=${cfg.channelMode}, auto_setup=${cfg.autoSetup}).`
  );
  writeCentralManifest(cfg);
  setInterval(() => {
    sendCentralHeartbeat(cfg).catch(() => {});
  }, 60000);
  startWhatsAppSocket().catch((err) => {
    logLine('ERROR', 'whatsapp.bridge', `Falha inicial ao conectar WhatsApp: ${err.message}`);
  });
});

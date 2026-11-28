import fs from 'node:fs';
import path from 'node:path';

let DatabaseSync = null;
try {
  const sqliteMod = await import('node:sqlite');
  DatabaseSync = sqliteMod.DatabaseSync;
} catch {
  DatabaseSync = null;
}

const startedAt = Date.now();
let logDb = null;
let logDbPath = '';

export function initLogDb(targetPath) {
  if (!targetPath || !DatabaseSync) {
    return;
  }
  try {
    const dir = path.dirname(targetPath);
    fs.mkdirSync(dir, { recursive: true });
    logDb = new DatabaseSync(targetPath);
    logDb.exec('PRAGMA journal_mode=WAL;');
    logDb.exec(`
      CREATE TABLE IF NOT EXISTS logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        timestamp TEXT NOT NULL,
        level TEXT NOT NULL,
        source TEXT NOT NULL,
        message TEXT NOT NULL,
        raw_line TEXT NOT NULL
      );
      CREATE INDEX IF NOT EXISTS idx_logs_timestamp ON logs(timestamp);
    `);
    logDbPath = targetPath;
  } catch {
    logDb = null;
  }
}

export function logLine(level, source, message) {
  const ts = new Date().toISOString();
  const lvl = String(level || 'INFO').toUpperCase();
  const src = String(source || 'whatsapp.bridge');
  const msg = String(message || '');
  const raw = `[${ts}] [${lvl}] [${src}] ${msg}`;
  if (lvl === 'ERROR' || lvl === 'CRITICAL') {
    console.error(raw);
  } else {
    console.log(raw);
  }
  if (logDb) {
    try {
      const stmt = logDb.prepare(
        'INSERT INTO logs (timestamp, level, source, message, raw_line) VALUES (?, ?, ?, ?, ?)'
      );
      stmt.run(ts, lvl, src, msg, raw);
    } catch {
    }
  }
}

export function getHealthPayload(cfg, extra = {}) {
  return {
    status: 'ok',
    app_name: cfg.appName,
    version: cfg.appVersion,
    environment: cfg.appEnvironment,
    uptime_sec: Math.floor((Date.now() - startedAt) / 1000),
    timestamp: new Date().toISOString(),
    ...extra
  };
}

export function writeCentralManifest(cfg) {
  if (!cfg.manifestPath) {
    return null;
  }
  const manifest = {
    schema_version: '2.0',
    app_name: cfg.appName,
    version: cfg.appVersion,
    runtime: cfg.appRuntime,
    service_name: cfg.appServiceName,
    owner_user: cfg.appOwnerUser,
    port: cfg.port,
    health_url: cfg.healthUrl || `http://127.0.0.1:${cfg.port}/health`,
    environment: cfg.appEnvironment,
    logs_db_path: logDbPath || cfg.logDbPath || '',
    protected: cfg.appProtected,
    pid: process.pid,
    updated_at: new Date().toISOString(),
    sbom_files: [path.resolve(cfg.bridgeDir, 'package.json')],
    sensitive_paths: [path.resolve(cfg.rootDir, '.env')],
    expected_outbound_hosts: ['web.whatsapp.com', 'mmg.whatsapp.net']
  };
  try {
    const dir = path.dirname(cfg.manifestPath);
    fs.mkdirSync(dir, { recursive: true });
    const tmpPath = path.join(dir, `.central-app-${process.pid}-${Date.now()}.tmp`);
    fs.writeFileSync(tmpPath, JSON.stringify(manifest, null, 2), 'utf-8');
    fs.renameSync(tmpPath, cfg.manifestPath);
    return cfg.manifestPath;
  } catch (err) {
    logLine('WARNING', 'whatsapp.telemetry', `Falha ao gravar manifesto: ${err.message}`);
    return null;
  }
}

export async function sendCentralHeartbeat(cfg) {
  writeCentralManifest(cfg);
  if (!cfg.centralApiUrl || !cfg.centralAppToken) {
    return false;
  }
  try {
    const resp = await fetch(`${cfg.centralApiUrl.replace(/\/+$/, '')}/api/v1/sdk/heartbeat`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'X-App-Token': cfg.centralAppToken
      },
      body: JSON.stringify({ version: cfg.appVersion, status: 'ok' }),
      signal: AbortSignal.timeout(5000)
    });
    return resp.ok;
  } catch {
    return false;
  }
}

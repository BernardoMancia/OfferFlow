import crypto from 'node:crypto';
import fs from 'node:fs';
import https from 'node:https';
import path from 'node:path';
import {
  WAProto,
  encodeNewsletterMessage,
  generateMessageIDV2
} from '@whiskeysockets/baileys';
import { executeWMexQuery } from '@whiskeysockets/baileys/lib/Socket/mex.js';
import sharp from 'sharp';
import { logLine } from './telemetry.mjs';

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

function normalizeText(value) {
  return String(value || '')
    .normalize('NFKD')
    .replace(/[\u0300-\u036f]/g, '')
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, ' ')
    .trim();
}

function buildInviteUrl(inviteCode) {
  const clean = String(inviteCode || '').trim();
  if (!clean) {
    return '';
  }
  if (clean.startsWith('http://') || clean.startsWith('https://')) {
    return clean;
  }
  return `https://whatsapp.com/channel/${clean}`;
}

export function loadCatalog(bridgeDir) {
  const p = path.join(bridgeDir, 'catalog.json');
  return JSON.parse(fs.readFileSync(p, 'utf-8'));
}

export function loadChannelState(stateFile) {
  if (!fs.existsSync(stateFile)) {
    return { channels: {}, updated_at: null };
  }
  try {
    const parsed = JSON.parse(fs.readFileSync(stateFile, 'utf-8'));
    if (parsed && typeof parsed === 'object' && parsed.channels) {
      return parsed;
    }
  } catch {
  }
  return { channels: {}, updated_at: null };
}

export function saveChannelState(stateFile, state) {
  fs.mkdirSync(path.dirname(stateFile), { recursive: true });
  state.updated_at = new Date().toISOString();
  const tmp = `${stateFile}.tmp`;
  fs.writeFileSync(tmp, JSON.stringify(state, null, 2), 'utf-8');
  fs.renameSync(tmp, stateFile);
}

async function discoverSubscribedNewsletters(sock) {
  const discovered = [];
  try {
    const res = await executeWMexQuery(
      {},
      '6388546374527196',
      'xwa2_newsletter_subscribed',
      sock.query,
      sock.generateMessageTag
    );
    const items = Array.isArray(res) ? res : [];
    for (const item of items) {
      const id = item?.id;
      const meta = item?.thread_metadata || {};
      const viewer = item?.viewer_metadata || {};
      const role = String(viewer?.role || '').toUpperCase();
      if (!id || !String(id).endsWith('@newsletter')) {
        continue;
      }
      if (role && !['OWNER', 'ADMIN'].includes(role)) {
        continue;
      }
      discovered.push({
        jid: id,
        name: meta?.name?.text || item?.name || '',
        description: meta?.description?.text || item?.description || '',
        invite: meta?.invite || item?.invite || ''
      });
    }
  } catch (err) {
    logLine('INFO', 'whatsapp.channels', `Descoberta MEX opcional indisponível (${err.message}); usando estado persistido.`);
  }
  return discovered;
}

function matchSpecToDiscovered(spec, discoveredList) {
  const normTargetTitle = normalizeText(spec.title);
  const normShort = normalizeText(spec.short_name);
  for (const item of discoveredList) {
    const normName = normalizeText(item.name);
    if (!normName) {
      continue;
    }
    if (normName === normTargetTitle || (normShort && normName.includes(normShort) && normName.includes('offerflow'))) {
      return item;
    }
  }
  return null;
}

function extractInviteFromMetadata(meta) {
  if (!meta || typeof meta !== 'object') {
    return '';
  }
  const code =
    meta.invite ||
    meta.thread_metadata?.invite ||
    meta.result?.thread_metadata?.invite ||
    '';
  return buildInviteUrl(code);
}

function formatHubDirectoryWhatsApp(catalogChannels, stateChannels, channelMode) {
  if (channelMode === 'single_channel') {
    return [
      '⚡ *BEM-VINDO AO CANAL OFFERFLOW • OFERTAS ML*',
      '━━━━━━━━━━━━━━━━━━━━',
      '',
      'Aqui você recebe *todas as melhores ofertas, cupons e quedas reais de preço do Mercado Livre* em um só lugar — Tech, Games, Casa, Ferramentas, Moda, Beleza, Pet & Bebês:',
      '',
      '✅ *Apenas produtos Novos ou Recondicionados*',
      '🏅 *Apenas vendedores reputação Verde ou Amarela*',
      '',
      '🔔 _Ative o sininho no topo deste canal para receber as quedas de preço e bugs na hora!_'
    ].join('\n');
  }

  const lines = [
    '⚡ *BEM-VINDO À COMUNIDADE OFFERFLOW*',
    '━━━━━━━━━━━━━━━━━━━━',
    '',
    'Aqui você encontra os *melhores achados, cupons e quedas reais de preço* com curadoria rigorosa *100% Mercado Livre*:',
    '',
    '✅ *Apenas produtos Novos ou Recondicionados*',
    '🏅 *Apenas vendedores reputação Verde ou Amarela*',
    '',
    '👇 *Siga abaixo os canais das categorias que você mais gosta:*',
    ''
  ];

  let linkedCount = 0;
  for (const spec of catalogChannels) {
    if (spec.key === 'hub') {
      continue;
    }
    const entry = stateChannels[spec.key];
    if (entry && entry.invite_url) {
      lines.push(`${spec.emoji} *${spec.short_name}*`);
      lines.push(`👉 ${entry.invite_url}`);
      lines.push('');
      linkedCount += 1;
    }
  }

  if (linkedCount === 0) {
    lines.push('🔔 _Ative o sininho neste canal para receber as melhores ofertas em tempo real!_');
  } else {
    lines.push('🔔 _Ative as notificações nos canais escolhidos para não perder nenhuma oferta relâmpago!_');
  }
  return lines.join('\n').trim();
}

function formatCategoryWelcomeWhatsApp(spec, hubInviteUrl) {
  const lines = [
    `${spec.emoji} *${spec.title}*`,
    '━━━━━━━━━━━━━━━━━━━━',
    '',
    spec.description,
    '',
    '✅ Apenas produtos Novos/Recondicionados e vendedores reputação Verde ou Amarela.',
    '🔔 _Ative o sininho no topo do canal para receber as quedas de preço na hora!_'
  ];
  if (hubInviteUrl) {
    lines.push('');
    lines.push(`⚡ *Comunidade Central OfferFlow:*\n${hubInviteUrl}`);
  }
  return lines.join('\n');
}

export async function autoSetupChannels(sock, cfg, options = {}) {
  const force = Boolean(options.force);
  const catalog = loadCatalog(cfg.bridgeDir);
  const state = loadChannelState(cfg.stateFile);

  const targetSpecs =
    cfg.channelMode === 'single_channel'
      ? catalog.channels
          .filter((c) => c.key === 'hub')
          .map((c) => ({
            ...c,
            title: c.single_channel_title || c.title,
            description: c.single_channel_description || c.description
          }))
      : catalog.channels;

  logLine(
    'INFO',
    'whatsapp.channels',
    `Iniciando auto-configuração de canais WhatsApp (modo=${cfg.channelMode}, total=${targetSpecs.length}, force=${force})...`
  );

  const remoteDiscovered = await discoverSubscribedNewsletters(sock);
  if (remoteDiscovered.length > 0) {
    logLine('INFO', 'whatsapp.channels', `${remoteDiscovered.length} canal(is) próprio(s) detectado(s) na conta WhatsApp.`);
  }

  const summary = {
    mode: cfg.channelMode,
    created: [],
    updated: [],
    skipped: [],
    errors: []
  };

  let createdAny = false;

  for (const spec of targetSpecs) {
    const existing = state.channels[spec.key] || {};
    let jid = existing.jid || '';
    let inviteUrl = existing.invite_url || '';
    let isNewlyCreated = false;

    try {
      if (jid) {
        try {
          const meta = await sock.newsletterMetadata('jid', jid);
          if (!meta || !meta.id) {
            jid = '';
          } else {
            const freshInvite = extractInviteFromMetadata(meta);
            if (freshInvite) {
              inviteUrl = freshInvite;
            }
          }
        } catch {
        }
      }

      if (!jid && remoteDiscovered.length > 0) {
        const matched = matchSpecToDiscovered(spec, remoteDiscovered);
        if (matched) {
          jid = matched.jid;
          inviteUrl = buildInviteUrl(matched.invite) || inviteUrl;
          logLine('INFO', 'whatsapp.channels', `Canal existente mapeado automaticamente: [${spec.key}] -> ${jid}`);
        }
      }

      if (!jid) {
        logLine('INFO', 'whatsapp.channels', `Criando canal WhatsApp [${spec.key}]: ${spec.title}`);
        const created = await sock.newsletterCreate(spec.title, spec.description);
        jid = created?.id || '';
        inviteUrl = buildInviteUrl(created?.invite) || inviteUrl;
        if (!jid) {
          throw new Error('newsletterCreate não retornou JID do canal.');
        }
        isNewlyCreated = true;
        createdAny = true;
        summary.created.push(spec.key);
        await sleep(2500);
      } else if (force || existing.title !== spec.title || existing.description !== spec.description) {
        try {
          await sock.newsletterUpdateName(jid, spec.title);
        } catch (nameErr) {
          logLine('WARNING', 'whatsapp.channels', `Aviso ao atualizar nome de [${spec.key}]: ${nameErr.message}`);
        }
        try {
          await sock.newsletterUpdateDescription(jid, spec.description);
        } catch (descErr) {
          logLine('WARNING', 'whatsapp.channels', `Aviso ao atualizar descrição de [${spec.key}]: ${descErr.message}`);
        }
        summary.updated.push(spec.key);
      } else {
        summary.skipped.push(spec.key);
      }

      if (!inviteUrl) {
        try {
          const meta = await sock.newsletterMetadata('jid', jid);
          inviteUrl = extractInviteFromMetadata(meta) || inviteUrl;
        } catch {
        }
      }

      let photoApplied = Boolean(existing.photo_applied);
      if (force || isNewlyCreated || !photoApplied) {
        const avatarPath = path.resolve(cfg.avatarsDir, spec.avatar_file);
        if (fs.existsSync(avatarPath)) {
          try {
            const imgBuf = fs.readFileSync(avatarPath);
            await sock.newsletterUpdatePicture(jid, imgBuf);
            photoApplied = true;
            logLine('INFO', 'whatsapp.channels', `Foto 3D aplicada no canal WhatsApp [${spec.key}].`);
            await sleep(1200);
          } catch (picErr) {
            logLine('WARNING', 'whatsapp.channels', `Falha ao aplicar foto 3D em [${spec.key}]: ${picErr.message}`);
          }
        }
      }

      state.channels[spec.key] = {
        category_key: spec.key,
        title: spec.title,
        description: spec.description,
        jid,
        invite_url: inviteUrl,
        photo_applied: photoApplied,
        welcomed: Boolean(existing.welcomed),
        updated_at: new Date().toISOString()
      };
      saveChannelState(cfg.stateFile, state);

      if (isNewlyCreated) {
        await sleep(cfg.createDelayMs);
      }
    } catch (err) {
      const msg = err?.message || String(err);
      logLine('ERROR', 'whatsapp.channels', `Erro ao configurar canal [${spec.key}]: ${msg}`);
      summary.errors.push({ key: spec.key, error: msg });
      await sleep(3000);
    }
  }

  const hubEntry = state.channels.hub;
  const hubInviteUrl = hubEntry?.invite_url || '';

  for (const spec of targetSpecs) {
    if (spec.key === 'hub') {
      continue;
    }
    const entry = state.channels[spec.key];
    if (!entry || !entry.jid || entry.welcomed) {
      continue;
    }
    try {
      const welcomeText = formatCategoryWelcomeWhatsApp(spec, hubInviteUrl);
      await sock.sendMessage(entry.jid, { text: welcomeText });
      entry.welcomed = true;
      saveChannelState(cfg.stateFile, state);
      logLine('INFO', 'whatsapp.channels', `Boas-vindas enviada no canal WhatsApp [${spec.key}].`);
      await sleep(1500);
    } catch (err) {
      logLine('WARNING', 'whatsapp.channels', `Falha ao enviar boas-vindas em [${spec.key}]: ${err.message}`);
    }
  }

  if (hubEntry && hubEntry.jid && (!hubEntry.welcomed || createdAny || force)) {
    try {
      const dirText = formatHubDirectoryWhatsApp(catalog.channels, state.channels, cfg.channelMode);
      await sock.sendMessage(hubEntry.jid, { text: dirText });
      hubEntry.welcomed = true;
      saveChannelState(cfg.stateFile, state);
      logLine('INFO', 'whatsapp.channels', 'Diretório oficial da Comunidade OfferFlow publicado no Hub WhatsApp.');
    } catch (err) {
      logLine('WARNING', 'whatsapp.channels', `Falha ao publicar diretório no Hub WhatsApp: ${err.message}`);
    }
  }

  logLine(
    'INFO',
    'whatsapp.channels',
    `Auto-configuração concluída: criados=${summary.created.length}, atualizados=${summary.updated.length}, prontos=${summary.skipped.length}, erros=${summary.errors.length}.`
  );
  return { summary, channels: state.channels };
}

export function resolveTargetChannelJid(cfg, categoryKey) {
  const state = loadChannelState(cfg.stateFile);
  const cleanKey = String(categoryKey || 'hub').trim().toLowerCase();
  if (cfg.channelMode === 'single_channel') {
    return state.channels.hub || null;
  }
  return state.channels[cleanKey] || state.channels.ofertas_bugs || state.channels.hub || null;
}

function uploadRawNewsletterMedia(hostname, auth, sha256B64Url, buf, mediaKind = 'image') {
  const endpoint = `/newsletter/newsletter-${mediaKind}`;
  const url = `https://${hostname}${endpoint}/${sha256B64Url}?auth=${encodeURIComponent(auth)}&token=${sha256B64Url}`;
  return new Promise((resolve, reject) => {
    const req = https.request(
      url,
      {
        method: 'POST',
        headers: {
          'Content-Type': 'application/octet-stream',
          'Content-Length': buf.length,
          Origin: 'https://web.whatsapp.com'
        },
        timeout: 15000
      },
      (res) => {
        const chunks = [];
        res.on('data', (c) => chunks.push(c));
        res.on('end', () => {
          const text = Buffer.concat(chunks).toString('utf-8');
          resolve({ status: res.statusCode || 0, text });
        });
      }
    );
    req.on('timeout', () => {
      req.destroy(new Error('timeout upload newsletter media'));
    });
    req.on('error', reject);
    req.write(buf);
    req.end();
  });
}

async function prepareNewsletterJpeg(rawBuf) {
  const mainImg = await sharp(rawBuf)
    .rotate()
    .flatten({ background: '#ffffff' })
    .resize(1280, 1280, { fit: 'inside', withoutEnlargement: true })
    .jpeg({ quality: 88, mozjpeg: true })
    .toBuffer({ resolveWithObject: true });

  let jpegThumbnail = undefined;
  try {
    jpegThumbnail = await sharp(mainImg.data)
      .resize(96, 96, { fit: 'inside', withoutEnlargement: true })
      .jpeg({ quality: 60 })
      .toBuffer();
  } catch {
  }

  return {
    buffer: mainImg.data,
    width: mainImg.info?.width || undefined,
    height: mainImg.info?.height || undefined,
    jpegThumbnail
  };
}

async function sendNewsletterImageDirect(sock, jid, imgBuf, caption, waitForMessageAck) {
  const prepared = await prepareNewsletterJpeg(imgBuf);
  const sha256Buf = crypto.createHash('sha256').update(prepared.buffer).digest();
  const sha256B64Url = sha256Buf
    .toString('base64')
    .replace(/\+/g, '-')
    .replace(/\//g, '_')
    .replace(/=+$/, '');

  let mediaConn = await sock.refreshMediaConn(false);
  let uploadJson = null;
  const hosts = Array.isArray(mediaConn?.hosts) ? mediaConn.hosts : [];
  for (let attempt = 0; attempt < 2 && !uploadJson; attempt++) {
    const activeHosts = attempt === 0 ? hosts : (mediaConn?.hosts || []);
    for (const h of activeHosts) {
      if (!h?.hostname) continue;
      try {
        const up = await uploadRawNewsletterMedia(
          h.hostname,
          mediaConn.auth,
          sha256B64Url,
          prepared.buffer,
          'image'
        );
        if (up.status === 200 && up.text) {
          const parsed = JSON.parse(up.text);
          if (parsed && (parsed.url || parsed.direct_path)) {
            uploadJson = parsed;
            break;
          }
        }
      } catch {
      }
    }
    if (!uploadJson && attempt === 0) {
      mediaConn = await sock.refreshMediaConn(true);
    }
  }

  if (!uploadJson) {
    throw new Error('Falha ao enviar imagem ao endpoint /newsletter/newsletter-image');
  }

  const msgId = generateMessageIDV2(sock.user?.id);
  const imageMessage = {
    url: uploadJson.url,
    directPath: uploadJson.direct_path,
    fileSha256: sha256Buf,
    fileLength: prepared.buffer.length,
    mimetype: 'image/jpeg',
    caption
  };
  if (prepared.width) imageMessage.width = prepared.width;
  if (prepared.height) imageMessage.height = prepared.height;
  if (prepared.jpegThumbnail) imageMessage.jpegThumbnail = prepared.jpegThumbnail;

  const protoMsg = WAProto.Message.create({ imageMessage });
  const bytes = encodeNewsletterMessage(protoMsg);
  const mediaId = uploadJson.handle || uploadJson.fbid || '';

  const ackPromise = waitForMessageAck ? waitForMessageAck(msgId, 8000) : null;
  await sock.sendNode({
    tag: 'message',
    attrs: {
      to: jid,
      id: msgId,
      type: 'media',
      ...(mediaId ? { media_id: String(mediaId) } : {})
    },
    content: [
      {
        tag: 'plaintext',
        attrs: {
          mediatype: 'image'
        },
        content: bytes
      }
    ]
  });

  const ack = ackPromise ? await ackPromise : null;
  if (ack && ack.error) {
    throw new Error(`Servidor WhatsApp rejeitou imagem do canal (ack error=${ack.error})`);
  }

  return {
    message_id: msgId,
    server_id: ack?.server_id || ''
  };
}

export async function publishToWhatsAppChannel(sock, cfg, payload, waitForMessageAck = null) {
  const target = resolveTargetChannelJid(cfg, payload.category_key);
  if (!target || !target.jid) {
    return { ok: false, error: `Nenhum canal WhatsApp configurado para '${payload.category_key}'.` };
  }
  const text = String(payload.text || '').trim();
  const imageUrl = String(payload.image_url || '').trim();
  if (!text) {
    return { ok: false, error: 'Texto vazio para publicação no WhatsApp.' };
  }

  if (imageUrl.startsWith('http://') || imageUrl.startsWith('https://')) {
    try {
      const resp = await fetch(imageUrl, {
        headers: {
          'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'
        },
        signal: AbortSignal.timeout(12000)
      });
      if (resp.ok) {
        const arrBuf = await resp.arrayBuffer();
        const imgBuf = Buffer.from(arrBuf);
        if (imgBuf.length > 512 && imgBuf.length < 10 * 1024 * 1024) {
          const sent = await sendNewsletterImageDirect(
            sock,
            target.jid,
            imgBuf,
            text,
            waitForMessageAck
          );
          logLine(
            'INFO',
            'whatsapp.publish',
            `Publicada com foto no canal [${target.category_key}] (server_id=${sent.server_id || 'ok'}, id=${sent.message_id}).`
          );
          return {
            ok: true,
            jid: target.jid,
            category_key: target.category_key,
            has_photo: true,
            message_id: sent.message_id,
            server_id: sent.server_id
          };
        }
      }
    } catch (imgErr) {
      logLine('WARNING', 'whatsapp.publish', `Falha na imagem (${imgErr.message}); enviando como texto.`);
    }
  }

  const msgId = generateMessageIDV2(sock.user?.id);
  const ackPromise = waitForMessageAck ? waitForMessageAck(msgId, 8000) : null;
  await sock.sendMessage(target.jid, { text }, { messageId: msgId });
  const ack = ackPromise ? await ackPromise : null;
  if (ack && ack.error) {
    logLine('ERROR', 'whatsapp.publish', `Servidor WhatsApp rejeitou texto do canal (ack error=${ack.error}).`);
    return {
      ok: false,
      error: `WhatsApp rejeitou publicação no canal (error=${ack.error}).`
    };
  }
  logLine(
    'INFO',
    'whatsapp.publish',
    `Publicada em texto no canal [${target.category_key}] (server_id=${ack?.server_id || 'ok'}, id=${msgId}).`
  );
  return {
    ok: true,
    jid: target.jid,
    category_key: target.category_key,
    has_photo: false,
    message_id: msgId,
    server_id: ack?.server_id || ''
  };
}

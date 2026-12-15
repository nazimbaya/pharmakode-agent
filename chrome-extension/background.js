/* global chrome, fetch, URL */
/**
 * Service Worker Pharmakode SIL Bridge (Manifest V3).
 * - Relaie les captures patients et validations vers l'agent local Pharmakode UNIQUEMENT.
 * - Maintient une file de retry locale (chrome.storage.local) si l'agent est hors ligne.
 * - Met à jour le badge de l'icône (vert = connecté, rouge = hors ligne, orange = clé invalide).
 */
"use strict";

const DEFAULT_CONFIG = {
  agentUrl: "http://127.0.0.1:17420",
  localKey: "",
  silProfile: "auto",
  debugMode: false,
  silHostFilter: "",
  enableValidationTrigger: false,
};

const ALARM_HEALTH_FLUSH = "pharmakode_health_and_flush";
const ALARM_SYNC_SELECTORS = "pharmakode_sync_selectors";
const MAX_QUEUE_SIZE = 500;
const FETCH_TIMEOUT_MS = 4500;
const DISCOVER_TIMEOUT_MS = 900;
const DISCOVER_BATCH_SIZE = 32;
const DISCOVER_COOLDOWN_MS = 45000;

// Lecture seule uniquement (règles CSS publiques, AUCUNE donnée patient ni labo envoyée — Loi 18-07)
const REMOTE_SELECTORS_URLS = [
  "https://pharmakode.dz/agent/selectors.json",
  "https://pharmakode.web.app/agent/selectors.json",
];
const REMOTE_SELECTORS_TIMEOUT_MS = 6000;
const REMOTE_SELECTORS_MAX_BYTES = 131072;
const REMOTE_SELECTORS_REFRESH_MINUTES = 360; // 6 heures
const REMOTE_SELECTORS_MIN_INTERVAL_MS = 10 * 60 * 1000; // 10 min hors sync forcée
const ALLOWED_SECTION_FIELDS = {
  accueil: ["nip", "idp", "nom", "prenom", "phone", "portalUrl", "saveButtons"],
  validation: [
    "nip",
    "idp",
    "nom",
    "prenom",
    "phone",
    "portalUrl",
    "paymentIndicators",
    "validateButtons",
  ],
};

let isScanningSubnet = false;
let lastScanAtMs = 0;

function todayKey() {
  const d = new Date();
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

function normalizeAgentUrl(raw) {
  let u = String(raw || DEFAULT_CONFIG.agentUrl).trim().replace(/\/+$/, "");
  if (!u) u = DEFAULT_CONFIG.agentUrl;
  if (!/^https?:\/\//i.test(u)) {
    u = "http://" + u;
  }
  return u;
}

/**
 * Garde-fou Loi 18-07 : l'extension ne doit JAMAIS envoyer de données vers Internet public.
 * Seuls localhost, 127.0.0.1, les IP privées LAN (RFC 1918) et les noms d'hôtes intranet locaux sont autorisés.
 */
function isAllowedLocalAgentUrl(rawUrl) {
  try {
    const parsed = new URL(normalizeAgentUrl(rawUrl));
    if (parsed.protocol !== "http:" && parsed.protocol !== "https:") return false;
    const host = parsed.hostname.toLowerCase();
    if (host === "localhost" || host === "127.0.0.1" || host === "::1") return true;
    if (/^10\.\d{1,3}\.\d{1,3}\.\d{1,3}$/.test(host)) return true;
    if (/^192\.168\.\d{1,3}\.\d{1,3}$/.test(host)) return true;
    if (/^172\.(1[6-9]|2\d|3[0-1])\.\d{1,3}\.\d{1,3}$/.test(host)) return true;
    if (host.endsWith(".local") || host.endsWith(".lan") || !host.includes(".")) return true;
    return false;
  } catch (_err) {
    return false;
  }
}

async function getConfig() {
  const data = await chrome.storage.local.get(Object.keys(DEFAULT_CONFIG));
  return {
    ...DEFAULT_CONFIG,
    ...(data || {}),
    agentUrl: normalizeAgentUrl(data && data.agentUrl ? data.agentUrl : DEFAULT_CONFIG.agentUrl),
  };
}

async function setBadge(state) {
  try {
    if (state === "connected") {
      await chrome.action.setBadgeText({ text: "OK" });
      await chrome.action.setBadgeBackgroundColor({ color: "#10B981" });
    } else if (state === "auth_error") {
      await chrome.action.setBadgeText({ text: "KEY" });
      await chrome.action.setBadgeBackgroundColor({ color: "#F59E0B" });
    } else {
      await chrome.action.setBadgeText({ text: "OFF" });
      await chrome.action.setBadgeBackgroundColor({ color: "#EF4444" });
    }
  } catch (_err) {
    // Ignore badge errors during worker startup
  }
}

async function fetchWithTimeout(url, options, timeoutMs = FETCH_TIMEOUT_MS) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    return await fetch(url, { ...options, signal: controller.signal });
  } finally {
    clearTimeout(timer);
  }
}

function extractPrivateIpv4Target(rawUrl) {
  try {
    const parsed = new URL(normalizeAgentUrl(rawUrl));
    const host = parsed.hostname.toLowerCase();
    const isPrivateV4 =
      /^10\.\d{1,3}\.\d{1,3}\.\d{1,3}$/.test(host) ||
      /^192\.168\.\d{1,3}\.\d{1,3}$/.test(host) ||
      /^172\.(1[6-9]|2\d|3[0-1])\.\d{1,3}\.\d{1,3}$/.test(host);
    if (!isPrivateV4) return null;
    const parts = host.split(".");
    return {
      protocol: parsed.protocol || "http:",
      prefix: `${parts[0]}.${parts[1]}.${parts[2]}`,
      currentOctet: parseInt(parts[3], 10),
      port: parsed.port || "17420",
    };
  } catch (_err) {
    return null;
  }
}

function buildOrderedOctets(centerOctet) {
  const octets = [];
  const seen = new Set();
  const add = (n) => {
    if (n >= 1 && n <= 254 && !seen.has(n)) {
      seen.add(n);
      octets.push(n);
    }
  };
  // Priorité aux IP voisines de l'ancienne IP (DHCP réattribue souvent une IP proche)
  if (Number.isInteger(centerOctet) && centerOctet >= 1 && centerOctet <= 254) {
    for (let delta = 1; delta <= 25; delta += 1) {
      add(centerOctet + delta);
      add(centerOctet - delta);
    }
  }
  for (let n = 1; n <= 254; n += 1) {
    if (n !== centerOctet) add(n);
  }
  return octets;
}

async function probeAgentCandidate(url, localKey) {
  try {
    const resp = await fetchWithTimeout(
      `${url}/local/health`,
      {
        method: "GET",
        headers: { "X-Pharmakode-Local-Key": localKey },
      },
      DISCOVER_TIMEOUT_MS
    );
    if (!resp.ok) return null;
    const body = await resp.json();
    if (body && body.status === "ok") {
      return {
        url,
        version: body.version || "",
        cachedContactsCount: Number(body.cached_contacts_count || 0),
      };
    }
  } catch (_err) {
    // Candidat hors ligne ou port fermé
  }
  return null;
}

/**
 * Auto-redécouverte 100 % locale (Loi 18-07) : si le PC Windows change d'IP après un redémarrage
 * ou une coupure de courant, scanne le sous-réseau /24 local avec la clé X-Pharmakode-Local-Key
 * et met à jour agentUrl automatiquement en ~2–3 secondes.
 */
async function autoDiscoverAgentOnSubnet(cfg, force = false) {
  if (!cfg.localKey) return null;
  const target = extractPrivateIpv4Target(cfg.agentUrl);
  if (!target) return null;

  const now = Date.now();
  if (isScanningSubnet) return null;
  if (!force && now - lastScanAtMs < DISCOVER_COOLDOWN_MS) return null;

  isScanningSubnet = true;
  lastScanAtMs = now;
  try {
    const octets = buildOrderedOctets(target.currentOctet);
    for (let i = 0; i < octets.length; i += DISCOVER_BATCH_SIZE) {
      const batch = octets.slice(i, i + DISCOVER_BATCH_SIZE);
      const results = await Promise.all(
        batch.map((oct) =>
          probeAgentCandidate(`${target.protocol}//${target.prefix}.${oct}:${target.port}`, cfg.localKey)
        )
      );
      const found = results.find(Boolean);
      if (found) {
        await chrome.storage.local.set({ agentUrl: found.url });
        await setBadge("connected");
        const st = {
          connected: true,
          authError: false,
          version: found.version,
          cachedContactsCount: found.cachedContactsCount,
          agentUrl: found.url,
          autoRecovered: true,
          lastError: "",
        };
        await saveAgentStatus(st);
        return st;
      }
    }
    return null;
  } finally {
    isScanningSubnet = false;
  }
}

async function incrementDailySynced(delta) {
  const today = todayKey();
  const stored = await chrome.storage.local.get(["dailyStats"]);
  const current = stored.dailyStats && stored.dailyStats.date === today
    ? stored.dailyStats
    : { date: today, syncedCount: 0 };
  current.syncedCount += delta;
  await chrome.storage.local.set({ dailyStats: current });
  return current.syncedCount;
}

async function saveAgentStatus(statusObj) {
  await chrome.storage.local.set({
    agentStatus: {
      ...statusObj,
      lastCheckIso: new Date().toISOString(),
    },
  });
}

async function checkAgentHealth(options = {}) {
  const allowAutoDiscover = options.allowAutoDiscover !== false;
  const forceDiscover = Boolean(options.forceDiscover);
  const cfg = await getConfig();
  if (!isAllowedLocalAgentUrl(cfg.agentUrl)) {
    await setBadge("offline");
    const st = {
      connected: false,
      authError: false,
      version: "",
      cachedContactsCount: 0,
      lastError: "URL refusée (seuls localhost et réseau local LAN sont autorisés).",
    };
    await saveAgentStatus(st);
    return st;
  }

  if (!cfg.localKey) {
    await setBadge("auth_error");
    const st = {
      connected: false,
      authError: true,
      version: "",
      cachedContactsCount: 0,
      lastError: "Clé locale X-Pharmakode-Local-Key non renseignée.",
    };
    await saveAgentStatus(st);
    return st;
  }

  try {
    const resp = await fetchWithTimeout(`${cfg.agentUrl}/local/health`, {
      method: "GET",
      headers: {
        "X-Pharmakode-Local-Key": cfg.localKey,
      },
    });

    if (resp.status === 401) {
      await setBadge("auth_error");
      const st = {
        connected: false,
        authError: true,
        version: "",
        cachedContactsCount: 0,
        lastError: "Clé locale refusée par l'agent (HTTP 401).",
      };
      await saveAgentStatus(st);
      return st;
    }

    if (!resp.ok) {
      await setBadge("offline");
      const st = {
        connected: false,
        authError: false,
        version: "",
        cachedContactsCount: 0,
        lastError: `Erreur HTTP ${resp.status}`,
      };
      await saveAgentStatus(st);
      return st;
    }

    const body = await resp.json();
    await setBadge("connected");
    const st = {
      connected: true,
      authError: false,
      version: body.version || "",
      cachedContactsCount: Number(body.cached_contacts_count || 0),
      agentUrl: cfg.agentUrl,
      autoRecovered: false,
      lastError: "",
    };
    await saveAgentStatus(st);
    return st;
  } catch (err) {
    // Si l'IP LAN ne répond plus (ex: PC Windows redémarré avec nouvelle IP DHCP), auto-redécouverte silencieuse !
    if (allowAutoDiscover) {
      const recovered = await autoDiscoverAgentOnSubnet(cfg, forceDiscover);
      if (recovered) {
        return recovered;
      }
    }

    await setBadge("offline");
    const detail = err && err.name === "AbortError"
      ? "Délai dépassé (vérifiez que l'agent Windows est allumé sur le même Wi-Fi)."
      : "Agent local Pharmakode injoignable.";
    const st = {
      connected: false,
      authError: false,
      version: "",
      cachedContactsCount: 0,
      agentUrl: cfg.agentUrl,
      lastError: detail,
    };
    await saveAgentStatus(st);
    return st;
  }
}

async function postToAgent(cfg, endpoint, payload) {
  if (!isAllowedLocalAgentUrl(cfg.agentUrl)) {
    return { ok: false, retryable: false, error: "URL non locale interdite." };
  }
  if (!cfg.localKey) {
    return { ok: false, retryable: true, authError: true, error: "Clé locale manquante." };
  }

  try {
    const resp = await fetchWithTimeout(`${cfg.agentUrl}${endpoint}`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Pharmakode-Local-Key": cfg.localKey,
      },
      body: JSON.stringify(payload),
    });

    let body = {};
    try {
      body = await resp.json();
    } catch (_err) {
      body = {};
    }

    if (resp.ok) {
      return { ok: true, status: resp.status, body };
    }
    if (resp.status === 401) {
      return { ok: false, retryable: true, authError: true, error: "Clé locale invalide (401)." };
    }
    if (resp.status >= 400 && resp.status < 500) {
      return { ok: false, retryable: false, error: body.error || `HTTP ${resp.status}` };
    }
    return { ok: false, retryable: true, error: `HTTP ${resp.status}` };
  } catch (_err) {
    return { ok: false, retryable: true, error: "Agent hors ligne ou délai dépassé." };
  }
}

async function enqueueItem(kind, payload) {
  const stored = await chrome.storage.local.get(["offlineQueue"]);
  const queue = Array.isArray(stored.offlineQueue) ? stored.offlineQueue : [];

  const dedupKey = `${kind}|${payload.idp || ""}|${payload.nip || ""}|${payload.phone || ""}`;
  const filtered = queue.filter((item) => item.dedupKey !== dedupKey);
  filtered.push({
    kind,
    payload,
    dedupKey,
    queuedAt: new Date().toISOString(),
    attempts: 1,
  });

  const trimmed = filtered.slice(-MAX_QUEUE_SIZE);
  await chrome.storage.local.set({ offlineQueue: trimmed });
  return trimmed.length;
}

async function flushOfflineQueue() {
  const stored = await chrome.storage.local.get(["offlineQueue"]);
  const queue = Array.isArray(stored.offlineQueue) ? stored.offlineQueue : [];
  if (queue.length === 0) return { flushed: 0, remaining: 0 };

  const cfg = await getConfig();
  if (!cfg.localKey || !isAllowedLocalAgentUrl(cfg.agentUrl)) {
    return { flushed: 0, remaining: queue.length };
  }

  const remaining = [];
  let flushed = 0;

  for (let i = 0; i < queue.length; i += 1) {
    const item = queue[i];
    const endpoint = item.kind === "VALIDATION_EVENT"
      ? "/local/events/validated"
      : "/local/patients/capture";

    const res = await postToAgent(cfg, endpoint, item.payload);
    if (res.ok) {
      flushed += 1;
      if (item.kind === "CAPTURE_PATIENT") {
        await incrementDailySynced(1);
      }
    } else if (res.retryable) {
      // Agent de nouveau indisponible : on remet cet élément et les suivants dans la file
      remaining.push({ ...item, attempts: (item.attempts || 1) + 1 });
      for (let j = i + 1; j < queue.length; j += 1) {
        remaining.push(queue[j]);
      }
      await setBadge(res.authError ? "auth_error" : "offline");
      break;
    }
    // Si erreur 400 non-retryable, on laisse tomber l'élément invalide
  }

  await chrome.storage.local.set({ offlineQueue: remaining });
  if (flushed > 0) {
    await checkAgentHealth();
  }
  return { flushed, remaining: remaining.length };
}

async function handleIncomingEvent(kind, payload) {
  const cfg = await getConfig();
  const endpoint = kind === "VALIDATION_EVENT"
    ? "/local/events/validated"
    : "/local/patients/capture";

  const res = await postToAgent(cfg, endpoint, payload);
  if (res.ok) {
    await setBadge("connected");
    if (kind === "CAPTURE_PATIENT") {
      await incrementDailySynced(1);
    }
    if (res.body && typeof res.body.cached_contacts_count === "number") {
      const prev = (await chrome.storage.local.get(["agentStatus"])).agentStatus || {};
      await saveAgentStatus({
        ...prev,
        connected: true,
        authError: false,
        cachedContactsCount: res.body.cached_contacts_count,
        lastError: "",
      });
    }
    // Profiter de la connexion active pour vider d'éventuels éléments en attente
    flushOfflineQueue().catch(() => {});
    return { ok: true, queued: false, response: res.body };
  }

  if (res.retryable) {
    const queueSize = await enqueueItem(kind, payload);
    await setBadge(res.authError ? "auth_error" : "offline");
    // Si l'IP LAN a changé, lancer une auto-redécouverte en arrière-plan pour vider la file aussitôt
    if (!res.authError) {
      autoDiscoverAgentOnSubnet(cfg, false)
        .then((recovered) => {
          if (recovered) flushOfflineQueue();
        })
        .catch(() => {});
    }
    return { ok: false, queued: true, queueSize, error: res.error };
  }

  return { ok: false, queued: false, error: res.error };
}

function sanitizeStringList(list, maxItems, maxItemLen) {
  if (!Array.isArray(list)) return [];
  const out = [];
  for (const item of list) {
    if (typeof item !== "string") continue;
    const trimmed = item.trim();
    if (!trimmed || trimmed.length > maxItemLen) continue;
    out.push(trimmed);
    if (out.length >= maxItems) break;
  }
  return out;
}

function sanitizeRegexPatternList(list, maxItems = 20) {
  const raw = sanitizeStringList(list, maxItems, 120);
  const valid = [];
  for (const pat of raw) {
    try {
      // Vérifie que la regex compile sans erreur avant de l'accepter
      // eslint-disable-next-line no-new
      new RegExp(pat, "i");
      valid.push(pat);
    } catch (_err) {
      // Ignore pattern invalide
    }
  }
  return valid;
}

function sanitizeSelectorSection(rawSection, allowedFields) {
  if (!rawSection || typeof rawSection !== "object") return {};
  const section = {};
  for (const field of allowedFields) {
    if (Array.isArray(rawSection[field])) {
      const cleaned = sanitizeStringList(rawSection[field], 30, 180);
      if (cleaned.length > 0) {
        section[field] = cleaned;
      }
    }
  }
  return section;
}

/**
 * Valide et assainit strictement le fichier distant selectors.json avant mise en cache.
 * Rejette tout schéma inconnu ou profil malformé pour ne jamais casser l'extension sur le terrain.
 */
function validateRemoteSelectorsPayload(raw) {
  if (!raw || typeof raw !== "object") {
    return { ok: false, error: "Payload JSON invalide." };
  }
  if (Number(raw.schema_version) !== 1) {
    return { ok: false, error: "Version de schéma selectors.json non supportée." };
  }
  const version = String(raw.version || "").trim().slice(0, 40);
  if (!version) {
    return { ok: false, error: "Champ 'version' manquant dans selectors.json." };
  }
  if (!raw.profiles || typeof raw.profiles !== "object" || Array.isArray(raw.profiles)) {
    return { ok: false, error: "Objet 'profiles' manquant dans selectors.json." };
  }

  const profiles = {};
  const entries = Object.entries(raw.profiles).slice(0, 40);
  for (const [rawId, prof] of entries) {
    const id = String(rawId || "").trim().toLowerCase();
    if (!/^[a-z0-9_-]{2,32}$/.test(id)) continue;
    if (!prof || typeof prof !== "object" || Array.isArray(prof)) continue;

    const engine = prof.engine === "elis" ? "elis" : "declarative";
    const label = String(prof.label || id).trim().slice(0, 64) || id;
    const accueil = sanitizeSelectorSection(prof.accueil, ALLOWED_SECTION_FIELDS.accueil);
    const validation = sanitizeSelectorSection(prof.validation, ALLOWED_SECTION_FIELDS.validation);

    if (Object.keys(accueil).length === 0 && Object.keys(validation).length === 0) {
      continue;
    }

    profiles[id] = {
      id,
      label,
      engine,
      urlHints: sanitizeRegexPatternList(prof.urlHints, 20),
      domHints: sanitizeStringList(prof.domHints, 15, 160),
      accueilUrlPatterns: sanitizeRegexPatternList(prof.accueilUrlPatterns, 20),
      validationUrlPatterns: sanitizeRegexPatternList(prof.validationUrlPatterns, 20),
      accueil,
      validation,
    };
  }

  if (Object.keys(profiles).length === 0) {
    return { ok: false, error: "Aucun profil SIL valide dans selectors.json." };
  }

  return {
    ok: true,
    config: {
      schema_version: 1,
      version,
      updated_at: String(raw.updated_at || "").trim().slice(0, 40),
      notes: String(raw.notes || "").trim().slice(0, 200),
      profiles,
    },
  };
}

function summarizeRemoteProfiles(remoteSelectors) {
  if (!remoteSelectors || !remoteSelectors.profiles) return [];
  return Object.values(remoteSelectors.profiles).map((p) => ({
    id: p.id,
    label: p.label,
    engine: p.engine,
  }));
}

async function syncRemoteSelectors(force = false) {
  const stored = await chrome.storage.local.get(["remoteSelectors", "remoteSelectorsMeta"]);
  const prevMeta = stored.remoteSelectorsMeta || null;
  if (!force && prevMeta && prevMeta.fetchedAtIso && stored.remoteSelectors) {
    const ageMs = Date.now() - Date.parse(prevMeta.fetchedAtIso);
    if (!Number.isNaN(ageMs) && ageMs >= 0 && ageMs < REMOTE_SELECTORS_MIN_INTERVAL_MS) {
      return {
        ok: true,
        cached: true,
        meta: prevMeta,
        profiles: summarizeRemoteProfiles(stored.remoteSelectors),
      };
    }
  }

  let lastError = "Serveur de règles injoignable (mode hors ligne actif).";
  for (const baseUrl of REMOTE_SELECTORS_URLS) {
    try {
      const url = force ? `${baseUrl}?t=${Date.now()}` : baseUrl;
      const resp = await fetchWithTimeout(
        url,
        {
          method: "GET",
          cache: force ? "no-cache" : "default",
          headers: { Accept: "application/json" },
        },
        REMOTE_SELECTORS_TIMEOUT_MS
      );
      if (!resp.ok) {
        lastError = `HTTP ${resp.status} sur ${baseUrl}`;
        continue;
      }
      const rawText = await resp.text();
      if (rawText.length > REMOTE_SELECTORS_MAX_BYTES) {
        lastError = "Fichier selectors.json trop volumineux.";
        continue;
      }
      const parsed = JSON.parse(rawText);
      const validated = validateRemoteSelectorsPayload(parsed);
      if (!validated.ok) {
        lastError = validated.error;
        continue;
      }

      const meta = {
        version: validated.config.version,
        updatedAt: validated.config.updated_at || "",
        fetchedAtIso: new Date().toISOString(),
        source: baseUrl,
        profileCount: Object.keys(validated.config.profiles).length,
        lastError: "",
      };
      await chrome.storage.local.set({
        remoteSelectors: validated.config,
        remoteSelectorsMeta: meta,
      });
      return {
        ok: true,
        cached: false,
        meta,
        profiles: summarizeRemoteProfiles(validated.config),
      };
    } catch (err) {
      lastError = err && err.name === "AbortError"
        ? "Délai dépassé lors de la synchronisation des règles SIL."
        : "Impossible de joindre pharmakode.dz (règles locales utilisées).";
    }
  }

  // Fallback silencieux : on conserve intact le dernier cache remoteSelectors
  const fallbackMeta = {
    ...(prevMeta || {}),
    lastAttemptIso: new Date().toISOString(),
    lastError,
  };
  await chrome.storage.local.set({ remoteSelectorsMeta: fallbackMeta });
  return {
    ok: false,
    cached: Boolean(stored.remoteSelectors),
    meta: fallbackMeta,
    profiles: summarizeRemoteProfiles(stored.remoteSelectors),
    error: lastError,
  };
}

function ensureAlarms() {
  chrome.alarms.create(ALARM_HEALTH_FLUSH, { periodInMinutes: 1 });
  chrome.alarms.create(ALARM_SYNC_SELECTORS, { periodInMinutes: REMOTE_SELECTORS_REFRESH_MINUTES });
}

if (typeof chrome !== "undefined" && chrome.runtime && chrome.runtime.onInstalled) {
  chrome.runtime.onInstalled.addListener(() => {
    ensureAlarms();
    syncRemoteSelectors(true).catch(() => {});
    checkAgentHealth().then((st) => {
      if (st.connected) flushOfflineQueue();
    });
  });

  chrome.runtime.onStartup.addListener(() => {
    ensureAlarms();
    syncRemoteSelectors(false).catch(() => {});
    checkAgentHealth().then((st) => {
      if (st.connected) flushOfflineQueue();
    });
  });

  chrome.alarms.onAlarm.addListener((alarm) => {
    if (alarm.name === ALARM_HEALTH_FLUSH) {
      checkAgentHealth().then((st) => {
        if (st.connected) flushOfflineQueue();
      });
      return;
    }
    if (alarm.name === ALARM_SYNC_SELECTORS) {
      syncRemoteSelectors(false).catch(() => {});
    }
  });

  chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
    if (!message || !message.type) return false;

    if (message.type === "CAPTURE_PATIENT" || message.type === "VALIDATION_EVENT") {
      handleIncomingEvent(message.type, message.payload || {})
        .then(sendResponse)
        .catch((err) => sendResponse({ ok: false, error: String(err) }));
      return true;
    }

    if (message.type === "CHECK_HEALTH" || message.type === "DISCOVER_AGENT") {
      const forceDiscover = message.type === "DISCOVER_AGENT";
      checkAgentHealth({ allowAutoDiscover: true, forceDiscover })
        .then(async (st) => {
          if (st.connected) await flushOfflineQueue();
          const stored = await chrome.storage.local.get([
            "agentUrl",
            "offlineQueue",
            "dailyStats",
            "remoteSelectors",
            "remoteSelectorsMeta",
          ]);
          sendResponse({
            status: st,
            agentUrl: stored.agentUrl || DEFAULT_CONFIG.agentUrl,
            queueLength: Array.isArray(stored.offlineQueue) ? stored.offlineQueue.length : 0,
            dailyStats: stored.dailyStats || { date: todayKey(), syncedCount: 0 },
            remoteSelectorsMeta: stored.remoteSelectorsMeta || null,
            remoteProfiles: summarizeRemoteProfiles(stored.remoteSelectors),
          });
        })
        .catch((err) => sendResponse({ error: String(err) }));
      return true;
    }

    if (message.type === "SYNC_REMOTE_SELECTORS") {
      syncRemoteSelectors(Boolean(message.force !== false))
        .then(sendResponse)
        .catch((err) => sendResponse({ ok: false, error: String(err) }));
      return true;
    }

    if (message.type === "FLUSH_QUEUE") {
      flushOfflineQueue()
        .then(sendResponse)
        .catch((err) => sendResponse({ flushed: 0, error: String(err) }));
      return true;
    }

    return false;
  });
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = {
    validateRemoteSelectorsPayload,
    isAllowedLocalAgentUrl,
    summarizeRemoteProfiles,
  };
}

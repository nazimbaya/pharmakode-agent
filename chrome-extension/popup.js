/* global document, chrome, URL */
"use strict";

const $ = (id) => document.getElementById(id);

function todayKey() {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

function showFeedback(text, level) {
  const el = $("feedback");
  if (!text) {
    el.className = "feedback";
    el.textContent = "";
    return;
  }
  el.className = `feedback show ${level || "ok"}`;
  el.textContent = text;
}

function renderRemoteRules(meta, profiles, preferredValue) {
  const select = $("silProfile");
  const currentValue = preferredValue || select.value || "auto";

  // Conserver les 3 options de base, puis injecter dynamiquement les profils SIL distants
  const baseOptions = [
    { value: "auto", label: "Automatique (eLIS, SIL distants, puis générique)" },
    { value: "elis", label: "eLIS (ASP.NET WebForms)" },
  ];
  const extraProfiles = Array.isArray(profiles)
    ? profiles.filter((p) => p && p.id && p.id !== "elis" && p.id !== "auto" && p.id !== "custom")
    : [];

  select.innerHTML = "";
  for (const opt of baseOptions) {
    const el = document.createElement("option");
    el.value = opt.value;
    el.textContent = opt.label;
    select.appendChild(el);
  }
  for (const prof of extraProfiles) {
    const el = document.createElement("option");
    el.value = prof.id;
    el.textContent = `${prof.label || prof.id} (distant)`;
    select.appendChild(el);
  }
  const customOpt = document.createElement("option");
  customOpt.value = "custom";
  customOpt.textContent = "Générique / Personnalisé";
  select.appendChild(customOpt);

  const hasCurrent = Array.from(select.options).some((o) => o.value === currentValue);
  select.value = hasCurrent ? currentValue : "auto";

  const rulesEl = $("rulesStatus");
  if (!rulesEl) return;
  rulesEl.textContent = "Règles SIL : ";
  const strong = document.createElement("strong");
  if (meta && meta.version) {
    const count = Number(meta.profileCount || (Array.isArray(profiles) ? profiles.length : 0));
    strong.textContent = `v${meta.version}`;
    rulesEl.appendChild(strong);
    rulesEl.appendChild(document.createTextNode(` (${count} profils)`));
  } else {
    strong.textContent = "locales intégrées";
    rulesEl.appendChild(strong);
  }
}

function renderStatus(status, queueLength, dailyStats) {
  const pill = $("statusPill");
  const statusText = $("statusText");

  if (status && status.connected) {
    pill.className = "status-pill ok";
    statusText.textContent = status.version ? `Connecté · v${status.version}` : "Connecté";
    showFeedback("", "");
  } else if (status && status.authError) {
    pill.className = "status-pill warn";
    statusText.textContent = "Clé requise";
    showFeedback(status.lastError || "Renseignez la clé locale depuis « Diagnostiquer Pharmakode ».", "warn");
  } else {
    pill.className = "status-pill err";
    statusText.textContent = "Agent hors ligne";
    if (status && status.lastError) {
      showFeedback(status.lastError, "err");
    }
  }

  const today = todayKey();
  const synced = dailyStats && dailyStats.date === today ? Number(dailyStats.syncedCount || 0) : 0;
  $("syncedToday").textContent = String(synced);
  $("cachedCount").textContent = String(status ? Number(status.cachedContactsCount || 0) : 0);
  $("queueInfo").textContent = queueLength > 0
    ? `File d'attente : ${queueLength} (retry auto)`
    : "File d'attente : 0";
}

function normalizeUrlInput(raw) {
  let u = String(raw || "http://127.0.0.1:17420").trim().replace(/\/+$/, "");
  if (!/^https?:\/\//i.test(u)) u = "http://" + u;
  return u;
}

function getLanOriginPattern(agentUrl) {
  try {
    const parsed = new URL(agentUrl);
    const host = parsed.hostname.toLowerCase();
    if (host === "127.0.0.1" || host === "localhost") {
      return null;
    }
    // IMPORTANT Chrome MV3 : les match patterns interdisent le numéro de port (hostname, pas host)
    return `${parsed.protocol}//${parsed.hostname}/*`;
  } catch (_err) {
    return null;
  }
}

async function refreshHealth(forceDiscover = false) {
  return new Promise((resolve) => {
    const msgType = forceDiscover ? "DISCOVER_AGENT" : "CHECK_HEALTH";
    chrome.runtime.sendMessage({ type: msgType }, (resp) => {
      if (chrome.runtime.lastError || !resp) {
        renderStatus({ connected: false, lastError: "Service Worker indisponible." }, 0, null);
        resolve();
        return;
      }
      if (resp.agentUrl) {
        $("agentUrl").value = resp.agentUrl;
      }
      if (resp.remoteSelectorsMeta || resp.remoteProfiles) {
        renderRemoteRules(resp.remoteSelectorsMeta, resp.remoteProfiles);
      }
      renderStatus(resp.status, resp.queueLength || 0, resp.dailyStats);
      if (resp.status && resp.status.connected && resp.status.autoRecovered) {
        showFeedback("Nouvelle IP détectée automatiquement : " + resp.agentUrl + " ✓", "ok");
      }
      resolve(resp);
    });
  });
}

async function loadForm() {
  const stored = await chrome.storage.local.get([
    "agentUrl",
    "localKey",
    "silProfile",
    "silHostFilter",
    "debugMode",
    "enableValidationTrigger",
    "agentStatus",
    "offlineQueue",
    "dailyStats",
    "remoteSelectors",
    "remoteSelectorsMeta",
  ]);

  $("agentUrl").value = stored.agentUrl || "http://127.0.0.1:17420";
  $("localKey").value = stored.localKey || "";
  const storedProfiles = stored.remoteSelectors && stored.remoteSelectors.profiles
    ? Object.values(stored.remoteSelectors.profiles).map((p) => ({ id: p.id, label: p.label, engine: p.engine }))
    : [];
  renderRemoteRules(stored.remoteSelectorsMeta || null, storedProfiles, stored.silProfile || "auto");
  $("silHostFilter").value = stored.silHostFilter || "";
  $("debugMode").checked = Boolean(stored.debugMode);
  $("enableValidationTrigger").checked = Boolean(stored.enableValidationTrigger);

  renderStatus(
    stored.agentStatus || null,
    Array.isArray(stored.offlineQueue) ? stored.offlineQueue.length : 0,
    stored.dailyStats || null
  );

  await refreshHealth();
}

$("toggleKeyBtn").addEventListener("click", () => {
  const input = $("localKey");
  const isPwd = input.type === "password";
  input.type = isPwd ? "text" : "password";
  $("toggleKeyBtn").textContent = isPwd ? "Cacher" : "Voir";
});

$("scanLanBtn").addEventListener("click", async () => {
  const agentUrl = normalizeUrlInput($("agentUrl").value);
  const localKey = $("localKey").value.trim();
  if (!localKey) {
    showFeedback("Saisissez d'abord la clé locale (X-Pharmakode-Local-Key).", "warn");
    return;
  }
  await chrome.storage.local.set({ agentUrl, localKey });
  const btn = $("scanLanBtn");
  btn.disabled = true;
  btn.textContent = "Scan…";
  showFeedback("Recherche automatique de l'agent sur le réseau local…", "ok");
  try {
    const resp = await refreshHealth(true);
    if (resp && resp.status && resp.status.connected) {
      showFeedback("Agent trouvé sur " + (resp.agentUrl || agentUrl) + " ✓", "ok");
    } else {
      showFeedback("Agent introuvable sur ce sous-réseau Wi-Fi.", "err");
    }
  } finally {
    btn.disabled = false;
    btn.textContent = "Scanner";
  }
});

$("saveBtn").addEventListener("click", async () => {
  const agentUrl = normalizeUrlInput($("agentUrl").value);
  const localKey = $("localKey").value.trim();
  const silProfile = $("silProfile").value;
  const silHostFilter = $("silHostFilter").value.trim();
  const debugMode = $("debugMode").checked;
  const enableValidationTrigger = $("enableValidationTrigger").checked;

  $("agentUrl").value = agentUrl;

  // 1. Lancer l'enregistrement immédiatement (sans attendre la boîte de permission qui peut fermer la popup)
  const savePromise = chrome.storage.local.set({
    agentUrl,
    localKey,
    silProfile,
    silHostFilter,
    debugMode,
    enableValidationTrigger,
  });

  // 2. Appeler chrome.permissions.request SYNCHRONEMENT dans le gestionnaire de clic
  //    (évite toute perte du user gesture ; si déjà accordée, Chrome résout immédiatement true sans popup)
  let granted = true;
  const originPattern = getLanOriginPattern(agentUrl);
  if (originPattern) {
    try {
      granted = await chrome.permissions.request({ origins: [originPattern] });
    } catch (_err) {
      granted = false;
    }
  }

  await savePromise;

  if (!granted) {
    showFeedback("Autorisation réseau LAN refusée pour " + originPattern, "warn");
  } else {
    showFeedback("Paramètres enregistrés — test de connexion…", "ok");
  }

  const resp = await refreshHealth();
  if (resp && resp.status && resp.status.connected) {
    showFeedback("Connexion réussie à l'agent local Pharmakode ✓", "ok");
  }
});

$("syncRulesBtn").addEventListener("click", () => {
  const btn = $("syncRulesBtn");
  btn.disabled = true;
  btn.textContent = "Synchro…";
  chrome.runtime.sendMessage({ type: "SYNC_REMOTE_SELECTORS", force: true }, (resp) => {
    btn.disabled = false;
    btn.textContent = "↻ Synchro";
    if (chrome.runtime.lastError || !resp) {
      showFeedback("Impossible de synchroniser les règles SIL.", "err");
      return;
    }
    renderRemoteRules(resp.meta || null, resp.profiles || []);
    if (resp.ok) {
      showFeedback(
        `Règles SIL synchronisées (v${resp.meta && resp.meta.version ? resp.meta.version : "?"}) ✓`,
        "ok"
      );
    } else {
      showFeedback(resp.error || "Mode hors ligne : règles locales conservées.", "warn");
    }
  });
});

$("inspectBtn").addEventListener("click", async () => {
  const box = $("inspectBox");
  box.className = "inspect-box show";
  box.textContent = "Inspection de l'onglet actif…";

  try {
    const tabs = await chrome.tabs.query({ active: true, currentWindow: true });
    const tab = tabs && tabs[0];
    if (!tab || !tab.id) {
      box.textContent = "Aucun onglet actif détecté.";
      return;
    }
    chrome.tabs.sendMessage(tab.id, { type: "RUN_DEBUG_INSPECT" }, (resp) => {
      if (chrome.runtime.lastError || !resp) {
        box.textContent = "Page non inspectable (rechargez l'onglet SIL ou vérifiez l'URL http/https).";
        return;
      }
      box.textContent = JSON.stringify(resp.report, null, 2);
    });
  } catch (err) {
    box.textContent = "Erreur inspection : " + String(err);
  }
});

document.addEventListener("DOMContentLoaded", loadForm);

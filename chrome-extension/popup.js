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

async function requestLanOriginPermissionIfNeeded(agentUrl) {
  try {
    const parsed = new URL(agentUrl);
    const host = parsed.hostname.toLowerCase();
    if (host === "127.0.0.1" || host === "localhost") {
      return true;
    }
    // IMPORTANT Chrome MV3 : les match patterns interdisent le numéro de port (hostname, pas host)
    const originPattern = `${parsed.protocol}//${parsed.hostname}/*`;
    const already = await chrome.permissions.contains({ origins: [originPattern] });
    if (already) return true;
    return await chrome.permissions.request({ origins: [originPattern] });
  } catch (_err) {
    return false;
  }
}

async function refreshHealth() {
  return new Promise((resolve) => {
    chrome.runtime.sendMessage({ type: "CHECK_HEALTH" }, (resp) => {
      if (chrome.runtime.lastError || !resp) {
        renderStatus({ connected: false, lastError: "Service Worker indisponible." }, 0, null);
        resolve();
        return;
      }
      renderStatus(resp.status, resp.queueLength || 0, resp.dailyStats);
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
  ]);

  $("agentUrl").value = stored.agentUrl || "http://127.0.0.1:17420";
  $("localKey").value = stored.localKey || "";
  $("silProfile").value = stored.silProfile || "auto";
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

$("saveBtn").addEventListener("click", async () => {
  const agentUrl = normalizeUrlInput($("agentUrl").value);
  const localKey = $("localKey").value.trim();
  const silProfile = $("silProfile").value;
  const silHostFilter = $("silHostFilter").value.trim();
  const debugMode = $("debugMode").checked;
  const enableValidationTrigger = $("enableValidationTrigger").checked;

  $("agentUrl").value = agentUrl;

  const granted = await requestLanOriginPermissionIfNeeded(agentUrl);
  if (!granted) {
    showFeedback("Autorisation réseau LAN refusée pour " + agentUrl, "warn");
  }

  await chrome.storage.local.set({
    agentUrl,
    localKey,
    silProfile,
    silHostFilter,
    debugMode,
    enableValidationTrigger,
  });

  showFeedback("Paramètres enregistrés — test de connexion…", "ok");
  const resp = await refreshHealth();
  if (resp && resp.status && resp.status.connected) {
    showFeedback("Connexion réussie à l'agent local Pharmakode ✓", "ok");
  }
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

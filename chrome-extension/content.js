/* global window, document, chrome */
/**
 * Content Script Pharmakode SIL Bridge.
 * Charge l'adaptateur correspondant au profil SIL configuré et observe silencieusement
 * UNIQUEMENT les champs d'identification et de mobile patient (conformité Loi 18-07).
 * Aucun envoi vers Internet : tout transite via chrome.runtime vers le Service Worker local.
 */
(function initPharmakodeContent(global) {
  "use strict";

  const U = global.PharmakodeUtils;
  const adapters = global.PharmakodeAdapters || {};
  if (!U || typeof chrome === "undefined" || !chrome.storage) return;

  const DEFAULT_SETTINGS = {
    silProfile: "auto", // "auto" | "elis" | "custom"
    debugMode: false,
    silHostFilter: "",
    enableValidationTrigger: false,
    customSelectors: null,
  };

  let settings = { ...DEFAULT_SETTINGS };
  let activeAdapter = null;
  let detachCurrent = null;
  const recentFingerprints = new Map();

  function isDebug() {
    return Boolean(settings.debugMode);
  }

  function log(...args) {
    if (isDebug()) {
      // eslint-disable-next-line no-console
      console.log("[Pharmakode][Content]", ...args);
    }
  }

  function hostMatchesFilter(href, filterStr) {
    const raw = String(filterStr || "").trim();
    if (!raw) return true;
    const lowerHref = String(href || "").toLowerCase();
    const tokens = raw
      .split(/[\s,;]+/)
      .map((s) => s.trim().toLowerCase())
      .filter(Boolean);
    if (!tokens.length) return true;
    return tokens.some((tok) => lowerHref.includes(tok));
  }

  function isDuplicateRecent(key, windowMs) {
    const now = Date.now();
    for (const [k, ts] of recentFingerprints.entries()) {
      if (now - ts > windowMs) recentFingerprints.delete(k);
    }
    const prev = recentFingerprints.get(key);
    if (prev && now - prev < windowMs) return true;
    recentFingerprints.set(key, now);
    return false;
  }

  function sendToBackground(type, payload) {
    try {
      chrome.runtime.sendMessage({ type, payload }, (resp) => {
        if (chrome.runtime.lastError) {
          log("Erreur communication background :", chrome.runtime.lastError.message);
          return;
        }
        log("Réponse agent local (" + type + ") :", resp);
      });
    } catch (err) {
      log("Impossible d'envoyer au Service Worker :", err);
    }
  }

  function handleCapture(payload) {
    const phone = U.normalizeDzPhone(payload.phone);
    if (!phone) return;
    if (!payload.nip && !payload.idp && !payload.nom) return;

    const fp = ["CAP", payload.idp || "", payload.nip || "", payload.nom || "", phone].join("|");
    if (isDuplicateRecent(fp, 5000)) return;

    sendToBackground("CAPTURE_PATIENT", {
      nip: payload.nip || "",
      idp: payload.idp || "",
      nom: payload.nom || "",
      prenom: payload.prenom || "",
      phone,
      source_sil: payload.source_sil || "generic",
    });
  }

  function handleValidated(payload) {
    if (!settings.enableValidationTrigger) return;
    if (!payload.idp && !payload.nip && !payload.nom) return;

    const fp = ["VAL", payload.idp || "", payload.nip || "", payload.nom || ""].join("|");
    if (isDuplicateRecent(fp, 10000)) return;

    sendToBackground("VALIDATION_EVENT", {
      nip: payload.nip || "",
      idp: payload.idp || "",
      nom: payload.nom || "",
      prenom: payload.prenom || "",
      phone: payload.phone ? U.normalizeDzPhone(payload.phone) || "" : "",
      url_portail: payload.url_portail || "",
      payment_ok: payload.payment_ok !== false,
      source_sil: payload.source_sil || "generic",
    });
  }

  function pickAdapter() {
    const profile = String(settings.silProfile || "auto").toLowerCase();
    if (profile === "elis" && adapters.elis) {
      return adapters.elis;
    }
    if (profile === "custom" && adapters.generic) {
      return adapters.generic;
    }
    // Mode "auto" : priorité à l'adaptateur spécialisé (eLIS), sinon générique
    if (adapters.elis && adapters.elis.matches(document, global.location)) {
      return adapters.elis;
    }
    return adapters.generic || null;
  }

  function mountAdapter() {
    if (detachCurrent) {
      try {
        detachCurrent();
      } catch (_err) {
        // Ignore
      }
      detachCurrent = null;
      activeAdapter = null;
    }

    if (!hostMatchesFilter(global.location.href, settings.silHostFilter)) {
      log("Page exclue par le filtre d'hôte SIL :", settings.silHostFilter);
      return;
    }

    const chosen = pickAdapter();
    if (!chosen) return;

    activeAdapter = chosen;
    detachCurrent = chosen.attach({
      doc: document,
      loc: global.location,
      onCapture: handleCapture,
      onValidated: handleValidated,
      isDebug,
      customSelectors: settings.silProfile === "custom" ? settings.customSelectors : null,
      enableValidationTrigger: Boolean(settings.enableValidationTrigger),
    });
  }

  function loadAndMount() {
    chrome.storage.local.get(
      ["silProfile", "debugMode", "silHostFilter", "enableValidationTrigger", "customSelectors"],
      (stored) => {
        settings = { ...DEFAULT_SETTINGS, ...(stored || {}) };
        mountAdapter();
      }
    );
  }

  chrome.storage.onChanged.addListener((changes, areaName) => {
    if (areaName !== "local") return;
    let mustRemount = false;
    for (const key of ["silProfile", "debugMode", "silHostFilter", "enableValidationTrigger", "customSelectors"]) {
      if (key in changes) {
        settings[key] = changes[key].newValue;
        mustRemount = true;
      }
    }
    if (mustRemount) {
      mountAdapter();
    }
  });

  // Inspection terrain déclenchée depuis le bouton « Inspecter l'onglet » de la popup
  chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
    if (!msg || msg.type !== "RUN_DEBUG_INSPECT") return false;
    const adapter = activeAdapter || pickAdapter();
    const report = adapter && typeof adapter.inspect === "function"
      ? adapter.inspect(document, global.location, settings.customSelectors)
      : { adapter: "none", error: "Aucun adaptateur actif" };

    // eslint-disable-next-line no-console
    console.group("[Pharmakode] Inspection terrain — " + global.location.href);
    // eslint-disable-next-line no-console
    console.table(report);
    // eslint-disable-next-line no-console
    console.groupEnd();

    sendResponse({ ok: true, url: global.location.href, report });
    return true;
  });

  loadAndMount();
})(window);

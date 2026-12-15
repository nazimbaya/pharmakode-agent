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
    silProfile: "auto", // "auto" | "elis" | "custom" | <id profil distant selectors.json>
    debugMode: false,
    silHostFilter: "",
    enableValidationTrigger: false,
    customSelectors: null,
    remoteSelectors: null,
  };

  let settings = { ...DEFAULT_SETTINGS };
  let activeSelection = null;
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

  function pickAdapterSelection() {
    const remoteCfg = settings.remoteSelectors && typeof settings.remoteSelectors === "object"
      ? settings.remoteSelectors
      : null;
    const remoteProfiles = (remoteCfg && remoteCfg.profiles) || {};
    const remoteVersion = (remoteCfg && remoteCfg.version) || "local";

    // Mettre à jour à chaud les sélecteurs eLIS si une surcharge distante est présente
    if (adapters.elis && typeof adapters.elis.applyRemoteProfile === "function") {
      adapters.elis.applyRemoteProfile(remoteProfiles.elis || null, remoteVersion);
    }

    const profile = String(settings.silProfile || "auto").toLowerCase();
    if (profile === "elis" && adapters.elis) {
      return { adapter: adapters.elis, remoteProfile: remoteProfiles.elis || null, remoteVersion };
    }
    if (profile === "custom" && adapters.generic) {
      return { adapter: adapters.generic, remoteProfile: null, remoteVersion };
    }

    // Profil SIL distant sélectionné explicitement dans la popup (ex: santymed, gestiumlab, softlam...)
    if (profile !== "auto" && remoteProfiles[profile]) {
      const explicitProf = remoteProfiles[profile];
      if (explicitProf.engine === "elis" && adapters.elis) {
        return { adapter: adapters.elis, remoteProfile: explicitProf, remoteVersion };
      }
      if (adapters.remote) {
        return { adapter: adapters.remote, remoteProfile: explicitProf, remoteVersion };
      }
    }

    // Mode "auto" : 1) Profil déclaratif distant qui matche l'URL/DOM, 2) eLIS, 3) générique
    if (adapters.remote && remoteCfg) {
      const matchedRemote = adapters.remote.findMatchingProfile(document, global.location, remoteCfg);
      if (matchedRemote) {
        return { adapter: adapters.remote, remoteProfile: matchedRemote, remoteVersion };
      }
    }
    if (adapters.elis && adapters.elis.matches(document, global.location)) {
      return { adapter: adapters.elis, remoteProfile: remoteProfiles.elis || null, remoteVersion };
    }
    if (adapters.generic) {
      return { adapter: adapters.generic, remoteProfile: null, remoteVersion };
    }
    return null;
  }

  function mountAdapter() {
    if (detachCurrent) {
      try {
        detachCurrent();
      } catch (_err) {
        // Ignore
      }
      detachCurrent = null;
      activeSelection = null;
    }

    if (!hostMatchesFilter(global.location.href, settings.silHostFilter)) {
      log("Page exclue par le filtre d'hôte SIL :", settings.silHostFilter);
      return;
    }

    const selection = pickAdapterSelection();
    if (!selection || !selection.adapter) return;

    activeSelection = selection;
    detachCurrent = selection.adapter.attach({
      doc: document,
      loc: global.location,
      onCapture: handleCapture,
      onValidated: handleValidated,
      isDebug,
      customSelectors: settings.silProfile === "custom" ? settings.customSelectors : null,
      enableValidationTrigger: Boolean(settings.enableValidationTrigger),
      remoteProfile: selection.remoteProfile,
      remoteVersion: selection.remoteVersion,
    });
  }

  function loadAndMount() {
    chrome.storage.local.get(
      ["silProfile", "debugMode", "silHostFilter", "enableValidationTrigger", "customSelectors", "remoteSelectors"],
      (stored) => {
        settings = { ...DEFAULT_SETTINGS, ...(stored || {}) };
        mountAdapter();
      }
    );
  }

  chrome.storage.onChanged.addListener((changes, areaName) => {
    if (areaName !== "local") return;
    let mustRemount = false;
    for (const key of [
      "silProfile",
      "debugMode",
      "silHostFilter",
      "enableValidationTrigger",
      "customSelectors",
      "remoteSelectors",
    ]) {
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
    const selection = activeSelection || pickAdapterSelection();
    const adapter = selection && selection.adapter;
    let report = { adapter: "none", error: "Aucun adaptateur actif" };
    if (adapter && typeof adapter.inspect === "function") {
      if (adapter.name === "remote") {
        report = adapter.inspect(document, global.location, selection.remoteProfile, selection.remoteVersion);
      } else {
        report = adapter.inspect(document, global.location, settings.customSelectors);
      }
    }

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

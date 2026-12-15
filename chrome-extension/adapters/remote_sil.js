/* global window, document, MutationObserver */
/**
 * Adaptateur déclaratif universel Pharmakode piloté par `selectors.json`.
 * Permet d'ajouter ou corriger à distance n'importe quel SIL web (Santymed, GestiumLAB,
 * SoftLAM, React, Vue, PHP, Laravel, etc.) en 2 minutes sans republier l'extension.
 *
 * Conformité Loi 18-07 : ne lit UNIQUEMENT que les champs d'identification (NIP/IDP/Nom/Prénom)
 * et le mobile patient. Aucune lecture des résultats d'analyses biologiques.
 */
(function initRemoteSilAdapter(global) {
  "use strict";

  const U = global.PharmakodeUtils;
  if (!U) return;

  function compileProfile(profile) {
    if (!profile || typeof profile !== "object") return null;
    return {
      id: String(profile.id || "remote").toLowerCase(),
      label: String(profile.label || profile.id || "SIL distant"),
      engine: profile.engine || "declarative",
      urlHints: U.compileRegexList(profile.urlHints, []),
      domHints: Array.isArray(profile.domHints) ? profile.domHints.filter((s) => typeof s === "string" && s.trim()) : [],
      accueilUrlPatterns: U.compileRegexList(profile.accueilUrlPatterns, [/accueil/i, /patient/i, /dossier/i]),
      validationUrlPatterns: U.compileRegexList(profile.validationUrlPatterns, [/validation/i, /valider/i, /biologiste/i]),
      accueil: profile.accueil && typeof profile.accueil === "object" ? profile.accueil : {},
      validation: profile.validation && typeof profile.validation === "object" ? profile.validation : {},
    };
  }

  function isValidationScreen(compiled, loc) {
    const path = String((loc && ((loc.pathname || "") + (loc.search || "") + (loc.hash || ""))) || "");
    return compiled.validationUrlPatterns.some((rx) => rx.test(path));
  }

  function profileMatchesPage(compiled, doc, loc) {
    if (!compiled || compiled.engine !== "declarative") return false;
    const href = String((loc && loc.href) || "");
    if (compiled.urlHints.length > 0 && compiled.urlHints.some((rx) => rx.test(href))) {
      return true;
    }
    if (compiled.domHints.length > 0 && doc && typeof doc.querySelector === "function") {
      for (const sel of compiled.domHints) {
        try {
          if (doc.querySelector(sel)) return true;
        } catch (_err) {
          // Ignore sélecteur CSS invalide
        }
      }
    }
    return false;
  }

  function extractFromSection(doc, sectionCfg) {
    const cfg = sectionCfg || {};
    const nipRes = U.readFirstSelectorValue(doc, cfg.nip || [], true);
    const idpRes = U.readFirstSelectorValue(doc, cfg.idp || [], true);
    const nomRes = U.readFirstSelectorValue(doc, cfg.nom || [], true);
    const preRes = U.readFirstSelectorValue(doc, cfg.prenom || [], true);
    const telRes = U.readFirstSelectorValue(doc, cfg.phone || [], true);
    const urlRes = cfg.portalUrl
      ? U.readFirstPortalUrl(doc, cfg.portalUrl)
      : { value: "", selector: null };

    return {
      nip: U.cleanId(nipRes.value),
      idp: U.cleanId(idpRes.value),
      nom: U.cleanText(nomRes.value),
      prenom: U.cleanText(preRes.value),
      phone: U.normalizeDzPhone(telRes.value),
      rawPhone: telRes.value,
      urlPortail: urlRes.value,
      matchedSelectors: {
        nip: nipRes.selector,
        idp: idpRes.selector,
        nom: nomRes.selector,
        prenom: preRes.selector,
        phone: telRes.selector,
        urlPortail: urlRes.selector,
      },
    };
  }

  function detectPaymentOk(doc, validationCfg) {
    const selectors = (validationCfg && validationCfg.paymentIndicators) || [];
    if (!selectors.length) return true;
    const res = U.readFirstSelectorValue(doc, selectors, true);
    if (!res.value) return true;
    const norm = U.normalizeForMatch(res.value);
    if (/(impaye|non paye|non regle|a payer|bloque)/.test(norm)) {
      return false;
    }
    const m = norm.match(/reste[^\d]*(\d+(?:[.,]\d+)?)/);
    if (m) {
      const reste = parseFloat(m[1].replace(",", "."));
      if (!Number.isNaN(reste) && reste > 0) return false;
    }
    return true;
  }

  function matchesButton(target, selectors, textPattern) {
    if (!target || !target.closest) return false;
    if (Array.isArray(selectors)) {
      for (const sel of selectors) {
        try {
          if (target.closest(sel)) return true;
        } catch (_err) {
          // Ignore
        }
      }
    }
    const clickable = target.closest('button, input[type="submit"], input[type="button"], a[role="button"], a');
    if (clickable && textPattern) {
      const label = U.normalizeForMatch(clickable.value || clickable.textContent || clickable.title || "");
      if (textPattern.test(label)) return true;
    }
    return false;
  }

  const RemoteSilAdapter = {
    name: "remote",

    findMatchingProfile(doc, loc, remoteConfig) {
      if (!remoteConfig || !remoteConfig.profiles || typeof remoteConfig.profiles !== "object") {
        return null;
      }
      for (const prof of Object.values(remoteConfig.profiles)) {
        const compiled = compileProfile(prof);
        if (profileMatchesPage(compiled, doc, loc)) {
          return prof;
        }
      }
      return null;
    },

    inspect(doc, loc, remoteProfile, version) {
      const compiled = compileProfile(remoteProfile);
      if (!compiled) {
        return { adapter: "remote", error: "Profil SIL distant introuvable." };
      }
      const onVal = isValidationScreen(compiled, loc) && Object.keys(compiled.validation).length > 0;
      const section = onVal ? compiled.validation : compiled.accueil;
      const extracted = extractFromSection(doc, section);
      return {
        adapter: "remote:" + compiled.id,
        label: compiled.label,
        selectorsVersion: version || "remote",
        screen: onVal ? "validation" : "accueil",
        nip: extracted.nip || "(non trouvé)",
        idp: extracted.idp || "(non trouvé)",
        nom: extracted.nom || "(non trouvé)",
        prenom: extracted.prenom || "(non trouvé)",
        phoneMasked: extracted.phone ? U.maskPhone(extracted.phone) : "(non trouvé / invalide)",
        urlPortail: extracted.urlPortail || "(aucun lien sur cet écran)",
        matchedSelectors: extracted.matchedSelectors,
      };
    },

    attach(ctx) {
      const { doc, loc, onCapture, onValidated, isDebug, enableValidationTrigger, remoteProfile, remoteVersion } = ctx;
      const compiled = compileProfile(remoteProfile);
      if (!compiled) {
        return function noopDetach() {};
      }

      const log = U.createLogger(isDebug, "SIL:" + compiled.id);
      const PENDING_STORAGE_KEY = "pharmakode_remote_pending_" + compiled.id;
      const PENDING_TTL_MS = 90000;
      let lastCapturedFp = "";

      function savePending(data) {
        if (!data || !data.phone || !data.nom) return;
        try {
          global.sessionStorage.setItem(
            PENDING_STORAGE_KEY,
            JSON.stringify({
              nomNorm: U.normalizeForMatch(data.nom),
              prenom: data.prenom || "",
              phone: data.phone,
              ts: Date.now(),
            })
          );
        } catch (_err) {
          // Ignore
        }
      }

      function resolvePending(data) {
        if (data.phone || (!data.nip && !data.idp)) return null;
        try {
          const raw = global.sessionStorage.getItem(PENDING_STORAGE_KEY);
          if (!raw) return null;
          const pending = JSON.parse(raw);
          if (!pending || !pending.phone || Date.now() - Number(pending.ts || 0) > PENDING_TTL_MS) {
            global.sessionStorage.removeItem(PENDING_STORAGE_KEY);
            return null;
          }
          const currentNom = U.normalizeForMatch(data.nom || "");
          if (!currentNom || !pending.nomNorm || currentNom === pending.nomNorm) {
            return pending;
          }
        } catch (_err) {
          // Ignore
        }
        return null;
      }

      function tryCapture(triggerName) {
        const data = extractFromSection(doc, compiled.accueil);

        if (!data.phone && (data.nip || data.idp)) {
          const pending = resolvePending(data);
          if (pending) {
            data.phone = pending.phone;
            if (!data.prenom && pending.prenom) data.prenom = pending.prenom;
          }
        }

        if (!data.phone || (!data.nip && !data.idp && !data.nom)) {
          return false;
        }

        if (triggerName === "form_submit" || triggerName === "click_save" || triggerName === "field_change") {
          savePending(data);
        }

        const fp = [data.nip, data.idp, data.nom, data.prenom, data.phone].join("|");
        if (fp === lastCapturedFp) return false;
        lastCapturedFp = fp;

        if (data.nip || data.idp) {
          try {
            global.sessionStorage.removeItem(PENDING_STORAGE_KEY);
          } catch (_err) {
            // Ignore
          }
        }

        log("Capture patient (" + triggerName + ") [v" + (remoteVersion || "remote") + "]", {
          nip: data.nip,
          idp: data.idp,
          nom: data.nom,
          prenom: data.prenom,
          phone: U.maskPhone(data.phone),
          selectors: data.matchedSelectors,
        });

        onCapture({
          nip: data.nip,
          idp: data.idp,
          nom: data.nom,
          prenom: data.prenom,
          phone: data.phone,
          source_sil: compiled.id,
        });
        return true;
      }

      function tryValidation(triggerName) {
        if (!enableValidationTrigger) return;
        const section = Object.keys(compiled.validation).length > 0 ? compiled.validation : compiled.accueil;
        const data = extractFromSection(doc, section);
        if (!data.idp && !data.nip && !data.nom) return;

        const paymentOk = detectPaymentOk(doc, compiled.validation);
        log("Validation détectée (" + triggerName + ")", {
          nip: data.nip,
          idp: data.idp,
          payment_ok: paymentOk,
        });
        onValidated({
          nip: data.nip,
          idp: data.idp,
          nom: data.nom,
          prenom: data.prenom,
          phone: data.phone || "",
          url_portail: data.urlPortail || "",
          payment_ok: paymentOk,
          source_sil: compiled.id,
        });
      }

      const handleSubmit = () => {
        if (isValidationScreen(compiled, loc)) {
          tryValidation("form_submit");
        } else {
          tryCapture("form_submit");
        }
      };

      const handleClick = (evt) => {
        const target = evt.target;
        if (isValidationScreen(compiled, loc)) {
          if (matchesButton(target, compiled.validation.validateButtons, /\bvalider\b|\bsigner\b/)) {
            tryValidation("click_valider");
          }
          return;
        }
        if (
          matchesButton(
            target,
            compiled.accueil.saveButtons,
            /\benregistrer\b|\bsauvegarder\b|\bsave\b|\bcreer\b|\bajouter\b|\bvalider\b/
          )
        ) {
          tryCapture("click_save");
        }
      };

      let blurTimer = null;
      const handleChange = (evt) => {
        if (isValidationScreen(compiled, loc)) return;
        if (!U.isAllowedIdentityInput(evt.target)) return;
        if (blurTimer) global.clearTimeout(blurTimer);
        blurTimer = global.setTimeout(() => {
          tryCapture("field_change");
        }, 600);
      };

      doc.addEventListener("submit", handleSubmit, true);
      doc.addEventListener("click", handleClick, true);
      doc.addEventListener("change", handleChange, true);

      let initTimer = null;
      if (!isValidationScreen(compiled, loc)) {
        initTimer = global.setTimeout(() => {
          tryCapture("page_load");
        }, 350);
      }

      let mutTimer = null;
      let observer = null;
      if (typeof MutationObserver !== "undefined" && doc.body) {
        observer = new MutationObserver(() => {
          if (isValidationScreen(compiled, loc)) return;
          if (mutTimer) global.clearTimeout(mutTimer);
          mutTimer = global.setTimeout(() => {
            const captured = tryCapture("dom_update");
            if (!captured && isDebug()) {
              log("DOM mis à jour — inspection :", RemoteSilAdapter.inspect(doc, loc, remoteProfile, remoteVersion));
            }
          }, 550);
        });
        observer.observe(doc.body, { childList: true, subtree: true });
      }

      log("Adaptateur distant '" + compiled.label + "' activé (v" + (remoteVersion || "remote") + ") sur", loc.href);

      return function detach() {
        doc.removeEventListener("submit", handleSubmit, true);
        doc.removeEventListener("click", handleClick, true);
        doc.removeEventListener("change", handleChange, true);
        if (observer) observer.disconnect();
        if (initTimer) global.clearTimeout(initTimer);
        if (blurTimer) global.clearTimeout(blurTimer);
        if (mutTimer) global.clearTimeout(mutTimer);
      };
    },
  };

  U.registerAdapter(RemoteSilAdapter);
})(window);

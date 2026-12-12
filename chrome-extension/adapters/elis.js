/* global window, document, MutationObserver */
/**
 * Adaptateur Pharmakode pour le SIL web eLIS (ASP.NET WebForms).
 *
 * CALIBRATION TERRAIN :
 * Tous les sélecteurs CSS / attributs sont isolés dans `ELIS_SELECTORS` ci-dessous.
 * En visite laboratoire, activez le mode Debug dans la popup et ouvrez DevTools (F12)
 * pour ajuster un sélecteur en 2 minutes si la version locale d'eLIS diffère.
 */
(function initElisAdapter(global) {
  "use strict";

  const U = global.PharmakodeUtils;
  if (!U) return;

  // =========================================================================
  // CONFIGURATION CENTRALISÉE DES SÉLECTEURS eLIS (ASP.NET)
  // =========================================================================
  const ELIS_SELECTORS = {
    // Détection des écrans eLIS (URL / chemin .aspx)
    // TODO: calibrer sur poste réel (vérifier le chemin exact IIS du laboratoire)
    urlHints: [/elis/i, /sil/i, /\.aspx(\?|$)/i],
    accueilUrlPatterns: [
      /accueil/i,
      /patient/i,
      /dossier/i,
      /demande/i,
      /enregistrement/i,
      /fichepatient/i,
    ],
    validationUrlPatterns: [
      /validation/i,
      /valider/i,
      /biologiste/i,
      /signature/i,
      /controle/i,
    ],

    // Champs d'identification sur l'écran Accueil Patient (.aspx)
    // Les contrôles ASP.NET utilisent souvent des préfixes `ctl00$ContentPlaceHolder1$...`
    // d'où l'usage de sélecteurs partiels `[id*="..."]` / `[name*="..."]`.
    accueil: {
      // TODO: calibrer sur poste réel
      nip: [
        'input[id*="txtNIP" i]',
        'input[id*="NIP" i]',
        'input[name*="NIP" i]',
        'input[id*="CodePatient" i]',
        'span[id*="lblNIP" i]',
      ],
      // TODO: calibrer sur poste réel
      idp: [
        'input[id*="txtIDP" i]',
        'input[id*="IDP" i]',
        'input[name*="IDP" i]',
        'input[id*="NumDossier" i]',
        'input[id*="NoDossier" i]',
        'input[id*="txtDossier" i]',
        'span[id*="lblIDP" i]',
        'span[id*="lblDossier" i]',
      ],
      // TODO: calibrer sur poste réel
      nom: [
        'input[id*="txtNom" i]:not([id*="Prenom" i])',
        'input[name*="Nom" i]:not([name*="Prenom" i])',
        'input[id*="NomPatient" i]',
      ],
      // TODO: calibrer sur poste réel
      prenom: [
        'input[id*="txtPrenom" i]',
        'input[id*="Prenom" i]',
        'input[name*="Prenom" i]',
      ],
      // TODO: calibrer sur poste réel
      phone: [
        'input[id*="txtTel" i]',
        'input[id*="Telephone" i]',
        'input[id*="Mobile" i]',
        'input[id*="GSM" i]',
        'input[name*="Tel" i]',
        'input[name*="Mobile" i]',
        'input[type="tel"]',
      ],
      // Boutons d'enregistrement / sauvegarde de la fiche patient
      // TODO: calibrer sur poste réel
      saveButtons: [
        'input[type="submit"][id*="Enregistrer" i]',
        'input[type="button"][id*="Enregistrer" i]',
        'button[id*="Enregistrer" i]',
        'input[type="submit"][id*="Save" i]',
        'input[type="submit"][id*="ValiderPatient" i]',
        'input[type="submit"][value*="Enregistrer" i]',
        'button[name*="Enregistrer" i]',
        'a[id*="btnEnregistrer" i]',
      ],
    },

    // Écran Validation.aspx (validation biologique par le médecin / pharmacien biologiste)
    validation: {
      // TODO: calibrer sur poste réel
      nip: [
        'span[id*="lblNIP" i]',
        'input[id*="txtNIP" i]',
        'input[id*="hdnNIP" i]',
        '[data-field="nip"]',
      ],
      // TODO: calibrer sur poste réel
      idp: [
        'span[id*="lblIDP" i]',
        'span[id*="lblDossier" i]',
        'span[id*="lblNumDossier" i]',
        'input[id*="txtIDP" i]',
        'input[id*="txtDossier" i]',
        '[data-field="idp"]',
      ],
      // TODO: calibrer sur poste réel
      nom: [
        'span[id*="lblNom" i]:not([id*="Prenom" i])',
        'input[id*="txtNom" i]:not([id*="Prenom" i])',
        '[data-field="nom"]',
      ],
      // TODO: calibrer sur poste réel
      prenom: [
        'span[id*="lblPrenom" i]',
        'input[id*="txtPrenom" i]',
        '[data-field="prenom"]',
      ],
      // TODO: calibrer sur poste réel
      phone: [
        'span[id*="lblTel" i]',
        'span[id*="lblMobile" i]',
        'input[id*="txtTel" i]',
      ],
      // Lien portail résultats éventuellement affiché sur Validation.aspx (facultatif)
      // TODO: calibrer sur poste réel
      portalUrl: [
        'a[id*="lnkPortail" i]',
        'a[id*="lnkResultat" i]',
        'a[href*="resultat" i]',
        'input[id*="txtUrlResultat" i]',
        'span[id*="lblLien" i]',
        '[data-field="url_portail"]',
      ],
      // Indicateur éventuel de règlement / impayé (facultatif)
      // TODO: calibrer sur poste réel
      paymentIndicators: [
        'span[id*="lblReste" i]',
        'span[id*="lblPaiement" i]',
        'span[id*="lblSolde" i]',
        '[data-field="payment_status"]',
      ],
      // Bouton "Valider" sur Validation.aspx
      // TODO: calibrer sur poste réel
      validateButtons: [
        'input[type="submit"][id*="btnValider" i]',
        'input[type="button"][id*="btnValider" i]',
        'button[id*="btnValider" i]',
        'input[type="submit"][value*="Valider" i]',
        'button[name*="Valider" i]',
        'a[id*="btnValider" i]',
      ],
    },
  };

  function isAspNetPage(doc, loc) {
    const href = String((loc && loc.href) || "");
    if (ELIS_SELECTORS.urlHints.some((rx) => rx.test(href))) return true;
    if (doc.querySelector('input[name="__VIEWSTATE"], input[name="__EVENTTARGET"]')) return true;
    return false;
  }

  function isValidationScreen(loc) {
    const path = String((loc && (loc.pathname + loc.search)) || "");
    return ELIS_SELECTORS.validationUrlPatterns.some((rx) => rx.test(path));
  }

  function extractFromSelectors(doc, sectionCfg, allowText) {
    const nipRes = U.readFirstSelectorValue(doc, sectionCfg.nip, allowText);
    const idpRes = U.readFirstSelectorValue(doc, sectionCfg.idp, allowText);
    const nomRes = U.readFirstSelectorValue(doc, sectionCfg.nom, allowText);
    const preRes = U.readFirstSelectorValue(doc, sectionCfg.prenom, allowText);
    const telRes = U.readFirstSelectorValue(doc, sectionCfg.phone, allowText);
    const urlRes = sectionCfg.portalUrl
      ? U.readFirstPortalUrl(doc, sectionCfg.portalUrl)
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

  function detectPaymentOk(doc) {
    const res = U.readFirstSelectorValue(doc, ELIS_SELECTORS.validation.paymentIndicators, true);
    if (!res.value) return true;
    const norm = U.normalizeForMatch(res.value);
    if (/(impaye|non paye|non regle|a payer|bloque)/.test(norm)) {
      return false;
    }
    // Si un "Reste à payer" numérique > 0 est affiché explicitement
    const m = norm.match(/reste[^\d]*(\d+(?:[.,]\d+)?)/);
    if (m) {
      const reste = parseFloat(m[1].replace(",", "."));
      if (!Number.isNaN(reste) && reste > 0) return false;
    }
    return true;
  }

  function matchesButton(target, selectors, textPattern) {
    if (!target || !target.closest) return false;
    for (const sel of selectors) {
      try {
        if (target.closest(sel)) return true;
      } catch (_err) {
        // Ignore
      }
    }
    const clickable = target.closest('button, input[type="submit"], input[type="button"], a');
    if (clickable && textPattern) {
      const label = U.normalizeForMatch(clickable.value || clickable.textContent || clickable.title || "");
      if (textPattern.test(label)) return true;
    }
    return false;
  }

  const ElisAdapter = {
    name: "elis",
    selectors: ELIS_SELECTORS,

    matches(doc, loc) {
      if (!isAspNetPage(doc, loc)) return false;
      const href = String((loc && loc.href) || "");
      if (/elis/i.test(href)) return true;
      const data = extractFromSelectors(doc, ELIS_SELECTORS.accueil, true);
      const foundCount = [data.nip, data.idp, data.phone, data.nom].filter(Boolean).length;
      if (foundCount >= 2) return true;
      return isValidationScreen(loc);
    },

    inspect(doc, loc) {
      const onVal = isValidationScreen(loc);
      const section = onVal ? ELIS_SELECTORS.validation : ELIS_SELECTORS.accueil;
      const extracted = extractFromSelectors(doc, section, true);
      return {
        adapter: "elis",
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
      const { doc, loc, onCapture, onValidated, isDebug, enableValidationTrigger } = ctx;
      const log = U.createLogger(isDebug, "eLIS");

      function tryCapture(triggerName) {
        const data = extractFromSelectors(doc, ELIS_SELECTORS.accueil, true);
        if (!data.phone || (!data.nip && !data.idp && !data.nom)) {
          log("Capture ignorée (" + triggerName + ") : champs incomplets", {
            nip: Boolean(data.nip),
            idp: Boolean(data.idp),
            nom: Boolean(data.nom),
            phoneValide: Boolean(data.phone),
          });
          return false;
        }
        log("Capture patient (" + triggerName + ")", {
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
          source_sil: "elis",
        });
        return true;
      }

      function tryValidation(triggerName) {
        if (!enableValidationTrigger) return;
        const data = extractFromSelectors(doc, ELIS_SELECTORS.validation, true);
        if (!data.idp && !data.nip && !data.nom) {
          log("Validation ignorée (" + triggerName + ") : aucun identifiant patient trouvé.");
          return;
        }
        const paymentOk = detectPaymentOk(doc);
        log("Événement validation détecté (" + triggerName + ")", {
          nip: data.nip,
          idp: data.idp,
          nom: data.nom,
          prenom: data.prenom,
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
          source_sil: "elis",
        });
      }

      const handleSubmit = () => {
        if (isValidationScreen(loc)) {
          tryValidation("form_submit");
        } else {
          tryCapture("form_submit");
        }
      };

      const handleClick = (evt) => {
        const target = evt.target;
        if (isValidationScreen(loc)) {
          if (matchesButton(target, ELIS_SELECTORS.validation.validateButtons, /\bvalider\b|\bsigner\b/)) {
            tryValidation("click_valider");
          }
          return;
        }
        if (matchesButton(target, ELIS_SELECTORS.accueil.saveButtons, /\benregistrer\b|\bsauvegarder\b|\bcreer\b|\bajouter\b|\bvalider\b/)) {
          tryCapture("click_enregistrer");
        }
      };

      let blurTimer = null;
      const handleChange = (evt) => {
        if (isValidationScreen(loc)) return;
        const el = evt.target;
        if (!U.isAllowedIdentityInput(el)) return;
        if (blurTimer) global.clearTimeout(blurTimer);
        blurTimer = global.setTimeout(() => {
          tryCapture("field_change");
        }, 600);
      };

      doc.addEventListener("submit", handleSubmit, true);
      doc.addEventListener("click", handleClick, true);
      doc.addEventListener("change", handleChange, true);

      // Surveille les mises à jour AJAX (UpdatePanel ASP.NET) sans surcharger le DOM
      let mutTimer = null;
      const observer = new MutationObserver(() => {
        if (isValidationScreen(loc)) return;
        if (mutTimer) global.clearTimeout(mutTimer);
        mutTimer = global.setTimeout(() => {
          if (isDebug()) {
            log("UpdatePanel / DOM mis à jour — inspection rapide :", ElisAdapter.inspect(doc, loc));
          }
        }, 900);
      });
      if (doc.body) {
        observer.observe(doc.body, { childList: true, subtree: true });
      }

      log("Adaptateur eLIS activé sur", loc.href);

      return function detach() {
        doc.removeEventListener("submit", handleSubmit, true);
        doc.removeEventListener("click", handleClick, true);
        doc.removeEventListener("change", handleChange, true);
        observer.disconnect();
        if (blurTimer) global.clearTimeout(blurTimer);
        if (mutTimer) global.clearTimeout(mutTimer);
      };
    },
  };

  U.registerAdapter(ElisAdapter);
})(window);

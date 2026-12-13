/* global window, document, MutationObserver */
/**
 * Adaptateur heuristique générique Pharmakode (compatible formulaires classiques, AJAX et SPA).
 * Détecte automatiquement les champs standard : NIP, IDP/Dossier, Téléphone/Mobile/GSM, Nom, Prénom.
 * Peut être surchargé par des sélecteurs personnalisés (`customSelectors`) en mode `custom`.
 */
(function initGenericAdapter(global) {
  "use strict";

  const U = global.PharmakodeUtils;
  if (!U) return;

  const GENERIC_RULES = {
    phone: /\b(telephone|tel|mobile|gsm|portable|whatsapp|cell|num.*tel)\b/,
    nip: /\b(nip|identifiant\s*permanent|id\s*patient|code\s*patient|matricule)\b/,
    idp: /\b(idp|dossier|num.*dossier|n[°o]?\s*dossier|demande|echantillon|reference|ref\s*bilan)\b/,
    prenom: /\b(prenom|first\s*name|given\s*name)\b/,
    nom: /\b(nom|last\s*name|family\s*name|patronyme)\b/,
    saveButton: /\b(enregistrer|sauvegarder|save|valider|confirmer|creer|ajouter|modifier|ok)\b/,
    validateButton: /\b(valider\s*(le\s*)?(bilan|dossier|resultat)|validation\s*biologique|signer)\b/,
  };

  function classifyInput(input) {
    if (!U.isAllowedIdentityInput(input)) return null;
    const type = (input.type || "text").toLowerCase();
    const label = U.getLabelTextForInput(input);

    if (type === "tel" || GENERIC_RULES.phone.test(label)) return "phone";
    if (GENERIC_RULES.nip.test(label)) return "nip";
    if (GENERIC_RULES.idp.test(label)) return "idp";
    if (GENERIC_RULES.prenom.test(label)) return "prenom";
    // Éviter que "nom d'utilisateur" ou "nom du laboratoire" soit pris pour le nom du patient
    if (
      GENERIC_RULES.nom.test(label) &&
      !/(utilisateur|user|login|labo|laboratoire|medecin|prescripteur|docteur|prenom)/.test(label)
    ) {
      return "nom";
    }
    return null;
  }

  function extractHeuristic(root, customSelectors) {
    const result = {
      nip: "",
      idp: "",
      nom: "",
      prenom: "",
      phone: null,
      matchedFields: {},
    };

    // 1. Priorité aux sélecteurs personnalisés éventuels (mode custom)
    if (customSelectors && typeof customSelectors === "object") {
      for (const field of ["nip", "idp", "nom", "prenom", "phone"]) {
        const sel = customSelectors[field];
        if (!sel) continue;
        const found = U.readFirstSelectorValue(root, [sel], true);
        if (found.value) {
          if (field === "phone") {
            const norm = U.normalizeDzPhone(found.value);
            if (norm) {
              result.phone = norm;
              result.matchedFields.phone = "custom:" + sel;
            }
          } else if (field === "nip" || field === "idp") {
            result[field] = U.cleanId(found.value);
            result.matchedFields[field] = "custom:" + sel;
          } else {
            result[field] = U.cleanText(found.value);
            result.matchedFields[field] = "custom:" + sel;
          }
        }
      }
    }

    // 2. Complétion heuristique sur les <input> visibles uniquement
    const inputs = root.querySelectorAll("input");
    for (const input of inputs) {
      if (!U.isAllowedIdentityInput(input)) continue;
      const val = String(input.value || "").trim();
      if (!val) continue;

      const kind = classifyInput(input);
      if (!kind) continue;

      if (kind === "phone" && !result.phone) {
        const norm = U.normalizeDzPhone(val);
        if (norm) {
          result.phone = norm;
          result.matchedFields.phone = input.name || input.id || input.placeholder || "input[tel]";
        }
      } else if ((kind === "nip" || kind === "idp") && !result[kind]) {
        result[kind] = U.cleanId(val);
        result.matchedFields[kind] = input.name || input.id || input.placeholder || kind;
      } else if ((kind === "nom" || kind === "prenom") && !result[kind]) {
        result[kind] = U.cleanText(val);
        result.matchedFields[kind] = input.name || input.id || input.placeholder || kind;
      }
    }

    return result;
  }

  function hasPatientForm(doc) {
    const inputs = doc.querySelectorAll("input");
    let hasPhone = false;
    let hasIdOrName = false;
    for (const inp of inputs) {
      const kind = classifyInput(inp);
      if (kind === "phone") hasPhone = true;
      if (kind === "nip" || kind === "idp" || kind === "nom") hasIdOrName = true;
      if (hasPhone && hasIdOrName) return true;
    }
    return false;
  }

  const GenericAdapter = {
    name: "generic",
    rules: GENERIC_RULES,

    matches(doc) {
      return hasPatientForm(doc);
    },

    inspect(doc, _loc, customSelectors) {
      const data = extractHeuristic(doc, customSelectors);
      return {
        adapter: "generic",
        hasPatientForm: hasPatientForm(doc),
        nip: data.nip || "(non trouvé)",
        idp: data.idp || "(non trouvé)",
        nom: data.nom || "(non trouvé)",
        prenom: data.prenom || "(non trouvé)",
        phoneMasked: data.phone ? U.maskPhone(data.phone) : "(non trouvé / invalide)",
        matchedFields: data.matchedFields,
      };
    },

    attach(ctx) {
      const { doc, loc, onCapture, onValidated, isDebug, customSelectors, enableValidationTrigger } = ctx;
      const log = U.createLogger(isDebug, "Generic");
      let lastCapturedFp = "";

      function scanRoot(root, triggerName) {
        const scope = root && root.querySelectorAll ? root : doc;
        const data = extractHeuristic(scope, customSelectors);
        if (!data.phone || (!data.nip && !data.idp && !data.nom)) {
          return false;
        }
        const fp = [data.nip, data.idp, data.nom, data.prenom, data.phone].join("|");
        if (fp === lastCapturedFp) {
          return false;
        }
        lastCapturedFp = fp;
        log("Capture patient (" + triggerName + ")", {
          nip: data.nip,
          idp: data.idp,
          nom: data.nom,
          prenom: data.prenom,
          phone: U.maskPhone(data.phone),
          fields: data.matchedFields,
        });
        onCapture({
          nip: data.nip,
          idp: data.idp,
          nom: data.nom,
          prenom: data.prenom,
          phone: data.phone,
          source_sil: customSelectors ? "custom" : "generic",
        });
        return true;
      }

      const handleSubmit = (evt) => {
        const form = evt.target && evt.target.tagName === "FORM" ? evt.target : doc;
        if (!scanRoot(form, "form_submit")) {
          scanRoot(doc, "form_submit_doc");
        }
      };

      const handleClick = (evt) => {
        const clickable = evt.target && evt.target.closest
          ? evt.target.closest('button, input[type="submit"], input[type="button"], a[role="button"]')
          : null;
        if (!clickable) return;

        const label = U.normalizeForMatch(clickable.value || clickable.textContent || clickable.title || "");
        if (enableValidationTrigger && GENERIC_RULES.validateButton.test(label)) {
          const data = extractHeuristic(doc, customSelectors);
          if (data.idp || data.nip || data.nom) {
            log("Validation générique détectée", { idp: data.idp, nip: data.nip });
            onValidated({
              nip: data.nip,
              idp: data.idp,
              nom: data.nom,
              prenom: data.prenom,
              phone: data.phone || "",
              payment_ok: true,
              source_sil: customSelectors ? "custom" : "generic",
            });
          }
          return;
        }

        if (GENERIC_RULES.saveButton.test(label)) {
          const scope = clickable.closest("form, .modal, [role='dialog']") || doc;
          if (!scanRoot(scope, "click_save")) {
            scanRoot(doc, "click_save_doc");
          }
        }
      };

      let debounceTimer = null;
      const handleChange = (evt) => {
        if (!U.isAllowedIdentityInput(evt.target)) return;
        const kind = classifyInput(evt.target);
        if (!kind) return;
        if (debounceTimer) global.clearTimeout(debounceTimer);
        debounceTimer = global.setTimeout(() => {
          const scope = evt.target.closest("form, .modal, [role='dialog']") || doc;
          scanRoot(scope, "input_change");
        }, 700);
      };

      // Capture initiale au chargement d'une fiche patient déjà remplie
      const initTimer = global.setTimeout(() => {
        scanRoot(doc, "page_load");
      }, 400);

      // Support SPA / modales / ID généré après sauvegarde AJAX
      let mutTimer = null;
      const observer = new MutationObserver(() => {
        if (mutTimer) global.clearTimeout(mutTimer);
        mutTimer = global.setTimeout(() => {
          const captured = scanRoot(doc, "dom_update");
          if (!captured && isDebug() && hasPatientForm(doc)) {
            log("Formulaire patient détecté après mutation DOM :", GenericAdapter.inspect(doc, loc, customSelectors));
          }
        }, 650);
      });

      doc.addEventListener("submit", handleSubmit, true);
      doc.addEventListener("click", handleClick, true);
      doc.addEventListener("change", handleChange, true);
      if (doc.body) {
        observer.observe(doc.body, { childList: true, subtree: true });
      }

      log("Adaptateur générique prêt sur", loc.href);

      return function detach() {
        doc.removeEventListener("submit", handleSubmit, true);
        doc.removeEventListener("click", handleClick, true);
        doc.removeEventListener("change", handleChange, true);
        observer.disconnect();
        global.clearTimeout(initTimer);
        if (debounceTimer) global.clearTimeout(debounceTimer);
        if (mutTimer) global.clearTimeout(mutTimer);
      };
    },
  };

  U.registerAdapter(GenericAdapter);
})(window);

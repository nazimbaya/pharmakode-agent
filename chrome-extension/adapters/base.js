/* global window, document */
/**
 * Interface commune et utilitaires stricts pour les adaptateurs SIL Pharmakode.
 * Conformité Loi 18-07 : ne lit JAMAIS les résultats biologiques ni les notes médicales.
 */
(function initPharmakodeBase(global) {
  "use strict";

  const registry = (global.PharmakodeAdapters = global.PharmakodeAdapters || {});

  /**
   * Normalise strictement un numéro mobile algérien vers +213[567]XXXXXXXX.
   * Rejette les fixes (02x, 03x, 04x) et tout format invalide.
   */
  function normalizeDzPhone(raw) {
    const str = String(raw || "").trim();
    if (!str) return null;

    const cleaned = str.replace(/^\+?0*213\s*\(\s*0\s*\)/, "213");
    let digits = cleaned.replace(/\D+/g, "");
    if (!digits) return null;

    if (digits.startsWith("00213")) {
      digits = digits.slice(5);
    } else if (digits.startsWith("213")) {
      digits = digits.slice(3);
    }

    if (digits.startsWith("0") && digits.length === 10) {
      digits = digits.slice(1);
    }

    if (digits.length === 9 && /^[567]/.test(digits)) {
      return "+213" + digits;
    }
    return null;
  }

  function maskPhone(phone) {
    const norm = normalizeDzPhone(phone);
    if (!norm) return "(invalide)";
    return "***" + norm.slice(-4);
  }

  function cleanId(raw) {
    return String(raw || "")
      .trim()
      .toUpperCase()
      .replace(/\s+/g, "")
      .slice(0, 64);
  }

  function cleanText(raw) {
    return String(raw || "")
      .replace(/\s+/g, " ")
      .trim()
      .slice(0, 80);
  }

  function normalizeForMatch(str) {
    return String(str || "")
      .normalize("NFD")
      .replace(/[\u0300-\u036f]/g, "")
      .toLowerCase()
      .trim();
  }

  /**
   * Garde-fou confidentialité : exclut les champs non pertinents ou médicaux
   * (mots de passe, textarea, tableaux de résultats biologiques).
   */
  function isAllowedIdentityInput(el) {
    if (!el || el.disabled) return false;
    const tag = (el.tagName || "").toUpperCase();
    if (tag !== "INPUT") return false;
    const type = (el.type || "text").toLowerCase();
    if (!["text", "tel", "number", "search"].includes(type)) return false;

    const meta = normalizeForMatch(
      [el.id, el.name, el.placeholder, el.getAttribute("aria-label")].join(" ")
    );
    if (/(resultat|analyse|biolog|commentaire|observation|diagnostic|conclusion|valeur|norme|unite)/.test(meta)) {
      return false;
    }
    return true;
  }

  function isElementVisible(el) {
    if (!el || !el.getBoundingClientRect) return false;
    const style = global.getComputedStyle ? global.getComputedStyle(el) : null;
    if (style && (style.display === "none" || style.visibility === "hidden")) return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 || rect.height > 0;
  }

  /**
   * Récupère le texte de label associé à un champ <input> (HTML standard ou tableaux ASP.NET).
   */
  function getLabelTextForInput(input) {
    const parts = [];
    if (!input) return "";

    if (input.id) {
      try {
        const explicit = document.querySelector('label[for="' + CSS.escape(input.id) + '"]');
        if (explicit && explicit.textContent) parts.push(explicit.textContent);
      } catch (_err) {
        // Ignore invalid CSS selector edge cases
      }
    }

    const parentLabel = input.closest("label");
    if (parentLabel && parentLabel.textContent) {
      parts.push(parentLabel.textContent);
    }

    const cell = input.closest("td, th, .form-group, .field, .row");
    if (cell) {
      const prev = cell.previousElementSibling;
      if (prev && prev.textContent && prev.textContent.length < 80) {
        parts.push(prev.textContent);
      }
      const lbl = cell.querySelector("label, .label, .control-label");
      if (lbl && lbl.textContent && lbl.textContent.length < 80) {
        parts.push(lbl.textContent);
      }
    }

    const prevSib = input.previousElementSibling;
    if (prevSib && prevSib.textContent && prevSib.textContent.length < 60) {
      parts.push(prevSib.textContent);
    }

    if (input.placeholder) parts.push(input.placeholder);
    if (input.getAttribute("aria-label")) parts.push(input.getAttribute("aria-label"));
    if (input.title) parts.push(input.title);
    if (input.name) parts.push(input.name);
    if (input.id) parts.push(input.id);

    return normalizeForMatch(parts.join(" "));
  }

  function readFirstSelectorValue(root, selectors, allowTextElement) {
    if (!Array.isArray(selectors) || !root) return { value: "", selector: null, element: null };
    for (const sel of selectors) {
      if (!sel || typeof sel !== "string") continue;
      let nodes;
      try {
        nodes = root.querySelectorAll(sel);
      } catch (_err) {
        continue;
      }
      for (const el of nodes) {
        const tag = (el.tagName || "").toUpperCase();
        if (tag === "INPUT" || tag === "SELECT") {
          const val = String(el.value || "").trim();
          if (val) return { value: val, selector: sel, element: el };
        } else if (allowTextElement) {
          const txt = cleanText(el.textContent || "");
          if (txt && txt.length <= 80) return { value: txt, selector: sel, element: el };
        }
      }
    }
    return { value: "", selector: null, element: null };
  }

  function readFirstPortalUrl(root, selectors) {
    if (!Array.isArray(selectors) || !root) return { value: "", selector: null };
    for (const sel of selectors) {
      if (!sel || typeof sel !== "string") continue;
      let nodes;
      try {
        nodes = root.querySelectorAll(sel);
      } catch (_err) {
        continue;
      }
      for (const el of nodes) {
        const candidates = [];
        if (el.href) candidates.push(String(el.href).trim());
        if (el.value) candidates.push(String(el.value).trim());
        if (el.textContent) candidates.push(String(el.textContent).trim());
        for (const cand of candidates) {
          const match = cand.match(/https?:\/\/[^\s"'<>]+/i);
          if (match) {
            return { value: match[0].replace(/[.,;]+$/, ""), selector: sel };
          }
        }
      }
    }
    return { value: "", selector: null };
  }

  function compileRegexList(patterns, fallbackRegexes) {
    const out = [];
    if (Array.isArray(patterns)) {
      for (const pat of patterns) {
        if (pat instanceof RegExp) {
          out.push(pat);
        } else if (typeof pat === "string" && pat.trim()) {
          try {
            out.push(new RegExp(pat.trim(), "i"));
          } catch (_err) {
            // Ignore regex distante invalide
          }
        }
      }
    }
    if (out.length > 0) return out;
    return Array.isArray(fallbackRegexes) ? fallbackRegexes.slice() : [];
  }

  function mergeSelectorLists(remoteList, fallbackList) {
    const seen = new Set();
    const out = [];
    for (const src of [remoteList, fallbackList]) {
      if (!Array.isArray(src)) continue;
      for (const sel of src) {
        if (typeof sel !== "string") continue;
        const clean = sel.trim();
        if (!clean || seen.has(clean)) continue;
        seen.add(clean);
        out.push(clean);
      }
    }
    return out;
  }

  function mergeSelectorSections(remoteSection, fallbackSection) {
    const r = remoteSection && typeof remoteSection === "object" ? remoteSection : {};
    const f = fallbackSection && typeof fallbackSection === "object" ? fallbackSection : {};
    const keys = new Set([...Object.keys(f), ...Object.keys(r)]);
    const merged = {};
    for (const k of keys) {
      merged[k] = mergeSelectorLists(r[k], f[k]);
    }
    return merged;
  }

  function createLogger(isDebugFn, tag) {
    return function log(...args) {
      if (typeof isDebugFn === "function" && isDebugFn()) {
        // eslint-disable-next-line no-console
        console.log("[Pharmakode][" + tag + "]", ...args);
      }
    };
  }

  function registerAdapter(adapter) {
    if (!adapter || !adapter.name) {
      throw new Error("Adaptateur SIL invalide : propriété 'name' requise.");
    }
    registry[adapter.name] = adapter;
  }

  global.PharmakodeUtils = {
    normalizeDzPhone,
    maskPhone,
    cleanId,
    cleanText,
    normalizeForMatch,
    isAllowedIdentityInput,
    isElementVisible,
    getLabelTextForInput,
    readFirstSelectorValue,
    readFirstPortalUrl,
    compileRegexList,
    mergeSelectorLists,
    mergeSelectorSections,
    createLogger,
    registerAdapter,
  };
})(window);

(args) => {
  const maxElements = args.maxElements || 90;
  const maxText = args.maxText || 6000;
  const clean = (value, limit) => String(value == null ? "" : value).replace(/\s+/g, " ").trim().slice(0, limit || 300);
  const textClean = (value) => String(value == null ? "" : value)
    .replace(/[ \t\f\v]+/g, " ")
    .replace(/\n{3,}/g, "\n\n")
    .trim();

  const isVisible = (el) => {
    const style = window.getComputedStyle(el);
    if (!style || style.display === "none" || style.visibility === "hidden" || parseFloat(style.opacity || "1") === 0) return false;
    const r = el.getBoundingClientRect();
    return r.width >= 1 && r.height >= 1;
  };

  const bboxOf = (el) => {
    const r = el.getBoundingClientRect();
    const left = Math.max(0, Math.floor(r.left));
    const top = Math.max(0, Math.floor(r.top));
    const right = Math.min(window.innerWidth, Math.ceil(r.right));
    const bottom = Math.min(window.innerHeight, Math.ceil(r.bottom));
    if (right - left < 1 || bottom - top < 1) return null;
    return { x: left, y: top, width: right - left, height: bottom - top };
  };

  const textWithoutOwnText = () => "";

  const accessibleName = (el) => {
    const labelledBy = el.getAttribute("aria-labelledby");
    if (labelledBy) {
      const parts = labelledBy.split(/\s+/).map((id) => {
        const n = document.getElementById(id);
        return n ? n.textContent : "";
      }).filter(Boolean);
      if (parts.length) return clean(parts.join(" "), 160);
    }
    const ariaLabel = el.getAttribute("aria-label");
    if (ariaLabel && clean(ariaLabel, 160)) return clean(ariaLabel, 160);
    if (el.labels && el.labels.length) {
      const labels = Array.from(el.labels).map((l) => l.textContent).filter(Boolean);
      if (labels.length) return clean(labels.join(" "), 160);
    }
    const tag = el.tagName;
    const type = (el.getAttribute("type") || "").toLowerCase();
    if (tag === "INPUT" && ["submit", "button", "reset", "image"].includes(type)) {
      const own = el.getAttribute("value") || el.getAttribute("alt") || "";
      if (clean(own, 160)) return clean(own, 160);
    }
    if (tag === "INPUT" || tag === "SELECT" || tag === "TEXTAREA") {
      const ph = el.getAttribute("placeholder");
      if (ph && clean(ph, 160)) return clean(ph, 160);
    } else {
      const own = el.innerText || el.textContent || "";
      if (clean(own, 160)) return clean(own, 160);
    }
    const title = el.getAttribute("title");
    if (title && clean(title, 160)) return clean(title, 160);
    const nameAttr = el.getAttribute("name");
    if (nameAttr && clean(nameAttr, 160)) return clean(nameAttr, 160);
    return "(unnamed)";
  };

  const roleFor = (el) => {
    const explicit = (el.getAttribute("role") || "").split(/\s+/)[0].toLowerCase();
    if (explicit) return explicit;
    const tag = el.tagName;
    if (tag === "A") return "link";
    if (tag === "BUTTON" || tag === "SUMMARY") return "button";
    if (tag === "SELECT") return "combobox";
    if (tag === "TEXTAREA") return "textbox";
    if (tag === "INPUT") {
      const type = (el.getAttribute("type") || "text").toLowerCase();
      if (type === "checkbox") return "checkbox";
      if (type === "radio") return "radio";
      if (type === "range") return "slider";
      if (["submit", "button", "reset", "image", "file"].includes(type)) return "button";
      return "textbox";
    }
    if (el.isContentEditable) return "textbox";
    return "generic";
  };

  const SENSITIVE_RE = /(password|passwd|passcode|pwd|cvv|cvc|csc|card[\s_-]?(number|holder|expiry|expiration|code)|credit[\s_-]?card|debit[\s_-]?card|security[\s_-]?code|ssn|social[\s_-]?security|api[\s_-]?key|access[\s_-]?token|refresh[\s_-]?token|secret|pin\b|iban|routing[\s_-]?number|bank[\s_-]?account|one[\s_-]?time[\s_-]?code)/i;

  const isSensitive = (el, name) => {
    if (/^[Pp]assword$/.test(el.getAttribute("type") || "")) return true;
    if (el.hasAttribute("data-agent-sensitive")) return true;
    const autocomplete = (el.getAttribute("autocomplete") || "").toLowerCase();
    if (/(^|\s)(cc-[a-z-]+|current-password|new-password|one-time-code)(\s|$)/.test(autocomplete)) return true;
    const parts = [
      el.getAttribute("name") || "",
      el.getAttribute("id") || "",
      el.getAttribute("placeholder") || "",
      autocomplete,
      el.getAttribute("aria-label") || "",
      name || "",
    ];
    return SENSITIVE_RE.test(parts.join(" "));
  };

  const selector = [
    "a[href]", "button", "input:not([type='hidden'])", "select", "textarea",
    "[role='button']", "[role='link']", "[role='tab']", "[role='menuitem']",
    "[role='checkbox']", "[role='radio']", "[role='combobox']", "[role='textbox']",
    "[contenteditable='true']", "summary",
  ].join(",");

  const rawElements = Array.from(document.querySelectorAll(selector));
  const seen = new Set();
  const elements = [];
  const links = [];
  const buttons = [];
  const formFields = [];
  const forms = new Map();
  const formState = window.__agentForms || (window.__agentForms = { n: 0 });
  const refState = window.__agentRefs || (window.__agentRefs = { n: 0 });

  const formKeyFor = (form) => {
    if (!form) return null;
    let key = form.getAttribute("data-agent-form");
    if (!key) {
      formState.n += 1;
      key = "f" + formState.n;
      form.setAttribute("data-agent-form", key);
    }
    return key;
  };

  for (const el of rawElements) {
    if (seen.has(el) || el.closest("[data-agent-mask]")) continue;
    seen.add(el);
    if (!isVisible(el)) continue;
    const bbox = bboxOf(el);
    if (!bbox) continue;
    if (elements.length >= maxElements) break;

    let id = el.getAttribute("data-agent-id");
    if (!id) {
      refState.n += 1;
      id = "e" + refState.n;
      el.setAttribute("data-agent-id", id);
    }

    const tag = el.tagName;
    const typeAttr = tag === "INPUT" ? (el.getAttribute("type") || "text").toLowerCase() : (tag === "BUTTON" ? (el.getAttribute("type") || "submit").toLowerCase() : "");
    const role = roleFor(el);
    const name = accessibleName(el);
    const sensitive = ["INPUT", "TEXTAREA", "SELECT"].includes(tag) || el.isContentEditable
      ? isSensitive(el, name) : false;
    const form = el.form || el.closest("form");
    let submitsForm = false;
    if (form) {
      if (tag === "BUTTON" && ["", "submit"].includes(typeAttr)) submitsForm = true;
      if (tag === "INPUT" && ["submit", "image"].includes(typeAttr)) submitsForm = true;
    }
    const formId = form ? formKeyFor(form) : null;

    const entry = {
      id, role, name, tag: tag.toLowerCase(),
      bbox,
    };
    if (typeAttr) entry.type = typeAttr;
    if (tag === "A" && el.hasAttribute("href")) entry.href = String(el.href || "").slice(0, 1000);
    if (el.target === "_blank") entry.opensNewTab = true;
    if (formId) entry.formId = formId;
    if (submitsForm) entry.submitsForm = true;
    if (el.disabled) entry.disabled = true;
    if (el.required) entry.required = true;
    if (tag === "INPUT" && ["checkbox", "radio"].includes(typeAttr)) entry.checked = !!el.checked;
    if (tag === "SELECT") {
      entry.options = Array.from(el.options).slice(0, 30).map((o) => ({ value: clean(o.value, 80), label: clean(o.textContent, 100), selected: o.selected }));
    }
    if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") {
      const rawValue = String(el.value == null ? "" : el.value);
      entry.value = sensitive ? (rawValue ? "[redacted]" : "") : rawValue.slice(0, 160);
    } else if (el.isContentEditable) {
      const text = String(el.innerText || "");
      entry.value = sensitive ? (text ? "[redacted]" : "") : text.slice(0, 160);
    }
    if (sensitive) entry.sensitive = true;
    const placeholder = el.getAttribute("placeholder");
    if (placeholder) entry.placeholder = clean(placeholder, 120);

    elements.push(entry);

    if (formId) {
      if (!forms.has(formId)) {
        forms.set(formId, {
          id: formId,
          action: String(form.action || window.location.href).slice(0, 1000),
          method: String(form.getAttribute("method") || "get").toUpperCase(),
          fieldIds: [],
          submitIds: [],
        });
      }
      const formInfo = forms.get(formId);
      if (submitsForm) formInfo.submitIds.push(id);
      else if (["INPUT", "TEXTAREA", "SELECT"].includes(tag) || el.isContentEditable) formInfo.fieldIds.push(id);
    }

    if (role === "link" || tag === "A") links.push(id);
    if (role === "button") buttons.push(id);
    if (["INPUT", "TEXTAREA", "SELECT"].includes(tag) || el.isContentEditable) {
      if (!submitsForm) formFields.push(id);
    }
  }

  const headings = [];
  for (const h of Array.from(document.querySelectorAll("h1,h2,h3,h4,h5,h6,[role='heading']"))) {
    if (headings.length >= 30) break;
    if (!isVisible(h)) continue;
    const text = clean(h.innerText || h.textContent || "", 200);
    if (!text) continue;
    const levelAttr = parseInt(h.getAttribute("aria-level") || "", 10);
    const level = h.tagName.match(/^H([1-6])$/i) ? parseInt(h.tagName[1], 10) : (levelAttr || 2);
    headings.push({ level, text });
  }

  const bodyText = textClean(document.body ? document.body.innerText : "");
  const truncated = bodyText.length > maxText;

  return {
    url: String(window.location.href),
    title: clean(document.title || "", 200),
    viewport: { width: window.innerWidth, height: window.innerHeight },
    scrollY: Math.round(window.scrollY || 0),
    documentHeight: Math.max(document.body ? document.body.scrollHeight : 0, document.documentElement ? document.documentElement.scrollHeight : 0),
    visibleText: truncated ? bodyText.slice(0, maxText) : bodyText,
    textTruncated: truncated,
    headings,
    elements,
    links,
    buttons,
    formFields,
    forms: Array.from(forms.values()),
  };
}

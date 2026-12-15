() => {
  const MARKER = "data-agent-mask";
  const SENSITIVE_RE = /(password|passwd|passcode|pwd|cvv|cvc|csc|card[\s_-]?(number|holder|expiry|expiration|code)|credit[\s_-]?card|debit[\s_-]?card|security[\s_-]?code|ssn|social[\s_-]?security|api[\s_-]?key|access[\s_-]?token|refresh[\s_-]?token|secret|pin\b|iban|routing[\s_-]?number|bank[\s_-]?account|one[\s_-]?time[\s_-]?code)/i;

  document.querySelectorAll("[" + MARKER + "]").forEach((node) => node.remove());

  const isSensitive = (el) => {
    const type = (el.getAttribute("type") || "").toLowerCase();
    if (type === "password") return true;
    if (el.hasAttribute("data-agent-sensitive")) return true;
    const autocomplete = (el.getAttribute("autocomplete") || "").toLowerCase();
    if (/(^|\s)(cc-[a-z-]+|current-password|new-password|one-time-code)(\s|$)/.test(autocomplete)) return true;
    const labelText = el.labels && el.labels.length ? Array.from(el.labels).map((l) => l.textContent).join(" ") : "";
    return SENSITIVE_RE.test([
      el.getAttribute("name") || "", el.getAttribute("id") || "", el.getAttribute("placeholder") || "",
      autocomplete, el.getAttribute("aria-label") || "", labelText,
    ].join(" "));
  };

  const targets = Array.from(document.querySelectorAll("input,select,textarea,[contenteditable='true']"))
    .filter((el) => !el.closest("[" + MARKER + "]") && isSensitive(el));

  const pairs = [];
  for (const el of targets) {
    const r = el.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) continue;
    const style = window.getComputedStyle(el);
    if (!style || style.display === "none" || style.visibility === "hidden" || parseFloat(style.opacity || "1") === 0) continue;
    if (r.right <= 0 || r.bottom <= 0 || r.left >= window.innerWidth || r.top >= window.innerHeight) continue;
    const overlay = document.createElement("div");
    overlay.setAttribute(MARKER, "1");
    overlay.setAttribute("aria-hidden", "true");
    overlay.style.position = "fixed";
    overlay.style.left = r.left + "px";
    overlay.style.top = r.top + "px";
    overlay.style.width = r.width + "px";
    overlay.style.height = r.height + "px";
    overlay.style.background = "#15171c";
    overlay.style.border = "1px solid #2a2f3a";
    overlay.style.borderRadius = "4px";
    overlay.style.boxSizing = "border-box";
    overlay.style.zIndex = "2147483647";
    overlay.style.pointerEvents = "none";
    overlay.setAttribute("data-agent-mask-for", el.getAttribute("data-agent-id") || "");
    (document.body || document.documentElement).appendChild(overlay);
    pairs.push([el, overlay]);
  }

  // Verify that every visible sensitive field is fully covered before a screenshot is allowed.
  for (const [el, overlay] of pairs) {
    const a = el.getBoundingClientRect();
    const b = overlay.getBoundingClientRect();
    const covered = b.left <= a.left + 0.5 && b.top <= a.top + 0.5 && b.right >= a.right - 0.5 && b.bottom >= a.bottom - 0.5;
    if (!covered) return { ok: false, masked: 0, reason: "A sensitive field could not be fully covered." };
  }
  return { ok: true, masked: pairs.length };
}

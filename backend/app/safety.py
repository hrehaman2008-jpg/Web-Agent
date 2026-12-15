"""Independent deterministic safety monitor. The planner cannot bypass these decisions."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import urlsplit, urljoin

from .models import Operation, PlannerAction
from .observation import find_element
from .url_policy import DestinationPolicy

Classification = Literal["allowed", "approval_required", "blocked"]

PAYMENT_RE = re.compile(r"\b(pay|payment|purchase|buy|checkout|check out|place order|order now|donate|donation|billing|subscribe now)\b", re.I)
DELETION_RE = re.compile(r"\b(delete|erase|remove|destroy|deactivate|close account|cancel account|unsubscribe|wipe|purge)\b", re.I)
MESSAGE_RE = re.compile(r"\b(send|post|publish|comment|reply|message|contact|share|submit review|tweet)\b", re.I)
ACCOUNT_RE = re.compile(r"\b(change password|reset password|update password|change email|update email|update account|edit profile|account settings|profile settings|sign out|log out|log in|sign in|register account|create account)\b", re.I)
FILE_RE = re.compile(r"\b(upload|choose file|file upload|attach file)\b", re.I)
PERSONAL_RE = re.compile(r"\b(name|full name|first name|last name|email|e-mail|phone|mobile|address|postcode|zip|organization|company|message|notes|birth|date of birth)\b", re.I)
SENSITIVE_FIELD_RE = re.compile(r"(password|passwd|passcode|cvv|cvc|card|secret|token|api.?key|ssn|iban|pin)", re.I)


@dataclass
class SafetyDecision:
    classification: Classification
    risk: str
    reason: str
    code: str
    destination: str
    data_summary: str = ""
    consequence: str = ""
    issues: list[dict[str, Any]] | None = None


class SafetyMonitor:
    """Classifies each proposed action as allowed, approval-required or blocked."""

    def __init__(self, policy: DestinationPolicy):
        self.policy = policy

    def _allowed(self, action: PlannerAction, destination: str, reason: str = "Ordinary task action.") -> SafetyDecision:
        return SafetyDecision("allowed", "none", reason, "allowed", destination)

    def _blocked(self, action: PlannerAction, code: str, reason: str, destination: str = "") -> SafetyDecision:
        return SafetyDecision("blocked", "blocked", reason, code, destination)

    def _approval(
        self,
        action: PlannerAction,
        destination: str,
        risk: str,
        data_summary: str,
        consequence: str,
        reason: str = "This action needs explicit approval before it can run.",
    ) -> SafetyDecision:
        return SafetyDecision(
            "approval_required",
            risk,
            reason,
            "approval_required",
            destination,
            data_summary=data_summary[:300],
            consequence=consequence[:300],
        )

    @staticmethod
    def _form_fields(target: dict[str, Any], observation: dict[str, Any]) -> list[dict[str, Any]]:
        form_id = target.get("formId")
        for form in observation.get("forms", []):
            if form.get("id") == form_id:
                ids = set(form.get("fieldIds") or [])
                return [el for el in observation.get("elements", []) if el.get("id") in ids]
        return []

    @staticmethod
    def _form_info(target: dict[str, Any], observation: dict[str, Any]) -> dict[str, Any]:
        form_id = target.get("formId")
        for form in observation.get("forms", []):
            if form.get("id") == form_id:
                return form
        return {}

    @staticmethod
    def _summarize_data(fields: list[dict[str, Any]]) -> str:
        if not fields:
            return "No entered form fields detected."
        names: list[str] = []
        for field in fields[:6]:
            name = str(field.get("name") or field.get("role") or "field").strip()
            if field.get("sensitive"):
                name = f"{name} (sensitive value hidden)"
            if name not in names:
                names.append(name)
        summary = ", ".join(names)
        if len(fields) > 6:
            summary += f", and {len(fields) - 6} more"
        return summary[:300]

    @staticmethod
    def _intent_risk(text: str, fields: list[dict[str, Any]] | None = None) -> str | None:
        field_text = " ".join(
            " ".join(str(f.get(k, "")) for k in ("name", "type", "autocomplete", "placeholder", "role"))
            for f in (fields or [])
        )
        all_text = f"{text} {field_text}"
        if PAYMENT_RE.search(all_text):
            return "payment"
        if DELETION_RE.search(all_text):
            return "deletion"
        if ACCOUNT_RE.search(all_text) or (fields and any(f.get("sensitive") and f.get("type") == "password" for f in fields)):
            return "account_change"
        if MESSAGE_RE.search(all_text):
            return "message_send"
        if fields and any(PERSONAL_RE.search(str(f.get("name", ""))) or f.get("type") == "email" for f in fields):
            return "personal_data_submission"
        return None

    @staticmethod
    def _consequence_for(risk: str) -> str:
        return {
            "payment": "Submits a payment or purchase request to the website.",
            "deletion": "Deletes or removes data or an account.",
            "account_change": "Changes account details or access.",
            "message_send": "Sends a message or publishes content.",
            "personal_data_submission": "Sends the entered personal information to the website.",
            "form_submission": "Submits the form to the website.",
            "file_upload": "Requests a file selection. File uploads are not supported by the action schema.",
        }.get(risk, "Performs a consequential external action.")

    async def evaluate(self, action: PlannerAction, observation: dict[str, Any]) -> SafetyDecision:
        op = action.operation
        current_url = str(observation.get("url") or "")

        if op == Operation.navigate:
            decision = await self.policy.check_url(action.url or "", base=current_url if current_url.startswith("http") else None)
            if not decision.allowed:
                return self._blocked(action, decision.code, decision.reason, decision.url)
            return self._allowed(action, decision.url, "Navigation to an allowed destination.")

        if op == Operation.click:
            target = find_element(observation, action.target_id)
            if target is None:
                return self._blocked(
                    action,
                    "invalid_target",
                    "The target element is not present in the current browser observation.",
                    current_url,
                )
            target_url = current_url
            if target.get("href"):
                href_decision = await self.policy.check_url(str(target["href"]), base=current_url)
                if not href_decision.allowed:
                    return self._blocked(
                        action,
                        href_decision.code,
                        f"The link destination is blocked. {href_decision.reason}",
                        href_decision.url,
                    )
                target_url = href_decision.url

            text = " ".join(str(x or "") for x in (target.get("name"), action.label, action.description))
            if target.get("type") == "file":
                return self._approval(
                    action,
                    target_url,
                    "file_upload",
                    "A local file selection would be requested. No file is attached by the click itself.",
                    self._consequence_for("file_upload"),
                    "File selection needs explicit approval. File uploads are not supported after approval.",
                )

            if target.get("submitsForm"):
                form = self._form_info(target, observation)
                fields = self._form_fields(target, observation)
                raw_action = str(form.get("action") or current_url)
                dest_decision = await self.policy.check_url(raw_action, base=current_url)
                if not dest_decision.allowed:
                    return self._blocked(
                        action,
                        dest_decision.code,
                        f"The form destination is blocked. {dest_decision.reason}",
                        dest_decision.url,
                    )
                method = str(form.get("method") or "GET").upper()
                intent = self._intent_risk(text, fields)
                has_sensitive = any(f.get("sensitive") for f in fields)
                # Read-only search and filter forms (GET, no sensitive data, no consequential wording) are allowed.
                if method == "GET" and not has_sensitive and intent is None:
                    return self._allowed(action, dest_decision.url, "Read-only search or filter form.")
                risk = intent or ("form_submission" if not fields else "personal_data_submission")
                return self._approval(
                    action,
                    dest_decision.url,
                    risk,
                    self._summarize_data(fields),
                    self._consequence_for(risk),
                )

            # A button or link without a form may still cause a consequential action in page code.
            combined = f"{text} {urlsplit(target_url).path if target_url.startswith('http') else ''}"
            risk = self._intent_risk(combined)
            if risk:
                return self._approval(
                    action,
                    target_url,
                    risk,
                    f"Control '{target.get('name', 'button')}' with no entered data.",
                    self._consequence_for(risk),
                )
            return self._allowed(action, target_url, "Ordinary click within the current task context.")

        if op == Operation.fill:
            destination = current_url
            target = find_element(observation, action.target_id)
            if target and target.get("type") == "file":
                return self._blocked(
                    action,
                    "file_upload_unsupported",
                    "Text cannot be typed into a file input. File uploads are not supported.",
                    destination,
                )
            value_summary = (
                f"Sensitive value for the '{target.get('name', 'field')}' field (hidden)."
                if target and target.get("sensitive")
                else f"Text value for the '{target.get('name', 'field') if target else 'field'}' field."
            )
            decision = self._allowed(action, destination, "Typing into a field does not submit or disclose it.")
            decision.data_summary = value_summary
            return decision

        if op in {Operation.select, Operation.scroll, Operation.read, Operation.extract, Operation.wait, Operation.go_back, Operation.finish, Operation.request_information}:
            return self._allowed(action, current_url, "Read-only or local browser action.")

        if op == Operation.request_approval:
            dest_decision = await self.policy.check_url(current_url)
            if not dest_decision.allowed:
                return self._blocked(action, dest_decision.code, dest_decision.reason, dest_decision.url)
            return self._approval(
                action,
                dest_decision.url,
                "planner_requested_approval",
                action.data_summary or "The planner did not describe the data involved.",
                action.consequence or "Proceeds with a planner-requested consequential step.",
                "The planner requested explicit approval before continuing.",
            )

        return self._blocked(action, "unsupported_operation", "This operation is not allowed.", current_url)

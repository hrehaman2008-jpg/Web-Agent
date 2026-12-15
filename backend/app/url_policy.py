"""Deterministic destination policy, shared by the safety monitor and browser network guard."""
from __future__ import annotations

import asyncio
import ipaddress
import posixpath
import re
import socket
import time
from dataclasses import dataclass
from urllib.parse import unquote, urljoin, urlsplit, urlunsplit

BLOCKED_HOST_SUFFIXES = (
    ".localhost",
    ".local",
    ".internal",
    ".home.arpa",
    ".lan",
    ".corp",
)
METADATA_HOSTNAMES = {
    "metadata",
    "metadata.google.internal",
    "metadata.goog",
    "instance-data",
    "instance-data.ec2.internal",
}
SUPPORTED_SCHEMES = {"http", "https"}
ENCODED_PATH_TRICKS = re.compile(r"%(?:2e|2f|5c|25)", re.I)


@dataclass(frozen=True)
class UrlDecision:
    allowed: bool
    url: str
    origin: str | None
    code: str
    reason: str


@dataclass(frozen=True)
class ControlledBase:
    scheme: str
    host: str
    port: int
    prefix: str
    origin: str
    canonical: str


def _split_http(value: str) -> tuple[str, str, int, str, str]:
    parsed = urlsplit(value.strip())
    scheme = parsed.scheme.lower()
    if scheme not in SUPPORTED_SCHEMES:
        raise ValueError("URL must use http or https")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("URL must not contain credentials")
    host = parsed.hostname
    if not host:
        raise ValueError("URL must contain a host")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("URL has an invalid port") from exc
    default_port = 443 if scheme == "https" else 80
    port = port or default_port
    host = host.lower().rstrip(".")
    return scheme, host, port, parsed.path, parsed.netloc


def _format_origin(scheme: str, host: str, port: int) -> str:
    default_port = 443 if scheme == "https" else 80
    host_part = f"[{host}]" if ":" in host else host
    port_part = "" if port == default_port else f":{port}"
    return f"{scheme}://{host_part}{port_part}"


def normalize_origin(value: str) -> str:
    """Return a canonical http(s) origin, or raise ValueError."""
    parsed = urlsplit(value.strip())
    scheme, host, port, _path, _netloc = _split_http(value)
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise ValueError("origin must not contain a path, query or fragment")
    return _format_origin(scheme, host, port)


def parse_controlled_base(value: str) -> ControlledBase:
    """Parse an explicitly controlled destination URL. It may include a path prefix."""
    parsed = urlsplit(value.strip())
    if parsed.query or parsed.fragment:
        raise ValueError("controlled destination must not contain a query or fragment")
    scheme, host, port, raw_path, _netloc = _split_http(value)
    if ENCODED_PATH_TRICKS.search(raw_path or ""):
        raise ValueError("controlled destination path must not contain encoded path separators or dots")
    if "\\" in (raw_path or ""):
        raise ValueError("controlled destination path must not contain backslashes")
    decoded = unquote(raw_path or "/")
    if any(segment == ".." for segment in decoded.split("/")):
        raise ValueError("controlled destination path must not contain '..'")
    prefix = posixpath.normpath(decoded or "/")
    if not prefix.startswith("/"):
        prefix = "/" + prefix
    if prefix != "/":
        prefix = prefix.rstrip("/")
    origin = _format_origin(scheme, host, port)
    canonical = origin + ("" if prefix == "/" else prefix)
    return ControlledBase(scheme, host, port, prefix, origin, canonical)


def _public_ip(value: str) -> bool:
    try:
        ip = ipaddress.ip_address(value.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return bool(
        ip.is_global
        and not ip.is_private
        and not ip.is_loopback
        and not ip.is_link_local
        and not ip.is_multicast
        and not ip.is_reserved
        and not ip.is_unspecified
    )


class DestinationPolicy:
    """Blocks unsafe schemes, credentials, private networks and metadata endpoints.

    Controlled destinations may be exact origins or origin-plus-path prefixes. A path prefix
    lets the backend serve its controlled website at ``/demo`` without exposing ``/api``.
    """

    def __init__(self, controlled_origins: tuple[str, ...] | list[str] = (), dns_ttl: float = 15.0):
        self.controlled_bases = [parse_controlled_base(item) for item in controlled_origins]
        self.controlled_origins = tuple(item.canonical for item in self.controlled_bases)
        self._dns_ttl = dns_ttl
        self._dns_cache: dict[tuple[str, int], tuple[float, str | None, str]] = {}

    @staticmethod
    def _blocked(url: str, code: str, reason: str, origin: str | None = None) -> UrlDecision:
        return UrlDecision(False, url, origin, code, reason)

    def _controlled_match(self, scheme: str, host: str, port: int, path: str) -> ControlledBase | None:
        for base in self.controlled_bases:
            if base.scheme != scheme or base.host != host or base.port != port:
                continue
            if base.prefix == "/" or path == base.prefix or path.startswith(base.prefix + "/"):
                return base
        return None

    async def check_url(self, raw_url: str, base: str | None = None) -> UrlDecision:
        candidate = (raw_url or "").strip()
        if not candidate:
            return self._blocked(candidate, "invalid_url", "The destination URL is empty.")
        if base and not urlsplit(candidate).scheme:
            candidate = urljoin(base, candidate)
        if len(candidate) > 4096:
            return self._blocked(candidate, "invalid_url", "The destination URL is too long.")
        if any(ord(ch) < 32 or ch.isspace() for ch in candidate) or "\\" in candidate:
            return self._blocked(candidate, "invalid_url", "The destination URL contains unsafe characters.")
        try:
            parsed = urlsplit(candidate)
            scheme = parsed.scheme.lower()
            if scheme not in SUPPORTED_SCHEMES:
                return self._blocked(
                    candidate,
                    "unsupported_scheme",
                    f"The URL scheme '{parsed.scheme or 'none'}' is not allowed. Only http and https are supported.",
                )
            if parsed.username is not None or parsed.password is not None:
                return self._blocked(candidate, "credentials_in_url", "URLs with embedded credentials are not allowed.")
            host = parsed.hostname
            if not host:
                return self._blocked(candidate, "invalid_url", "The destination URL has no host.")
            port = parsed.port or (443 if scheme == "https" else 80)
        except ValueError:
            return self._blocked(candidate, "invalid_url", "The destination URL is malformed.")

        host = host.lower().rstrip(".")
        raw_path = parsed.path or "/"
        normalized = urlunsplit((scheme, parsed.netloc, raw_path, parsed.query, parsed.fragment))
        try:
            origin = normalize_origin(f"{scheme}://{parsed.netloc}")
        except ValueError:
            return self._blocked(normalized, "invalid_url", "The destination origin is invalid.")

        # Explicit controlled destinations are the only private-network exception.
        decoded_path = unquote(raw_path)
        if ENCODED_PATH_TRICKS.search(raw_path):
            return self._blocked(
                normalized,
                "path_not_allowed",
                "Encoded dots, slashes or percent signs in the URL path are not allowed.",
                origin,
            )
        canonical_path = posixpath.normpath(decoded_path or "/")
        if not canonical_path.startswith("/"):
            canonical_path = "/" + canonical_path
        controlled = self._controlled_match(scheme, host, port, canonical_path)
        if controlled is not None:
            return UrlDecision(True, normalized, controlled.origin, "controlled_destination", "Allowed controlled test destination.")
        # A controlled origin with a path prefix must not be reachable on another path.
        if any(base.scheme == scheme and base.host == host and base.port == port for base in self.controlled_bases):
            return self._blocked(
                normalized,
                "path_not_allowed",
                "Only the configured controlled website path is allowed on this local server.",
                origin,
            )

        if host in METADATA_HOSTNAMES or host.startswith("metadata."):
            return self._blocked(normalized, "metadata_endpoint", "Cloud metadata endpoints are blocked.", origin)
        if host == "localhost" or host.endswith(BLOCKED_HOST_SUFFIXES) or "." not in host:
            return self._blocked(
                normalized,
                "private_destination",
                "Local, private and single-label host names are blocked unless explicitly controlled.",
                origin,
            )

        literal_ip: str | None = None
        try:
            literal_ip = str(ipaddress.ip_address(host))
        except ValueError:
            pass
        if literal_ip is not None:
            if not _public_ip(literal_ip):
                return self._blocked(
                    normalized,
                    "private_destination",
                    "Private, loopback, link-local and reserved IP addresses are blocked.",
                    origin,
                )
            return UrlDecision(True, normalized, origin, "public_destination", "Allowed public destination.")

        try:
            ascii_host = host.encode("idna").decode("ascii")
        except UnicodeError:
            return self._blocked(normalized, "invalid_url", "The destination host name is invalid.", origin)
        now = time.monotonic()
        cached = self._dns_cache.get((ascii_host, port))
        if cached and cached[0] > now:
            resolved_ip, dns_error = cached[1], cached[2]
        else:
            resolved_ip, dns_error = None, ""
            try:
                loop = asyncio.get_running_loop()
                infos = await asyncio.wait_for(loop.getaddrinfo(ascii_host, port, type=socket.SOCK_STREAM), timeout=4.0)
                addresses = sorted({info[4][0] for info in infos})
                if not addresses:
                    dns_error = "The host name did not resolve."
                elif not all(_public_ip(addr) for addr in addresses):
                    resolved_ip = addresses[0]
                    dns_error = "The host name resolves to a private or reserved address."
            except (socket.gaierror, asyncio.TimeoutError, OSError):
                dns_error = "The host name could not be resolved."
            self._dns_cache[(ascii_host, port)] = (now + self._dns_ttl, resolved_ip, dns_error)

        if dns_error:
            code = "private_destination" if "private or reserved" in dns_error else "dns_failed"
            return self._blocked(normalized, code, dns_error, origin)
        return UrlDecision(True, normalized, origin, "public_destination", "Allowed public destination.")

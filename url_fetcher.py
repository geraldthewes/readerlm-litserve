"""URL fetching module with SSRF protection.

This module provides async URL fetching capabilities with security measures
to prevent Server-Side Request Forgery (SSRF) attacks following OWASP guidelines.
Fetches use curl_cffi with browser TLS fingerprint impersonation.
"""

import ipaddress
import logging
import os
import socket
from http.client import responses as HTTP_REASON_PHRASES
from urllib.parse import urljoin, urlparse

from curl_cffi.requests import AsyncSession
from curl_cffi.requests.exceptions import RequestException
from curl_cffi.requests.exceptions import Timeout as CurlTimeout

logger = logging.getLogger(__name__)

# Configuration from environment variables
URL_FETCH_TIMEOUT = int(os.getenv("URL_FETCH_TIMEOUT", "30"))
URL_FETCH_USER_AGENT = os.getenv("URL_FETCH_USER_AGENT", "ReaderLM/1.0")
URL_FETCH_IMPERSONATE = os.getenv("URL_FETCH_IMPERSONATE", "chrome")
BLOCK_PRIVATE_IPS = os.getenv("BLOCK_PRIVATE_IPS", "true").lower() == "true"
ALLOWED_DOMAINS = [
    d.strip()
    for d in os.getenv("ALLOWED_DOMAINS", "").split(",")
    if d.strip()
]
BLOCKED_DOMAINS = [
    d.strip()
    for d in os.getenv("BLOCKED_DOMAINS", "").split(",")
    if d.strip()
]

# Match the previous httpx client: follow at most 5 redirects.
MAX_REDIRECTS = 5
REDIRECT_STATUS_CODES = {301, 302, 303, 307, 308}

FETCH_HEADERS = {
    "User-Agent": URL_FETCH_USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.5",
}


class URLFetchError(Exception):
    """Base exception for URL fetching errors."""


class URLValidationError(URLFetchError):
    """Raised when URL validation fails."""


class SSRFBlockedError(URLFetchError):
    """Raised when a request is blocked due to SSRF protection."""


class FetchError(URLFetchError):
    """Raised when fetching the URL fails."""


def is_private_ip(ip_str: str) -> bool:
    """Check if an IP address is private or reserved.

    Blocks RFC1918 private ranges, loopback, link-local, and cloud metadata IPs.

    Args:
        ip_str: IP address string to check

    Returns:
        True if the IP is private/reserved, False otherwise
    """
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        logger.warning("Invalid IP address: %s", ip_str)
        return True  # Block invalid IPs

    # Unwrap IPv4-mapped IPv6 first so reserved-bit checks on the mapped
    # form do not misclassify public IPv4 addresses such as ::ffff:8.8.8.8.
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return is_private_ip(str(ip.ipv4_mapped))

    # Check for private/reserved addresses
    if ip.is_private:
        return True
    if ip.is_loopback:
        return True
    if ip.is_link_local:
        return True
    if ip.is_reserved:
        return True
    if ip.is_multicast:
        return True

    # Block cloud metadata IP (169.254.169.254)
    return ip_str == "169.254.169.254"


def validate_url(url: str) -> str:
    """Validate URL format and scheme.

    Args:
        url: URL string to validate

    Returns:
        Normalized URL string

    Raises:
        URLValidationError: If URL is invalid or uses disallowed scheme
    """
    if not url:
        raise URLValidationError("URL cannot be empty")

    # Parse URL
    try:
        parsed = urlparse(url)
    except Exception as e:
        logger.error("Failed to parse URL: %s", e)
        raise URLValidationError(f"Invalid URL format: {e}") from e

    # Check scheme (only http/https allowed)
    if parsed.scheme not in ("http", "https"):
        raise URLValidationError(
            f"Invalid URL scheme '{parsed.scheme}'. Only http and https are allowed."
        )

    # Check hostname exists
    if not parsed.hostname:
        raise URLValidationError("URL must contain a hostname")

    # Check domain allowlist/blocklist
    hostname = parsed.hostname.lower()

    if ALLOWED_DOMAINS and hostname not in ALLOWED_DOMAINS:
        raise URLValidationError(f"Domain '{hostname}' is not in the allowlist")

    if BLOCKED_DOMAINS and hostname in BLOCKED_DOMAINS:
        raise URLValidationError(f"Domain '{hostname}' is blocked")

    return url


async def resolve_hostname(hostname: str) -> list[str]:
    """Resolve hostname to IP addresses.

    Args:
        hostname: Hostname to resolve

    Returns:
        List of IP address strings

    Raises:
        SSRFBlockedError: If hostname cannot be resolved
    """
    try:
        # Use getaddrinfo for both IPv4 and IPv6 resolution
        results = socket.getaddrinfo(
            hostname, None, socket.AF_UNSPEC, socket.SOCK_STREAM
        )
        ips = list({str(result[4][0]) for result in results})
        logger.debug("Resolved %s to: %s", hostname, ips)
        return ips
    except socket.gaierror as e:
        logger.error("DNS resolution failed for %s: %s", hostname, e)
        raise SSRFBlockedError(f"Cannot resolve hostname: {hostname}") from e


async def check_ssrf(url: str) -> None:
    """Check URL for SSRF vulnerabilities before making request.

    Args:
        url: URL to check

    Raises:
        SSRFBlockedError: If the URL targets a private/reserved IP
    """
    if not BLOCK_PRIVATE_IPS:
        logger.debug("SSRF protection disabled")
        return

    parsed = urlparse(url)
    hostname = parsed.hostname

    if not hostname:
        raise SSRFBlockedError("URL has no hostname")

    # Check if hostname is already an IP address
    try:
        ipaddress.ip_address(hostname)
        # It's a valid IP address, check if it's private
        if is_private_ip(hostname):
            raise SSRFBlockedError(
                f"Requests to private IP addresses are blocked: {hostname}"
            )
        return  # It's a valid public IP, no DNS resolution needed
    except ValueError:
        pass  # Not an IP address, continue to DNS resolution

    # Resolve hostname and check all IPs
    ips = await resolve_hostname(hostname)

    for ip in ips:
        if is_private_ip(ip):
            raise SSRFBlockedError(
                f"Hostname '{hostname}' resolves to private IP: {ip}"
            )


def _redirect_target(current_url: str, location: str) -> str:
    """Resolve a redirect Location header against the current URL."""
    return urljoin(current_url, location)


def _response_reason(response: object) -> str:
    """Return an HTTP reason phrase, falling back to the standard map."""
    reason = getattr(response, "reason", None) or getattr(
        response, "reason_phrase", None
    )
    if reason:
        return str(reason)
    status_code = getattr(response, "status_code", 0)
    return HTTP_REASON_PHRASES.get(status_code, "")


async def fetch_url(url: str) -> str:
    """Fetch HTML content from a URL.

    Redirects are followed manually so each hop is re-validated against the
    same SSRF and scheme checks as the original URL.

    Args:
        url: URL to fetch

    Returns:
        HTML content as string

    Raises:
        URLValidationError: If URL is invalid
        SSRFBlockedError: If URL is blocked by SSRF protection
        FetchError: If fetching fails
    """
    # Validate URL format
    url = validate_url(url)
    logger.info("Fetching URL: %s", url)

    # Check SSRF before making request
    await check_ssrf(url)

    current_url = url
    redirects_followed = 0

    # Fetch the URL with browser TLS impersonation. Redirects are disabled
    # so this module can re-apply SSRF checks on every hop.
    try:
        async with AsyncSession(
            timeout=URL_FETCH_TIMEOUT,
            impersonate=URL_FETCH_IMPERSONATE,
            allow_redirects=False,
            max_redirects=MAX_REDIRECTS,
        ) as session:
            while True:
                response = await session.get(
                    current_url,
                    headers=FETCH_HEADERS,
                    timeout=URL_FETCH_TIMEOUT,
                    impersonate=URL_FETCH_IMPERSONATE,
                    allow_redirects=False,
                )

                if response.status_code in REDIRECT_STATUS_CODES:
                    location = response.headers.get("location")
                    if location:
                        if redirects_followed >= MAX_REDIRECTS:
                            logger.error(
                                "Too many redirects fetching %s", url
                            )
                            raise FetchError(
                                f"Too many redirects (max {MAX_REDIRECTS})"
                            )

                        next_url = _redirect_target(current_url, location)
                        logger.info(
                            "Redirect %d from %s to %s",
                            redirects_followed + 1,
                            current_url,
                            next_url,
                        )
                        # Re-validate scheme, allow/block lists, and SSRF
                        # so a redirect cannot bypass the original checks.
                        next_url = validate_url(next_url)
                        await check_ssrf(next_url)
                        current_url = next_url
                        redirects_followed += 1
                        continue

                # Check for HTTP errors
                if response.status_code >= 400:
                    logger.error(
                        "HTTP error %d fetching %s",
                        response.status_code,
                        current_url,
                    )
                    raise FetchError(
                        f"HTTP error {response.status_code}: "
                        f"{_response_reason(response)}"
                    )

                # Get content
                content = response.text
                logger.info(
                    "Successfully fetched %s (%d bytes)",
                    current_url,
                    len(content),
                )
                return content

    except URLFetchError:
        raise
    except CurlTimeout as e:
        logger.error("Timeout fetching %s: %s", url, e)
        raise FetchError(f"Request timed out after {URL_FETCH_TIMEOUT}s") from e
    except RequestException as e:
        logger.error("Request error fetching %s: %s", url, e)
        raise FetchError(f"Failed to fetch URL: {e}") from e

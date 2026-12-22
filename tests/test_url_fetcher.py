"""Unit tests for the url_fetcher module."""

import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import urlparse

import pytest

from url_fetcher import (
    FetchError,
    SSRFBlockedError,
    URLValidationError,
    check_ssrf,
    fetch_url,
    is_private_ip,
    resolve_hostname,
    validate_url,
)


def _mock_response(
    status_code: int = 200,
    text: str = "<html><body>Test</body></html>",
    reason: str = "OK",
    location: str | None = None,
    headers: dict | None = None,
) -> MagicMock:
    """Build a curl_cffi-like response mock."""
    mock_response = MagicMock()
    mock_response.status_code = status_code
    mock_response.text = text
    mock_response.reason = reason
    mock_response.headers = headers or {}
    if location is not None:
        mock_response.headers["location"] = location
    return mock_response


def _mock_session(mock_session_class: MagicMock, get_side_effect) -> AsyncMock:
    """Attach an AsyncSession mock whose get() uses the given side effect."""
    mock_session = AsyncMock()
    mock_session.get.side_effect = get_side_effect
    mock_session.__aenter__.return_value = mock_session
    mock_session.__aexit__.return_value = None
    mock_session_class.return_value = mock_session
    return mock_session


class TestIsPrivateIP:
    """Tests for is_private_ip function."""

    def test_localhost_ipv4(self) -> None:
        """Test that localhost (127.0.0.1) is detected as private."""
        assert is_private_ip("127.0.0.1") is True

    def test_localhost_ipv6(self) -> None:
        """Test that IPv6 localhost (::1) is detected as private."""
        assert is_private_ip("::1") is True

    def test_rfc1918_class_a(self) -> None:
        """Test that 10.0.0.0/8 range is detected as private."""
        assert is_private_ip("10.0.0.1") is True
        assert is_private_ip("10.255.255.255") is True

    def test_rfc1918_class_b(self) -> None:
        """Test that 172.16.0.0/12 range is detected as private."""
        assert is_private_ip("172.16.0.1") is True
        assert is_private_ip("172.31.255.255") is True

    def test_rfc1918_class_c(self) -> None:
        """Test that 192.168.0.0/16 range is detected as private."""
        assert is_private_ip("192.168.0.1") is True
        assert is_private_ip("192.168.255.255") is True

    def test_link_local(self) -> None:
        """Test that link-local addresses are detected as private."""
        assert is_private_ip("169.254.1.1") is True

    def test_cloud_metadata_ip(self) -> None:
        """Test that AWS/GCP/Azure metadata IP is blocked."""
        assert is_private_ip("169.254.169.254") is True

    def test_public_ip(self) -> None:
        """Test that public IPs are not detected as private."""
        assert is_private_ip("8.8.8.8") is False
        assert is_private_ip("1.1.1.1") is False
        assert is_private_ip("93.184.216.34") is False  # example.com

    def test_invalid_ip(self) -> None:
        """Test that invalid IPs are treated as private (blocked)."""
        assert is_private_ip("not-an-ip") is True
        assert is_private_ip("") is True

    def test_ipv4_mapped_ipv6(self) -> None:
        """Test that IPv4-mapped IPv6 addresses are checked correctly."""
        # ::ffff:127.0.0.1 should be detected as private
        assert is_private_ip("::ffff:127.0.0.1") is True
        # ::ffff:8.8.8.8 should not be private
        assert is_private_ip("::ffff:8.8.8.8") is False


class TestValidateUrl:
    """Tests for validate_url function."""

    def test_valid_https_url(self) -> None:
        """Test that valid HTTPS URLs pass validation."""
        url = "https://example.com/page"
        assert validate_url(url) == url

    def test_valid_http_url(self) -> None:
        """Test that valid HTTP URLs pass validation."""
        url = "http://example.com/page"
        assert validate_url(url) == url

    def test_invalid_scheme_file(self) -> None:
        """Test that file:// scheme is rejected."""
        with pytest.raises(URLValidationError, match="Invalid URL scheme"):
            validate_url("file:///etc/passwd")

    def test_invalid_scheme_ftp(self) -> None:
        """Test that ftp:// scheme is rejected."""
        with pytest.raises(URLValidationError, match="Invalid URL scheme"):
            validate_url("ftp://example.com/file")

    def test_invalid_scheme_javascript(self) -> None:
        """Test that javascript: scheme is rejected."""
        with pytest.raises(URLValidationError, match="Invalid URL scheme"):
            validate_url("javascript:alert(1)")

    def test_missing_hostname(self) -> None:
        """Test that URLs without hostname are rejected."""
        with pytest.raises(URLValidationError, match="hostname"):
            validate_url("http:///path")

    def test_empty_url(self) -> None:
        """Test that empty URLs are rejected."""
        with pytest.raises(URLValidationError, match="cannot be empty"):
            validate_url("")

    def test_url_with_query_params(self) -> None:
        """Test that URLs with query parameters are valid."""
        url = "https://example.com/search?q=test&page=1"
        assert validate_url(url) == url

    def test_url_with_fragment(self) -> None:
        """Test that URLs with fragments are valid."""
        url = "https://example.com/page#section"
        assert validate_url(url) == url

    @patch("url_fetcher.ALLOWED_DOMAINS", ["example.com"])
    def test_allowed_domain(self) -> None:
        """Test that allowed domains pass validation."""
        assert validate_url("https://example.com/page") == "https://example.com/page"

    @patch("url_fetcher.ALLOWED_DOMAINS", ["example.com"])
    def test_disallowed_domain_with_allowlist(self) -> None:
        """Test that non-allowed domains are rejected when allowlist is set."""
        with pytest.raises(URLValidationError, match="not in the allowlist"):
            validate_url("https://other.com/page")

    @patch("url_fetcher.BLOCKED_DOMAINS", ["blocked.com"])
    def test_blocked_domain(self) -> None:
        """Test that blocked domains are rejected."""
        with pytest.raises(URLValidationError, match="is blocked"):
            validate_url("https://blocked.com/page")


class TestResolveHostname:
    """Tests for resolve_hostname function."""

    @pytest.mark.asyncio
    async def test_resolve_valid_hostname(self) -> None:
        """Test resolving a valid hostname."""
        with patch("socket.getaddrinfo") as mock_getaddrinfo:
            mock_getaddrinfo.return_value = [
                (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.34", 0))
            ]
            ips = await resolve_hostname("example.com")
            assert "93.184.216.34" in ips

    @pytest.mark.asyncio
    async def test_resolve_invalid_hostname(self) -> None:
        """Test that unresolvable hostnames raise SSRFBlockedError."""
        with patch("socket.getaddrinfo") as mock_getaddrinfo:
            mock_getaddrinfo.side_effect = socket.gaierror(8, "Name not resolved")
            with pytest.raises(SSRFBlockedError, match="Cannot resolve"):
                await resolve_hostname("nonexistent.invalid")


class TestCheckSsrf:
    """Tests for check_ssrf function."""

    @pytest.mark.asyncio
    async def test_public_ip_allowed(self) -> None:
        """Test that public IPs are allowed."""
        with patch("url_fetcher.resolve_hostname", new_callable=AsyncMock) as mock:
            mock.return_value = ["93.184.216.34"]
            # Should not raise
            await check_ssrf("https://example.com")

    @pytest.mark.asyncio
    async def test_private_ip_blocked(self) -> None:
        """Test that private IPs are blocked."""
        with pytest.raises(SSRFBlockedError, match="private IP"):
            await check_ssrf("http://127.0.0.1/secret")

    @pytest.mark.asyncio
    async def test_hostname_resolving_to_private_ip(self) -> None:
        """Test that hostnames resolving to private IPs are blocked."""
        with patch("url_fetcher.resolve_hostname", new_callable=AsyncMock) as mock:
            mock.return_value = ["192.168.1.1"]
            with pytest.raises(SSRFBlockedError, match="resolves to private IP"):
                await check_ssrf("https://evil.com")

    @pytest.mark.asyncio
    @patch("url_fetcher.BLOCK_PRIVATE_IPS", False)
    async def test_ssrf_protection_disabled(self) -> None:
        """Test that SSRF protection can be disabled."""
        # Should not raise even for private IP
        await check_ssrf("http://127.0.0.1/")


class TestFetchUrl:
    """Tests for fetch_url function."""

    @pytest.mark.asyncio
    async def test_successful_fetch(self) -> None:
        """Test successful URL fetch."""
        with (
            patch("url_fetcher.check_ssrf", new_callable=AsyncMock),
            patch("url_fetcher.AsyncSession") as mock_session_class,
        ):
            mock_response = _mock_response()
            mock_session = _mock_session(
                mock_session_class, get_side_effect=[mock_response]
            )

            result = await fetch_url("https://example.com")
            assert result == "<html><body>Test</body></html>"
            mock_session.get.assert_awaited()
            get_kwargs = mock_session.get.await_args.kwargs
            assert get_kwargs["allow_redirects"] is False
            assert get_kwargs["impersonate"] == "chrome"

    @pytest.mark.asyncio
    async def test_http_error(self) -> None:
        """Test that HTTP errors raise FetchError."""
        with (
            patch("url_fetcher.check_ssrf", new_callable=AsyncMock),
            patch("url_fetcher.AsyncSession") as mock_session_class,
        ):
            mock_response = _mock_response(
                status_code=404, text="missing", reason="Not Found"
            )
            _mock_session(mock_session_class, get_side_effect=[mock_response])

            with pytest.raises(FetchError, match="HTTP error 404"):
                await fetch_url("https://example.com/notfound")

    @pytest.mark.asyncio
    async def test_timeout(self) -> None:
        """Test that timeouts raise FetchError."""
        from curl_cffi.requests.exceptions import Timeout

        with (
            patch("url_fetcher.check_ssrf", new_callable=AsyncMock),
            patch("url_fetcher.AsyncSession") as mock_session_class,
        ):
            _mock_session(
                mock_session_class, get_side_effect=Timeout("Timeout")
            )

            with pytest.raises(FetchError, match="timed out"):
                await fetch_url("https://slow.example.com")

    @pytest.mark.asyncio
    async def test_request_error(self) -> None:
        """Test that connection failures raise FetchError."""
        from curl_cffi.requests.exceptions import ConnectionError as CurlConnectionError

        with (
            patch("url_fetcher.check_ssrf", new_callable=AsyncMock),
            patch("url_fetcher.AsyncSession") as mock_session_class,
        ):
            _mock_session(
                mock_session_class,
                get_side_effect=CurlConnectionError("connection refused"),
            )

            with pytest.raises(FetchError, match="Failed to fetch URL"):
                await fetch_url("https://example.com")

    @pytest.mark.asyncio
    async def test_invalid_url(self) -> None:
        """Test that invalid URLs raise URLValidationError."""
        with pytest.raises(URLValidationError):
            await fetch_url("file:///etc/passwd")

    @pytest.mark.asyncio
    async def test_ssrf_blocked(self) -> None:
        """Test that SSRF-blocked URLs raise SSRFBlockedError."""
        with pytest.raises(SSRFBlockedError):
            await fetch_url("http://127.0.0.1/admin")

    @pytest.mark.asyncio
    async def test_session_uses_chrome_impersonation_by_default(self) -> None:
        """Test that fetches default to Chrome TLS impersonation."""
        with (
            patch("url_fetcher.check_ssrf", new_callable=AsyncMock),
            patch("url_fetcher.AsyncSession") as mock_session_class,
        ):
            _mock_session(
                mock_session_class, get_side_effect=[_mock_response()]
            )

            await fetch_url("https://example.com")

            session_kwargs = mock_session_class.call_args.kwargs
            assert session_kwargs["impersonate"] == "chrome"
            assert session_kwargs["allow_redirects"] is False
            assert session_kwargs["timeout"] == 30

    @pytest.mark.asyncio
    @patch("url_fetcher.URL_FETCH_IMPERSONATE", "firefox")
    async def test_impersonation_target_is_configurable(self) -> None:
        """Test that the impersonation target can be overridden."""
        with (
            patch("url_fetcher.check_ssrf", new_callable=AsyncMock),
            patch("url_fetcher.AsyncSession") as mock_session_class,
        ):
            mock_session = _mock_session(
                mock_session_class, get_side_effect=[_mock_response()]
            )

            await fetch_url("https://example.com")

            session_kwargs = mock_session_class.call_args.kwargs
            assert session_kwargs["impersonate"] == "firefox"
            assert mock_session.get.await_args.kwargs["impersonate"] == "firefox"

    @pytest.mark.asyncio
    async def test_redirect_to_public_url_is_followed(self) -> None:
        """Test that HTTP redirects to public URLs are followed."""
        redirect = _mock_response(
            status_code=302,
            text="",
            reason="Found",
            location="https://example.com/final",
        )
        final = _mock_response(text="<html>final</html>")

        with (
            patch("url_fetcher.check_ssrf", new_callable=AsyncMock) as mock_ssrf,
            patch("url_fetcher.AsyncSession") as mock_session_class,
        ):
            mock_session = _mock_session(
                mock_session_class, get_side_effect=[redirect, final]
            )

            result = await fetch_url("https://example.com/start")
            assert result == "<html>final</html>"
            assert mock_session.get.await_count == 2
            assert mock_session.get.await_args_list[1].args[0] == (
                "https://example.com/final"
            )
            checked_urls = [call.args[0] for call in mock_ssrf.await_args_list]
            assert "https://example.com/start" in checked_urls
            assert "https://example.com/final" in checked_urls

    @pytest.mark.asyncio
    async def test_redirect_to_private_ip_is_blocked(self) -> None:
        """Test that redirects to private IPs cannot bypass SSRF checks."""
        redirect = _mock_response(
            status_code=302,
            text="",
            reason="Found",
            location="http://127.0.0.1/secret",
        )

        with (
            patch("url_fetcher.AsyncSession") as mock_session_class,
            patch(
                "url_fetcher.resolve_hostname", new_callable=AsyncMock
            ) as mock_resolve,
        ):
            mock_resolve.return_value = ["93.184.216.34"]
            mock_session = _mock_session(
                mock_session_class, get_side_effect=[redirect]
            )

            with pytest.raises(SSRFBlockedError, match="private IP"):
                await fetch_url("https://example.com/redirect")

            # The redirect target must not be requested.
            assert mock_session.get.await_count == 1

    @pytest.mark.asyncio
    async def test_redirect_to_link_local_metadata_is_blocked(self) -> None:
        """Test that redirects to cloud metadata IPs are blocked."""
        redirect = _mock_response(
            status_code=301,
            text="",
            reason="Moved Permanently",
            location="http://169.254.169.254/latest/meta-data/",
        )

        with (
            patch("url_fetcher.AsyncSession") as mock_session_class,
            patch(
                "url_fetcher.resolve_hostname", new_callable=AsyncMock
            ) as mock_resolve,
        ):
            mock_resolve.return_value = ["93.184.216.34"]
            _mock_session(mock_session_class, get_side_effect=[redirect])

            with pytest.raises(SSRFBlockedError, match="private IP"):
                await fetch_url("https://example.com/redirect")

    @pytest.mark.asyncio
    async def test_redirect_to_non_http_scheme_is_blocked(self) -> None:
        """Test that redirects to non-HTTP schemes are rejected."""
        redirect = _mock_response(
            status_code=302,
            text="",
            reason="Found",
            location="file:///etc/passwd",
        )

        with (
            patch("url_fetcher.check_ssrf", new_callable=AsyncMock),
            patch("url_fetcher.AsyncSession") as mock_session_class,
        ):
            mock_session = _mock_session(
                mock_session_class, get_side_effect=[redirect]
            )

            with pytest.raises(URLValidationError, match="Invalid URL scheme"):
                await fetch_url("https://example.com/redirect")

            assert mock_session.get.await_count == 1

    @pytest.mark.asyncio
    async def test_relative_redirect_is_resolved_and_checked(self) -> None:
        """Test that relative Location headers are resolved before SSRF checks."""
        redirect = _mock_response(
            status_code=302,
            text="",
            reason="Found",
            location="/next",
        )
        final = _mock_response(text="<html>next</html>")

        with (
            patch("url_fetcher.check_ssrf", new_callable=AsyncMock) as mock_ssrf,
            patch("url_fetcher.AsyncSession") as mock_session_class,
        ):
            mock_session = _mock_session(
                mock_session_class, get_side_effect=[redirect, final]
            )

            result = await fetch_url("https://example.com/start")
            assert result == "<html>next</html>"
            assert mock_session.get.await_args_list[1].args[0] == (
                "https://example.com/next"
            )
            checked_urls = [call.args[0] for call in mock_ssrf.await_args_list]
            assert "https://example.com/next" in checked_urls

    @pytest.mark.asyncio
    async def test_too_many_redirects(self) -> None:
        """Test that exceeding the redirect limit raises FetchError."""
        redirects = [
            _mock_response(
                status_code=302,
                text="",
                reason="Found",
                location=f"https://example.com/r{i}",
            )
            for i in range(6)
        ]

        with (
            patch("url_fetcher.check_ssrf", new_callable=AsyncMock),
            patch("url_fetcher.AsyncSession") as mock_session_class,
        ):
            _mock_session(mock_session_class, get_side_effect=redirects)

            with pytest.raises(FetchError, match="Too many redirects"):
                await fetch_url("https://example.com/start")

    @pytest.mark.asyncio
    async def test_non_html_content_type_still_returns_body(self) -> None:
        """Test that content type does not change the returned body text."""
        with (
            patch("url_fetcher.check_ssrf", new_callable=AsyncMock),
            patch("url_fetcher.AsyncSession") as mock_session_class,
        ):
            mock_response = _mock_response(
                text="plain text body",
                headers={"content-type": "text/plain"},
            )
            _mock_session(mock_session_class, get_side_effect=[mock_response])

            result = await fetch_url("https://example.com/plain")
            assert result == "plain text body"


class _LocalFetchHandler(BaseHTTPRequestHandler):
    """Tiny HTTP server used to exercise the real curl_cffi client."""

    def log_message(self, format: str, *args) -> None:
        return

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/ok":
            body = b"<html><body>curl_cffi works</body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if parsed.path == "/plain":
            body = b"hello from plain text"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if parsed.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/ok")
            self.end_headers()
            return
        if parsed.path == "/slow":
            time.sleep(2)
            body = b"too slow"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if parsed.path == "/missing":
            self.send_response(404)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"missing")
            return
        self.send_response(404)
        self.end_headers()


@pytest.fixture
def local_http_server():
    """Start a loopback HTTP server for live curl_cffi fetch tests."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _LocalFetchHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    try:
        yield f"http://{host}:{port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


class TestCurlCffiLiveFetch:
    """Live tests that exercise curl_cffi against a local HTTP server."""

    @pytest.mark.asyncio
    @patch("url_fetcher.BLOCK_PRIVATE_IPS", False)
    async def test_live_fetch_returns_html(self, local_http_server: str) -> None:
        """Test that curl_cffi can fetch HTML from a real HTTP server."""
        result = await fetch_url(f"{local_http_server}/ok")
        assert "curl_cffi works" in result

    @pytest.mark.asyncio
    @patch("url_fetcher.BLOCK_PRIVATE_IPS", False)
    async def test_live_fetch_preserves_non_html_body(
        self, local_http_server: str
    ) -> None:
        """Test that a non-HTML content type still returns the response body."""
        result = await fetch_url(f"{local_http_server}/plain")
        assert result == "hello from plain text"

    @pytest.mark.asyncio
    @patch("url_fetcher.BLOCK_PRIVATE_IPS", False)
    async def test_live_fetch_follows_relative_redirect(
        self, local_http_server: str
    ) -> None:
        """Test that curl_cffi fetches follow relative redirects."""
        result = await fetch_url(f"{local_http_server}/redirect")
        assert "curl_cffi works" in result

    @pytest.mark.asyncio
    @patch("url_fetcher.BLOCK_PRIVATE_IPS", False)
    @patch("url_fetcher.URL_FETCH_TIMEOUT", 1)
    async def test_live_fetch_timeout(self, local_http_server: str) -> None:
        """Test that a slow response raises the timeout FetchError."""
        with pytest.raises(FetchError, match="timed out"):
            await fetch_url(f"{local_http_server}/slow")

    @pytest.mark.asyncio
    @patch("url_fetcher.BLOCK_PRIVATE_IPS", False)
    async def test_live_fetch_http_error(self, local_http_server: str) -> None:
        """Test that a live HTTP 404 raises FetchError."""
        with pytest.raises(FetchError, match="HTTP error 404"):
            await fetch_url(f"{local_http_server}/missing")

    @pytest.mark.asyncio
    async def test_live_fetch_loopback_blocked_by_ssrf(
        self, local_http_server: str
    ) -> None:
        """Test that loopback targets remain blocked when SSRF protection is on."""
        with pytest.raises(SSRFBlockedError):
            await fetch_url(f"{local_http_server}/ok")

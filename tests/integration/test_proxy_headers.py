"""
Integration tests for proxy header security.

Tests X-Forwarded-For and X-Real-IP handling, spoofing prevention,
and production vs development mode behavior.
"""

from unittest.mock import patch


class TestProxyHeadersSecurity:
    """Test security of proxy header handling"""

    def test_proxy_headers_trusted_in_production_mode(self, client):
        """Test that X-Forwarded-For is trusted when DEBUG_MODE=False"""
        from backend.utils.http_rate_limiter import get_real_ip
        from fastapi import Request
        from unittest.mock import Mock

        # Simulate production mode
        with patch("backend.config.settings.DEBUG_MODE", False):
            request = Mock(spec=Request)
            request.headers = {"X-Forwarded-For": "198.51.100.50"}

            ip = get_real_ip(request)
            assert ip == "198.51.100.50"

    def test_debug_mode_uses_the_right_most_forwarded_hop(self, client):
        """Final review A3: DEBUG_MODE no longer short-circuits to the socket peer, which
        (behind ``--forwarded-allow-ips "*"``) is the client-forged left-most hop."""
        from backend.utils.http_rate_limiter import get_real_ip
        from fastapi import Request
        from unittest.mock import Mock

        with (
            patch("backend.config.settings.DEBUG_MODE", True),
            patch("backend.utils.http_rate_limiter.get_remote_address", return_value="1.2.3.4"),
        ):
            request = Mock(spec=Request)
            request.headers = {"X-Forwarded-For": "1.2.3.4, 198.51.100.50"}

            ip = get_real_ip(request)
            assert ip == "198.51.100.50"

    def test_x_real_ip_not_trusted(self, client):
        """Bug #301: X-Real-IP is client-controlled on Render and is ignored"""
        from backend.utils.http_rate_limiter import get_real_ip
        from fastapi import Request
        from unittest.mock import Mock

        with (
            patch("backend.config.settings.DEBUG_MODE", False),
            patch("backend.utils.http_rate_limiter.get_remote_address", return_value="127.0.0.1"),
        ):
            request = Mock(spec=Request)
            request.headers = {"X-Real-IP": "198.51.100.75"}

            ip = get_real_ip(request)
            assert ip == "127.0.0.1"

    def test_proxy_chain_extracts_right_most_ip(self, client):
        """Bug #301: the right-most X-Forwarded-For hop is used (first is forgeable)"""
        from backend.utils.http_rate_limiter import get_real_ip
        from fastapi import Request
        from unittest.mock import Mock

        with patch("backend.config.settings.DEBUG_MODE", False):
            request = Mock(spec=Request)
            # Client -> Proxy1 -> Proxy2 -> Server
            request.headers = {"X-Forwarded-For": "198.51.100.50, 203.0.113.1, 203.0.113.2"}

            ip = get_real_ip(request)
            assert ip == "203.0.113.2"  # appended by the proxy nearest us


class TestHeaderSpoofingPrevention:
    """Test prevention of IP spoofing via proxy headers"""

    def test_spoofed_headers_rejected_in_debug_mode(self, client, db_session):
        """Test that spoofed X-Forwarded-For headers are rejected in debug mode"""
        # In development (DEBUG_MODE=True), proxy headers should be ignored
        # This prevents attackers from bypassing rate limits by setting fake headers

        # Attempt to spoof IP via header
        headers_with_spoofed_ip = {
            "X-Forwarded-For": "1.2.3.4",  # Attacker claims to be from this IP
            "X-Real-IP": "5.6.7.8",
        }

        # Make requests with spoofed headers
        for _ in range(11):
            response = client.post(
                "/api/auth/login",
                json={"email": "test@example.com", "password": "testpass123"},
                headers=headers_with_spoofed_ip,
            )

        # Should be rate limited based on real IP, not spoofed header
        assert response.status_code == 429

    def test_rate_limiting_uses_real_ip_not_spoofed(self, client, db_session):
        """Rate limiting keys on the hop our proxy appended, not the client's spoofed one.

        Render's proxy appends the real peer to a client-supplied X-Forwarded-For, so the
        client controls only the left part (final review A3: same rule in DEBUG_MODE)."""
        # Make 10 requests with different spoofed IPs
        for i in range(10):
            response = client.post(
                "/api/auth/login",
                json={"email": "test@example.com", "password": "testpass123"},
                # Different spoofed IP each time; the proxy-appended hop stays the same.
                headers={"X-Forwarded-For": f"1.2.3.{i}, 203.0.113.5"},
            )
            # Should not be rate limited yet (real IP is the same)
            assert response.status_code != 429, f"Request {i+1} was rate limited"

        # 11th request should be rate limited (based on real IP, not headers)
        response = client.post(
            "/api/auth/login",
            json={"email": "test@example.com", "password": "testpass123"},
            headers={"X-Forwarded-For": "1.2.3.99, 203.0.113.5"},
        )
        assert response.status_code == 429


class TestInvalidIPFormats:
    """Test handling of invalid/malformed IP addresses"""

    def test_malformed_x_forwarded_for_gracefully_handled(self, client):
        """Test that malformed X-Forwarded-For doesn't crash"""
        from backend.utils.http_rate_limiter import get_real_ip
        from fastapi import Request
        from unittest.mock import Mock

        with (
            patch("backend.config.settings.DEBUG_MODE", False),
            patch("backend.utils.http_rate_limiter.get_remote_address", return_value="127.0.0.1"),
        ):
            request = Mock(spec=Request)
            request.headers = {"X-Forwarded-For": "invalid-ip-format"}

            # Should not crash, extracts first element
            ip = get_real_ip(request)
            assert ip == "invalid-ip-format"  # Returns as-is, validation happens elsewhere

    def test_empty_x_forwarded_for_falls_back(self, client):
        """Test that empty X-Forwarded-For falls back to direct IP"""
        from backend.utils.http_rate_limiter import get_real_ip
        from fastapi import Request
        from unittest.mock import Mock

        with (
            patch("backend.config.settings.DEBUG_MODE", False),
            patch("backend.utils.http_rate_limiter.get_remote_address", return_value="127.0.0.1"),
        ):
            request = Mock(spec=Request)
            request.headers = {"X-Forwarded-For": ""}

            ip = get_real_ip(request)
            # Empty header should fall back to X-Real-IP or direct IP
            assert ip == "127.0.0.1"

    def test_whitespace_only_x_forwarded_for(self, client):
        """Test that whitespace-only X-Forwarded-For is handled"""
        from backend.utils.http_rate_limiter import get_real_ip
        from fastapi import Request
        from unittest.mock import Mock

        with (
            patch("backend.config.settings.DEBUG_MODE", False),
            patch("backend.utils.http_rate_limiter.get_remote_address", return_value="127.0.0.1"),
        ):
            request = Mock(spec=Request)
            request.headers = {"X-Forwarded-For": "   "}

            ip = get_real_ip(request)
            assert ip.strip() == "" or ip == "127.0.0.1"  # Either stripped empty or fallback


class TestRateLimitBypassAttempts:
    """Test that rate limit bypass attempts are prevented"""

    def test_cannot_bypass_with_changing_x_forwarded_for(self, client, db_session):
        """Changing the client-controlled part of X-Forwarded-For doesn't bypass limits"""
        # Attacker tries to bypass by changing X-Forwarded-For on each request
        for i in range(11):
            response = client.post(
                "/api/auth/login",
                json={"email": "test@example.com", "password": "testpass123"},
                # Spoofed left part changes; the proxy-appended right-most hop doesn't.
                headers={"X-Forwarded-For": f"10.0.0.{i}, 203.0.113.6"},
            )

            if i < 10:
                # First 10 requests succeed (not rate limited)
                assert response.status_code != 429, f"Request {i+1} was prematurely rate limited"
            else:
                # 11th request is rate limited (keyed on the right-most hop)
                assert response.status_code == 429, "Rate limit bypass succeeded (security issue!)"

    def test_cannot_bypass_with_multiple_headers(self, client, db_session):
        """Test that setting multiple proxy headers doesn't bypass limits"""
        # Attacker tries to confuse parser with multiple headers
        headers = {
            "X-Forwarded-For": "10.0.0.1",
            "X-Real-IP": "10.0.0.2",
            "Forwarded": "for=10.0.0.3",
            "X-Originating-IP": "10.0.0.4",
        }

        for i in range(11):
            response = client.post(
                "/api/auth/login",
                json={"email": "test@example.com", "password": "testpass123"},
                headers=headers,
            )

        # Should still be rate limited
        assert response.status_code == 429


class TestProductionVsDebugMode:
    """Test differences between production and debug mode behavior"""

    def test_production_mode_trusts_proxy(self):
        """Test that production mode trusts X-Forwarded-For"""
        from backend.utils.http_rate_limiter import get_real_ip
        from fastapi import Request
        from unittest.mock import Mock

        with patch("backend.config.settings.DEBUG_MODE", False):
            request = Mock(spec=Request)
            request.headers = {"X-Forwarded-For": "203.0.113.50"}

            ip = get_real_ip(request)
            assert ip == "203.0.113.50"  # Trusts header

    def test_debug_mode_uses_the_same_order_as_production(self):
        """Final review A3: no DEBUG_MODE shortcut to the socket peer."""
        from backend.utils.http_rate_limiter import get_real_ip
        from fastapi import Request
        from unittest.mock import Mock

        with (
            patch("backend.config.settings.DEBUG_MODE", True),
            patch("backend.utils.http_rate_limiter.get_remote_address", return_value="127.0.0.1"),
        ):
            request = Mock(spec=Request)
            request.headers = {"X-Forwarded-For": "203.0.113.50"}

            ip = get_real_ip(request)
            assert ip == "203.0.113.50"

    def test_security_rationale_documented(self):
        """Test that security rationale is documented in code"""
        from backend.utils.http_rate_limiter import get_real_ip
        import inspect

        # Check that function docstring mentions security rationale
        docstring = inspect.getdoc(get_real_ip)
        assert "Security" in docstring or "production" in docstring.lower()
        assert "DEBUG_MODE" in docstring  # documents that debug mode has no shortcut

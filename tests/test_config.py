import unittest

from config import validate_proxy_url


class ProxyUrlTests(unittest.TestCase):
    def test_optional_and_valid_values(self):
        for value in ("", "http://localhost:8080", "socks5://localhost:1080"):
            validate_proxy_url(value)

    def test_placeholder_and_invalid_port(self):
        for value in ("http://host:port", "http://host:99999", "not-a-url"):
            with self.assertRaisesRegex(ValueError, "PROXY_URL is invalid"):
                validate_proxy_url(value)

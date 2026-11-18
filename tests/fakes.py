"""Fake HTTP client: returns canned responses, fails on any unexpected URL.

Guarantees the tests never touch the network.
"""

import json


class FakeHttp:
    def __init__(self, responses: dict[str, object], robots_ok: bool = True):
        self.responses = responses      # URL prefix -> dict/list (JSON) or str (text)
        self.robots_ok = robots_ok
        self.calls: list[tuple[str, dict | None, dict | None]] = []

    def _lookup(self, url):
        for prefix in sorted(self.responses, key=len, reverse=True):
            if url.startswith(prefix):
                return self.responses[prefix]
        raise OSError(f"unexpected URL in test: {url}")

    def get_json(self, url, params=None, headers=None):
        self.calls.append((url, params, headers))
        value = self._lookup(url)
        return json.loads(value) if isinstance(value, str) else value

    def get_text(self, url, params=None, headers=None):
        self.calls.append((url, params, headers))
        value = self._lookup(url)
        return value if isinstance(value, str) else json.dumps(value)

    def post_json(self, url, body, headers=None):
        self.calls.append((url, body, headers))
        value = self._lookup(url)
        if callable(value):
            value = value(body)
        return json.loads(value) if isinstance(value, str) else value

    def robots_allowed(self, url):
        return self.robots_ok

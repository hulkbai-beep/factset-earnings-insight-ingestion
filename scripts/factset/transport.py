from __future__ import annotations

import urllib.error
import urllib.request

from .models import HttpResponse


class RequestFailure(RuntimeError):
    """A network or transport failure without a usable HTTP response."""


class UrllibHttpClient:
    """Small injectable HTTP client; urllib follows redirects by default."""

    user_agent = "factset-earnings-insight-ingestion/1.0"

    def request(self, method: str, url: str, timeout: float) -> HttpResponse:
        request = urllib.request.Request(
            url,
            method=method,
            headers={"User-Agent": self.user_agent, "Accept": "application/pdf,*/*;q=0.1"},
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                body = b"" if method == "HEAD" else response.read()
                return HttpResponse(
                    status=response.status,
                    headers={key.lower(): value for key, value in response.headers.items()},
                    body=body,
                )
        except urllib.error.HTTPError as exc:
            body = b"" if method == "HEAD" else exc.read()
            return HttpResponse(
                status=exc.code,
                headers={key.lower(): value for key, value in exc.headers.items()},
                body=body,
            )
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise RequestFailure(str(exc)) from exc

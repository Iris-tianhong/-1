"""Internal HTTP requests from the query gateway to the API container."""

from dataclasses import dataclass
from http.client import HTTPException
from email.message import Message
import json
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import (
    HTTPRedirectHandler,
    ProxyHandler,
    Request,
    build_opener,
)


class UpstreamConnectionError(Exception):
    """The API did not return a complete HTTP response."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


@dataclass
class HttpResponse:
    status_code: int
    content: bytes
    headers: Message
    reason: str

    @property
    def ok(self):
        return 200 <= self.status_code < 300

    @property
    def text(self):
        return self.content.decode("utf-8", errors="replace")

    def json(self):
        return json.loads(self.text)


def request(method, url, *, params=None, headers=None, json_body=None, timeout=30):
    if params:
        url += "?" + urlencode(params, doseq=True)
    headers = dict(headers or {})
    data = None
    if json_body is not None:
        data = json.dumps(json_body).encode("utf-8")
        headers["Content-Type"] = "application/json"

    # Requests go directly to the API container. Do not forward the bearer through redirects.
    opener = build_opener(ProxyHandler({}), NoRedirect())
    outgoing = Request(url, method=method, data=data, headers=headers)
    try:
        try:
            response = opener.open(outgoing, timeout=timeout)
        except HTTPError as error:
            response = error
        with response:
            return HttpResponse(response.code, response.read(), response.headers, str(response.reason))
    except (URLError, OSError, HTTPException) as error:
        raise UpstreamConnectionError(str(error)) from error

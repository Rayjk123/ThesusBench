"""OpenAPI-validating HTTP client behind the ``api`` and ``replica`` fixtures."""
from __future__ import annotations

from typing import Any

import threading

import httpx
from openapi_core import OpenAPI
from openapi_core.datatypes import RequestParameters
from openapi_core.templating.paths.exceptions import PathError
from openapi_core.templating.responses.exceptions import ResponseNotFound
from werkzeug.datastructures import Headers, ImmutableMultiDict

from theseus.grader.interfaces import ContractViolation
from theseus.packloader.openapi import close_objects

DEFAULT_TIMEOUT = httpx.Timeout(10.0, connect=5.0)


class _Req:
    def __init__(self, req: httpx.Request):
        url = req.url
        self.host_url = f"{url.scheme}://{url.netloc.decode()}"
        self.path = url.path
        self.method = req.method.lower()
        self.body = req.content or None
        self.content_type = (req.headers.get("content-type") or "").lower()
        self.parameters = RequestParameters(
            query=ImmutableMultiDict(list(url.params.multi_items())),
            header=Headers(list(req.headers.multi_items())),
            cookie=ImmutableMultiDict(),
        )

    @property
    def full_url_pattern(self) -> str:
        return self.host_url + self.path


class _Resp:
    def __init__(self, resp: httpx.Response):
        self.status_code = resp.status_code
        self.data = resp.content
        self.headers = Headers(list(resp.headers.multi_items()))
        self.content_type = (resp.headers.get("content-type") or "").lower()


def _detail(e: Exception) -> str:
    """Readable explanation of an openapi-core error: schema errors first."""
    schema_msgs: list[str] = []
    chain: list[str] = []
    cur: BaseException | None = e
    while cur is not None:
        for se in getattr(cur, "schema_errors", None) or ():
            path = "/".join(str(p) for p in getattr(se, "absolute_path", []))
            schema_msgs.append(f"{path or '<body>'}: {getattr(se, 'message', se)}")
        chain.append(f"{type(cur).__name__}: {cur}")
        cur = cur.__cause__
    head = "; ".join(dict.fromkeys(schema_msgs)) if schema_msgs else chain[0]
    return head[:2000]


class ContractValidator:
    """Validates httpx responses against a (sliced) OpenAPI document.

    Object schemas are closed (``additionalProperties: false`` unless the spec says
    otherwise), so undocumented response fields are violations. Server URLs in the
    spec are ignored: any host matches.
    """

    def __init__(self, spec: dict[str, Any]):
        doc = close_objects(spec)
        doc["servers"] = [{"url": "/"}]
        self.openapi = OpenAPI.from_dict(doc)

    def check(self, resp: httpx.Response, expect_status: int | None = None) -> None:
        req = resp.request
        try:
            self.openapi.validate_response(_Req(req), _Resp(resp))
        except (ResponseNotFound, PathError) as e:
            if expect_status is not None and resp.status_code == expect_status:
                return  # an undocumented status the test asked for (405, 413, ...)
            raise ContractViolation(req.method, req.url.path, resp.status_code, _detail(e)) from None
        except Exception as e:  # openapi-core validation errors
            raise ContractViolation(req.method, req.url.path, resp.status_code, _detail(e)) from None


class ValidatingClient:
    """ContractClient implementation (see interfaces.py)."""

    def __init__(self, base_url: str, validator: ContractValidator | None, http: httpx.Client | None = None):
        self.base_url = base_url.rstrip("/")
        self._validator = validator
        self._http = http or httpx.Client(timeout=DEFAULT_TIMEOUT)
        self.last_response: httpx.Response | None = None
        # httpx.Client isn't safe to share across threads: tests that fan out requests
        # from a thread pool got "Bad file descriptor" from a pooled connection. The
        # creating thread uses the shared client; every other thread gets its own.
        self._owner = threading.get_ident()
        self._local = threading.local()
        self._extra: list[httpx.Client] = []
        self._extra_lock = threading.Lock()

    def _client(self) -> httpx.Client:
        if threading.get_ident() == self._owner:
            return self._http
        c = getattr(self._local, "client", None)
        if c is None:
            c = self._local.client = httpx.Client(timeout=DEFAULT_TIMEOUT)
            with self._extra_lock:
                self._extra.append(c)
        return c

    def request(self, method: str, path: str, *, expect_status: int | None = None, **kwargs: Any) -> httpx.Response:
        url = path if path.startswith(("http://", "https://")) else self.base_url + (path if path.startswith("/") else "/" + path)
        resp = self._client().request(method.upper(), url, **kwargs)
        self.last_response = resp
        if self._validator is not None:
            self._validator.check(resp, expect_status)
        if expect_status is not None and resp.status_code != expect_status:
            body = resp.text[:300]
            raise AssertionError(
                f"{method.upper()} {path}: expected status {expect_status}, got {resp.status_code}: {body}"
            )
        return resp

    def get(self, path: str, **kw: Any) -> httpx.Response:
        return self.request("GET", path, **kw)

    def post(self, path: str, **kw: Any) -> httpx.Response:
        return self.request("POST", path, **kw)

    def patch(self, path: str, **kw: Any) -> httpx.Response:
        return self.request("PATCH", path, **kw)

    def put(self, path: str, **kw: Any) -> httpx.Response:
        return self.request("PUT", path, **kw)

    def delete(self, path: str, **kw: Any) -> httpx.Response:
        return self.request("DELETE", path, **kw)

    def head(self, path: str, **kw: Any) -> httpx.Response:
        return self.request("HEAD", path, **kw)

    def options(self, path: str, **kw: Any) -> httpx.Response:
        return self.request("OPTIONS", path, **kw)

    def close(self) -> None:
        self._http.close()
        self.close_thread_clients()

    def close_thread_clients(self) -> None:
        with self._extra_lock:
            extra, self._extra = self._extra, []
        for c in extra:
            c.close()


def raw_client(base_url: str) -> httpx.Client:
    return httpx.Client(base_url=base_url, timeout=DEFAULT_TIMEOUT)


__all__ = ["ContractValidator", "ValidatingClient", "raw_client"]

"""
Shared httpx client factory.

Outbound requests from the panel identify as GnuKontrolR-Browser. Requests to a site
container's API (port 9000) are also signed with that site's own API token, and the
signature on the answer is checked.

Signature format, shared with docker/site-template/container_api.py:
  request   HMAC-SHA256(token, METHOD | path | request id | body)
  response  HMAC-SHA256(token, request id | body)
The request id is "<unix time>.<32 hex digits>", so the container can refuse old ones.
"""

import hashlib
import hmac
import os
import secrets
import time

import httpx

PANEL_UA = "GnuKontrolR-Browser/1.0"
CONTAINER_API_PORT = 9000
# Shared token: used by platform containers (mail events) and by sites created before
# every site had its own token.
CONTAINER_API_TOKEN = os.environ.get("CONTAINER_API_TOKEN", "")


def _sign(token: str, *parts: bytes) -> str:
    return hmac.new(token.encode(), b"|".join(parts), hashlib.sha256).hexdigest()


def sign_request(token: str, method: str, path: str, body: bytes = b"") -> tuple[str, str]:
    """Return (request_id, signature) for a unique signed request."""
    request_id = f"{int(time.time())}.{secrets.token_hex(16)}"
    return request_id, _sign(token, method.upper().encode(), path.encode(), request_id.encode(), body)


def verify_response_signature(token: str, request_id: str, body: bytes, sig: str) -> bool:
    """Verify the container's response signature matches."""
    return hmac.compare_digest(sig, _sign(token, request_id.encode(), body))


def panel_client(**kwargs) -> httpx.AsyncClient:
    """Return an AsyncClient with the panel User-Agent pre-set."""
    headers = dict(kwargs.pop("headers", {}))
    headers.setdefault("User-Agent", PANEL_UA)
    return _SignedClient(headers=headers, **kwargs)


class _SignedClient(httpx.AsyncClient):
    """AsyncClient that signs container API requests and checks the signed answers."""

    async def send(self, request: httpx.Request, *, stream: bool = False, **kwargs) -> httpx.Response:
        scheme, _, token = request.headers.get("Authorization", "").partition(" ")
        if request.url.port != CONTAINER_API_PORT or scheme != "Bearer" or not token:
            return await super().send(request, stream=stream, **kwargs)

        body = await request.aread()
        request_id, sig = sign_request(token, request.method, request.url.path, body)
        request.headers["X-Request-Id"] = request_id
        request.headers["X-Signature"] = sig
        response = await super().send(request, stream=stream, **kwargs)

        # Streamed downloads are too large to buffer, so the container does not sign them
        if stream:
            return response
        answer = response.headers.get("X-Response-Signature", "")
        if not answer or not verify_response_signature(token, request_id, response.content, answer):
            # A refused request (wrong token, proxy error) is reported by its status code
            if response.is_success:
                raise httpx.HTTPStatusError(
                    "The container's answer has no valid signature",
                    request=request,
                    response=response,
                )
        return response

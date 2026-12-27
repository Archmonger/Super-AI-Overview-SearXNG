"""The plugin's own HTTP transport.

SearXNG's ``searx.network`` is used only to read the configured TLS
verification flag; the request itself goes through ``http.client`` so the
streaming route can read the upstream body incrementally.
"""

import http.client
import json
import ssl
from urllib.parse import urlparse

try:
    from searx.network import get_network
except ImportError:
    get_network = None

from . import logger
from .constants import PLUGIN_NAME, STREAM_TIMEOUT_SEC

# Safety ceiling for one non-streaming response body. Chat-completion JSON is
# typically well under a megabyte; the cap exists only so a misbehaving
# upstream cannot make the plugin buffer forever. Exceeding it is a hard
# failure (logged, returns None), not a silent truncation.
MAX_NONSTREAM_RESPONSE_BYTES = 64 * 1024 * 1024


def _get_streaming_connection(url: str) -> tuple[http.client.HTTPConnection, str]:
    parsed = urlparse(url)
    host = parsed.hostname
    if not host:
        raise ValueError(f"URL has no host: {url!r}")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    path = parsed.path + ("?" + parsed.query if parsed.query else "")

    verify_ssl = True
    if get_network is not None:
        try:
            net = get_network()
            verify_ssl = getattr(net, "verify", True)
        except Exception as exc:  # noqa: BLE001 - optional TLS probe must not block requests
            logger.debug(f"{PLUGIN_NAME}: could not read network TLS setting: {exc}")

    conn: http.client.HTTPConnection
    if parsed.scheme == "https":
        ctx = (
            ssl.create_default_context() if verify_ssl else ssl._create_unverified_context()  # noqa: S323 - honors SearXNG's network.verify=false
        )
        conn = http.client.HTTPSConnection(host, port, timeout=STREAM_TIMEOUT_SEC, context=ctx)
    else:
        conn = http.client.HTTPConnection(host, port, timeout=STREAM_TIMEOUT_SEC)

    return conn, path


def _post_chat_completion(plugin, body, timeout_sec):
    """One non-streaming chat completion, parsed, or None.

    Goes through the same http.client path the streaming generator uses rather
    than searx.network: the streaming half already owns that transport choice
    (SSL verification taken from the network layer, timeouts, proxies) and a
    second way to reach the same endpoint would mean two sets of behaviour to
    keep honest.
    """
    conn = None
    try:
        conn, path = _get_streaming_connection(plugin.endpoint_url)
        conn.timeout = timeout_sec
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "HTTP-Referer": "https://github.com/searxng/searxng",
            "X-Title": "SearXNG",
        }
        if plugin.provider == "azure":
            headers["api-key"] = plugin.api_key
        else:
            headers["Authorization"] = f"Bearer {plugin.api_key}"
        conn.request("POST", path, body=json.dumps(body).encode("utf-8"), headers=headers)
        res = conn.getresponse()
        if res.status != 200:
            head = res.read(2048)
            logger.debug(
                f"{PLUGIN_NAME}: tool probe upstream {res.status}: {head[:200].decode('utf-8', errors='replace')}"
            )
            return None
        # Read the whole body. A single bounded read (the previous
        # res.read(262144)) cut valid responses larger than the cap mid-JSON,
        # and the parse failure below then looked exactly like a transport
        # error: a complete completion was silently discarded. Loop to EOF
        # with an explicit safety ceiling instead.
        chunks = []
        size = 0
        while True:
            chunk = res.read(65536)
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
            if size > MAX_NONSTREAM_RESPONSE_BYTES:
                logger.warning(
                    f"{PLUGIN_NAME}: upstream response exceeds {MAX_NONSTREAM_RESPONSE_BYTES} bytes; discarding it."
                )
                return None
        raw = b"".join(chunks)
        return json.loads(raw.decode("utf-8", errors="replace"))
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"{PLUGIN_NAME}: tool probe transport error: {exc}")
        return None
    finally:
        if conn:
            try:
                conn.close()
            except Exception as exc:  # noqa: BLE001 - cleanup must not mask the result
                logger.debug(f"{PLUGIN_NAME}: error closing probe connection: {exc}")

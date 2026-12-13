"""Fetch a .pptx from a cloud share link (Google Drive / Slides, Dropbox, OneDrive), in memory only.

The server only talks to an allow-list of cloud-storage hosts, follows redirects one hop at a time
(re-checking every hop against the allow-list), refuses hosts that resolve to private addresses,
and stops reading at the size cap. Nothing is written to disk.
"""

from __future__ import annotations

import base64
import ipaddress
import re
import socket
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

import httpx

ALLOWED_SUFFIXES = (
    "drive.google.com", "docs.google.com", "drive.usercontent.google.com", "googleusercontent.com",
    "dropbox.com", "dropboxusercontent.com",
    "1drv.ms", "onedrive.live.com", "api.onedrive.com", "1drv.com", "sharepoint.com", "livefilestore.com",
)
MAX_REDIRECTS = 6
TIMEOUT = httpx.Timeout(20.0, connect=8.0)
PPTX_MAGIC = b"PK\x03\x04"


class LinkError(ValueError):
    """A user-facing problem with the link."""


def _host_allowed(host: str | None) -> bool:
    host = (host or "").lower().rstrip(".")
    return any(host == s or host.endswith("." + s) for s in ALLOWED_SUFFIXES)


def _public_host(host: str) -> bool:
    try:
        infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if not ip.is_global:
            return False
    return True


def service_of(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    if "google" in host:
        return "Google Drive"
    if "dropbox" in host:
        return "Dropbox"
    return "OneDrive"


def direct_url(url: str) -> str:
    """Turn a share link into a direct-download URL. Raises LinkError for unsupported links."""
    url = (url or "").strip()
    p = urlparse(url)
    if p.scheme not in ("https", "http") or not p.hostname:
        raise LinkError("Paste a full share link that starts with https://")
    if not _host_allowed(p.hostname):
        raise LinkError("Only Google Drive, Google Slides, Dropbox and OneDrive links are supported.")
    host = p.hostname.lower()
    p = p._replace(scheme="https")

    if host == "docs.google.com":
        m = re.search(r"/presentation/d/([\w-]{10,})", p.path)
        if m:  # Google Slides: export straight to .pptx
            return f"https://docs.google.com/presentation/d/{m.group(1)}/export/pptx"
        raise LinkError("That Google link isn't a Slides presentation. Share the .pptx file or the Slides deck.")
    if host == "drive.google.com":
        m = re.search(r"/file/d/([\w-]{10,})", p.path)
        file_id = m.group(1) if m else parse_qs(p.query).get("id", [None])[0]
        if not file_id:
            raise LinkError("Couldn't find the file in that Google Drive link. Use Share > Copy link on the file.")
        return f"https://drive.usercontent.google.com/download?{urlencode({'id': file_id, 'export': 'download', 'confirm': 't'})}"
    if host.endswith("dropbox.com"):
        q = parse_qs(p.query)
        q.pop("dl", None)
        q["dl"] = ["1"]
        return urlunparse(p._replace(query=urlencode(q, doseq=True)))
    if host == "1drv.ms" or host == "onedrive.live.com":
        token = base64.urlsafe_b64encode(url.encode()).decode().rstrip("=")
        return f"https://api.onedrive.com/v1.0/shares/u!{token}/root/content"
    if host.endswith("sharepoint.com"):
        q = parse_qs(p.query)
        q["download"] = ["1"]
        return urlunparse(p._replace(query=urlencode(q, doseq=True)))
    return urlunparse(p)


async def fetch_pptx(url: str, max_bytes: int) -> tuple[bytes, str]:
    """Download the deck behind a share link. Returns (bytes, filename)."""
    target = direct_url(url)
    service = service_of(url)
    async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False,
                                 headers={"User-Agent": "PPT-Analyzer/1.0 (+deck download)"}) as client:
        for _ in range(MAX_REDIRECTS + 1):
            host = urlparse(target).hostname or ""
            if not _host_allowed(host) or not _public_host(host):
                raise LinkError(f"The {service} link redirected somewhere we don't download from.")
            async with client.stream("GET", target) as resp:
                if resp.is_redirect:
                    target = str(resp.url.join(resp.headers.get("location", "")))
                    continue
                if resp.status_code in (401, 403, 404):
                    raise LinkError(f"{service} wouldn't share that file. Set it to 'Anyone with the link can view' and try again.")
                if resp.status_code >= 400:
                    raise LinkError(f"{service} returned an error ({resp.status_code}). Try again in a minute.")
                length = resp.headers.get("content-length")
                if length and length.isdigit() and int(length) > max_bytes:
                    raise LinkError(f"That file is larger than {max_bytes // (1024 * 1024)} MB.")
                chunks, size = [], 0
                async for chunk in resp.aiter_bytes():
                    size += len(chunk)
                    if size > max_bytes:
                        raise LinkError(f"That file is larger than {max_bytes // (1024 * 1024)} MB.")
                    chunks.append(chunk)
                data = b"".join(chunks)
                if not data.startswith(PPTX_MAGIC):
                    raise LinkError(f"That {service} link didn't give us a .pptx file. Check it's shared publicly and is a PowerPoint or Slides deck.")
                return data, _filename(resp.headers.get("content-disposition", ""), service)
    raise LinkError(f"The {service} link redirected too many times.")


def _filename(disposition: str, service: str) -> str:
    m = re.search(r"filename\*=UTF-8''([^;]+)", disposition) or re.search(r'filename="?([^";]+)"?', disposition)
    if m:
        from urllib.parse import unquote
        name = unquote(m.group(1)).strip().replace("/", "_").replace("\\", "_")[:120]
        if name:
            return name if name.lower().endswith(".pptx") else name.rsplit(".", 1)[0] + ".pptx"
    return f"Deck from {service}.pptx"

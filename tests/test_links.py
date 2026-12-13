"""Share-link import: URL conversion and refusal rules (no network)."""

import pytest
from fastapi.testclient import TestClient

from app.links import LinkError, _filename, direct_url
from app.main import app


@pytest.mark.parametrize("url, expected", [
    ("https://drive.google.com/file/d/1AbCdEfGhIjKlMnOp/view?usp=sharing",
     "https://drive.usercontent.google.com/download?id=1AbCdEfGhIjKlMnOp&export=download&confirm=t"),
    ("https://drive.google.com/open?id=1AbCdEfGhIjKlMnOp",
     "https://drive.usercontent.google.com/download?id=1AbCdEfGhIjKlMnOp&export=download&confirm=t"),
    ("https://docs.google.com/presentation/d/1AbCdEfGhIjKlMnOpQr/edit#slide=id.p",
     "https://docs.google.com/presentation/d/1AbCdEfGhIjKlMnOpQr/export/pptx"),
    ("https://www.dropbox.com/scl/fi/abc/deck.pptx?rlkey=x&dl=0",
     "https://www.dropbox.com/scl/fi/abc/deck.pptx?rlkey=x&dl=1"),
])
def test_share_links_become_direct_downloads(url, expected):
    assert direct_url(url) == expected


def test_onedrive_uses_shares_api():
    assert direct_url("https://1drv.ms/p/s!AbCdEf").startswith("https://api.onedrive.com/v1.0/shares/u!")


@pytest.mark.parametrize("url", [
    "https://evil.example.com/deck.pptx",
    "https://drive.google.com.evil.com/file/d/1AbCdEfGhIjKlMnOp/view",
    "ftp://drive.google.com/file/d/1AbCdEfGhIjKlMnOp/view",
    "file:///etc/passwd",
    "http://127.0.0.1:8000/health",
    "https://docs.google.com/document/d/1AbCdEfGhIjKlMnOp/edit",
    "not a url",
])
def test_unsupported_links_are_refused(url):
    with pytest.raises(LinkError):
        direct_url(url)


def test_filename_from_content_disposition():
    assert _filename('attachment; filename="Quarterly review.pptx"', "Dropbox") == "Quarterly review.pptx"
    assert _filename("attachment; filename*=UTF-8''Plan%20B.pptx", "Dropbox") == "Plan B.pptx"
    assert _filename("", "OneDrive") == "Deck from OneDrive.pptx"
    assert "/" not in _filename('attachment; filename="../../x.pptx"', "Dropbox")


def test_fetch_link_endpoint_rejects_bad_input():
    client = TestClient(app)
    r = client.post("/fetch-link", json={"url": "https://evil.example.com/a.pptx"})
    assert r.status_code == 400 and "Google Drive" in r.json()["detail"]
    assert client.post("/fetch-link", json={"nope": 1}).status_code == 422
    assert client.post("/fetch-link", content=b"x" * 20000, headers={"content-type": "application/json"}).status_code == 413

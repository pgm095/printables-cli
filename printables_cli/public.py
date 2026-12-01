"""Anonymous access to public model files; no Chrome or account cookies."""
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

import httpx

ENDPOINT = "https://api.printables.com/graphql/"
FIELDS = {"stls": "stl", "otherFiles": "other"}
LIST = """query PublicFiles($id: ID!) {
  print(id: $id) { name stls { id name fileSize } otherFiles { id name fileSize } }
}"""
LINK = """mutation PublicLink($id: ID!, $model: ID!, $kind: DownloadFileTypeEnum!) {
  getDownloadLink(id: $id, printId: $model, fileType: $kind, source: model_detail) { ok output { link } }
}"""


class PublicError(Exception):
    pass


def graphql(client, query, **variables):
    try:
        resp = client.post(ENDPOINT, json={"query": query, "variables": variables})
        if resp.status_code in (401, 403, 429):
            raise PublicError(f"Anonymous API unavailable (HTTP {resp.status_code})")
        body = resp.json()
    except (httpx.HTTPError, ValueError):
        raise PublicError("Could not reach the public API or read its response") from None
    if body.get("errors") or not resp.is_success or not body.get("data"):
        raise PublicError("Printables rejected the public API request")
    return body["data"]


def files(client, model):
    entry = graphql(client, LIST, id=model).get("print")
    if not entry:
        raise PublicError("Model not found or not public")
    rows = []
    for field, kind in FIELDS.items():
        for row in entry.get(field) or []:
            ext = Path(row["name"]).suffix.lower()
            if ext in {".stl", ".3mf"}:
                rows.append({**row, "type": ext[1:], "api_type": kind})
    return entry["name"], rows


def download(client, model, row, dest):
    name = row["name"]
    if not name or name in {".", ".."} or "/" in name or "\\" in name or "\0" in name:
        raise PublicError("Unsafe file name in the API response")
    result = graphql(client, LINK, id=str(row["id"]), model=model, kind=row["api_type"])["getDownloadLink"] or {}
    link = (result.get("output") or {}).get("link")
    if not result.get("ok") or not link or urlsplit(link).scheme != "https":
        raise PublicError("Printables did not issue a public download link")
    part = None
    try:
        with client.stream("GET", link, follow_redirects=True) as resp:
            resp.raise_for_status()
            with tempfile.NamedTemporaryFile(dir=dest, delete=False) as stream:
                part = Path(stream.name)
                for chunk in resp.iter_bytes(256 * 1024):
                    stream.write(chunk)
        if row.get("fileSize") is not None and part.stat().st_size != row["fileSize"]:
            raise PublicError(f"Unexpected download size for {name}")
        part.replace(dest / name)
    except (httpx.HTTPError, OSError):
        raise PublicError(f"Could not download {name}") from None
    finally:
        if part is not None:
            part.unlink(missing_ok=True)

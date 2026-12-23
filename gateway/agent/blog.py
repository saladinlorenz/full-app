# -*- coding: utf-8 -*-
"""Publication sur le blog de l'utilisateur (WordPress, Ghost, webhook).

Trois adaptateurs réels, sans dépendance nouvelle (httpx déjà utilisé) :

- **WordPress** : REST `/wp-json/wp/v2/posts` + Application Password
  (`BLOG_USER` / `BLOG_APP_PASSWORD`). Crée un brouillon par défaut.
- **Ghost** : Admin API `/ghost/api/admin/posts/` avec JWT HS256 signé
  localement (`GHOST_ADMIN_KEY = id:secret`).
- **webhook** : POST JSON vers `BLOG_WEBHOOK_URL` (signature optionnelle
  `X-Blog-Secret`), pour un site maison.

Le statut par défaut est **draft**. `status="publish"` est un acte explicite :
la porte ACOS le classe en publication externe et demande une décision humaine.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import time
from typing import Any, Dict, List, Optional

import httpx

DEFAULT_TIMEOUT = 25.0


def _clean(text: Any, limit: int = 200_000) -> str:
    return str(text or "")[:limit]


def _env(*names: str) -> str:
    for name in names:
        value = os.getenv(name)
        if value:
            return str(value).strip()
    return ""


def _md_to_html(text: str) -> str:
    """Conversion minimale et prévisible (pas de dépendance markdown)."""
    src = str(text or "").replace("\r\n", "\n")
    blocks = re.split(r"\n{2,}", src)
    out: List[str] = []
    in_list = False
    for block in blocks:
        line = block.strip()
        if not line:
            continue
        if line.startswith("```"):
            body = re.sub(r"^```[a-zA-Z]*\n?", "", line)
            body = re.sub(r"\n?```$", "", body)
            out.append(f"<pre><code>{_esc(body)}</code></pre>")
            continue
        heading = re.match(r"^(#{1,4})\s+(.*)$", line)
        if heading:
            level = len(heading.group(1))
            out.append(f"<h{level}>{_inline(heading.group(2))}</h{level}>")
            continue
        if all(re.match(r"^\s*[-*]\s+", item) for item in line.split("\n")):
            items = [re.sub(r"^\s*[-*]\s+", "", item) for item in line.split("\n")]
            out.append("<ul>" + "".join(f"<li>{_inline(i)}</li>" for i in items) + "</ul>")
            in_list = True
            continue
        out.append(f"<p>{_inline(line)}</p>")
    return "\n".join(out)


def _esc(text: str) -> str:
    return (str(text).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;"))


def _inline(text: str) -> str:
    value = _esc(text)
    value = re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)",
                   r'<a href="\2">\1</a>', value)
    value = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", value)
    value = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<em>\1</em>", value)
    value = re.sub(r"`([^`]+)`", r"<code>\1</code>", value)
    return value


def _content_html(content: str, content_format: str = "auto") -> str:
    text = str(content or "")
    fmt = (content_format or "auto").lower()
    if fmt == "html":
        return text
    if fmt == "markdown":
        return _md_to_html(text)
    # auto : un contenu qui contient déjà des balises de bloc est laissé tel quel
    if re.search(r"<(p|h[1-6]|ul|ol|div|article|section|pre|blockquote)\b", text, re.I):
        return text
    return _md_to_html(text)


class BlogService:
    def __init__(self, provider: str = "") -> None:
        self.provider = (provider or _env("BLOG_PROVIDER")).lower().strip()

    # -- configuration -----------------------------------------------------

    def config(self) -> Dict[str, Any]:
        base = _env("BLOG_BASE_URL", "WORDPRESS_URL", "GHOST_URL")
        provider = self.provider
        if not provider:
            if _env("BLOG_WEBHOOK_URL"):
                provider = "webhook"
            elif _env("GHOST_ADMIN_KEY") and base:
                provider = "ghost"
            elif base and _env("BLOG_USER") and _env("BLOG_APP_PASSWORD"):
                provider = "wordpress"
        cfg = {
            "provider": provider or "none",
            "base": base,
            "user": _env("BLOG_USER"),
            "has_password": bool(_env("BLOG_APP_PASSWORD")),
            "has_ghost_key": bool(_env("GHOST_ADMIN_KEY")),
            "webhook": _env("BLOG_WEBHOOK_URL"),
            "default_status": _env("BLOG_DEFAULT_STATUS") or "draft",
        }
        cfg["configured"] = bool(
            (cfg["provider"] == "wordpress" and base and cfg["user"] and cfg["has_password"])
            or (cfg["provider"] == "ghost" and base and cfg["has_ghost_key"])
            or (cfg["provider"] == "webhook" and cfg["webhook"])
        )
        return cfg

    def status(self) -> Dict[str, Any]:
        cfg = self.config()
        out: Dict[str, Any] = {"ok": True, **cfg, "reachable": False, "error": ""}
        if not cfg["configured"]:
            out["error"] = ("blog non configuré : renseigner BLOG_PROVIDER + BLOG_BASE_URL "
                            "+ BLOG_USER/BLOG_APP_PASSWORD (WordPress) ou GHOST_ADMIN_KEY, "
                            "ou BLOG_WEBHOOK_URL")
            return out
        try:
            if cfg["provider"] == "wordpress":
                api = _wp_api(cfg["base"])
                resp = httpx.get(api, timeout=8.0)
                out["reachable"] = resp.status_code < 500
                out["site"] = (resp.json() or {}).get("name") if resp.headers.get(
                    "content-type", "").startswith("application/json") else None
                out["status_code"] = resp.status_code
            elif cfg["provider"] == "ghost":
                token = _ghost_jwt(_env("GHOST_ADMIN_KEY"))
                resp = httpx.get(_ghost_api(cfg["base"]) + "/site/",
                                 headers={"Authorization": f"Ghost {token}"}, timeout=8.0)
                out["reachable"] = resp.status_code == 200
                out["status_code"] = resp.status_code
                if resp.status_code == 200:
                    out["site"] = ((resp.json() or {}).get("site") or {}).get("title")
            else:
                out["reachable"] = bool(cfg["webhook"])
        except Exception as exc:  # noqa: BLE001
            out["error"] = f"{type(exc).__name__}: {exc}"
        return out

    # -- publication -------------------------------------------------------

    def publish(self, title: str, content: str, status: str = "",
                slug: str = "", excerpt: str = "", content_format: str = "auto",
                tags: Optional[List[str]] = None) -> Dict[str, Any]:
        cfg = self.config()
        if not cfg["configured"]:
            return {"ok": False, "error": "blog non configuré", "config": cfg}
        headline = _clean(title, 300).strip()
        body = _clean(content).strip()
        if not headline or not body:
            return {"ok": False, "error": "titre et contenu obligatoires"}
        final_status = (status or cfg["default_status"]).lower().strip()
        if final_status not in ("draft", "publish", "private", "future"):
            return {"ok": False, "error": f"statut blog inconnu : {final_status}"}
        html = _content_html(body, content_format)
        try:
            if cfg["provider"] == "wordpress":
                return self._wp_publish(cfg, headline, html, final_status, slug, excerpt)
            if cfg["provider"] == "ghost":
                return self._ghost_publish(cfg, headline, html, final_status, slug, excerpt,
                                           tags or [])
            return self._webhook_publish(cfg, headline, html, final_status, slug, excerpt,
                                         content_format)
        except httpx.HTTPStatusError as exc:
            return {"ok": False, "provider": cfg["provider"],
                    "error": f"HTTP {exc.response.status_code}",
                    "detail": exc.response.text[:1500]}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "provider": cfg["provider"],
                    "error": f"{type(exc).__name__}: {exc}"}

    def _wp_publish(self, cfg: Dict[str, Any], title: str, html: str, status: str,
                    slug: str, excerpt: str) -> Dict[str, Any]:
        payload: Dict[str, Any] = {"title": title, "content": html, "status": status}
        if slug:
            payload["slug"] = slug
        if excerpt:
            payload["excerpt"] = excerpt
        resp = httpx.post(_wp_api(cfg["base"]) + "/wp/v2/posts",
                          auth=httpx.BasicAuth(cfg["user"], _env("BLOG_APP_PASSWORD")),
                          json=payload, timeout=DEFAULT_TIMEOUT)
        if resp.status_code >= 400:
            raise httpx.HTTPStatusError("wordpress", request=resp.request, response=resp)
        data = resp.json()
        return {"ok": True, "provider": "wordpress", "id": data.get("id"),
                "status": data.get("status"), "link": data.get("link"),
                "slug": data.get("slug")}

    def _ghost_publish(self, cfg: Dict[str, Any], title: str, html: str, status: str,
                       slug: str, excerpt: str, tags: List[str]) -> Dict[str, Any]:
        token = _ghost_jwt(_env("GHOST_ADMIN_KEY"))
        post: Dict[str, Any] = {"title": title, "html": html,
                                "status": "published" if status == "publish" else status}
        if slug:
            post["slug"] = slug
        if excerpt:
            post["custom_excerpt"] = excerpt
        if tags:
            post["tags"] = [{"name": str(t)} for t in tags if str(t).strip()]
        resp = httpx.post(_ghost_api(cfg["base"]) + "/posts/?source=html",
                          headers={"Authorization": f"Ghost {token}"},
                          json={"posts": [post]}, timeout=DEFAULT_TIMEOUT)
        if resp.status_code >= 400:
            raise httpx.HTTPStatusError("ghost", request=resp.request, response=resp)
        items = ((resp.json() or {}).get("posts") or [{}])
        data = items[0] if items else {}
        return {"ok": True, "provider": "ghost", "id": data.get("id"),
                "status": data.get("status"), "url": data.get("url"),
                "slug": data.get("slug")}

    def _webhook_publish(self, cfg: Dict[str, Any], title: str, html: str, status: str,
                         slug: str, excerpt: str, content_format: str) -> Dict[str, Any]:
        payload = {"title": title, "content": html, "status": status,
                   "slug": slug, "excerpt": excerpt,
                   "content_format": content_format}
        headers = {"Content-Type": "application/json"}
        secret = _env("BLOG_WEBHOOK_SECRET")
        if secret:
            headers["X-Blog-Secret"] = secret
        resp = httpx.post(cfg["webhook"], json=payload, headers=headers,
                          timeout=DEFAULT_TIMEOUT)
        if resp.status_code >= 400:
            raise httpx.HTTPStatusError("webhook", request=resp.request, response=resp)
        try:
            data = resp.json()
        except Exception:
            data = {"raw": resp.text[:500]}
        return {"ok": True, "provider": "webhook", "status_code": resp.status_code,
                "response": data, "sent_status": status}

    # -- lecture -----------------------------------------------------------

    def list_posts(self, limit: int = 10) -> Dict[str, Any]:
        cfg = self.config()
        if not cfg["configured"]:
            return {"ok": False, "error": "blog non configuré", "config": cfg}
        n = max(1, min(50, int(limit)))
        try:
            if cfg["provider"] == "wordpress":
                resp = httpx.get(_wp_api(cfg["base"]) + "/wp/v2/posts",
                                 auth=httpx.BasicAuth(cfg["user"],
                                                      _env("BLOG_APP_PASSWORD")),
                                 params={"per_page": n, "status": "any",
                                         "_fields": "id,link,status,title,date,modified,slug"},
                                 timeout=DEFAULT_TIMEOUT)
                resp.raise_for_status()
                return {"ok": True, "provider": "wordpress", "posts": [
                    {"id": p.get("id"), "title": (p.get("title") or {}).get("rendered"),
                     "status": p.get("status"), "link": p.get("link"),
                     "date": p.get("date"), "slug": p.get("slug")}
                    for p in resp.json()]}
            if cfg["provider"] == "ghost":
                token = _ghost_jwt(_env("GHOST_ADMIN_KEY"))
                resp = httpx.get(_ghost_api(cfg["base"]) + f"/posts/?limit={n}",
                                 headers={"Authorization": f"Ghost {token}"},
                                 timeout=DEFAULT_TIMEOUT)
                resp.raise_for_status()
                return {"ok": True, "provider": "ghost", "posts": [
                    {"id": p.get("id"), "title": p.get("title"),
                     "status": p.get("status"), "url": p.get("url"),
                     "published_at": p.get("published_at"), "slug": p.get("slug")}
                    for p in (resp.json() or {}).get("posts", [])]}
            return {"ok": False, "error": "le fournisseur webhook ne permet pas la lecture"}
        except httpx.HTTPStatusError as exc:
            return {"ok": False, "error": f"HTTP {exc.response.status_code}",
                    "detail": exc.response.text[:1000]}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


# ---------------------------------------------------------------------------
# Endpoints & JWT
# ---------------------------------------------------------------------------

def _wp_api(base: str) -> str:
    root = str(base or "").rstrip("/")
    if not root:
        raise ValueError("BLOG_BASE_URL manquant")
    if root.endswith("/wp-json"):
        return root
    return root + "/wp-json"


def _ghost_api(base: str) -> str:
    root = str(base or "").rstrip("/")
    if not root:
        raise ValueError("BLOG_BASE_URL manquant")
    if root.endswith("/ghost/api/admin"):
        return root
    return root + "/ghost/api/admin"


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _ghost_jwt(key: str, ttl: int = 300) -> str:
    raw = str(key or "").strip()
    if ":" not in raw:
        raise ValueError("GHOST_ADMIN_KEY doit être 'id:secret'")
    key_id, secret = raw.split(":", 1)
    header = {"alg": "HS256", "typ": "JWT", "kid": key_id}
    now = int(time.time())
    payload = {"iat": now - 60, "exp": now + ttl, "aud": "/admin/"}
    signing_input = (_b64(json.dumps(header, separators=(",", ":")).encode())
                     + "." + _b64(json.dumps(payload, separators=(",", ":")).encode()))
    signature = hmac.new(bytes.fromhex(secret), signing_input.encode("ascii"),
                         hashlib.sha256).digest()
    return signing_input + "." + _b64(signature)


_SERVICE: Optional[BlogService] = None


def get_service() -> BlogService:
    global _SERVICE
    if _SERVICE is None:
        _SERVICE = BlogService()
    return _SERVICE


def configure(service: BlogService) -> None:
    global _SERVICE
    _SERVICE = service


def md_to_html(text: str) -> str:
    return _md_to_html(text)

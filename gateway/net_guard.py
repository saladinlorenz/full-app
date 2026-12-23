# -*- coding: utf-8 -*-
"""net_guard — anti-SSRF par le code : aucun outil ne doit envoyer une URL
d'un tiers pointer vers la machine locale, le réseau privé ou les métadonnées
du cloud. localhost n'est PAS une défense (tout processus de la machine
peut déjà frapper :8000/:8900 — voir audit §14)."""
from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlparse

BLOCKED_HOSTS = {"metadata.google.internal", "metadata", "169.254.169.254"}


def safe_url(url: str) -> str:
    """Valide et normalise une URL fournie par un modèle/page. Lève
    ValueError avec la raison exacte si interdite."""
    u = urlparse(str(url or "").strip())
    if u.scheme not in ("http", "https"):
        raise ValueError(f"schéme interdit: '{u.scheme or '(vide)'}' — http/https seulement")
    host = u.hostname or ""
    if not host:
        raise ValueError("URL sans hôte")
    if host.lower() in BLOCKED_HOSTS:
        raise ValueError("hôte de métadonnées cloud interdit")
    try:
        infos = socket.getaddrinfo(host, u.port or (443 if u.scheme == "https" else 80))
    except socket.gaierror:
        raise ValueError(f"hôte insoluble: {host}")
    for _fam, _t, _p, _c, sa in infos:
        ip = ipaddress.ip_address(sa[0])
        if (ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_reserved or ip.is_multicast or ip.is_unspecified):
            raise ValueError(f"cible interne interdite: {host} -> {ip}")
    return u.geturl()

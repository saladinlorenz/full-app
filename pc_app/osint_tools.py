"""OSINT reseau : outils d'enquete sans cle API (WHOIS/RDAP, DNS, TLS/CT, IP, archives).

Ces outils alimentent l'agent d'enquete du module deep_research. Chacun renvoie
un dictionnaire JSON-serialisable ; l'echec est porte par la cle "error" (aucune
exception ne remonte a l'agent, qui continuerait sa boucle).

Principes :
 - aucune cle API : services publics (rdap.org, bootstrap IANA, resolveurs
   publics, crt.sh, Wayback Machine, ipapi/ipinfo) avec repli de service ;
 - anti-SSRF : domaines valides, adresses privees/refusees refusees, lecture de
   page deleguee aux garde-fous de web_search ;
 - digests compacts : les resultats repassent par le contexte du modele local.
"""
from __future__ import annotations

import ipaddress
import os
import re
import socket
import ssl
import struct
import tempfile
import time
from collections import Counter
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse

import web_search

# --------------------------------------------------------------------------- #
# Constantes
# --------------------------------------------------------------------------- #
HTTP_TIMEOUT = 8.0
CT_TIMEOUT = 12.0
DNS_RESOLVERS = ("1.1.1.1", "8.8.8.8", "9.9.9.9")
QTYPES: dict[str, int] = {"A": 1, "NS": 2, "CNAME": 5, "SOA": 6, "MX": 15, "TXT": 16, "AAAA": 28}
RCODES = {0: "NOERROR", 1: "FORMERR", 2: "SERVFAIL", 3: "NXDOMAIN", 4: "NOTIMP", 5: "REFUSED"}

TOOLS: dict[str, dict[str, str]] = {
    "whois_lookup": {
        "args": "domain",
        "desc": "WHOIS/RDAP : registrar, creation/expiration, statuts, serveurs de noms, DNSSEC",
        "example": '{"domain": "exemple.com"}',
    },
    "dns_lookup": {
        "args": "domain",
        "desc": "Enregistrements DNS A/AAAA/MX/NS/TXT/CNAME (infrastructure et verification)",
        "example": '{"domain": "exemple.com"}',
    },
    "tls_lookup": {
        "args": "host",
        "desc": "Certificat TLS (emetteur, validite, SAN) + transparence des certificats (sous-domaines)",
        "example": '{"host": "exemple.com"}',
    },
    "ip_lookup": {
        "args": "ip",
        "desc": "ASN, operateur, pays, ville, plage IP d'une adresse publique",
        "example": '{"ip": "1.1.1.1"}',
    },
    "wayback_lookup": {
        "args": "url",
        "desc": "Historique Wayback Machine : captures, premiere/derniere version, captures par an",
        "example": '{"url": "https://exemple.com"}',
    },
    "read_page": {
        "args": "url",
        "desc": "Lire et nettoyer une page web (titre, date, texte) pour en extraire des faits",
        "example": '{"url": "https://exemple.com/page"}',
    },
}


def _err(message: str) -> dict[str, Any]:
    return {"error": web_search._cut(str(message or "erreur inconnue").strip(), 300)}


def _is_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(str(value))
        return True
    except ValueError:
        return False


def _host(value: Any) -> str:
    """Normalise une URL ou un domaine en nom de domaine valide (sinon "")."""
    raw = str(value or "").strip().lower()
    if not raw:
        return ""
    if "://" in raw:
        raw = urlparse(raw).hostname or ""
    raw = raw.split("/")[0].split("?")[0].split("#")[0].split("@")[-1]
    if raw.count(":") == 1:
        raw = raw.split(":")[0]
    raw = raw.strip(".")
    if not raw or " " in raw or "." not in raw or _is_ip(raw):
        return ""
    try:
        raw = raw.encode("idna").decode("ascii")
    except (UnicodeError, UnicodeDecodeError):
        return ""
    labels = raw.split(".")
    if len(labels) > 127:
        return ""
    if len(labels) > 2 and labels[0] == "www":
        labels = labels[1:]  # www. n'apporte rien a l'investigation d'infrastructure
        raw = ".".join(labels)
    for label in labels:
        if not re.fullmatch(r"[a-z0-9-]{1,63}", label) or label.startswith("-") or label.endswith("-"):
            return ""
    return raw


def _http_json(url: str, params: dict[str, Any] | None = None,
               timeout: float = HTTP_TIMEOUT) -> Any:
    """GET JSON public, tolerant aux erreurs HTTP (le code reste lisible)."""
    headers = {"Accept": "application/json, application/rdap+json, */*;q=0.5"}
    response = web_search._session().get(url, params=params, headers=web_search._headers(headers),
                                         timeout=(4, max(4.0, float(timeout))))
    if response.status_code >= 400:
        raise RuntimeError(f"HTTP {response.status_code}")
    try:
        return response.json()
    except ValueError as exc:
        raise RuntimeError("reponse non-JSON") from exc


# --------------------------------------------------------------------------- #
# 1. DNS (UDP minimal, sans dependance)
# --------------------------------------------------------------------------- #
def _encode_name(name: str) -> bytes:
    out = bytearray()
    for label in str(name).strip(".").split("."):
        raw = label.encode("idna") if any(ord(ch) > 127 for ch in label) else label.encode("utf-8")
        if not 1 <= len(raw) <= 63:
            raise ValueError("libelle DNS invalide")
        out += bytes([len(raw)]) + raw
    out.append(0)
    return bytes(out)


def _decode_name(data: bytes, offset: int) -> tuple[str, int]:
    """Decode un nom DNS avec pointeurs de compression (retourne nom + offset fin)."""
    labels: list[str] = []
    end = offset
    jumped = False
    hops = 0
    while True:
        if offset >= len(data) or hops > 60:
            raise ValueError("nom DNS tronque")
        length = data[offset]
        if length == 0:
            if not jumped:
                end = offset + 1
            break
        if length & 0xC0 == 0xC0:
            if offset + 1 >= len(data):
                raise ValueError("pointeur DNS tronque")
            pointer = ((length & 0x3F) << 8) | data[offset + 1]
            if not jumped:
                end = offset + 2
            offset = pointer
            jumped = True
            hops += 1
            continue
        offset += 1
        chunk = data[offset:offset + length]
        if len(chunk) != length:
            raise ValueError("libelle DNS tronque")
        labels.append(chunk.decode("utf-8", "replace"))
        offset += length
        hops += 1
    return ".".join(labels), end


def _rdata_text(rtype: int, rdata: bytes, data: bytes, abs_offset: int) -> str:
    """Texte d'un RDATA (les noms peuvent pointer hors du bloc rdata)."""
    try:
        if rtype == 1 and len(rdata) == 4:
            return socket.inet_ntoa(rdata)
        if rtype == 28 and len(rdata) == 16:
            return socket.inet_ntop(socket.AF_INET6, rdata)
        if rtype in (2, 5, 12):
            return _decode_name(data, abs_offset)[0]
        if rtype == 15 and len(rdata) >= 3:
            pref = struct.unpack(">H", rdata[:2])[0]
            return f"{pref} {_decode_name(data, abs_offset + 2)[0]}"
        if rtype == 16:
            parts, cursor = [], 0
            while cursor < len(rdata):
                size = rdata[cursor]
                cursor += 1
                parts.append(rdata[cursor:cursor + size].decode("utf-8", "replace"))
                cursor += size
            return "".join(parts)
        if rtype == 6:
            mname, cursor = _decode_name(data, abs_offset)
            rname, cursor = _decode_name(data, cursor)
            serial = struct.unpack(">I", data[cursor:cursor + 4])[0] if cursor + 4 <= len(data) else 0
            return f"{mname} {rname} serial={serial}"
    except (ValueError, struct.error, IndexError, OSError):
        return ""
    return rdata[:60].hex()


def _dns_query(name: str, qtype: str, server: str, timeout: float = 4.0) -> list[str]:
    qid = int.from_bytes(os.urandom(2), "big")
    payload = struct.pack(">HHHHHH", qid, 0x0100, 1, 0, 0, 0) + _encode_name(name) + \
        struct.pack(">HH", QTYPES[qtype], 1)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(timeout)
        sock.sendto(payload, (server, 53))
        data, _ = sock.recvfrom(4096)
    if len(data) < 12:
        raise RuntimeError("reponse DNS trop courte")
    _, flags, qd, an, _ns, _ar = struct.unpack(">HHHHHH", data[:12])
    rcode = flags & 0x0F
    if rcode:
        raise RuntimeError(f"rcode {RCODES.get(rcode, rcode)}")
    if flags & 0x0200:
        raise RuntimeError("reponse tronquee (TC)")
    offset = 12
    for _ in range(qd):
        _, offset = _decode_name(data, offset)
        offset += 4
    values: list[str] = []
    for _ in range(an):
        _, offset = _decode_name(data, offset)
        if offset + 10 > len(data):
            break
        rtype, rclass, _ttl, rdlen = struct.unpack(">HHIH", data[offset:offset + 10])
        offset += 10
        start = offset
        offset += rdlen
        if rclass != 1 or rtype != QTYPES[qtype]:
            continue
        text = _rdata_text(rtype, data[start:start + rdlen], data, start).strip()
        if text and text not in values:
            values.append(text)
    return values


def dns_lookup(domain: Any, types: Any = None, timeout: float = 4.0) -> dict[str, Any]:
    host = _host(domain)
    if not host:
        return _err("Domaine invalide (ex : exemple.com)")
    wanted = [str(t).upper() for t in (types or ("A", "AAAA", "MX", "NS", "TXT", "CNAME"))]
    wanted = [t for t in wanted if t in QTYPES][:8]
    records: dict[str, list[str]] = {}
    errors: list[str] = []
    resolver = ""
    for qtype in wanted:
        last = ""
        for server in DNS_RESOLVERS:
            try:
                values = _dns_query(host, qtype, server, timeout)
                resolver = resolver or server
                if values:
                    records[qtype] = values[:12]
                    last = ""
                    break
            except Exception as exc:  # refus reseau, timeout, rcode...
                last = web_search._error_text(exc)
        if last:
            errors.append(f"{qtype} : {last}")
    if not records and "A" in wanted:
        try:
            addrs = sorted({info[4][0] for info in socket.getaddrinfo(host, None)})
            if addrs:
                records["A"] = addrs[:12]
                resolver = resolver or "systeme"
                errors = [e for e in errors if not e.startswith("A ")]
        except OSError as exc:
            errors.append(web_search._error_text(exc))
    out: dict[str, Any] = {"domain": host, "records": records, "resolver": resolver}
    if errors:
        out["errors"] = errors[:4]
    if not records and not errors:
        out["error"] = "Aucun enregistrement DNS trouve."
    return out


# --------------------------------------------------------------------------- #
# 2. WHOIS / RDAP
# --------------------------------------------------------------------------- #
_JCARD_TYPES = {"text", "uri", "date", "time", "date-time", "boolean", "integer",
                "float", "utc-offset", "binary"}


def _vcard(entity: dict[str, Any]) -> dict[str, str]:
    """jCard -> {"fn": "..."}.

    RFC 7095 : ["fn", {}, "text", "Valeur"] (4 elements, valeur en 3),
    certains serveurs renvoient la forme courte ["fn", {}, "Valeur"].
    """
    out: dict[str, str] = {}
    array = entity.get("vcardArray")
    if not isinstance(array, list) or len(array) < 2 or not isinstance(array[1], list):
        return out
    for item in array[1]:
        if not isinstance(item, (list, tuple)) or len(item) < 3:
            continue
        key = str(item[0] or "").lower()
        value = item[3] if len(item) >= 4 else item[2]
        if isinstance(value, str) and value.strip().lower() in _JCARD_TYPES:
            continue  # type de valeur sans valeur utile
        if isinstance(value, (list, tuple)):
            value = ", ".join(str(v) for v in value)
        text = web_search._squash(value, 160)
        if text and key not in out:
            out[key] = text
    return out


def _entity_cards(data: dict[str, Any]) -> list[tuple[list[str], dict[str, str]]]:
    cards: list[tuple[list[str], dict[str, str]]] = []
    stack = list(data.get("entities") or [])
    depth = 0
    while stack and depth < 40:
        entity = stack.pop(0)
        depth += 1
        if not isinstance(entity, dict):
            continue
        roles = [str(r).lower() for r in (entity.get("roles") or [])]
        cards.append((roles, _vcard(entity)))
        stack.extend(entity.get("entities") or [])
    return cards


def parse_rdap(data: dict[str, Any], domain: str, source: str) -> dict[str, Any]:
    """Extrait les champs utiles d'une reponse RDAP (exposable au modele)."""
    result: dict[str, Any] = {
        "domain": str(data.get("ldhName") or domain).lower(),
        "source": source,
        "handle": str(data.get("handle") or ""),
        "registrar": "",
        "registrant": "",
        "email": "",
        "country": "",
        "created": "",
        "changed": "",
        "expires": "",
        "status": [],
        "nameservers": [],
        "dnssec": None,
        "privacy_proxy": False,
    }
    for event in data.get("events") or []:
        if not isinstance(event, dict):
            continue
        action = str(event.get("eventAction") or "").lower()
        date = str(event.get("eventDate") or "").strip()[:19]
        if not date:
            continue
        if "registration" in action:
            result["created"] = date
        elif "expiration" in action:
            result["expires"] = date
        elif action == "last changed":
            result["changed"] = date
    for roles, card in _entity_cards(data):
        if "registrar" in roles and not result["registrar"]:
            result["registrar"] = card.get("fn") or card.get("org") or ""
        if "registrant" in roles and not result["registrant"]:
            result["registrant"] = card.get("org") or card.get("fn") or ""
            result["email"] = card.get("email") or result["email"]
            result["country"] = card.get("country") or result["country"]
        if "abuse" in roles and not result["email"]:
            result["email"] = card.get("email") or ""
    result["status"] = [str(s) for s in (data.get("status") or [])][:8]
    nameservers: list[str] = []
    for ns in data.get("nameservers") or []:
        if isinstance(ns, dict) and ns.get("ldhName"):
            nameservers.append(str(ns["ldhName"]).lower())
    result["nameservers"] = sorted(set(nameservers))[:8]
    secure = data.get("secureDNS")
    if isinstance(secure, dict) and secure.get("delegationSigned") is not None:
        result["dnssec"] = bool(secure.get("delegationSigned"))
    notices = " ".join(
        str(n.get("description"))
        for n in (data.get("notices") or []) if isinstance(n, dict)
    ).lower()
    result["privacy_proxy"] = bool(re.search(r"redact|privacy|gdpr|data privacy", notices))
    if not result["registrant"] and not result["privacy_proxy"]:
        result["privacy_proxy"] = True  # registrant absent : quasi toujours un proxy RGPD
    return result


def whois_lookup(domain: Any, timeout: float = 10.0) -> dict[str, Any]:
    host = _host(domain)
    if not host:
        return _err("Domaine invalide (ex : exemple.com)")
    attempts: list[str] = []
    try:
        data = _http_json(f"https://rdap.org/domain/{host}", timeout=timeout)
        if isinstance(data, dict) and (data.get("ldhName") or data.get("handle")):
            return parse_rdap(data, host, "rdap.org")
        attempts.append("rdap.org : enregistrement absent")
    except Exception as exc:
        attempts.append(f"rdap.org : {web_search._error_text(exc)}")
    try:
        boot = _http_json("https://data.iana.org/rdap/dns.json", timeout=timeout)
        tld = host.rsplit(".", 1)[-1]
        for service in boot.get("services") or []:
            if not isinstance(service, list) or len(service) < 2:
                continue
            tlds, urls = service[0] or [], service[1] or []
            if not any(str(t).lower() == tld for t in tlds):
                continue
            base = str(urls[0]).rstrip("/")
            data = _http_json(f"{base}/domain/{host}", timeout=timeout)
            if isinstance(data, dict):
                return parse_rdap(data, host, base)
            attempts.append(f"{base} : reponse vide")
    except Exception as exc:
        attempts.append(f"bootstrap IANA : {web_search._error_text(exc)}")
    return _err("WHOIS/RDAP indisponible : " + " · ".join(attempts))


# --------------------------------------------------------------------------- #
# 3. Certificats TLS + transparence (crt.sh)
# --------------------------------------------------------------------------- #
def _decode_der_cert(der: bytes) -> dict[str, Any]:
    """Certificat DER -> dictionnaire via l'API interne CPython (best effort)."""
    decoder = getattr(getattr(ssl, "_ssl", None), "_test_decode_cert", None)
    if decoder is None or not der:
        return {}
    path = ""
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".pem", delete=False) as handle:
            handle.write(ssl.DER_cert_to_PEM_cert(der))
            path = handle.name
        return dict(decoder(path) or {})
    except Exception:
        return {}
    finally:
        if path:
            try:
                os.unlink(path)
            except OSError:
                pass


def _rdn_name(pairs: Any) -> str:
    values = []
    for pair in pairs or ():
        if isinstance(pair, (list, tuple)):
            for key, value in pair:
                if str(key).lower() in ("commonname", "organization", "organizationalunitname"):
                    values.append(str(value))
    return " / ".join(values[:3])


def _cert_date(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    for fmt in ("%b %d %H:%M:%S %Y %Z", "%b %d %H:%M:%S %Y"):
        try:
            return time.strftime("%Y-%m-%d", time.strptime(text, fmt))
        except ValueError:
            continue
    return text[:19]


def _parse_ct(entries: Any, hostname: str) -> dict[str, Any]:
    """Certificats CT (crt.sh) : sous-domaines, emetteurs, periodes de validite."""
    if not isinstance(entries, list):
        return {}
    subs: set[str] = set()
    issuers: set[str] = set()
    not_before, not_after = "", ""
    count = 0
    for entry in entries[:400]:
        if not isinstance(entry, dict):
            continue
        count += 1
        issuer = web_search._squash(entry.get("issuer_name"), 120)
        if issuer:
            issuers.add(issuer)
        not_before = not_before or web_search._squash(entry.get("not_before"), 10)
        not_after = not_after or web_search._squash(entry.get("not_after"), 10)
        for name in str(entry.get("name_value") or "").splitlines():
            name = name.strip().lower().lstrip("*.")
            if name and (name == hostname or name.endswith("." + hostname)):
                subs.add(name)
        if len(subs) >= 60:
            break
    out: dict[str, Any] = {"ct_count": count, "subdomains": sorted(subs)[:60]}
    if issuers:
        out["ct_issuers"] = sorted(issuers)[:5]
    if not_before:
        out["ct_not_before"] = not_before[:10]
    if not_after:
        out["ct_not_after"] = not_after[:10]
    return out


def tls_lookup(host: Any, timeout: float = 8.0, ct_timeout: float = CT_TIMEOUT) -> dict[str, Any]:
    hostname = _host(host)
    if not hostname and _is_ip(str(host or "").strip()):
        hostname = str(host).strip()
    if not hostname:
        return _err("Hote invalide (ex : exemple.com)")
    result: dict[str, Any] = {"host": hostname, "errors": []}
    try:
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        sni = None if _is_ip(hostname) else hostname
        with socket.create_connection((hostname, 443), timeout) as raw:
            with context.wrap_socket(raw, server_hostname=sni) as wrapped:
                result["protocol"] = wrapped.version() or ""
                der = wrapped.getpeercert(binary_form=True)
        info = _decode_der_cert(der or b"")
        issuer = _rdn_name(info.get("issuer"))
        subject = _rdn_name(info.get("subject"))
        if issuer:
            result["issuer"] = issuer[:160]
        if subject:
            result["subject"] = subject[:160]
        result["not_before"] = _cert_date(info.get("notBefore"))
        result["not_after"] = _cert_date(info.get("notAfter"))
        sans = [value for kind, value in (info.get("subjectAltName") or ()) if str(kind).upper() == "DNS"]
        if sans:
            result["san"] = sans[:40]
    except Exception as exc:
        result["errors"].append(f"main TLS : {web_search._error_text(exc)}")
    if not _is_ip(hostname):
        # CT : sous-domaines (wildcard) puis certificats de l'hote exact
        queried = False
        for query in (f"%.{hostname}", hostname):
            queried = True
            entries = None
            last_exc: Exception | None = None
            for attempt in range(2):  # crt.sh renvoie souvent un 502 transitoire
                try:
                    entries = _http_json("https://crt.sh/",
                                         params={"q": query, "output": "json"},
                                         timeout=ct_timeout)
                    break
                except Exception as exc:
                    last_exc = exc
                    if attempt == 0:
                        time.sleep(0.8)
            if entries is None:
                result["errors"].append(
                    f"crt.sh : {web_search._error_text(last_exc or RuntimeError('vide'))}")
                continue
            parsed = _parse_ct(entries, hostname)
            if parsed.get("ct_count"):
                result.update(parsed)
                result["ct_source"] = "crt.sh"
                break
        if queried and not result.get("ct_source") and not result["errors"]:
            result["errors"].append("crt.sh : aucun certificat trouve")
    return result


# --------------------------------------------------------------------------- #
# 4. IP / ASN / operateur
# --------------------------------------------------------------------------- #
def _rdap_ip(ip: str, timeout: float) -> dict[str, Any]:
    """RDAP IP via bootstrap IANA : nom, responsable, plage, pays (sans cle)."""
    family = "ipv4" if ipaddress.ip_address(ip).version == 4 else "ipv6"
    boot = _http_json(f"https://data.iana.org/rdap/{family}.json", timeout=timeout)
    address = ipaddress.ip_address(ip)
    base, best_prefix = "", -1
    for service in boot.get("services") or []:
        if not isinstance(service, list) or len(service) < 2:
            continue
        for cidr in service[0] or []:
            try:
                network = ipaddress.ip_network(str(cidr), strict=False)
            except ValueError:
                continue
            if address in network and network.prefixlen > best_prefix and service[1]:
                base, best_prefix = str(service[1][0]).rstrip("/"), network.prefixlen
    if not base:
        return {}
    data = _http_json(f"{base}/ip/{ip}", timeout=timeout)
    if not isinstance(data, dict):
        return {}
    out = {
        "handle": str(data.get("handle") or ""),
        "range_name": str(data.get("name") or ""),
        "country": str(data.get("country") or "").upper(),
        "start": str(data.get("startAddress") or ""),
        "end": str(data.get("endAddress") or ""),
        "rdap": base,
    }
    for roles, card in _entity_cards(data):
        if roles and not out.get("org"):
            out["org"] = card.get("org") or card.get("fn") or ""
        if card.get("country") and not out["country"]:
            out["country"] = str(card["country"]).upper()
    return out


def ip_lookup(ip: Any, timeout: float = 8.0) -> dict[str, Any]:
    raw = str(ip or "").strip()
    try:
        address = ipaddress.ip_address(raw)
    except ValueError:
        return _err("Adresse IP invalide")
    if not address.is_global:
        return _err("Adresse IP privee ou reservee refusee (SSRF)")
    raw = str(address)
    out: dict[str, Any] = {"ip": raw, "sources": [], "errors": []}
    try:
        data = _http_json(f"https://ipapi.co/{raw}/json/", timeout=timeout)
        if isinstance(data, dict) and not data.get("error"):
            out["asn"] = str(data.get("asn") or "")
            out["org"] = str(data.get("org") or "")
            out["country"] = str(data.get("country_name") or "")
            out["city"] = str(data.get("city") or "")
            out["region"] = str(data.get("region") or "")
            out["network"] = str(data.get("network") or "")
            out["sources"].append("ipapi.co")
    except Exception as exc:
        out["errors"].append(f"ipapi.co : {web_search._error_text(exc)}")
    if not out.get("org"):
        try:
            data = _http_json(f"https://ipinfo.io/{raw}/json", timeout=timeout)
            if isinstance(data, dict) and not data.get("error"):
                org = str(data.get("org") or "")
                match = re.match(r"(AS\d+)\s*(.*)", org)
                if match:
                    out["asn"], out["org"] = match.group(1), match.group(2)
                else:
                    out["org"] = org
                out["country"] = str(data.get("country") or "")
                out["city"] = str(data.get("city") or "")
                out["hostname"] = str(data.get("hostname") or "")
                out["sources"].append("ipinfo.io")
        except Exception as exc:
            out["errors"].append(f"ipinfo.io : {web_search._error_text(exc)}")
    try:
        rdap = _rdap_ip(raw, timeout)
        if rdap:
            out.update({k: v for k, v in rdap.items() if v and not out.get(k)})
            out["sources"].append("rdap-iana")
    except Exception as exc:
        out["errors"].append(f"rdap : {web_search._error_text(exc)}")
    if not out["sources"]:
        out["error"] = "Aucun reseau public disponible pour cette IP."
    else:
        out["errors"] = out["errors"][:3]
    return out


# --------------------------------------------------------------------------- #
# 5. Archives (Wayback Machine)
# --------------------------------------------------------------------------- #
def _cdx_rows(rows: Any) -> list[list[str]]:
    """Normalise une reponse CDX (avec ou sans entete, ligne nue ou liste)."""
    data = rows if isinstance(rows, list) else []
    if not data:
        return []
    if isinstance(data[0], str):
        data = [data]  # une seule ligne renvoyee a nu
    elif isinstance(data[0], list) and data[0] and str(data[0][0]).lower() == "timestamp":
        data = data[1:]  # entete JSON
    out: list[list[str]] = []
    for row in data:
        if isinstance(row, (list, tuple)) and row and str(row[0])[:4].isdigit():
            out.append([str(row[0]), str(row[1] if len(row) > 1 else ""),
                        str(row[2] if len(row) > 2 else ""),
                        str(row[3] if len(row) > 3 else "")])
    return out


def parse_cdx(rows: Any, target: str, extra_last: Any = None,
              sampled: bool = False) -> dict[str, Any]:
    """Lignes CDX [[timestamp, original, status, mimetype], ...] -> synthese.

    `rows` est un echantillon ascendant (premiere capture en tete) : quand
    `limit` est atteint, la liste s'arrete a l'anciennete. La vraie derniere
    capture vient alors de `extra_last` (requete `limit=-1`).
    """
    captures = _cdx_rows(rows)
    if not captures:
        return {"url": target, "captures": 0, "first": "", "last": "",
                "first_snapshot": "", "last_snapshot": "", "years": {},
                "note": "Aucune capture archivee (site jamais archive ou URL differente)."}
    first = captures[0]
    last = captures[-1]
    tail = _cdx_rows(extra_last)
    if tail and tail[-1][0] > last[0]:
        last = tail[-1]
    years = dict(sorted(Counter(row[0][:4] for row in captures).items()))
    out: dict[str, Any] = {
        "url": target,
        "captures": len(captures),
        "first": first[0],
        "last": last[0],
        "first_snapshot": f"https://web.archive.org/web/{first[0]}/{first[1]}",
        "last_snapshot": f"https://web.archive.org/web/{last[0]}/{last[1]}",
        "years": years,
        "sample": [
            {"date": row[0], "status": row[2], "mimetype": row[3],
             "snapshot": f"https://web.archive.org/web/{row[0]}/{row[1]}"}
            for row in (first, last)
        ],
        "archive_today": f"https://archive.ph/newest/{target}",
    }
    if sampled:
        out["sampled"] = True
        out["note"] = (f"Echantillon de {len(captures)} captures (limite atteinte) ; "
                       "premiere et derniere dates fiables, comptes et annees partiels.")
    return out


def wayback_lookup(url: Any, timeout: float = 12.0) -> dict[str, Any]:
    target = str(url or "").strip()
    if "://" not in target:
        target = "https://" + target
    parsed = urlparse(target)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return _err("URL invalide")
    target = target.split("#", 1)[0]
    base = {"url": target, "output": "json",
            "fl": "timestamp,original,statuscode,mimetype"}
    limit = 1000
    try:
        # echantillon ascendant (collapse=digest) : premiere capture + annees
        rows = _http_json("https://web.archive.org/cdx/search/cdx",
                          params={**base, "collapse": "digest", "limit": str(limit)},
                          timeout=timeout)
    except Exception as exc:
        return _err(f"Wayback Machine : {web_search._error_text(exc)}")
    sample = _cdx_rows(rows)
    extra_last: Any = None
    try:
        # limit negatif = derniere ligne de l'index (l'API ignore reverse/order)
        extra_last = _http_json("https://web.archive.org/cdx/search/cdx",
                                params={**base, "limit": "-1"}, timeout=timeout)
    except Exception:
        extra_last = None  # repli : derniere capture de l'echantillon
    return parse_cdx(rows, target, extra_last=extra_last,
                     sampled=len(sample) >= limit)


# --------------------------------------------------------------------------- #
# 6. Lecture de page (delegue aux garde-fous de web_search)
# --------------------------------------------------------------------------- #
def read_page(url: Any, timeout: float = 8.0, use_relay: bool = True) -> dict[str, Any]:
    target = str(url or "").strip()
    if "://" not in target:
        target = "https://" + target
    parsed = urlparse(target)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return _err("URL invalide")
    if not web_search._is_public_url(target):
        return _err("URL refusee (interne ou non publique)")
    page = web_search._safe_fetch(target, timeout, use_relay)
    if not page:
        return _err("Page illisible (bloquee, vide ou hors ligne)")
    text = str(page.get("text") or "")
    passages = [p for p in (page.get("passages") or []) if p][:6]
    out = {
        "url": str(page.get("url") or target),
        "title": web_search._squash(page.get("title"), 160),
        "date": str(page.get("date") or ""),
        "text": text[:4000],
    }
    if passages:
        out["passages"] = passages
    if not out["text"]:
        return _err("Page sans texte exploitable")
    return out


# --------------------------------------------------------------------------- #
# Dispatch (appele par l'agent d'enquete)
# --------------------------------------------------------------------------- #
def run(name: str, args: Any = None, timeout: float = 8.0,
        use_relay: bool = True) -> dict[str, Any]:
    """Execute un outil OSINT ; renvoie toujours un dict avec "error" en cas de souci."""
    key = str(name or "").strip()
    data = args if isinstance(args, dict) else {}
    try:
        if key == "whois_lookup":
            return whois_lookup(data.get("domain") or data.get("url") or data.get("host"))
        if key == "dns_lookup":
            return dns_lookup(data.get("domain") or data.get("url") or data.get("host"))
        if key == "tls_lookup":
            return tls_lookup(data.get("host") or data.get("domain") or data.get("url"))
        if key == "ip_lookup":
            return ip_lookup(data.get("ip") or data.get("address"))
        if key == "wayback_lookup":
            return wayback_lookup(data.get("url") or data.get("domain") or data.get("host"))
        if key == "read_page":
            return read_page(data.get("url"), timeout=timeout, use_relay=use_relay)
        return _err(f"Outil inconnu : {key or '(vide)'}")
    except Exception as exc:  # defense : l'agent doit pouvoir continuer
        return _err(web_search._error_text(exc))


def catalog() -> str:
    """Catalogue d'outils a injecter dans le prompt du modele (chef d'enquete)."""
    lines = []
    for name, spec in TOOLS.items():
        lines.append(f"- {name}({spec['args']}) : {spec['desc']} | exemple {spec['example']}")
    return "\n".join(lines)


def digest(result: dict[str, Any], limit: int = 1200) -> str:
    """Resultat d'outil -> lignes courtes lisibles par le modele."""
    if not isinstance(result, dict):
        return web_search._squash(result, limit)
    if result.get("error") and len(result) <= 2:
        return f"ECHEC : {result['error']}"
    lines: list[str] = []
    if result.get("error"):
        lines.append(f"ECHEC partiel : {result['error']}")
    for key, value in result.items():
        if key in ("errors", "error", "snapshot", "text", "passages"):
            continue
        if isinstance(value, dict):
            inner = "; ".join(
                f"{k}={', '.join(map(str, v[:6])) if isinstance(v, list) else v}"
                for k, v in list(value.items())[:8]
            )
            lines.append(f"{key} : {web_search._squash(inner, 400)}")
        elif isinstance(value, list):
            if not value:
                continue
            lines.append(f"{key} : {', '.join(web_search._squash(v, 60) for v in value[:10])}")
        elif value not in ("", None):
            lines.append(f"{key} : {value}")
    text = "\n".join(lines)
    extra = result.get("text") or ""
    if isinstance(extra, str) and extra:
        text += "\nExtrait de la page : " + web_search._squash(extra, limit // 2)
    return web_search._cut(text, limit)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()

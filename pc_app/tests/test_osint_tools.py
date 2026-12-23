"""Tests des outils OSINT reseau (osint_tools) : hermetiques, aucun appel reseau.

Seuls les traitements locaux sont verifies : normalisation des domaines,
encodage/decodage des messages DNS, parsing RDAP et CDX, garde-fous SSRF.
"""
from __future__ import annotations

import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import osint_tools
from osint_tools import (digest, dns_lookup, ip_lookup, parse_cdx, parse_rdap, read_page,
                         run, tls_lookup, whois_lookup)

SAMPLE_RDAP = {
    "ldhName": "EXAMPLE.COM",
    "handle": "ABC-123",
    "status": ["client transfer prohibited", "active"],
    "events": [
        {"eventAction": "registration", "eventDate": "1995-08-14T04:00:00Z"},
        {"eventAction": "expiration", "eventDate": "2025-08-13T04:00:00Z"},
        {"eventAction": "last changed", "eventDate": "2024-01-01T00:00:00Z"},
        {"eventAction": "last update of rdap database", "eventDate": "2025-02-01T00:00:00Z"},
    ],
    "entities": [
        {"roles": ["registrar"], "handle": "R1",
         "vcardArray": ["vcard", [["fn", {}, "Registrar Test Inc"],
                                  ["email", {}, "contact@reg.example"]]]},
        {"roles": ["registrant"],
         "vcardArray": ["vcard", [["org", {}, "Example LLC"], ["country", {}, "FR"]]]},
    ],
    "nameservers": [{"ldhName": "NS1.EXAMPLE.COM"}, {"ldhName": "ns2.example.com"}],
    "secureDNS": {"delegationSigned": True},
    "notices": [{"description": "Some data has been masked for privacy reasons"}],
}

SAMPLE_CDX = [
    ["timestamp", "original", "statuscode", "mimetype"],
    ["20010101120000", "http://a.test/", "200", "text/html"],
    ["20050101120000", "http://a.test/", "200", "text/html"],
    ["20200101120000", "http://a.test/x", "404", "text/html"],
]


# --------------------------------------------------------------------------- #
# Domaines et hotes
# --------------------------------------------------------------------------- #
def test_host_normalization():
    assert osint_tools._host("https://www.Example.com/path?q=1") == "example.com"
    assert osint_tools._host("example.com:8443") == "example.com"
    assert osint_tools._host("shop.example.com.") == "shop.example.com"
    assert osint_tools._host("localhost") == ""
    assert osint_tools._host("1.2.3.4") == ""  # une IP n'est pas un domaine
    assert osint_tools._host("jean dupont") == ""
    assert osint_tools._host("-bad-.com") == ""
    assert osint_tools._host("") == ""


def test_is_ip():
    assert osint_tools._is_ip("8.8.8.8")
    assert osint_tools._is_ip("2001:db8::1")
    assert not osint_tools._is_ip("example.com")


# --------------------------------------------------------------------------- #
# DNS (message encode/decode sans reseau)
# --------------------------------------------------------------------------- #
def test_dns_name_encode_decode_roundtrip():
    name = "www.example.com"
    wire = osint_tools._encode_name(name)
    decoded, end = osint_tools._decode_name(wire, 0)
    assert decoded == name
    assert end == len(wire)


def test_dns_name_decode_with_compression_pointer():
    suffix = b"\x07example\x03com\x00"
    data = suffix + b"\x03www" + struct.pack(">H", 0xC000 | 0)
    decoded, end = osint_tools._decode_name(data, len(suffix))
    assert decoded == "www.example.com"
    assert end == len(data)


def test_dns_name_decode_rejects_pointer_loop():
    try:
        osint_tools._decode_name(struct.pack(">H", 0xC000), 0)
    except ValueError:
        pass
    else:
        raise AssertionError("boucle de pointeurs DNS non detectee")


def test_rdata_text_types():
    message = b"\x00" * 8 + b"\x01\x02\x03\x04"
    assert osint_tools._rdata_text(1, message[8:12], message, 8) == "1.2.3.4"
    txt = b"\x0bhello world"
    assert osint_tools._rdata_text(16, txt, message, 0) == "hello world"
    mx = b"\x00" * 4 + struct.pack(">H", 10) + b"\x04mail\x00"
    assert osint_tools._rdata_text(15, mx[4:], mx, 4) == "10 mail"
    assert osint_tools._rdata_text(99, b"\xde\xad", message, 0) == "dead"  # type inconnu


def test_dns_lookup_rejects_bad_domain():
    out = dns_lookup("pas un domaine")
    assert "error" in out and "invalide" in out["error"]


# --------------------------------------------------------------------------- #
# WHOIS / RDAP
# --------------------------------------------------------------------------- #
def test_parse_rdap_extracts_key_fields():
    result = parse_rdap(SAMPLE_RDAP, "example.com", "test")
    assert result["domain"] == "example.com"
    assert result["registrar"] == "Registrar Test Inc"
    assert result["created"].startswith("1995")
    assert result["expires"].startswith("2025")
    assert result["changed"].startswith("2024")  # "last update of rdap database" ignore
    assert result["registrant"] == "Example LLC"
    assert result["country"] == "FR"
    assert result["dnssec"] is True
    assert result["privacy_proxy"] is True  # notice "masked for privacy"
    assert "ns1.example.com" in result["nameservers"]
    assert result["status"][:2] == ["client transfer prohibited", "active"]


def test_whois_lookup_rejects_bad_domain():
    assert "error" in whois_lookup("ceci n est pas un domaine")


# --------------------------------------------------------------------------- #
# Certificats / IP / archives
# --------------------------------------------------------------------------- #
def test_parse_ct_collects_subdomains():
    entries = [
        {"issuer_name": "C=FR, CN=Example CA", "common_name": "shop.example.com",
         "name_value": "www.example.com", "not_before": "2024-05-02", "not_after": "2024-08-01"},
        {"issuer_name": "C=FR, CN=Example CA", "common_name": "shop.example.com",
         "name_value": "*.api.example.com", "not_before": "2024-05-02",
         "not_after": "2024-08-01"},
        {"issuer_name": "C=US, CN=Other", "common_name": "autre.test",
         "name_value": "autre.test", "not_before": "2020", "not_after": "2021"},
    ]
    parsed = osint_tools._parse_ct(entries, "example.com")
    assert parsed["ct_count"] == 3
    assert parsed["subdomains"] == ["api.example.com", "www.example.com"]
    assert parsed["ct_not_before"] == "2024-05-02"
    assert any("Example CA" in issuer for issuer in parsed["ct_issuers"])


def test_tls_lookup_rejects_bad_host():
    assert "error" in tls_lookup("pas-un-hote valide!")


def test_ip_lookup_refuses_private_addresses():
    out = ip_lookup("192.168.1.10")
    assert "error" in out and "privee" in out["error"]
    assert "error" in ip_lookup("127.0.0.1")
    assert "error" in ip_lookup("pas une ip")


def test_parse_cdx_builds_timeline():
    out = parse_cdx(SAMPLE_CDX, "http://a.test/")
    assert out["captures"] == 3
    assert out["first"] == "20010101120000"
    assert out["last"] == "20200101120000"
    assert out["years"] == {"2001": 1, "2005": 1, "2020": 1}
    assert out["first_snapshot"].startswith("https://web.archive.org/web/20010101120000/")
    assert out["archive_today"].startswith("https://archive.ph/newest/")


def test_parse_cdx_empty_archive():
    out = parse_cdx([["timestamp", "original", "statuscode", "mimetype"]], "http://b.test/")
    assert out["captures"] == 0
    assert "Aucune capture" in out["note"]


def test_wayback_lookup_rejects_bad_url():
    assert "error" in osint_tools.wayback_lookup("ftp://exemple.com")


# --------------------------------------------------------------------------- #
# Lecture de page et dispatch
# --------------------------------------------------------------------------- #
def test_read_page_refuses_local_urls():
    out = read_page("http://localhost/admin")
    assert "error" in out
    assert "error" in read_page("http://")


def test_run_dispatch_unknown_tool_and_errors():
    assert "error" in run("outil_inconnu", {})
    assert "error" in run("", None)
    assert "error" in run("whois_lookup", {"domain": "mauvais domaine"})


def test_catalog_lists_all_tools():
    text = osint_tools.catalog()
    for name in osint_tools.TOOLS:
        assert name in text
    assert "exemple.com" in text


def test_digest_formats_results():
    assert digest({"error": "boom"}).startswith("ECHEC")
    text = digest({"domain": "a.com", "resolver": "1.1.1.1",
                   "records": {"A": ["1.2.3.4"]}, "errors": []})
    assert "domain : a.com" in text
    assert "1.2.3.4" in text
    long = digest({"text": "un texte de page " * 400}, limit=500)
    assert len(long) <= 510


# --------------------------------------------------------------------------- #
# Regressions (corrige en direct) : dates TLS, jCard RFC 7095, derniere capture
# --------------------------------------------------------------------------- #
def test_cert_date_returns_iso_date():
    assert osint_tools._cert_date("Mar 15 21:00:00 2024 GMT") == "2024-03-15"
    assert osint_tools._cert_date("Mar 15 21:00:00 2024") == "2024-03-15"
    assert osint_tools._cert_date("") == ""
    assert osint_tools._cert_date("pas une date") == "pas une date"


def test_vcard_handles_rfc7095_four_elements():
    entity = {"roles": ["registrar"],
              "vcardArray": ["vcard",
                             [["version", {}, "text", "4.0"],
                              ["fn", {}, "text", "RESERVED-Internet Assigned Numbers Authority"]]]}
    card = osint_tools._vcard(entity)
    assert card.get("fn") == "RESERVED-Internet Assigned Numbers Authority"
    assert card.get("version") == "4.0"  # valeur en index 3, pas le type "text"
    data = dict(SAMPLE_RDAP)
    data["entities"] = [entity]
    assert parse_rdap(data, "example.com", "rdap.org")["registrar"].startswith("RESERVED")


def test_parse_cdx_uses_last_row_for_last_capture():
    out = parse_cdx(SAMPLE_CDX, "http://a.test/",
                    extra_last=["20260101120000", "http://a.test/", "200", "text/html"])
    assert out["first"] == "20010101120000"
    assert out["last"] == "20260101120000"
    assert out["last_snapshot"].startswith("https://web.archive.org/web/20260101120000/")
    assert out["sample"][-1]["date"] == "20260101120000"
    # reponse JSON complete (entete + ligne) : la meme logique
    with_header = parse_cdx(
        SAMPLE_CDX, "http://a.test/",
        extra_last=[["timestamp", "original", "statuscode", "mimetype"],
                    ["20260101120000", "http://a.test/", "200", "text/html"]])
    assert with_header["last"] == "20260101120000"
    # une valeur plus ancienne que l'echantillon ne doit pas ecraser la derniere
    older = parse_cdx(SAMPLE_CDX, "http://a.test/",
                      extra_last=["20000101120000", "http://a.test/", "200", "text/html"])
    assert older["last"] == "20200101120000"


def test_parse_cdx_flags_truncated_sample():
    out = parse_cdx(SAMPLE_CDX, "http://a.test/", sampled=True)
    assert out["sampled"] is True
    assert "limite atteinte" in out["note"]
    assert "sampled" not in parse_cdx(SAMPLE_CDX, "http://a.test/")

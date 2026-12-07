"""The add-in's one-time setup: certificate and manifest (the registry and certutil calls touch the real PC)."""

import pytest

from provenance.addin.install import ADDIN_ID, make_certificate, write_manifest


def test_certificate_is_for_localhost_signed_by_a_local_ca_and_reused(tmp_path):
    x509 = pytest.importorskip("cryptography.x509")  # only the certificate needs it; the manifest tests run without
    crt, key = make_certificate(tmp_path)
    first = crt.stat().st_mtime_ns
    cert = x509.load_pem_x509_certificate(crt.read_bytes())
    names = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert "localhost" in names.get_values_for_type(x509.DNSName)
    ca = x509.load_pem_x509_certificate((tmp_path / "ca.crt").read_bytes())
    assert cert.issuer == ca.subject and ca.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
    assert make_certificate(tmp_path) == (crt, key) and crt.stat().st_mtime_ns == first


def test_manifest_points_at_localhost_and_carries_the_card_titles(tmp_path):
    xml = write_manifest(tmp_path, 47811).read_text(encoding="utf-8")
    assert "https://localhost:47811/taskpane.html" in xml and ADDIN_ID in xml
    assert 'Name="WordApi" MinVersion="1.3"' in xml  # annotations (1.7) are checked at run time, with a fallback
    for title in ("Strong resemblance to AI text", "Mild resemblance to AI text", "Weak resemblance to AI text"):
        assert title in xml
    assert "{" not in xml.split("?>", 1)[1]  # every placeholder filled


def test_the_phrase_card_in_word_points_to_the_pane_for_options(tmp_path):
    xml = write_manifest(tmp_path, 47811).read_text(encoding="utf-8")
    assert '<bt:String id="Card.PhraseSubtitle" DefaultValue="Options are in the Provenance pane"/>' in xml

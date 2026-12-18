"""SatViewer — Portail de visualisation de données satellites ARCO et STAC."""

from __future__ import annotations

import os
import ssl
import sys
import tempfile
from pathlib import Path

__version__ = "0.1.0"


def _bootstrap_tls_and_gdal_early() -> None:
    """Configure les certificats CA dans un chemin ASCII avant tout import de rasterio/GDAL.

    Sur Windows, les chemins contenant des accents (ex. `Projet par défaut`) font échouer
    Schannel/libcurl dans GDAL lorsque `GDAL_CURL_CA_BUNDLE` pointe vers `.venv/.../certifi`.
    On exporte donc `certifi` + les autorités racine système dans le dossier temp ASCII.
    """
    try:
        import truststore

        truststore.inject_into_ssl()
    except ImportError:
        pass

    try:
        import certifi

        pem_path = Path(tempfile.gettempdir()) / "satviewer_ca_bundle.pem"
        if not pem_path.exists():
            chunks = [Path(certifi.where()).read_text(encoding="utf-8")]
            if sys.platform == "win32" and hasattr(ssl, "enum_certificates"):
                for store_name in ("ROOT", "CA"):
                    for cert_bytes, encoding, _trust in ssl.enum_certificates(store_name):
                        if encoding == "x509_asn":
                            chunks.append(ssl.DER_cert_to_PEM_cert(cert_bytes))
            pem_path.write_text("\n".join(chunks), encoding="ascii")

        ca_str = str(pem_path)
        for env_var in ("GDAL_CURL_CA_BUNDLE", "PROJ_CURL_CA_BUNDLE", "CURL_CA_BUNDLE", "SSL_CERT_FILE"):
            os.environ.setdefault(env_var, ca_str)
    except Exception:
        pass

    # Sous Windows derrière proxy d'entreprise, Schannel échoue parfois sur la vérification CRL/OCSP
    # (`CERT_TRUST_REVOCATION_STATUS_UNKNOWN`). Désactivable via SATVIEWER_GDAL_HTTP_UNSAFESSL=false.
    if sys.platform == "win32":
        raw_flag = os.environ.get("SATVIEWER_GDAL_HTTP_UNSAFESSL", "true").lower()
        if raw_flag in {"1", "true", "yes"}:
            os.environ.setdefault("GDAL_HTTP_UNSAFESSL", "YES")


_bootstrap_tls_and_gdal_early()

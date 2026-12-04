"""Verified HTTPS trust for the bundled Python runtime.

Windows' current CA cache can be incomplete on a clean/offline installation.
Keep its roots (including an explicitly trusted HTTPS proxy) and add the pinned
Mozilla roots that already ship with BlockHarbor. Never replace verification
with an unverified context or retry a failed handshake without hostname checks.
"""

from __future__ import annotations

import os
import ssl
from urllib.error import URLError

import certifi


def context():
    """Return a verified client context, respecting explicit OpenSSL CA paths."""
    cafile = os.environ.get("SSL_CERT_FILE") or None
    capath = os.environ.get("SSL_CERT_DIR") or None
    if cafile or capath:
        # A managed/private trust configuration is intentional. Do not silently
        # expand it with public roots, or ignore a missing configured CA file.
        try:
            return ssl.create_default_context(cafile=cafile, capath=capath)
        except (OSError, ssl.SSLError) as exc:
            raise ValueError("Не удалось прочитать настроенное хранилище сертификатов HTTPS. Проверь SSL_CERT_FILE и SSL_CERT_DIR.") from exc
    result = ssl.create_default_context()
    result.load_verify_locations(cafile=certifi.where())
    return result


def certificate_message(error):
    """Explain certificate failures without exposing URLs or proxy credentials."""
    reason = error.reason if isinstance(error, URLError) else error
    if not isinstance(reason, ssl.SSLCertVerificationError):
        return ""
    code = getattr(reason, "verify_code", None)
    if code in {9, 10}:
        return "Срок действия сертификата HTTPS не соответствует текущей дате. Проверь дату и время на компьютере."
    if code in {62, 64}:
        return "Сертификат HTTPS выдан для другого адреса. Проверь настройки HTTPS-прокси или фильтрации соединений."
    return "Не удалось проверить сертификат HTTPS-сервера. Проверь дату и время, системные сертификаты и настройки HTTPS-прокси."

"""``default_client`` para ``quantilica-core`` sem ``quantilica.core.client``.

Cópia transitória: o cliente padrão mora em ``quantilica.core.client``, na
versão do ``quantilica-core`` que traz esse módulo, e o ``quantilica.cli.sdk`` o
reexporta de lá. Este módulo só é usado com um core mais velho e sai quando o
piso do ``quantilica-core`` no ``pyproject.toml`` subir para uma versão que o
tenha.
"""

from __future__ import annotations

import os
from typing import Any

from quantilica.core.http import HttpClient, resolve_verify_from_env
from quantilica.core.logging import get_logger

__all__ = ["default_client"]

logger = get_logger(__name__)


def default_client(*, min_timeout: float | None = None) -> HttpClient:
    """Create a default HttpClient with standard configuration.

    Mesmo contrato de ``quantilica.core.client.default_client``.
    """
    verify = resolve_verify_from_env()
    if verify is False:
        logger.warning(
            "TLS verification disabled via QUANTILICA_SSL_VERIFY — "
            "use only for hosts with broken chains"
        )
    attempts = int(os.environ.get("QUANTILICA_HTTP_ATTEMPTS", "5"))
    timeout = float(os.environ.get("QUANTILICA_HTTP_TIMEOUT", "180.0"))
    if min_timeout is not None and "QUANTILICA_HTTP_TIMEOUT" not in os.environ:
        timeout = max(timeout, float(min_timeout))
    retry_base_delay = float(os.environ.get("QUANTILICA_HTTP_RETRY_DELAY", "2.0"))
    # Só repassado quando definido: preserva o default do core.
    extra: dict[str, Any] = {}
    max_resumes = os.environ.get("QUANTILICA_HTTP_MAX_RESUMES", "").strip()
    if max_resumes:
        extra["max_resumes"] = int(max_resumes)
    return HttpClient(
        timeout=timeout,
        verify=verify,
        attempts=attempts,
        retry_base_delay=retry_base_delay,
        emulate_browser=True,
        **extra,
    )

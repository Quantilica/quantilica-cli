"""O HEAD de frescor: cliente com orçamento ``probe_*`` e memória de host."""

from __future__ import annotations

import contextlib
import datetime as dt
import os
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import urlsplit

import httpx2
from quantilica.core.exceptions import FetchError
from quantilica.core.http import HttpClient
from quantilica.core.sync import FreshnessPolicy

if TYPE_CHECKING:
    from quantilica.cli.sdk import FetcherApp


# Probe Range: novas tentativas em status ou erro de transporte transitório
# (``DEFAULT_RETRY_EXCEPTIONS``) antes de desistir.
_PROBE_RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})


_PROBE_ATTEMPTS = 3


class _ProbeNotFoundError(Exception):
    """O GET de probe Range respondeu 404 (URL removida no servidor)."""


def _connect_failure(exc: BaseException | None) -> BaseException | None:
    """Achar, na cadeia da exceção, a falha de CONEXÃO (não de resposta).

    O cliente do core esgota as tentativas e levanta ``RetryError`` com a
    última falha em ``__cause__``; por isso a cadeia é percorrida. Só
    ``ConnectTimeout`` e ``ConnectError`` contam: resposta lenta, status de erro
    e conexão reiniciada provam que há alguém do outro lado.
    """
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        if isinstance(exc, httpx2.ConnectTimeout | httpx2.ConnectError):
            return exc
        seen.add(id(exc))
        exc = exc.__cause__ or exc.__context__
    return None


class _ProbeHttpClient(HttpClient):
    """``HttpClient`` do HEAD de frescor: lembra por que o HEAD falhou.

    ``HttpFreshnessProbe`` e ``head_last_modified_date`` engolem a exceção; o
    ``FetcherApp`` precisa saber se foi falta de conexão (para falhar rápido) e
    se o HEAD falhou de qualquer jeito (para não repeti-lo).
    """

    head_failed: bool = False
    connect_failure: BaseException | None = None

    def _remember(self, exc: Exception) -> None:
        self.head_failed = True
        if self.connect_failure is None and _connect_failure(exc) is not None:
            self.connect_failure = exc

    def head_or_get(self, *args: Any, **kwargs: Any) -> Any:
        try:
            return super().head_or_get(*args, **kwargs)
        except Exception as exc:
            self._remember(exc)
            raise


@dataclass
class _HostCheck:
    """Estado de um host na memória do ``check`` (ver ``_registrar_conexao_check``)."""

    suspeita_desde: int  # ordem do registro da primeira falha
    inicio: float  # relógio em que COMEÇOU a sonda dessa primeira falha
    causa: str
    confirmado: bool = False


def _env_number(name: str, cast_to: Callable[[str], Any]) -> Any:
    """Valor numérico de uma variável de ambiente, ou ``None`` se ausente/inválido."""
    raw = os.environ.get(name, "").strip()
    if not raw:
        return None
    try:
        return cast_to(raw)
    except ValueError:
        return None


def _timeout_of(client: Any) -> float:
    """Timeout numérico do cliente (0 se não for um número)."""
    timeout = getattr(client, "timeout", None)
    return float(timeout) if isinstance(timeout, int | float) else 0.0


def _host_key(url: str) -> str:
    parts = urlsplit(url)
    return f"{(parts.hostname or '').lower()}:{parts.port or ''}"


def _probe_declared(self: FetcherApp) -> bool:
    """Se o app declarou algum orçamento (``probe_*``) para o HEAD de frescor."""
    return (
        self.probe_timeout is not None
        or self.probe_attempts is not None
        or self.probe_retry_delay is not None
        or self.probe_fail_fast_on_connect
    )


def _probe_client(self: FetcherApp) -> _ProbeHttpClient | None:
    """Cliente do HEAD de frescor com o orçamento ``probe_*``, ou ``None``.

    ``None`` (sem ``probe_*`` declarado, ou cliente que não é HTTP) significa
    "use ``self.client``", como sempre. O cliente devolvido ainda não foi
    aberto: o ``HttpClient`` do core monta o httpx2 no ``__enter__`` com o
    timeout que o objeto tem NAQUELE momento, então o orçamento é definido
    aqui, antes do ``with``. É um objeto novo a cada chamada (não mexe no
    cliente do app, que as threads de um ``sync`` ou ``check`` compartilham).
    """
    from quantilica.cli import sdk  # o HttpClient que os testes trocam

    base = self.client
    if not self._probe_declared() or not isinstance(base, sdk.HttpClient):
        return None

    def capped(current: Any, cap: Any, env: Any) -> Any:
        # Teto: vale o menor entre o cliente, o parâmetro e o ambiente
        # (o ambiente só entra quando o parâmetro correspondente existe).
        if cap is None:
            return current
        values = [v for v in (current, cap, env) if v is not None]
        return min(values)

    client = _ProbeHttpClient(
        timeout=capped(
            base.timeout,
            self.probe_timeout,
            _env_number("QUANTILICA_HTTP_TIMEOUT", float),
        ),
        headers=dict(base.headers),
        follow_redirects=base.follow_redirects,
        attempts=capped(
            base.attempts,
            self.probe_attempts,
            _env_number("QUANTILICA_HTTP_ATTEMPTS", int),
        ),
        retry_base_delay=capped(
            base.retry_base_delay,
            self.probe_retry_delay,
            _env_number("QUANTILICA_HTTP_RETRY_DELAY", float),
        ),
        verify=base.verify,
        transport=base.transport,
        limits=base.limits,
        emulate_browser=True,
    )
    if base.host_policies:
        # A guarda do host (ritmo e recuo de 429) é criada na primeira
        # requisição e fica com o ``_sleep`` do cliente que a criou: crie-a
        # agora, pelo cliente base, para que o teto da sonda não a alcance.
        guard_for = getattr(base, "_guard_for", None)
        if callable(guard_for):
            for host in base.host_policies:
                guard_for(f"https://{host}/")
    if self.probe_retry_delay is not None and hasattr(client, "_sleep"):
        # Um ``Retry-After`` do servidor não pode esticar a espera da sonda
        # além do teto declarado (vale só para este cliente).
        real_sleep = client._sleep
        cap = client.retry_base_delay
        client._sleep = lambda seconds: real_sleep(min(seconds, cap))
    if base.host_policies:
        client.share_host_state(base)
    return client


def _clone_http_client(base: HttpClient) -> HttpClient:
    """Cria um ``HttpClient`` por thread com a mesma config e estado de host."""
    from quantilica.cli import sdk  # o HttpClient que os testes trocam

    client = sdk.HttpClient(
        timeout=base.timeout,
        headers=dict(base.headers),
        follow_redirects=base.follow_redirects,
        attempts=base.attempts,
        retry_base_delay=base.retry_base_delay,
        verify=base.verify,
        transport=base.transport,
        limits=base.limits,
        emulate_browser=True,
        max_resumes=base.max_resumes,
        jitter=base.jitter,
        http2=base.http2,
    )
    if base.host_policies:
        client.share_host_state(base)
    return client


@contextlib.contextmanager
def _probe_scope(self: FetcherApp) -> Iterator[Any]:
    """Cliente aberto para um HEAD de frescor (reutilizado por thread no ``check``)."""
    from quantilica.cli import sdk  # o HttpClient que os testes trocam

    if self._em_check_datasets and self._check_thread_local is not None:
        cached = getattr(self._check_thread_local, "client", None)
        if cached is not None:
            if isinstance(cached, _ProbeHttpClient):
                cached.head_failed = False
                cached.connect_failure = None
            yield cached
            return
        if isinstance(self.client, sdk.HttpClient):
            created: HttpClient | None = None
            if self._probe_declared():
                created = self._probe_client()
            elif (
                "head" not in self.client.__dict__
                and "stream" not in self.client.__dict__
            ):
                created = self._clone_http_client(self.client)
            if created is not None:
                created.__enter__()
                self._check_thread_local.client = created
                with self._check_clients_lock:
                    self._check_clients.append(created)
                yield created
                return
    probe = self._probe_client()
    if probe is None:
        yield self.client
        return
    with probe as client:
        yield client


def _reset_hosts_check(self: FetcherApp) -> None:
    with self._hosts_check_lock:
        self._hosts_check.clear()


def _hosts_check_ticket(self: FetcherApp) -> tuple[int, float]:
    """Ordem e relógio do INÍCIO de uma sonda do ``check``."""
    with self._hosts_check_lock:
        self._hosts_check_seq += 1
        return self._hosts_check_seq, self._clock()


def _guard_host_check(self: FetcherApp, url: str) -> None:
    """Falha na hora se o ``check`` já confirmou o host fora do ar.

    Só age com ``probe_fail_fast_on_connect``, e só no ``check``: o ``sync``
    não guarda memória de host (cada arquivo falha por si).

    Raises:
        FetchError: Se a queda do host de ``url`` foi confirmada nesta
            execução do ``check``.
    """
    if not self.probe_fail_fast_on_connect:
        return
    with self._hosts_check_lock:
        registro = self._hosts_check.get(_host_key(url))
    if registro is not None and registro.confirmado:
        raise FetchError(
            "fonte inacessível (sem conexão ou falha de TLS, confirmada em "
            f"duas sondas desta execução): {url}: {registro.causa}"
        )


def _registrar_conexao_check(
    self: FetcherApp,
    url: str,
    ticket: tuple[int, float],
    failure: BaseException | None,
    limite: float = 0.0,
) -> None:
    """Atualiza a memória de host do ``check`` com o resultado de uma sonda.

    A primeira falha de conexão só deixa o host sob suspeita. A queda só é
    confirmada por uma segunda falha de uma sonda que COMEÇOU (a) depois de
    a primeira ser registrada (ordem maior: sondas simultâneas falham juntas
    no mesmo soluço e não confirmam nada) e (b) pelo menos ``limite``
    segundos (o timeout da sonda) depois de a sonda que abriu a suspeita ter
    começado: um ``ConnectError`` pode ser instantâneo (DNS), e um soluço de
    poucos segundos não pode condenar o host. Qualquer resposta do host
    (inclusive status de erro) limpa o registro.
    """
    if not self.probe_fail_fast_on_connect:
        return
    key = _host_key(url)
    seq, started = ticket
    with self._hosts_check_lock:
        if failure is None:
            self._hosts_check.pop(key, None)
            return
        registro = self._hosts_check.get(key)
        if registro is None:
            self._hosts_check_seq += 1
            self._hosts_check[key] = _HostCheck(
                suspeita_desde=self._hosts_check_seq,
                inicio=started,
                causa=repr(failure),
            )
        elif seq > registro.suspeita_desde and (started - registro.inicio >= limite):
            registro.confirmado = True


def _sem_conexao(
    self: FetcherApp, url: str, client: Any, failure: BaseException
) -> FetchError:
    """Monta o erro de ``fonte inacessível`` de um HEAD que não conectou."""
    cause = _connect_failure(failure) or failure
    attempts = getattr(client, "attempts", "?")
    timeout = getattr(client, "timeout", None)
    budget = f"{timeout:.0f} s" if isinstance(timeout, int | float) else "?"
    return FetchError(
        f"fonte inacessível (sem conexão ou falha de TLS em {attempts} "
        f"tentativa(s) de {budget}): {url}: {cause!r}"
    )


def _freshness_policy(self: FetcherApp) -> FreshnessPolicy | None:
    """A ``freshness_policy`` declarada pelo app, ou ``None``.

    ``None`` quando o app não declara política ou o valor é inválido: o
    ``check`` e o ``sync`` seguem então o comportamento padrão (HEAD).
    """
    raw = getattr(self, "freshness_policy", None)
    if not raw:
        return None
    try:
        return FreshnessPolicy(raw)
    except ValueError:
        return None


def _is_remote_only(self: FetcherApp) -> bool:
    """``True`` quando ``freshness_policy`` é ``FreshnessPolicy.REMOTE_ONLY``."""
    return self._freshness_policy() == FreshnessPolicy.REMOTE_ONLY


def _safe_head_date(self: FetcherApp, url: str) -> dt.date | None:
    """Data do ``Last-Modified`` por HEAD, ou ``None`` se indisponível.

    Usa o orçamento ``probe_*`` do app, se declarado. Falha de HEAD, inclusive
    a de conexão, nunca impede o download (devolve ``None``): o GET, com os
    seus retries, decide. A falha rápida de
    ``probe_fail_fast_on_connect`` é só do ``check`` (``check_entry``).
    """
    policy = None
    if getattr(self, "freshness_policy", None):
        try:
            from quantilica.core.sync import FreshnessPolicy

            policy = FreshnessPolicy(self.freshness_policy)
        except Exception:  # noqa: BLE001 - política inválida: sem carimbo
            return None
        if policy == FreshnessPolicy.REMOTE_ONLY:
            # O conteúdo é a única verdade (sha256); não sondar
            # com HEAD — o timestamp do nome virá dos metadados da
            # própria entrada, não de uma sondagem remota.
            return None
    with self._probe_scope() as client:
        return self._head_date_with(client, url, policy)


def _head_date_with(
    self: FetcherApp, client: Any, url: str, policy: Any
) -> dt.date | None:
    with contextlib.suppress(Exception):
        if policy is not None:
            from quantilica.core.sync import HttpFreshnessProbe

            # Só HTTP tem HEAD; com FtpClient o erro cai no suppress abaixo.
            probe = HttpFreshnessProbe(cast(HttpClient, client), policy=policy)
            stat = probe.probe(url)
            if stat and stat.last_modified:
                return stat.last_modified.date()
            if getattr(client, "head_failed", False):
                # O HEAD falhou: o de ``head_last_modified_date`` é o mesmo
                # pedido e só repetiria a espera (o orçamento curto vale uma vez).
                return None
        return cast(HttpClient, client).head_last_modified_date(url)
    return None

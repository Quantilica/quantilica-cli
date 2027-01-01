"""SDK for building Quantilica data fetchers.

Provides the FetcherApp class which eliminates boilerplate across fetchers.
"""

from __future__ import annotations

import datetime as dt
import threading
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

import typer
from quantilica.core.ftp import FtpClient
from quantilica.core.http import HttpClient as HttpClient
from quantilica.core.logging import get_logger
from quantilica.core.registry import FetcherInfo

from quantilica.cli import discovery as _discovery
from quantilica.cli._sdk import (
    check as _check,
)
from quantilica.cli._sdk import (
    commands as _commands,
)
from quantilica.cli._sdk import (
    convert as _convert,
)
from quantilica.cli._sdk import (
    download as _download,
)
from quantilica.cli._sdk import (
    probe as _probe,
)
from quantilica.cli._sdk import (
    sync as _sync,
)
from quantilica.cli._sdk.commands import (  # noqa: F401
    _sync_accepts_summary_json,
)
from quantilica.cli._sdk.convert import (  # noqa: F401
    IF_CONVERTER_OLDER_ENV,
    _env_flag_set,
)

# Os nomes de sempre de quantilica.cli.sdk: reexportados daqui.
from quantilica.cli._sdk.entry import (  # noqa: F401
    _VERSION_STAMP,
    LISTING_ERROR_REASON,
    PENDING_PUBLICATION_KEY,
    PENDING_PUBLICATION_REASON,
    DataRepository,
    _catalog_size,
    _coerce_source_datetime,
    _current_local_version,
    _head_without_validators,
    _is_not_found,
    _is_pending_publication,
    _parse_head_date,
    _parse_head_datetime,
    _partition_label,
    _split_stamp,
    _version_covers_remote,
    default_path_builder,
    derive_fetcher_info,
    make_resolve_groups,
)
from quantilica.cli._sdk.plan import (  # noqa: F401
    CheckPlan,
    CheckPlanItem,
    SyncPlan,
    SyncPlanItem,
    _short_remote,
    plan_listing_errors,
)
from quantilica.cli._sdk.probe import (  # noqa: F401
    _PROBE_ATTEMPTS,
    _PROBE_RETRY_STATUSES,
    _connect_failure,
    _env_number,
    _host_key,
    _HostCheck,
    _ProbeHttpClient,
    _ProbeNotFoundError,
    _timeout_of,
)
from quantilica.cli._sdk.sync import (  # noqa: F401
    EXIT_SYNC_PARTIAL,
    SYNC_WORKERS_ENVVAR,
)
from quantilica.cli.discovery import DiscoveryReport, DiscoverySpec
from quantilica.cli.summary import DownloadStats
from quantilica.cli.ui import get_console as get_console

try:
    from quantilica.core.client import (  # pyright: ignore[reportMissingImports]
        default_client as default_client,
    )
except ModuleNotFoundError as _exc:
    # Só a ausência do módulo (core que ainda não o traz) usa a cópia de reserva;
    # um defeito dentro do módulo novo precisa aparecer.
    if _exc.name != "quantilica.core.client":
        raise
    from quantilica.cli._client_legado import default_client as default_client

# O mesmo logger de quando tudo morava em ``sdk.py``.
logger = get_logger("quantilica.cli.sdk")


# Espera-base entre tentativas da sonda Range (lida daqui pelo _sdk.check).
_PROBE_BACKOFF_S = 1.0

# ``client`` apagado (ver ``FetcherApp.client``).
_NO_CLIENT: Any = object()


__all__ = [
    "EXIT_SYNC_PARTIAL",
    "LISTING_ERROR_REASON",
    "PENDING_PUBLICATION_KEY",
    "PENDING_PUBLICATION_REASON",
    "SYNC_WORKERS_ENVVAR",
    "derive_fetcher_info",
    "CheckPlan",
    "CheckPlanItem",
    "DataRepository",
    "FetcherApp",
    "SyncPlan",
    "SyncPlanItem",
    "default_client",
    "default_path_builder",
    "plan_listing_errors",
    "make_resolve_groups",
]


class FetcherApp:
    """Standard orchestrator for Quantilica fetchers.

    Args:
        name: Name of the fetcher (e.g., 'comex-fetcher').
        help: Help text for the CLI.
        groups_dict: Dictionary of dataset groups and their metadata.
        aliases_dict: Dictionary of alias mappings to dataset groups.
        list_datasets: Callback to list datasets given a group ID.
        path_builder: Callback to build the destination path. If None, uses
            :func:`default_path_builder` (canonical ``DataRepository`` layout).
        default_output: Default output directory path.
        client: HTTP or FTP client instance. Defaults to default_client().
        source_id: Source ID recorded in download manifests. Defaults to
            ``name`` without the ``-fetcher`` suffix. When ``default_output``
            is omitted it is derived as ``/data/{source_id}``.
        info: Fatos da fonte (:class:`~quantilica.core.registry.FetcherInfo`).
            Sem ele, um ``FetcherInfo`` mínimo é derivado de ``name`` e
            ``info_declared`` fica ``False`` (compatibilidade com fetchers antigos).
        build_default_commands: If True (default), registers the built-in
            ``sync`` and ``list`` commands. Set to False to register only
            custom commands via :meth:`attach_command`.
        expected_empty_groups: Grupos que, por desenho, podem devolver zero
            entradas de ``list_datasets`` (ex.: um grupo só de catálogo, sem
            arquivo para baixar). O ``sync``/``check`` sem essa declaração
            trata catálogo inteiro vazio como erro (saída 1, "catálogo vazio
            para <grupos>") e grupo vazio isolado como aviso (``empty_groups``
            no ``--summary-json``); os grupos declarados aqui ficam fora das
            duas regras. Só declare o que é vazio de verdade por desenho: um
            grupo que esvazia porque a fonte mudou precisa continuar falhando.
        probe_timeout: Teto, em segundos, do timeout de cada requisição do
            HEAD de frescor do host (o do ``check`` e o do ``sync``). ``None``
            (padrão) mantém o do cliente.
        probe_attempts: Teto de tentativas do HEAD de frescor. ``None`` mantém
            as do cliente.
        probe_retry_delay: Teto, em segundos, da espera-base entre tentativas do
            HEAD de frescor. ``None`` mantém a do cliente.
        default_modified_source: Procedência da data de origem gravada no
            ``source_meta`` do sidecar quando não há data nenhuma (nem o
            ``Last-Modified`` do servidor, nem a do catálogo ou a do plano):
            tipicamente ``"coleta"``, para a fonte que não informa nada. Uma
            data conhecida mantém a sua própria procedência.
        probe_fail_fast_on_connect: Se ``True``, um HEAD que não consegue
            CONECTAR (``ConnectTimeout``/``ConnectError`` depois de esgotadas as
            tentativas) significa fonte fora do ar: só o ``check`` age assim (no
            ``sync`` o HEAD que falha devolve ``None`` e o GET decide); o item sai ``download`` com motivo
            ``metadata-unavailable: fonte inacessível (...)``, e o
            ``sync --from-plan`` seguinte o acusa como erro. No ``check``, o
            host só é dado como fora do ar com confirmação: uma segunda sonda,
            que começou depois de registrada a primeira falha e pelo menos o
            timeout da sonda depois do início da que abriu a suspeita, também
            não conecta (sondas simultâneas falham juntas num mesmo soluço, e
            um soluço de DNS de poucos segundos acaba antes do prazo: nenhum
            dos dois confirma); daí em diante, e só naquela execução, as demais
            entradas do host falham na hora, sem gastar o orçamento. Qualquer
            resposta do host limpa a suspeita. O ``sync`` não guarda memória de
            host: cada arquivo falha por si. Falha de HEAD que não é de conexão
            (status de erro, resposta lenta, servidor sem HEAD) continua sem
            impedir o download. ``ConnectError`` também cobre falha de TLS e de
            DNS, daí a mensagem "sem conexão ou falha de TLS".
    Orçamento do HEAD de frescor: os quatro parâmetros ``probe_*`` valem para
    todo HEAD de frescor do host, e só para ele (o download mantém o orçamento
    do cliente). Os três primeiros são tetos: vale o menor entre o parâmetro, o
    do cliente e o da variável de ambiente correspondente
    (``QUANTILICA_HTTP_TIMEOUT``, ``QUANTILICA_HTTP_ATTEMPTS``,
    ``QUANTILICA_HTTP_RETRY_DELAY``), quando definida. Sem nenhum ``probe_*``,
    o HEAD usa o cliente do app como sempre usou. Com uma fonte fora do ar, o
    ``check`` gasta, no pior caso, duas rodadas de ``probe_attempts`` x
    ``probe_timeout`` por thread (a primeira falha e a que a confirma), e não
    5 x 180 s por URL. Um ``Retry-After`` do servidor não estica a espera da
    sonda além de ``probe_retry_delay`` (quando declarado).

    Contrato de entrada do catálogo (cada ``dict`` devolvido por
    ``list_datasets``), além de ``url``/``id``/``group``:

    * ``pending_publication``: ``True`` marca a entrada do período corrente
      que o catálogo gera antes de a fonte publicá-lo (virada de ano/mês).
      Um 404 em todas as URLs dessa entrada deixa de ser erro: o ``sync`` a
      conta como pulada (motivo ``pending-publication``, log em INFO, sem
      efeito no código de saída) e o ``check`` a devolve como
      ``skip-unavailable``/``pending-publication``. Sem a marca, 404 segue
      sendo erro do arquivo. Outros erros (403, 5xx, rede) continuam erros
      mesmo com a marca.
    """

    # Contadores do último ``download_datasets`` (para o ``--summary-json``);
    # ``None`` se ainda não rodou ou se o fetcher substituiu o método.
    last_download_stats: DownloadStats | None = None

    # Procedência da data de origem quando nem o servidor nem o catálogo dão
    # uma (ver ``ModifiedSource`` no core): um fetcher cuja fonte não informa
    # nada declara ``"coleta"`` e o sidecar registra o motivo da ausência de
    # data. Também pode ser passado no construtor (``default_modified_source``).
    default_modified_source: str | None = None

    # Carimbo do nome pelo arquivo baixado. Desligado (padrão), o nome do bruto
    # leva a data da consulta (HEAD do ``check`` ou do plano) feita ANTES do
    # download: se a fonte regrava o arquivo entre a consulta e o GET, o conteúdo
    # novo ganha o nome da edição velha e, se o nome já existia, a sobrescreve.
    # Ligado, o ``Last-Modified`` da resposta do GET decide o nome (a mesma
    # convenção de data do ``path_builder``) e um bruto existente nunca é
    # sobrescrito com conteúdo diferente: a edição nova vai ao lado, com carimbo
    # de hora (``@AAAAMMDDTHHMMSS``). Só vale com um cliente que aceita
    # ``target_for_last_modified`` (``HttpClient`` do core com o parâmetro); com
    # outro (``FtpClient``, core anterior) é ignorado sem erro. O fetcher liga
    # com ``stamp_from_response = True`` na subclasse.
    stamp_from_response: bool = False

    def __init__(
        self,
        name: str,
        *,
        help: str = "",
        groups_dict: dict[str, dict[str, Any]],
        aliases_dict: dict[str, list[str]],
        list_datasets: Callable[[str], list[dict[str, Any]]],
        path_builder: Callable[[Path, dict[str, Any], dt.date | None], Path]
        | None = None,
        default_output: Path | None = None,
        source_id: str | None = None,
        client: HttpClient | FtpClient | None = None,
        freshness_policy: Any = None,
        info: FetcherInfo | None = None,
        build_default_commands: bool = True,
        expected_empty_groups: Iterable[str] = (),
        probe_timeout: float | None = None,
        probe_attempts: int | None = None,
        probe_retry_delay: float | None = None,
        probe_fail_fast_on_connect: bool = False,
        probe_use_range: bool = True,
        default_modified_source: str | None = None,
    ):
        if probe_timeout is not None and probe_timeout <= 0:
            raise ValueError("probe_timeout deve ser positivo")
        if probe_attempts is not None and probe_attempts < 1:
            raise ValueError("probe_attempts deve ser pelo menos 1")
        if probe_retry_delay is not None and probe_retry_delay < 0:
            raise ValueError("probe_retry_delay não pode ser negativo")
        self.name = name
        self.help = help
        self.groups = groups_dict
        self.aliases = aliases_dict
        self.list_datasets = list_datasets
        self.path_builder = path_builder or default_path_builder
        # source_id explícito vence; senão deriva de `name` sem o sufixo
        # "-fetcher" (comportamento histórico).
        self.source_id = source_id or name.replace("-fetcher", "")
        self.default_output = default_output or Path(f"/data/{self.source_id}")
        self.client = client or default_client()
        self.freshness_policy = freshness_policy
        self.info_declared = info is not None
        self.info: FetcherInfo = info or derive_fetcher_info(name)

        self.expected_empty_groups: frozenset[str] = frozenset(expected_empty_groups)
        self.probe_timeout = probe_timeout
        self.probe_attempts = probe_attempts
        self.probe_retry_delay = probe_retry_delay
        self.probe_fail_fast_on_connect = probe_fail_fast_on_connect
        self.probe_use_range = probe_use_range
        if default_modified_source is not None:
            self.default_modified_source = default_modified_source
        # Memória de host do ``check`` (``probe_fail_fast_on_connect``): ver
        # ``_registro_host``. Só vale dentro de um ``check_datasets``.
        self._hosts_check: dict[str, _HostCheck] = {}
        self._hosts_check_lock = threading.Lock()
        self._hosts_check_seq = 0
        self._em_check_datasets = False
        #: Gancho de descoberta (``discovery_report``): declaração e falhas
        #: pendentes do comando em curso.
        self.discovery_spec: DiscoverySpec | None = None
        self.discovery: DiscoveryReport | None = None
        self._check_thread_local: threading.local | None = None
        self._check_clients: list[HttpClient] = []
        self._check_clients_lock = threading.Lock()
        self._plan_head_dates: dict[str, dt.date] | None = None
        self._plan_head_times: dict[str, dt.datetime] | None = None
        self._clock: Callable[[], float] = time.monotonic
        self.all_group_keys = list(self.groups.keys())
        self.all_keys = self.all_group_keys + list(self.aliases.keys())
        self.resolve_groups = make_resolve_groups(groups_dict, aliases_dict)

        # O objeto typer principal
        self.app = typer.Typer(help=help)
        # O entry point `quantilica.fetchers` aponta para o Typer; este atributo
        # deixa `quantilica registry export` chegar ao FetcherApp.
        self.app.fetcher_app = self  # type: ignore[attr-defined]
        if build_default_commands:
            self._build_commands()

    # ``client`` se comporta como um atributo comum, com um valor por thread nas
    # threads de ``download_datasets``: atribuir e apagar ali só vale para elas.
    # Não depende do ``__init__``: subclasses atribuem antes dele e testes criam
    # o app com ``__new__``.
    def _thread_state(self) -> threading.local:
        # ``dict.setdefault`` é atômico: duas threads recebem o mesmo objeto.
        return self.__dict__.setdefault("_client_local", threading.local())

    @property
    def client(self) -> HttpClient | FtpClient:
        """O cliente do app; numa thread de ``download_datasets``, o dela."""
        local = self._thread_state()
        value = getattr(local, "client", self.__dict__.get("_client", _NO_CLIENT))
        if value is _NO_CLIENT:
            raise AttributeError(
                f"{type(self).__name__!r} object has no attribute 'client'"
            )
        return value

    @client.setter
    def client(self, value: HttpClient | FtpClient) -> None:
        local = self._thread_state()
        if hasattr(local, "client"):
            local.client = value
        else:
            self._client = value

    @client.deleter
    def client(self) -> None:
        # Como num atributo comum, o valor some (``mock.patch.object`` conta com
        # isso para repor o anterior).
        _ = self.client
        local = self._thread_state()
        if hasattr(local, "client"):
            local.client = _NO_CLIENT
        else:
            del self._client

    def attach_command(
        self,
        cmd_func: Callable[..., Any],
        name: str | None = None,
        **kwargs: Any,
    ) -> None:
        """Register a custom subcommand on the app.

        Lets fetchers add subcommands (e.g. ``convert``, ``pipeline``,
        ``archive``) cleanly, without subclassing and overriding
        ``_build_commands``.

        Args:
            cmd_func: The Typer command function to register.
            name: The command name. Defaults to the function name.
            **kwargs: Extra options forwarded to ``typer.Typer.command()``.
        """
        self.app.command(name=name, **kwargs)(cmd_func)

    def discovery_report(self, spec: DiscoverySpec) -> DiscoveryReport:
        """Liga o gancho de descoberta (ver :mod:`quantilica.cli.discovery`).

        Pode ser chamado em qualquer ponto, uma vez por app; levanta
        ``ValueError`` se ``spec`` é inválida ou o gancho já está ligado.
        """
        return _discovery.attach(self, spec)

    # Sondagem de frescor (``_sdk/probe.py``)
    _probe_declared = _probe._probe_declared
    _probe_client = _probe._probe_client
    _clone_http_client = staticmethod(_probe._clone_http_client)
    _probe_scope = _probe._probe_scope
    _reset_hosts_check = _probe._reset_hosts_check
    _hosts_check_ticket = _probe._hosts_check_ticket
    _guard_host_check = _probe._guard_host_check
    _registrar_conexao_check = _probe._registrar_conexao_check
    _sem_conexao = _probe._sem_conexao
    _freshness_policy = _probe._freshness_policy
    _is_remote_only = _probe._is_remote_only
    _safe_head_date = _probe._safe_head_date
    _head_date_with = _probe._head_date_with

    # Download (``_sdk/download.py``)
    _download_file = _download._download_file
    _source_origin_kwargs = _download._source_origin_kwargs
    _client_accepts = _download._client_accepts
    download_skip_reason = _download.download_skip_reason
    _entry_output = _download._entry_output
    _stamped_output = _download._stamped_output
    _file_accepts = _download._file_accepts
    download_entry = _download.download_entry
    _expand_group = _download._expand_group
    download_datasets = _download.download_datasets

    # check (``_sdk/check.py``)
    check_entry = _check.check_entry
    _check_entry_http = _check._check_entry_http
    _stamped_edition = _check._stamped_edition
    entry_from_plan = _check.entry_from_plan
    _range_probe = _check._range_probe
    _check_entry_isolated = _check._check_entry_isolated
    check_datasets = _check.check_datasets

    # sync (``_sdk/sync.py``)
    _list_catalog = _sync._list_catalog
    _guard_catalog = _sync._guard_catalog
    _fail_empty_catalog = _sync._fail_empty_catalog
    _run_sync = _sync._run_sync

    # convert e archive (``_sdk/convert.py``)
    _analysis_hint = _convert._analysis_hint
    _default_lake = _convert._default_lake
    _run_convert = _convert._run_convert
    _convert_counts = staticmethod(_convert._convert_counts)
    _report_convert = _convert._report_convert
    command_convert = _convert.command_convert
    command_archive = _convert.command_archive

    # Montagem dos comandos (``_sdk/commands.py``)
    command_pipeline = _commands.command_pipeline
    command_backfill = _commands.command_backfill
    _registered_sync = _commands._registered_sync
    _sync_command = _commands._sync_command
    _pipeline_sync_kwargs = staticmethod(_commands._pipeline_sync_kwargs)
    _build_commands = _commands._build_commands

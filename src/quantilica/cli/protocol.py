"""Tipos do contrato entre um coletor e o host ``quantilica``.

Só tipos: descrevem o que o host lê e chama, sem mudar o que ele aceita em
execução. A conferência que acusa nomes errados está em
:mod:`quantilica.cli.testing`.

A entrada de catálogo é o ``dict`` que o ``list_datasets`` devolve. O
:class:`quantilica.core.catalog.DatasetEntry` continua sendo a classe para
*montar* entradas (o ``to_dict`` dele já atende a este contrato);
:class:`CatalogEntry` descreve o ``dict`` que chega ao host.
"""

# Sem ``from __future__ import annotations``: o ``TypedDict`` precisa avaliar os
# ``NotRequired`` para separar os campos obrigatórios.
import datetime as dt
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, NotRequired, Protocol, TypedDict

if TYPE_CHECKING:
    from quantilica.core.http import ProgressCallback

    from quantilica.cli.sdk import CheckPlanItem

__all__ = ["CatalogEntry", "Collector", "Converter"]


class CatalogEntry(TypedDict):
    """Os campos de uma entrada de catálogo que o host lê.

    O coletor pode acrescentar campos próprios; o host os leva ao plano sem
    os interpretar.
    """

    id: str
    url: str
    # Pasta do dataset no layout canônico; na falta, ``dataset`` e ``id``.
    group: NotRequired[str]
    dataset: NotRequired[str]
    ext: NotRequired[str]
    slug: NotRequired[str]
    # URLs tentadas, na ordem, quando ``url`` responde 404.
    fallback_urls: NotRequired[Sequence[str]]
    # Assinatura esperada do arquivo; na falta, vale a da extensão.
    expected_format: NotRequired[str]
    # Período corrente que a fonte pode ainda não ter publicado (404 tolerado).
    pending_publication: NotRequired[bool]
    # Metadados de origem e tamanho que o catálogo conhece.
    remote_size: NotRequired[int | None]
    remote_modified: NotRequired[str | dt.date | dt.datetime | None]
    source_modified: NotRequired[str | dt.date | dt.datetime | None]
    modified_source: NotRequired[str | None]
    # Falha de listagem levada ao plano pelo ``check``.
    type: NotRequired[str]
    error: NotRequired[str]
    error_class: NotRequired[str]
    # Partição: o rótulo pronto ou as partes (em inglês ou em português).
    partition: NotRequired[str | None]
    year: NotRequired[int | str | None]
    ano: NotRequired[int | str | None]
    semester: NotRequired[int | str | None]
    semestre: NotRequired[int | str | None]
    quarter: NotRequired[int | str | None]
    trimestre: NotRequired[int | str | None]
    month: NotRequired[int | str | None]
    mes: NotRequired[int | str | None]
    day: NotRequired[int | str | None]
    dia: NotRequired[int | str | None]
    uf: NotRequired[str | None]
    region: NotRequired[str | None]


class Converter(Protocol):
    """O conversor de ``command_convert``/``command_pipeline`` (bruto → lake).

    O host passa ``dataset`` e ``force`` só a quem os declara. Quem declara
    também ``if_converter_older`` o recebe como argumento; os demais, pela
    variável de ambiente ``QUANTILICA_IF_CONVERTER_OLDER``. A forma antiga
    ``func(entrada, lake)`` segue aceita em execução, sem ``--dataset`` nem
    ``--force``.
    """

    def __call__(
        self,
        input_dir: Path,
        lake_dir: Path,
        /,
        *,
        dataset: list[str] | None = None,
        force: bool = False,
    ) -> object: ...


class Collector(Protocol):
    """O coletor como o host o usa; o ``FetcherApp`` o implementa."""

    name: str
    source_id: str
    groups: dict[str, dict[str, Any]]

    def list_datasets(self, group: str, /) -> list[dict[str, Any]]: ...

    def path_builder(
        self,
        output_dir: Path,
        entry: dict[str, Any],
        last_modified: dt.date | None,
        /,
    ) -> Path: ...

    def check_entry(
        self, entry: dict[str, Any], output_dir: Path
    ) -> "CheckPlanItem": ...

    def download_entry(
        self,
        entry: dict[str, Any],
        output_dir: Path,
        *,
        dry_run: bool = False,
        progress: "ProgressCallback | None" = None,
        force: bool = False,
    ) -> Path: ...

    def download_skip_reason(self, entry: dict[str, Any], path: Path) -> str | None: ...

"""Conferência de um coletor contra o contrato com o host.

O host decide o que passar a um coletor olhando assinaturas e lê a entrada de
catálogo com ``.get``: um parâmetro ou um campo escrito com o nome errado some
sem erro. Estas funções acusam esses casos. O coletor as adota com uma classe
em ``tests/``, como os testes-padrão de :mod:`quantilica.core.testing`::

    from quantilica.cli.testing import ProtocolTests


    class TestProtocolo(ProtocolTests):
        package = "exemplo_fetcher"

O catálogo costuma depender de rede; para conferi-lo, o coletor devolve em
:meth:`ProtocolTests.entries` as entradas montadas sobre respostas gravadas.
"""

from __future__ import annotations

import difflib
import importlib
import inspect
from collections.abc import Callable, Collection, Iterable, Mapping
from typing import Any, ClassVar

from quantilica.cli.protocol import CatalogEntry
from quantilica.cli.sdk import FetcherApp

__all__ = [
    "ProtocolTests",
    "check_catalog",
    "check_collector",
    "check_converter",
]

_CAMPOS = frozenset(CatalogEntry.__annotations__)
_OBRIGATORIOS = ("id", "url")
_CAMPOS_SINONIMOS = {
    "size": "remote_size",
    "extension": "ext",
    "format": "expected_format",
    "last_modified": "remote_modified",
    "modified": "remote_modified",
    "pending": "pending_publication",
}
_TIPOS: dict[str, tuple[type, ...]] = {
    "id": (str,),
    "url": (str,),
    "ext": (str,),
    "expected_format": (str,),
    "fallback_urls": (list, tuple),
    "pending_publication": (bool,),
    "remote_size": (int,),
}

_CONVERSOR = ("dataset", "force", "if_converter_older")
_CONVERSOR_SINONIMOS = {
    "dataset_id": "dataset",
    "forced": "force",
    "forcar": "force",
    "if_older": "if_converter_older",
}

# Como o host chama cada gancho: (posicionais, nomeados que sempre ou às vezes vão).
_GANCHOS: dict[str, tuple[int, tuple[str, ...]]] = {
    "check_datasets": (2, ("workers",)),
    "check_entry": (2, ()),
    "download_datasets": (2, ("workers", "force")),
    "download_entry": (2, ("progress", "force")),
    "download_skip_reason": (2, ()),
    "entry_from_plan": (1, ()),
    "_download_file": (2, ("progress", "force")),
}
# Nomeados do ``_download_file`` que só vão a quem os declara.
_ARQUIVO = (
    "dataset_id",
    "expected_format",
    "expected_size",
    "modified_source",
    "source_modified",
    "target_for_last_modified",
)
_ARQUIVO_SINONIMOS = {
    "dataset": "dataset_id",
    "format": "expected_format",
    "size": "expected_size",
    "modified": "source_modified",
    "last_modified": "source_modified",
}
# Nomeados que o ``pipeline`` só passa ao ``sync`` que os declara.
_SYNC = ("dry_run", "summary_json", "verbose", "workers")
_SYNC_SINONIMOS = {"threads": "workers", "jobs": "workers", "dryrun": "dry_run"}


def _parecido(
    nome: str, conhecidos: Collection[str], sinonimos: Mapping[str, str]
) -> str | None:
    """O nome conhecido que ``nome`` provavelmente queria ser, se algum."""
    if nome in conhecidos:
        return None
    if nome in sinonimos:
        return sinonimos[nome]

    def normal(texto: str) -> str:
        return texto.replace("_", "").lower().removesuffix("s")

    for certo in sorted(conhecidos):
        if normal(certo) == normal(nome):
            return certo
    if len(nome) < 5:
        return None
    longos = sorted(c for c in conhecidos if len(c) >= 5)
    achado = difflib.get_close_matches(nome, longos, n=1, cutoff=0.85)
    return achado[0] if achado else None


def check_catalog(
    entries: Iterable[Mapping[str, Any]], *, extra_keys: Collection[str] = ()
) -> list[str]:
    """Problemas das entradas de catálogo (lista vazia: nenhum).

    Acusa campo obrigatório ausente, campo com tipo que o host não entende e
    campo com nome parecido com um que o host lê (quando este não está na
    entrada). ``extra_keys`` são campos próprios do coletor que não devem ser
    tomados por engano.
    """
    problemas: dict[str, str] = {}  # mensagem -> primeiro id
    for entrada in entries:
        eid = str(entrada.get("id", "?"))
        for campo in _OBRIGATORIOS:
            if not entrada.get(campo):
                problemas.setdefault(f"entrada sem o campo obrigatório {campo!r}", eid)
        for campo, valor in entrada.items():
            tipos = _TIPOS.get(campo)
            if tipos and valor is not None:
                inteiro_falso = tipos == (int,) and isinstance(valor, bool)
                if inteiro_falso or not isinstance(valor, tipos):
                    problemas.setdefault(
                        f"campo {campo!r} com tipo {type(valor).__name__}", eid
                    )
            if campo in extra_keys:
                continue
            certo = _parecido(campo, _CAMPOS, _CAMPOS_SINONIMOS)
            if certo and certo not in entrada:
                problemas.setdefault(
                    f"campo {campo!r} não é lido pelo host; seria {certo!r}?", eid
                )
    return [f"{mensagem} (ex.: {eid})" for mensagem, eid in problemas.items()]


def _assinatura(func: Callable[..., Any]) -> inspect.Signature | None:
    try:
        return inspect.signature(func)
    except (TypeError, ValueError):
        return None


def _nomes_errados(
    onde: str,
    nomes: Iterable[str],
    conhecidos: Collection[str],
    sinonimos: Mapping[str, str],
) -> list[str]:
    presentes = set(nomes)
    problemas = []
    for nome in sorted(presentes):
        certo = _parecido(nome, conhecidos, sinonimos)
        if certo and certo not in presentes:
            problemas.append(
                f"{onde}: o host não passa {nome!r}; o nome seria {certo!r}?"
            )
    return problemas


def _chamada(
    onde: str, func: Callable[..., Any], posicionais: int, nomeados: Iterable[str]
) -> list[str]:
    """``func`` aceita a chamada que o host faz?"""
    assinatura = _assinatura(func)
    if assinatura is None:
        return []
    problemas = []
    for extra in [(), *((nome,) for nome in nomeados)]:
        try:
            assinatura.bind(*[None] * posicionais, **dict.fromkeys(extra))
        except TypeError as exc:
            detalhe = f" com {extra[0]}=" if extra else ""
            problemas.append(f"{onde}: não aceita a chamada do host{detalhe}: {exc}")
            if not extra:
                break
    return problemas


def check_converter(func: Callable[..., Any]) -> list[str]:
    """Problemas da assinatura de um conversor (lista vazia: nenhum)."""
    problemas = _chamada("conversor", func, 2, ())
    assinatura = _assinatura(func)
    if assinatura is None:
        return problemas
    nomes = list(assinatura.parameters)[2:]
    return problemas + _nomes_errados(
        "conversor", nomes, _CONVERSOR, _CONVERSOR_SINONIMOS
    )


def check_collector(app: FetcherApp) -> list[str]:
    """Problemas dos ganchos e do ``sync`` de um ``FetcherApp`` (vazia: nenhum).

    Olha o que o coletor substituiu, por subclasse ou por atribuição na
    instância: se cada gancho aceita a chamada do host e se não há parâmetro
    com nome parecido com um dos que o host só passa a quem os declara. Não
    acessa a rede.
    """
    problemas: list[str] = []
    for nome, (posicionais, nomeados) in _GANCHOS.items():
        gancho = getattr(app, nome)
        if getattr(gancho, "__func__", gancho) is getattr(FetcherApp, nome):
            continue
        problemas += _chamada(nome, gancho, posicionais, nomeados)
        assinatura = _assinatura(gancho)
        if nome == "_download_file" and assinatura is not None:
            problemas += _nomes_errados(
                nome, assinatura.parameters, _ARQUIVO, _ARQUIVO_SINONIMOS
            )
    problemas += _chamada("path_builder", app.path_builder, 3, ())

    comandos = {
        comando.name or comando.callback.__name__.replace("_", "-")
        for comando in app.app.registered_commands
        if comando.callback is not None
    }
    sync = app._sync_command() if "pipeline" in comandos else None
    if sync is not None:
        parametros = [p.name for p in sync.params if p.name]
        if "output" not in parametros:
            problemas.append("sync: sem o parâmetro 'output', o pipeline recusa rodar")
        problemas += _nomes_errados("sync", parametros, _SYNC, _SYNC_SINONIMOS)
    return problemas


class ProtocolTests:
    """Testes-padrão do contrato com o host. Herde e declare ``package``.

    O nome não começa por ``Test`` de propósito: o pytest só coleta a subclasse.
    """

    #: Pacote Python do coletor (``"exemplo_fetcher"``).
    package: ClassVar[str]
    #: Nome do ``FetcherApp`` em ``<package>.plugin``.
    fetcher_attr: ClassVar[str] = "fetcher"
    #: Nome do conversor em ``<package>.plugin``; ``None`` se não há.
    converter_attr: ClassVar[str | None] = "convert"
    #: Campos próprios da entrada que parecem campos do host, mas não são.
    extra_keys: ClassVar[Collection[str]] = ()

    def entries(self) -> Iterable[Mapping[str, Any]]:
        """Entradas de catálogo a conferir (sem rede). Nenhuma por padrão."""
        return ()

    def _plugin(self) -> Any:
        return importlib.import_module(f"{self.package}.plugin")

    def test_protocolo_ganchos(self) -> None:
        problemas = check_collector(getattr(self._plugin(), self.fetcher_attr))
        assert not problemas, "\n".join(problemas)

    def test_protocolo_conversor(self) -> None:
        if self.converter_attr is None:
            return
        problemas = check_converter(getattr(self._plugin(), self.converter_attr))
        assert not problemas, "\n".join(problemas)

    def test_protocolo_catalogo(self) -> None:
        problemas = check_catalog(self.entries(), extra_keys=self.extra_keys)
        assert not problemas, "\n".join(problemas)

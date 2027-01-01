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
    "Problem",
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

# Como o host chama cada gancho: (quantos posicionais, nomeados que vão sempre,
# nomeados que só vão às vezes).
_GANCHOS: dict[str, tuple[int, tuple[str, ...], tuple[str, ...]]] = {
    "check_datasets": (2, (), ("workers",)),
    "check_entry": (2, (), ()),
    "download_datasets": (2, (), ("workers", "force")),
    "download_entry": (2, (), ("progress", "force")),
    "download_skip_reason": (2, (), ()),
    "entry_from_plan": (1, (), ()),
    "_download_file": (2, (), ("progress", "force")),
    "_entry_output": (4, (), ()),
    "_run_sync": (
        1,
        ("groups", "output", "dry_run", "workers", "from_plan", "force"),
        (),
    ),
    "_safe_head_date": (1, (), ()),
}
# Atributos do app (e não métodos da classe) que o host também chama.
_ATRIBUTOS = ("list_datasets", "path_builder")
# Quão parecido um nome do coletor precisa ser para ser tomado por um gancho.
_SEMELHANCA_GANCHO = 0.9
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


class Problem(str):
    """A mensagem de um problema, com a ``key`` que o identifica.

    A chave (``sync.threads``, ``conversor.datasets``, ``download_entry.force``) é
    o que se declara em :attr:`ProtocolTests.known_deviations`.
    """

    key: str

    def __new__(cls, key: str, message: str) -> Problem:
        problem = super().__new__(cls, message)
        problem.key = key
        return problem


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
    problemas: dict[str, tuple[str, str]] = {}  # mensagem -> (chave, 1.º id)
    for entrada in entries:
        eid = str(entrada.get("id", "?"))
        for campo in _OBRIGATORIOS:
            if not entrada.get(campo):
                problemas.setdefault(
                    f"entrada sem o campo obrigatório {campo!r}",
                    (f"catalogo.{campo}", eid),
                )
        for campo, valor in entrada.items():
            tipos = _TIPOS.get(campo)
            if tipos and valor is not None:
                inteiro_falso = tipos == (int,) and isinstance(valor, bool)
                if inteiro_falso or not isinstance(valor, tipos):
                    problemas.setdefault(
                        f"campo {campo!r} com tipo {type(valor).__name__}",
                        (f"catalogo.{campo}", eid),
                    )
            if campo in extra_keys:
                continue
            certo = _parecido(campo, _CAMPOS, _CAMPOS_SINONIMOS)
            if certo and certo not in entrada:
                problemas.setdefault(
                    f"campo {campo!r} não é lido pelo host; seria {certo!r}?",
                    (f"catalogo.{campo}", eid),
                )
    return [
        Problem(chave, f"{mensagem} (ex.: {eid})")
        for mensagem, (chave, eid) in problemas.items()
    ]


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
                Problem(
                    f"{onde}.{nome}",
                    f"{onde}: o host não passa {nome!r}; o nome seria {certo!r}?",
                )
            )
    return problemas


def _chamada(
    onde: str,
    func: Callable[..., Any],
    posicionais: int,
    sempre: Iterable[str] = (),
    as_vezes: Iterable[str] = (),
) -> list[str]:
    """``func`` aceita a chamada que o host faz?"""
    assinatura = _assinatura(func)
    if assinatura is None:
        return []
    problemas = []
    fixos = dict.fromkeys(sempre)
    for extra in [(), *((nome,) for nome in as_vezes)]:
        try:
            assinatura.bind(*[None] * posicionais, **fixos, **dict.fromkeys(extra))
        except TypeError as exc:
            detalhe = f" com {extra[0]}=" if extra else ""
            mensagem = f"{onde}: não aceita a chamada do host{detalhe}: {exc}"
            chave = ".".join((onde, *extra))
            problemas.append(Problem(chave, mensagem))
            if not extra:
                break
    return problemas


def _gancho_parecido(nome: str, ganchos: list[str]) -> str | None:
    """O gancho que ``nome`` provavelmente queria ser, se algum."""

    def normal(texto: str) -> str:
        return texto.replace("_", "").lower().replace("entries", "entry")

    for gancho in ganchos:
        if normal(nome) == normal(gancho):
            return gancho
    achado = difflib.get_close_matches(nome, ganchos, 1, _SEMELHANCA_GANCHO)
    return achado[0] if achado else None


def _nomes_quase_certos(app: FetcherApp) -> list[str]:
    """Métodos do coletor com nome quase igual ao de um gancho (nunca chamados)."""
    proprios: set[str] = set()
    for classe in type(app).__mro__:
        if classe is FetcherApp:
            break
        proprios.update(n for n, v in vars(classe).items() if _e_funcao(v))
    proprios.update(n for n, v in vars(app).items() if callable(v))
    ganchos = sorted({*_GANCHOS, *_ATRIBUTOS})
    problemas = []
    for nome in sorted(proprios):
        if nome.startswith("__") or nome in ganchos or hasattr(FetcherApp, nome):
            continue
        certo = _gancho_parecido(nome, ganchos)
        if certo:
            mensagem = f"{nome!r}: o host não chama esse nome; seria {certo!r}?"
            problemas.append(Problem(nome, mensagem))
    return problemas


def _e_funcao(valor: object) -> bool:
    return inspect.isfunction(valor) or isinstance(valor, staticmethod | classmethod)


def check_converter(func: Callable[..., Any]) -> list[str]:
    """Problemas da assinatura de um conversor (lista vazia: nenhum)."""
    problemas = _chamada("conversor", func, 2)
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
    problemas = _nomes_quase_certos(app)
    for nome, (posicionais, sempre, as_vezes) in _GANCHOS.items():
        gancho = getattr(app, nome)
        if getattr(gancho, "__func__", gancho) is getattr(FetcherApp, nome):
            continue
        problemas += _chamada(nome, gancho, posicionais, sempre, as_vezes)
        assinatura = _assinatura(gancho)
        if nome == "_download_file" and assinatura is not None:
            problemas += _nomes_errados(
                nome, assinatura.parameters, _ARQUIVO, _ARQUIVO_SINONIMOS
            )
    problemas += _chamada("list_datasets", app.list_datasets, 1)
    problemas += _chamada("path_builder", app.path_builder, 3)

    comandos = {
        comando.name or comando.callback.__name__.replace("_", "-")
        for comando in app.app.registered_commands
        if comando.callback is not None
    }
    sync = app._sync_command() if "pipeline" in comandos else None
    if sync is not None:
        parametros = [p.name for p in sync.params if p.name]
        if "output" not in parametros:
            mensagem = "sync: sem o parâmetro 'output', o pipeline recusa rodar"
            problemas.append(Problem("sync.output", mensagem))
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
    #: Desvios conhecidos: ``{chave do problema: motivo}``. Só esses deixam de
    #: reprovar; um que não existe mais, ou sem motivo, reprova.
    known_deviations: ClassVar[Mapping[str, str]] = {}

    def entries(self) -> Iterable[Mapping[str, Any]]:
        """Entradas de catálogo a conferir (sem rede). Nenhuma por padrão."""
        return ()

    def _plugin(self) -> Any:
        return importlib.import_module(f"{self.package}.plugin")

    def _ganchos(self) -> list[str]:
        return check_collector(getattr(self._plugin(), self.fetcher_attr))

    def _conversor(self) -> list[str]:
        if self.converter_attr is None:
            return []
        conversor = getattr(self._plugin(), self.converter_attr, None)
        assert conversor is not None, (
            f"o plugin não tem {self.converter_attr!r}; se o coletor não converte, "
            "declare converter_attr = None"
        )
        return check_converter(conversor)

    def _catalogo(self) -> list[str]:
        return check_catalog(self.entries(), extra_keys=self.extra_keys)

    def _reprova(self, problemas: list[str]) -> None:
        # Sem chave (um ``str`` comum), não há desvio que o cubra: reprova.
        chaves = [(p, getattr(p, "key", None)) for p in problemas]
        novos = [
            f"{p} [chave: {chave}]"
            for p, chave in chaves
            if chave not in self.known_deviations
        ]
        assert not novos, "\n".join(novos)

    def test_protocolo_ganchos(self) -> None:
        self._reprova(self._ganchos())

    def test_protocolo_conversor(self) -> None:
        self._reprova(self._conversor())

    def test_protocolo_catalogo(self) -> None:
        self._reprova(self._catalogo())

    def test_protocolo_desvios(self) -> None:
        sem_motivo = [k for k, v in self.known_deviations.items() if not v.strip()]
        assert not sem_motivo, f"desvio declarado sem motivo: {sem_motivo}"
        achados = {
            p.key
            for p in [*self._ganchos(), *self._conversor(), *self._catalogo()]
            if isinstance(p, Problem)
        }
        sobra = sorted(set(self.known_deviations) - achados)
        assert not sobra, f"desvio declarado que não existe mais: {sobra}"

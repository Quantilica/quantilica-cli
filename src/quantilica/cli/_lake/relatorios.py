"""Relatórios de ``lake audit`` (domínios) e ``lake propor-contrato``."""

from __future__ import annotations

from pathlib import Path
from typing import Any


def _auditar_dominios(
    lake: Path, sources: list[str] | None, caminhos: list[Path]
) -> tuple[list[Any], list[str]]:
    """Confere os domínios declarados nos contratos; devolve (achados, avisos).

    Contratos: os do pacote do conversor de cada fonte (entry point
    ``quantilica.lake``) e os de ``caminhos``. Um contrato é conferido na fonte que
    tem o dataset dele no lake; o domínio é procurado na mesma fonte.
    """
    from quantilica.cli import lake_dominios as dom

    fontes = sources or sorted(
        d.name
        for d in lake.iterdir()
        if d.is_dir() and not d.name.startswith((".", "_"))
    )
    pares: list[tuple[str, str]] = []  # (fonte ou "", texto do contrato)
    avisos: list[str] = []
    for fonte in fontes:
        try:
            from quantilica.core.lake import load_lake_converter

            conversor = load_lake_converter(fonte)
        except Exception:
            conversor = None
        if conversor is None:
            continue
        for _nome, caminho in dom.contratos_do_conversor(conversor):
            pares.append((fonte, caminho.read_text(encoding="utf-8")))
    for caminho in caminhos:
        achados_arquivos = dom.contratos_em(caminho)
        if not achados_arquivos:
            avisos.append(f"--contratos {caminho}: nenhum *.columns.toml encontrado")
        pares.extend(("", c.read_text(encoding="utf-8")) for c in achados_arquivos)
    if not pares:
        avisos.append(
            "dominios: nenhum contrato de colunas encontrado (informe --contratos "
            "ou instale o fetcher da fonte); nada conferido"
        )
        return [], avisos

    achados: list[Any] = []
    vistos: set[tuple[str, str, str, str, str]] = set()
    conferidos = 0
    for fonte_do_par, texto in pares:
        try:
            dataset_id, refs = dom.referencias_do_contrato(texto)
        except ValueError as exc:
            avisos.append(f"dominios: contrato ilegível ({exc})")
            continue
        if dataset_id is None or not refs:
            continue
        candidatas = [fonte_do_par] if fonte_do_par else fontes
        for fonte in candidatas:
            if not (lake / fonte / dataset_id).is_dir():
                continue
            conferidos += 1
            for a in dom.conferir_referencias(lake, fonte, refs):
                chave = (a.fonte, a.dataset, a.coluna, a.chave, a.ref)
                if chave not in vistos:
                    vistos.add(chave)
                    achados.append(a)
    avisos.append(f"dominios: {conferidos} dataset(s) com domínio declarado conferidos")
    return achados, avisos


def _texto_com_dominios(
    report: Any, achados: list[Any], avisos: list[str], ok: bool
) -> str:
    """Texto do motor mais o bloco de domínios (o status final inclui o dele)."""
    texto = report.to_text()
    if not ok and report.ok:
        texto = texto.replace(": APROVADO", f": REPROVADO ({len(achados)} achados)", 1)
    linhas = [f"  aviso: {a}" for a in avisos]
    if achados:
        from quantilica.cli.lake_dominios import CATEGORIA_AUDITORIA

        linhas.append(
            f"  {CATEGORIA_AUDITORIA}: {len(achados)}  "
            "(domínio declarado no contrato que não existe no lake)"
        )
        linhas += [f"    {a.fonte}/{a.dataset}: {a.mensagem}" for a in achados]
    return texto + "\n" + "\n".join(linhas)


def _json_com_dominios(
    report: Any, achados: list[Any], avisos: list[str], ok: bool
) -> str:
    import json

    from quantilica.cli.lake_dominios import CATEGORIA_AUDITORIA

    corpo = report.to_dict()
    corpo["ok"] = ok
    corpo["findings"] = [*corpo["findings"], *(a.to_dict() for a in achados)]
    if achados:
        corpo["findings_by_category"][CATEGORIA_AUDITORIA] = len(achados)
    corpo["notes"] = [*corpo["notes"], *avisos]
    corpo["checks"]["dominios"] = "ok" if not achados else "reprovado"
    return json.dumps(corpo, indent=2, ensure_ascii=False)


def _resumo_propostas(propostas: list[Any]) -> str:
    """Tabela de texto: uma linha por dataset."""
    cabecalho = ("dataset", "colunas", "tipadas", "renomear", "revisar")
    linhas = [
        (
            p.dataset_id,
            str(len(p.colunas)),
            f"{p.pct_tipadas:.0f}%",
            str(len(p.renomeacoes)),
            str(p.a_revisar),
        )
        for p in propostas
    ]
    larguras = [
        max(len(cabecalho[i]), *(len(linha[i]) for linha in linhas))
        for i in range(len(cabecalho))
    ]

    def formatar(linha: tuple[str, ...]) -> str:
        celulas = [linha[0].ljust(larguras[0])] + [
            linha[i].rjust(larguras[i]) for i in range(1, len(linha))
        ]
        return "  ".join(celulas).rstrip()

    saida = [formatar(cabecalho), formatar(tuple("-" * w for w in larguras))]
    saida += [formatar(linha) for linha in linhas]
    return "\n".join(saida)


# ``__module__`` continua o do módulo de onde vieram.
for _objeto in (
    _auditar_dominios,
    _texto_com_dominios,
    _json_com_dominios,
    _resumo_propostas,
):
    _objeto.__module__ = "quantilica.cli.lake"
del _objeto

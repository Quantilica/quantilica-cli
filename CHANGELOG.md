# Changelog

Todas as mudanças notáveis deste projeto serão documentadas neste arquivo.

O formato segue [Keep a Changelog](https://keepachangelog.com/pt-BR/1.1.0/),
e este projeto adere ao [Semantic Versioning](https://semver.org/lang/pt-BR/).

## [0.41.1] - 2027-01-01

### Alterado

- Partes internas de `quantilica.cli.lake`, `lake_contrato` e `lake_dominios` foram para o pacote privado `quantilica.cli._lake`. Comandos, saídas e nomes importáveis desses três módulos continuam os mesmos.
- Um monkeypatch nesses módulos pode perder efeito, no todo ou em parte, para os nomes que foram para `_lake`: o código movido os lê de lá. É o caso de `err_console` (os avisos do `lake select` e do `build` e o andamento deixam de seguir a troca), de `TOLERANCIA`, de `SENTINELAS_SUSPEITAS` e das funções auxiliares. Vale também para os módulos e nomes importados: trocar `lake_contrato.date` ou `lake.logging`, por exemplo, não alcança mais o código movido.

## [0.41.0] - 2027-01-01

### Adicionado

- `quantilica.cli.protocol`: `CatalogEntry` (a entrada de catálogo como o host a lê), `Converter` e `Collector`.
- `quantilica.cli.testing`: conferência do contrato para os testes do coletor (`ProtocolTests`, `check_catalog`, `check_collector`, `check_converter`). Acusa campo, parâmetro ou gancho com nome parecido com um do host, que hoje some sem erro, e gancho com assinatura que o host não consegue chamar. Um desvio conhecido se declara em `ProtocolTests.known_deviations`, com o motivo. O host não mudou o que aceita.

### Alterado

- O código de `quantilica.cli.sdk` foi dividido em módulos por assunto (pacote interno `quantilica.cli._sdk`). `FetcherApp` e a API do SDK continuam sendo importados de `quantilica.cli.sdk`.
- Trocar um nome por monkeypatch em `quantilica.cli.sdk` só tem efeito para `HttpClient`, `_PROBE_BACKOFF_S` e os que o `FetcherApp.__init__` usa (`default_client`, `default_path_builder`, `derive_fetcher_info`). Os demais nomes passam a ser lidos de dentro de `quantilica.cli._sdk`, que é privado.
- Deixam de existir em `quantilica.cli.sdk` nomes que ele só importava: `httpx2` e o Rich; do core, `FetchError`, `HttpStatusError`, `FreshnessPolicy`, `ProgressCallback`, `DEFAULT_RETRY_EXCEPTIONS`, `StampedDataRepository` e funções de caminho e manifesto; do cli, `SummaryRecorder`, `SUMMARY_SCHEMA_VERSION`, `ProgressPool`, `graceful_executor`, as barras de progresso, `setup_rich_logging` e o que vinha de `vigente`; e módulos da biblioteca padrão. Importe-os da origem.

### Corrigido

- `download_datasets` paralelo: `self.client` era trocado no objeto compartilhado pelas threads, e uma podia ler o cliente de outra. Cada thread passa a enxergar o seu; fora delas o app mantém o cliente dele. Antes, depois de um Ctrl-C o app também podia ficar com o cliente de uma thread.
- `ui.graceful_executor`: um erro dentro do bloco saía na hora e deixava os downloads pendentes rodando em segundo plano. Agora ele só sai depois que eles terminam.
- Ctrl-C no `sync` e no `check` em paralelo: os downloads pendentes são cancelados. Antes o comando avisava a interrupção, mas eles rodavam até o fim antes de o processo acabar. Vale para quem usa `ui.graceful_executor` e levanta `typer.Exit`.

## [0.40.0] - 2027-01-01

### Adicionado

- **Rótulo por época em `lake rotular`:** lê também o dataset opcional `dominio-epocas` da fonte (`dataset`, `coluna`, `dominio_dataset`, `dominio_tabela`, `tipo_tabela`, `posicao`, `tamanho`, `desde`, `ate`) e escolhe a tabela pelo `ano` (ou `ano`/`mes`) de cada linha; período sem entrada fica sem rótulo. `--data-referencia`/`--data-da-linha` não valem para essas colunas (aviso). `lake audit --dominios` confere também as tabelas de `dominios_por_epoca` dos contratos. Lake sem `dominio-epocas` funciona como antes; um cli anterior ignora o dataset e deixa as colunas por época sem rótulo.
- **`quantilica lake rotular SOURCE DATASET`**: devolve o dataset com os rótulos dos domínios juntados, lendo o dataset `dominio-colunas` da fonte para saber qual tabela de domínio vale para cada coluna codificada. O código fica e o rótulo entra em coluna nova logo depois (`sexo` -> `sexo_rotulo`; agrupamento ou segundo domínio: `<coluna>_<tabela>`). Opções: `--lake`, `-c/--coluna`, `--agrupamentos`, `--data-referencia` (vigência; padrão: a linha sem `data_fim_vigencia`), `-p/--particao CHAVE=VALOR` (vários valores na mesma chave: `ano=1999,2008`), `-n/--limite`, `-o/--saida` (Parquet ou CSV) e `--tudo` (com `--saida`, sem partição nem limite, o comando recusa materializar o dataset inteiro sem ele). Respeita `posicao`/`tamanho` do vínculo; código sem rótulo fica nulo e a contagem por coluna sai em stderr. Usa DuckDB (extra `lake`). Domínio principal é o da coluna `principal` do `dominio-colunas`, qualquer que seja o `tipo_tabela` da tabela (CID e outras hierárquicas são `agrupamento`); `--agrupamentos` inclui os não principais. Tabela hierárquica (uma linha por nível): `<coluna>_rotulo` é o do maior `nivel`, sem duplicar linhas, e `--niveis` acrescenta `<coluna>_rotulo_n<k>`. Com `posicao` sem `tamanho`, vale o comprimento máximo do `codigo` da tabela. `--data-da-linha COLUNA` escolhe a vigência pela data de cada linha. Alvo fora do esquema de domínio, de outra fonte ou com tabela ausente: erro de uso claro. Tabela sem linha vigente (sistema encerrado, como o CIH) usa a última vigência, com aviso. Coluna de data casa com código de período (`2022-08-01` com `202208`). Pede um lake com os datasets `dominio-colunas` e `dominio-<sistema>`.
- **`quantilica lake audit --dominios [--contratos ARQ|PASTA|REPO]`**: confere se cada `dominio` e item de `dominios_agrupamento` dos contratos de colunas aponta para dataset e tabela que existem no lake; o achado `dominio_inexistente` reprova a saída, inclusive quando o dataset existe mas não está no esquema de domínio (`tabela`, `tipo_tabela`, `codigo`, `rotulo`, `nivel`, vigência). Contratos: os do pacote do conversor de cada fonte e os de `--contratos`. Desligado por padrão; lê o TOML direto, sem depender das chaves novas do `quantilica-analytics`.

## [0.39.0] - 2026-12-30

### Adicionado

- **`FetcherApp.stamp_from_response`: o carimbo do nome pelo arquivo baixado, e o bruto que não se sobrescreve.** Atributo de classe, `False` por padrão (com ele desligado nada muda para nenhuma fonte: nomes, número de requisições, manifesto e saída são os de antes). O bruto leva no nome a data de modificação do arquivo na fonte, mas o `sync` a tirava do `Last-Modified` do HEAD feito antes do download (o do plano do `check` ou o dele mesmo): se a fonte regravava o arquivo entre o HEAD e o GET, o conteúdo da edição nova era gravado com o nome da velha e, se o nome já existia, a sobrescrevia, contra a regra de que o bruto é append-only. Ligado na subclasse (`stamp_from_response = True`), `download_entry` passa ao cliente o `target_for_last_modified` do `quantilica-core`, que recalcula o destino pelo `Last-Modified` da resposta do GET com o `path_builder` da própria entrada (a mesma convenção de data: o dia do cabeçalho; quando HEAD e GET concordam o nome é idêntico ao de hoje, inclusive o das URLs de reserva com outra extensão), e a edição nova de um nome já ocupado por outro conteúdo vai ao lado, com carimbo de hora (`@AAAAMMDDTHHMMSS`); com o mesmo conteúdo nada é regravado. Vale para o `sync` direto e para o `sync --from-plan`. `download_datasets`, `download_skip_reason` e o manifesto usam o caminho que o cliente devolve. O `check` passa a reconhecer a edição gravada ao lado, a versão mais alta do dia e a réplica defasada (`skip-up-to-date`, com o `local_path` da edição; motivo `local-newer` quando o HEAD fala de uma edição mais velha que a do disco), para o arquivo já baixado sob o nome certo não ser baixado de novo e uma edição velha não virar laço de downloads. Cliente que não aceita o parâmetro (`FtpClient`, `quantilica-core` anterior) e `_download_file` sobrescrito sem o parâmetro ignoram a opção sem erro. Não cobre a sonda por `Range` do `check` (fonte que recusa HEAD). As regras de nome e de proteção do bruto (versão mais alta do dia, edição velha de réplica defasada, só prova de corrupção autoriza substituir) são as do `quantilica-core` que traz `target_for_last_modified`; o piso sobe quando ele for lançado.
- O `check` avisa no log (WARNING, com os nomes e a data da fonte) quando dá `local-newer`: é o caso em que uma republicação real da fonte com data anterior à da versão mantida, no mesmo dia, não é guardada. O descarte equivalente no download sai como AVISO do `quantilica-core`.
- `_download_file` aceita `target_for_last_modified` e o repassa ao cliente quando ele o aceita; `FetcherApp._entry_output` concentra o nome calculado pelo `path_builder` (com a extensão da URL de reserva), sem mudar o resultado.

### Alterado

- **Piso `quantilica-core>=0.44.0`** (também no extra `docs`): é a primeira versão com `download_with_manifest(target_for_last_modified=...)`.

## [0.38.1] - 2026-12-28

A 0.38.0 não chegou a ser publicada; esta versão a substitui, com as mesmas mudanças e as duas correções abaixo.

### Corrigido

- **Verificação de tipos com um `quantilica-core` anterior ao que traz `quantilica.core.client`**: o import condicional de `default_client` (que tem cópia de reserva) deixa de ser reprovado.
- **Teste do gancho de descoberta no Windows**: o resumo JSON é lido em UTF-8.

## [0.38.0] - 2026-12-28

### Adicionado

- **Gancho de descoberta (`quantilica.cli.discovery`, `FetcherApp.discovery_report`)**: o host passa a fazer a falha de listagem de um fetcher aparecer, em vez de cada fetcher copiar o remendo. O fetcher declara como obter as falhas (`DiscoverySpec`: `failures` por grupo ou `listing`, que devolve entradas e falhas juntas) e o host gera a entrada sentinela do `check`, o erro `descoberta:<grupo>` do `sync` e a tolerância do `check`, sem estado global, sem trocar o callback do comando e sem trocar métodos do app: a ordem em que o fetcher atribui os seus métodos não importa. No `sync` cada falha vira erro do resultado (saída 3 se algo baixou, 1 se nada baixou; no `--dry-run`, 1); no `check`, um item `skip-unavailable`/`listing-error` do plano (o `check` sai 0 e o `sync --from-plan` o conta como erro), ou, com `on_check="abort"`, saída 1 sem gravar plano. `error_for` escolhe o id e a mensagem do erro por falha, `max_causes` limita as causas citadas por grupo, `groups` expande o grupo pedido em canônicos e `tolerate` envolve a listagem do `check`. Cada falha gera uma linha ERROR por comando (logger `quantilica.cli.discovery`, prefixo com o nome do app); o `list` não consulta o gancho. As falhas pendentes são descartadas no início de cada `sync` e `check`, então um comando não acusa a falha de um grupo que outro comando listou no mesmo processo. `FetcherApp.check_entry` devolve o item `listing-error` para a entrada sentinela.

### Alterado

- **`default_client` vem de `quantilica.core.client`** (aceita `min_timeout`) e `quantilica.cli.sdk` o reexporta: o caminho de import antigo segue valendo e a configuração do cliente (cabeçalhos, tentativas, prazo, verificação TLS e as variáveis `QUANTILICA_*`) não mudou. Com um `quantilica-core` que ainda não tem `quantilica.core.client`, o cli usa uma cópia de reserva interna.
- **`quantilica install` e `quantilica uninstall` recusam rodar dentro de uma geração do runner**: quando existe `geracao.json` ao lado do `sys.prefix`, os dois saem com 1 e mandam usar `quantilica runner update`. Fora de uma geração nada muda.
- **Configuração de desenvolvimento do repositório**: o `uv` resolve pelo índice Quantilica antes do PyPI (um homônimo de `quantilica-analytics` no PyPI nunca é escolhido) e o `ruff` passa a limitar a complexidade das funções (o que já passava do limite fica listado e só pode diminuir). Não muda o pacote instalado.

### Descontinuado

- **`quantilica.cli.sources.SOURCES_REGISTRY` emite `DeprecationWarning` ao ser acessado.** É o nome antigo da reserva offline de fontes; não tem substituto público e será removido numa versão futura.

### Removido

- **Desvios para versões do `quantilica-core` e do `quantilica-analytics` anteriores ao piso declarado.** O cli exige `quantilica-core>=0.38.0` (e o extra `lake`, `quantilica-analytics>=0.24.0`); essas versões já trazem `quantilica.core.lake`, a tabela e a legenda de variáveis de `quantilica.core.docs`, `HttpClient.share_host_state` e os parâmetros `max_resumes`, `jitter` e `http2` do `HttpClient`, e o `lake build`/`lake audit` do analytics aceita `if_converter_older`, `checks_de_colunas` e `cast_nulls_max_frac`. Saem os `hasattr`/`getattr` e os `except ImportError` que protegiam o cli de um core ou analytics mais antigo, junto com o aviso "quantilica-core sem share_host_state" e as mensagens "pede uma versão mais nova". Nada muda para quem está no piso ou acima.
- **Três auxiliares privados sem chamador** (`_current_data_files`, `_ano_so_digitos`, `_two_digits`). Não eram API.

## [0.37.1] - 2026-12-23

### Alterado

- **Plugins carregados sob demanda**: `quantilica --version`, `quantilica <fonte> ...` e `quantilica <comando> ...` importam só o plugin invocado (a fonte é achada pelo id canônico ou pelo nome do entry point, sem `ep.load()`); a ajuda de topo e os apelidos de fonte seguem carregando todos os plugins, como antes. `--version` cai de ~5 s para menos de 1 s. Um plugin que falha ao importar continua sendo avisado e não impede os outros.

### Corrigido

- O pyright deixa de acusar os imports opcionais de `quantilica.analytics` no módulo do contrato do lake (só anotações de tipo, sem mudança de comportamento).

## [0.37.0] - 2026-12-22

### Alterado

- Pisos de `quantilica-core` sobem para `>=0.38.0` (inclui o extra `docs`) e de `quantilica-analytics` (extra `lake`) para `>=0.24.0`.

### Adicionado

- **`quantilica docs variaveis --legenda`** (opt-in): além da tabela, escreve logo abaixo do título da seção `Variáveis` um texto curto derivado do contrato de colunas (`gerar_legenda_variaveis` do `quantilica-core`) que explica as colunas: nome no lake e na fonte, tipo declarado, nulos e sentinelas, unidade e período. O texto fica entre marcadores `<!-- gerado:legenda-variaveis -->`; a introdução escrita à mão não é tocada, o comando é idempotente e, sem `--legenda`, um bloco já existente fica como está. Com `--check`, `--legenda` também acusa a página sem a legenda. Exige um `quantilica-core` com `gerar_legenda_variaveis`.
- **`quantilica docs variaveis REPO [--dataset ID] [--check]`**: regenera a tabela `Variáveis` de `docs/datasets/<id>.md` a partir do contrato de colunas do dataset (`src/<pacote>/contratos/<id>.columns.toml`), com o período de cada coluna lido do `<id>.schema.json` ao lado; o resto da página fica como está. `--dataset` (repetível) limita os datasets. Com `--check` nada é gravado e a saída é 1 se alguma tabela difere do contrato. Exige um `quantilica-core` que traga `gerar_tabela_variaveis`.
- **`quantilica docs check`** passa a conferir, nos datasets que têm contrato de colunas, as colunas do contrato contra o `<id>.schema.json`, a coluna `Tipo` do dicionário contra o tipo do esquema e a descrição de cada coluna; o resumo informa quantos datasets têm contrato. Sem contrato, a verificação é a de antes.
- **`quantilica lake propor-contrato SOURCE`**: rascunha o contrato de colunas de cada dataset de uma fonte, só lendo o lake. Para cada dataset lê o rodapé e uma amostra (`--amostra`, padrão 50000 linhas; `--maior-arquivo-mb`, padrão 256, nunca carrega inteiro um arquivo maior) do Parquet mais recente e grava `<dataset>.columns.toml` (contrato com `contract_version = 2`) e `<dataset>.renomeacoes.json` (`{"dataset_id", "fonte", "renomeacoes": [{"de", "para"}]}`, só as colunas que mudam de nome), mais um resumo no terminal (colunas, percentual já tipado, nomes a mudar, colunas a revisar). Nome pelo glossário (casamento exato e único) ou normalizado; tipo preservado quando o Parquet já é tipado e inferido da amostra quando é texto (datas `dmy`/`ymd`/`aaaamm`/`mmm-aaaa`, instantes, flags, inteiros fora de nomes de código, decimais com vírgula ou ponto, `decimal(p,s)` para valores com casas fixas); sentinelas frequentes são declaradas. Cada decisão leva o motivo num comentário e a dúvida em `# REVISAR`; o rascunho é verificado com `DataContract.check_definition()`. `--lake` aceita `QUANTILICA_LAKE_DIR`; `--out` dentro do lake é recusado. Exige o extra `lake` com um `quantilica-analytics` que traga o contrato tipado.
- **`lake audit --colunas/--no-colunas`** (padrão desligado) e **`--cast-nulls-max-frac`** (padrão 0,001): repassam ao motor as checagens de colunas (nome fora do padrão, tipo proibido, tipo instável entre arquivos, divergência do contrato e `quantilica.cast_nulls` acima do limite). As categorias novas aparecem no resumo e no JSON como as demais; `schema_version_ausente` é informativa e não reprova a saída. Com um `quantilica-analytics` sem as checagens, `--colunas` avisa que pede uma versão mais nova.

## [0.36.0] - 2026-12-15

### Alterado

- **`check` respeita a `freshness_policy` do app** (`FetcherApp.check_entry`). Sem política, em `HEAD_OR_MANIFEST` e em `REMOTE_ONLY` o veredito é o de sempre (o `REMOTE_ONLY` segue sondando: o planejador de ingestão precisa do tamanho remoto e o 404 da fonte tem de aparecer no plano). Em `HEAD_FALLBACK_GET`: (1) o HEAD recusado com 400 ou 501, além de 403 e 405, passa ao probe `Range: bytes=0-0`; (2) o HEAD `200` sem nenhum validador (sem `ETag`, sem `Last-Modified` e sem `Content-Length` positivo) também passa ao probe, com uma tentativa só e no cliente de sondagem; (3) o probe compara o tamanho com a versão local vigente, achada pelo nome sem o carimbo `@data` (antes só valia o nome com a data do servidor ou a de hoje, então `size-match-range-probe` não acontecia com arquivo carimbado), mas só a aceita como atual se ela cobre o que a resposta diz da fonte: com `Last-Modified`, o carimbo do nome (sem carimbo, a data do mtime) tem de ser igual ou mais novo que a data dele; com `ETag`, se o sidecar da versão guarda o `ETag` de origem (`source_meta.etag`), ele tem de ser igual (sem o dado no sidecar o `ETag` não decide). Se não cobre, compara com o nome do `sync` (o do `Last-Modified`), como sem política, e a republicação aparece como `download`; (4) o probe sem tamanho, mas com `ETag` ou `Last-Modified`, devolve esses validadores no veredito (`download`, `range-probe`) em vez de descartá-los; (5) se nem o probe traz validador, o veredito é `download` com `no-validators`. `local_path` segue sendo o que o `sync` gravaria.
- **`CheckPlanItem` ganha dois campos opcionais**, gravados no plano só quando existem (planos antigos continuam válidos): `policy` (a política declarada, informativa) e `current_local_path` (a versão local vigente, informativa, nos vereditos do `HEAD_FALLBACK_GET` que a procuram). Nenhum consumidor decide por eles.
- A versão local vigente é achada comparando o nome sem o carimbo `@AAAAMMDD[THHMMSS]`, extensões inclusive: serve a qualquer extensão (`.pdf`, `.ods`) e não confunde `.csv.gz` com `.csv.zip`.

### Corrigido

- A reserva offline do `quantilica health` (usada sem registro público e sem cache) sonda o `comex` no host atual da fonte e o `inmet` em um endpoint que responde: o host antigo do comex saiu do ar e `/estacoes` do inmet devolve 404.

## [0.35.0] - 2026-12-13

### Adicionado

- **`remote_size` da entrada vai ao cliente HTTP como `expected_size`.** O `download_entry` repassa ao `download_with_manifest` o tamanho em bytes que o catálogo declara na entrada (`entry["remote_size"]`), para que um download truncado seja detectado e refeito: sem `Content-Length`, o cliente do core (0.34 ou mais novo) recusa o download menor que esse tamanho e baixa de novo o arquivo local menor que ele (o maior nunca é tido por defasado, pois o catálogo pode estar desatualizado); o `check` aplica o mesmo critério ao julgar o arquivo local, então um arquivo truncado deixa de aparecer como `skip-up-to-date` no plano; quando o servidor declara o próprio tamanho, ele vale mais. Só vale um inteiro positivo (ou o texto de um), só na URL principal da entrada (não nas `fallback_urls`) e só se o cliente e o `_download_file` aceitam o parâmetro (o `FtpClient` não aceita); sem tamanho, nada muda. `_download_file` ganha o parâmetro opcional `expected_size`.

### Alterado

- **Piso de `quantilica-core` sobe para `>=0.34.0`** (também no extra `docs`), versão que traz o `expected_size`.

## [0.34.1] - 2026-12-12

### Corrigido

- **Piso de `quantilica-analytics` no extra `lake`.** Sobe de `>=0.18.0` para `>=0.18.2`, que declara `polars>=1.30.0` e `duckdb>=2.0.0`; com os pisos da 0.18.0 o extra instalava versões em que a gravação do Parquet e a suíte falham.
- **Pisos das dependências por versão do Python.** `pyarrow>=15.0.0` não tem roda para o Python 3.13 (a primeira é a 18.0.0; para o 3.14, a 22.0.0) e `pyyaml>=6.0` não tem roda para o 3.12 (6.0.1; 6.0.2 para o 3.13 e 6.0.3 para o 3.14): em instalação no piso o `uv` tentava compilar e falhava. O extra `lake` e o grupo `dev` passam a declarar o piso de cada Python com marcadores de ambiente.
- **Pisos que a suíte não suportava.** `typer>=0.15.0` sobe para `>=0.16.0`: as versões 0.15.0 a 0.15.3 quebram com o Click 8.2 ou mais novo (`make_metavar() missing ... 'ctx'`) e a 0.15.4 limita o Click a menos de 8.2. `quantilica-core>=0.25.0` sobe para `>=0.29.0` (também no extra `docs`): o repasse da data de origem ao sidecar usa o que o core só traz a partir dessa versão (`read_sidecar_source_meta`, `source_modified` e `modified_source`). `polars>=1.0` no grupo `dev` sobe para `>=1.30.0` (a gravação de Parquet com `metadata=` que os testes do lake exercitam só existe a partir daí). A suíte (572 testes) passa nos pisos em 3.12, 3.13 e 3.14. O workflow de testes ganha o job do piso (`piso: informative`).
- **`quantilica manifests status`: cadências `weekdays` e `irregular`.** `weekdays` (coleta a cada dia útil) passa a contar a idade em dias úteis, com a mesma tolerância de `daily` (1,5): uma coleta de sexta vista no fim de semana ou na segunda não é atraso; só a partir da segunda falta útil. `irregular` (sem periodicidade fixa) nunca fica "atrasado" e mostra o mesmo traço da cadência ausente. Um teste garante que todo valor de `CADENCIAS` do registro do core é conhecido pelo comando.

## [0.34.0] - 2026-12-06

### Adicionado

- **Metadados da origem no sidecar (`FetcherApp`).** O `sync` repassa ao `download_with_manifest` o que já sabe da origem do arquivo, só como metadado do sidecar (nada muda no frescor): `entry["source_modified"]` com `entry["modified_source"]` (data do catálogo e sua procedência; `"catalogo"` se ausente), `entry["remote_modified"]` (data da listagem; procedência `"list"` com um `FtpClient` e `"catalogo"` nos demais, se a entrada não declara uma) e a data do HEAD do plano do `check`, com `modified_source="header"`, que vence a da entrada. O `Last-Modified` ou o `MDTM` do servidor continua valendo mais. A data do plano só vale `"header"` quando o item do plano diz que veio da sonda genérica: `CheckPlanItem` ganha `remote_last_modified_source` (`"header"` ou `None`; planos antigos e `check_entry` próprios ficam `None` e a data não é repassada). Uma procedência sem data só é repassada se for `"coleta"`. `remote_size` e a dica de frescor do `FtpClient` (`remote_size`/`remote_modified`) não são repassados, porque a data do `LIST` não iguala o `MDTM` gravado. Só é repassado o que o cliente aceita, então um core mais antigo segue funcionando.
- **`default_modified_source`** (parâmetro do `FetcherApp` ou atributo de classe): procedência da data de origem quando não há data nenhuma, por exemplo `"coleta"` para a fonte que não informa nada. `_download_file` ganha os parâmetros opcionais `source_modified` e `modified_source`.

## [0.33.0] - 2026-12-05

### Adicionado

- **Gancho `FetcherApp.download_skip_reason(entry, path)`.** Um plugin pode declarar que o download de uma entrada foi descartado de propósito (por exemplo, geração anterior à vigente); o `sync` registra a entrada como pulada, com o motivo, em `skipped_items`, e não a conta como baixada nem como falha. Sem o gancho, nada muda.

### Corrigido

- **`sync`: o HEAD de frescor que falha na conexão não derruba mais o download.** Com `probe_fail_fast_on_connect`, a falha de conexão do HEAD (2 tentativas curtas) abortava o arquivo sem tentar o GET, que tem mais tentativas, tempo maior e retomada. Agora o HEAD sem resposta vale como data desconhecida e o download decide. O `check` continua falhando rápido. No `sync`, a mensagem de uma queda de conexão passa a vir do download, e não mais de "fonte inacessível".

## [0.32.0] - 2026-12-04

### Adicionado

- **`convert --if-converter-older`** (comando padrão de `FetcherApp.command_convert`) e **`lake build --if-converter-older`**: reconvertem só o que foi gravado por uma revisão anterior do conversor, sem reconstruir tudo. O conversor declara a revisão (`LakeWriter(converter_revision=N)` do `quantilica-analytics`); sem revisão declarada a opção não muda nada, e sem a opção o comportamento é o de antes. No `convert`, a opção chega à função como `if_converter_older=True` quando a assinatura a aceita e, senão, pela variável `QUANTILICA_IF_CONVERTER_OLDER` durante a chamada (restaurada depois). No `lake build`, exige um `quantilica-analytics` que aceite `if_converter_older` e falha com mensagem clara se o instalado não aceita.

## [0.31.0] - 2026-12-01

### Adicionado

- **`probe_use_range` no `FetcherApp`.** Parâmetro opcional (padrão `True`, sem mudança de comportamento). Com `probe_use_range=False`, o GET que substitui um HEAD recusado no `check` não envia `Range: bytes=0-0`: serve a fontes cujo `Last-Modified` muda quando a resposta é parcial. Segue pedindo `Accept-Encoding: identity`.
- **Reuso das datas do plano no `sync --from-plan`.** O `Last-Modified` já verificado pelo `check` e gravado no plano é aproveitado pelo `sync`, que não repete o HEAD de frescor por arquivo. A política `REMOTE_ONLY` continua consultando a fonte.

### Alterado

- **Um cliente HTTP por thread no `check`.** As sondas de frescor do `check` reaproveitam a conexão (pooling por thread, com a mesma configuração e o estado de host do cliente do app) e os clientes são fechados ao fim da execução, em vez de abrir um cliente por sonda.

## [0.30.2] - 2026-11-28

### Adicionado

- **Orçamento do HEAD de frescor por fetcher.** `FetcherApp` aceita `probe_timeout`, `probe_attempts`, `probe_retry_delay` e `probe_fail_fast_on_connect` (todos opcionais; sem eles nada muda). Valem para todo HEAD de frescor do host, o do `sync` (`_safe_head_date`, via `download_entry`) e o do `check` (`check_entry`, inclusive o GET `Range` que substitui um HEAD recusado), e só para eles: o download mantém o orçamento do cliente. Os três primeiros são tetos, e um valor menor em `QUANTILICA_HTTP_TIMEOUT`, `QUANTILICA_HTTP_ATTEMPTS` ou `QUANTILICA_HTTP_RETRY_DELAY` prevalece. O orçamento é fixado antes de o cliente ser aberto (o `HttpClient` do core monta o httpx no `__enter__`), num cliente próprio do HEAD que não mexe no do app (compartilhado entre as threads).
- **Falha rápida sem conexão.** Com `probe_fail_fast_on_connect=True`, o HEAD que não consegue conectar (`ConnectTimeout`/`ConnectError` na cadeia do erro de repetição do core) quer dizer fonte fora do ar. No `sync` o arquivo falha na hora com `fonte inacessível (...)` (em `errors` do `--summary-json`), sem tentar o download nem um segundo HEAD. No `check` o item sai `download` com motivo `metadata-unavailable: fonte inacessível (...)`, e não `skip-unavailable` (que significa "a fonte não tem o arquivo", não "não consegui perguntar"): o plano segue completo e o `sync --from-plan` seguinte acusa o erro. No `check` o host só é dado como fora do ar com confirmação: uma segunda sonda, que começou depois de registrada a primeira falha e pelo menos o timeout da sonda depois do início da que abriu a suspeita, também não conecta (sondas simultâneas falham juntas num mesmo soluço, e um soluço de DNS de poucos segundos acaba antes do prazo: nenhum dos dois confirma; qualquer resposta do host limpa a suspeita); depois disso, e só naquela execução do `check` (a memória é zerada no início de cada `check_datasets` e de cada `check_entry` avulso), as demais entradas do host falham na hora, sem gastar o orçamento. O `sync` não guarda memória de host: cada arquivo falha por si, e um soluço de rede não derruba os seguintes. A mensagem diz "sem conexão ou falha de TLS" (o `ConnectError` cobre as duas). Falhas do HEAD que não são de conexão continuam sem impedir o download. Com a fonte fora do ar, o `check` gasta duas rodadas do orçamento da sonda (por exemplo, 2 x 30 s cada) por thread, em vez de 5 x 180 s por URL.
- A guarda de host (`HostPolicy`: ritmo e recuo de 429) é criada pelo cliente do app antes da sonda, então o teto de espera da sonda não a alcança.
- Um `Retry-After` do servidor não estica a espera do HEAD de frescor além de `probe_retry_delay` (só no cliente da sonda).

## [0.30.1] - 2026-11-28

### Corrigido

- **`sync --from-plan` conta a falha de descoberta do plano.** Os itens `skip-unavailable` com motivo `listing-error` (o que o `check` grava quando uma parte do catálogo não pôde ser listada) eram ignorados e o `sync` saía 0 sem os arquivos que faltavam. Agora cada um é um erro do `sync` (`errors` do `--summary-json`, com o `id` do item e `<error_class>: <error>` da entrada, ou a URL se não houver texto): sai 3 se algo baixou e 1 se nada baixou; com `--dry-run`, sai 1. Novos `LISTING_ERROR_REASON` e `plan_listing_errors(plan)` em `quantilica.cli.sdk`. O README documenta o contrato (seção para autores de fetcher). Quem tem `sync` próprio e já conta esses itens (`datasus`) não é afetado.

## [0.30.0] - 2026-11-28

### Adicionado

- **Catálogo vazio não é sucesso.** `sync` e `check` saem com 1 e dizem `catálogo vazio para <grupos>` quando `list_datasets` não devolve nenhuma entrada para os grupos pedidos (o motivo vai em `error` do `--summary-json`, que também ganha `empty_groups`). Grupo vazio isolado, com os outros cheios, vira aviso em WARNING e entra em `empty_groups`, sem mudar o código de saída. `sync --from-plan` com um plano sem nenhuma entrada verificada também sai com 1. Um grupo vazio por desenho se declara no construtor, `FetcherApp(..., expected_empty_groups=[...])` (fica fora do aviso e da regra; se todos os grupos pedidos estão declarados, o `sync` sai com 0).
- **Entrada ainda não publicada.** A entrada do catálogo marcada com `pending_publication = True` tem o 404 tolerado: o `sync` a conta como pulada (`skipped`, com `skipped_items: [{"id", "reason": "pending-publication"}]` no `--summary-json` e log em INFO) e o código de saída não muda; o `check` a devolve como `skip-unavailable`, motivo `pending-publication`. Sem a marca nada muda, e outros erros HTTP (403, 5xx) seguem como erro com ou sem ela. Constantes `PENDING_PUBLICATION_KEY` e `PENDING_PUBLICATION_REASON` em `quantilica.cli.sdk`.
- `--summary-json`: campos `empty_groups` e `skipped_items` (a versão do esquema continua 1: só campos novos).

### Corrigido

- README: os exemplos de `sync` usavam argumentos que não existem (`comex sync 2024`, `inmet sync 2020 2021`, `td sync --dataset prices`); o `sync` recebe grupos ou apelidos de grupo (`comex sync trade-exp`, `inmet sync bdmep`, `td sync prices`). A instalação dos fetchers passa a ser `quantilica install <fonte>` (eles não estão no PyPI), e a do extra `lake` indica o índice próprio, de onde vem o `quantilica-analytics`. Entram os comandos que faltavam (`install`, `uninstall`, `doctor`, `health`, `manifests`, `registry`, `docs`).
- `<fetcher> pipeline` chamava o primeiro `sync` registrado, não o que o `typer` resolve pelo nome (o último): um plugin com `sync` próprio (`datasus`, por exemplo) rodava o `sync` padrão, e um com `build_default_commands=False` (`tse`) caía em `TypeError: ... unexpected keyword argument 'groups'`. Agora o `pipeline` usa o `sync` efetivo e repassa só os argumentos que ele declara (`groups` ou o único argumento variádico, `-o/--output`, `--dry-run`, `--workers`, `--verbose`, `--summary-json`). O que o `sync` não aceita e o `pipeline` precisa repassar (`-o/--output`, `--dry-run` pedido, grupos pedidos, opção obrigatória sem padrão) sai com 2 e uma mensagem clara, em vez de `TypeError` ou de baixar de verdade num `--dry-run`; `--workers` e `--verbose` não aceitos são omitidos (`--workers` na linha de comando avisa em stderr).
- `<fetcher> convert` e o passo 2 do `pipeline` saem com 1 e `diretório de entrada do conversor não existe: <caminho>` quando a pasta de entrada não existe, sem chamar o conversor (alguns devolviam resultado vazio e saíam com 0). Pasta existente: sem mudança.
- `command_backfill`: a falha guardada no checkpoint de uma unidade que a lista atual não gera mais (uma unidade de erro de uma listagem que falhou na execução anterior) não prende mais o backfill em saída 1 com `--resume`; só contam as falhas de unidades da lista atual, e as descartadas ficam em INFO.
- Catálogo vazio no `sync`: o `download_datasets` do plugin ainda roda, com a lista vazia (fora do `--dry-run`), e os erros que ele devolver entram no resumo e na tela junto com `catálogo vazio para <grupos>` (que vai em `error`); antes a causa que só o plugin conhece (falha de descoberta de um grupo, por exemplo) sumia. No `check`, o `check_datasets` do plugin roda antes da mensagem de catálogo vazio, e ele pode abortar com a causa dele.
- `sync --from-plan` com plano sem itens, de um catálogo vazio só de grupos declarados em `expected_empty_groups`: o `check` grava `"expected_empty": true` no plano (campo novo de `CheckPlan`, gravado só quando verdadeiro) e o `sync --from-plan` o aceita com saída 0, como o `sync` sem plano. Plano vazio sem a marca segue saindo com 1.
- O 404 tolerado de `pending_publication` olha só a própria exceção e o `__cause__`, não o `__context__`: um tempo esgotado ou 5xx levantado enquanto um 404 era tratado (ou depois de um 404 na URL principal, na URL alternativa) continua erro.

## [0.29.0] - 2026-11-25

### Corrigido

- `<fetcher> convert` e `<fetcher> pipeline` não entregam mais ao conversor todas as versões carimbadas do mesmo arquivo bruto (`nome@AAAAMMDD.ext`). Quando a pasta de entrada tem mais de uma versão de algum arquivo, o conversor recebe uma visão temporária só com a vigente (a escolha de `quantilica.core.lake.select_current`, montada por `materialize_view` com hardlinks ou symlinks), e a visão é removida ao final, também em erro. Ela fica em `QUANTILICA_LAKE_SCRATCH` ou, sem a variável, no diretório temporário do sistema (`TMPDIR`). Sem nenhum arquivo com mais de uma versão, o conversor recebe a pasta original, como antes. A visão nunca copia dados: se o scratch não aceita link a partir do bruto, o comando sai com erro claro, sugerindo apontar `QUANTILICA_LAKE_SCRATCH` para uma pasta do mesmo volume do bruto e fora da pasta do bruto, ou passar a pasta da visão vigente pronta (`quantilica lake select`); scratch dentro da pasta do bruto também sai com esse erro claro (código 1). As pastas de visão começam com ponto (`.quantilica-vigente-*`); as deixadas por um processo morto (o `owner.json` de cada visão guarda o pid e o host) são removidas na próxima montagem, inclusive as do prefixo antigo, sem ponto. Novo módulo `quantilica.cli.vigente` (`vigente_view`, `superseded_versions`, `converter_selects_versions`, que também reconhece a declaração em `functools.partial` e em `__wrapped__`).
- O nome da pasta da visão é o do caminho recebido (`absolute()`), não o do destino de um link simbólico.
- `quantilica lake build --sources ...` não avisa de versões antigas para fonte cujo conversor instalado declara `selects_versions` (o `antt` recebe várias versões de propósito), e `quantilica lake select` não reduz essas fontes à versão vigente: entram na visão com todas as versões (e `--exclude` não vale para elas). Sem o conversor instalado, vale o comportamento geral. (Ajustado abaixo: `--exclude` passou a valer.)
- `quantilica lake select` com fontes de seleção própria (`selects_versions`, como o `antt`) não apaga mais `<visão>/<fonte>` para recriá-la a cada execução: cada pasta de fonte comum passa por `materialize_view` e as de seleção própria são sincronizadas de forma incremental (liga o que falta, mantém o que já está no lugar, remove só o que sumiu do bruto). Sem a janela com a fonte vazia, sem copiar tudo de novo em `--mode copy` e sem inflar `removidos`. Pastas da visão que deixaram de ser fonte do bruto continuam saindo; arquivos soltos na raiz do bruto são avisados em stderr e ficam fora quando há fonte de seleção própria.
- `quantilica lake select --exclude` vale para as fontes de seleção própria (caminho `<fonte>/<arquivo>` ou sha256): excluir a versão mais nova de um recurso (identidade pela URL do manifesto, a mesma regra do ledger) tira também as versões anteriores do mesmo recurso da visão, com aviso em stderr, para o conversor não converter a anterior no lugar.
- A sobreposição entre o scratch e o bruto é conferida explicitamente antes de montar a visão vigente; um `ValueError` de outra origem deixa de ser apresentado como "scratch dentro do bruto".

### Adicionado

- Conversor que escolhe a versão vigente por conta própria (por exemplo, pelo recurso do manifesto em vez do nome do arquivo) declara `selects_versions = True` na função registrada em `command_convert`/`command_pipeline` (ou no objeto do entry point `quantilica.lake`) e recebe a pasta original, sem a visão por nome.
- `quantilica lake build --sources ...` avisa em `stderr` quando uma das fontes tem mais de uma versão do mesmo arquivo (quantidade e exemplos), lembrando que a entrada deveria ser a visão vigente de `quantilica lake select`. Só avisa: o comportamento do build não muda. Sem `--sources` não avisa (evitaria varrer o input inteiro, o lake todo).

## [0.28.0] - 2026-11-24

### Removido

- **Quebra:** comandos de uso interno da equipe saíram do pacote. Deixam de existir `quantilica catalog sync` (o grupo `catalog` inteiro), as opções `--somente-leitura`, `--estado`, `--limpar-marcador`, `--exceptions-from-ledger` e `--exceptions-max-age-hours` do `quantilica lake audit`, a opção `--estado` e a variável `QUANTILICA_LAKE_ESTADO` do `quantilica docs schema`, e os módulos `quantilica.cli.catalog`, `quantilica.cli.lake_estado` e `quantilica.cli.ledger_exceptions`. Quem passar uma dessas opções recebe erro de uso (código 2). O restante de `lake select`, `lake build` e `lake audit` (inclusive `--ledger` e `--exceptions`) e de `docs` continua igual.
- Entradas antigas deste arquivo que descreviam esses comandos foram resumidas.

### Alterado

- Comentários e textos do pacote falam em "agendador" e não em rotinas específicas de uma equipe; os códigos de saída do `sync` não mudam.
- O fallback do diretório do lake (`_default_lake_dir`) deixa de usar `~/data/lake` e passa a usar `$XDG_DATA_HOME/quantilica/lake` (ou `~/.local/share/quantilica/lake`), igual ao `quantilica.core.lake.lake_root()`. `QUANTILICA_LAKE_DIR` e `QUANTILICA_DATA_DIR` continuam tendo precedência.

## [0.27.0] - 2026-11-19

### Adicionado
- `sync --summary-json ARQUIVO` (e `pipeline --summary-json`, que o repassa ao passo de download): grava, ao terminar, um resumo JSON com o que antes só saía na linha de texto `Concluído: X/Y arquivo(s) baixado(s)`. Esquema versão 1: `schema_version`, `tool`/`tool_version`, `fetcher`, `command`, `status` (`success`, `partial`, `interrupted` ou `failed`), `exit_code`, `dry_run`, `started_at`/`finished_at`/`duration_seconds` (UTC), `total`, `succeeded` (o numerador de `Concluído`, inclui o que já estava em dia), `failed`, `downloaded` (transferências de fato), `skipped` (em dia), `bytes_downloaded`, `errors` (até 100 `{id, message}`, com `errors_truncated`) e `error` (motivo de falha que não é de arquivo: plano inválido, grupo desconhecido, exceção inesperada). `downloaded`, `skipped` e `bytes_downloaded` vêm do callback de progresso do cliente e são `null` quando o fetcher substitui `download_datasets`. A gravação é atômica, cria a pasta pai e nunca muda o código de saída: se falhar, avisa em `stderr`. Também grava na falha (grupo ou plano inválido, interrupção, exceção). Novo módulo `quantilica.cli.summary` (`SummaryRecorder`, `DownloadStats`, `write_summary_json`) para os `sync` próprios dos fetchers adotarem o mesmo contrato; `FetcherApp.last_download_stats` expõe os contadores do último `download_datasets`.
- `--summary-json` também grava no timeout: com a opção pedida, o `sync` instala um handler de `SIGTERM` que levanta `SystemExit(143)` (restaura o anterior ao sair), então o arquivo sai com `status` `interrupted` e `exit_code` 143. O `graceful_executor` passou a cancelar as entradas pendentes também nesse caso. Ctrl-C fora do download vira `Exit(130)` explícito, igual ao `exit_code` do arquivo em qualquer versão do typer.
- `pipeline --summary-json` só repassa a opção se o `sync` registrado aceita o parâmetro `summary_json`; senão avisa no `stderr` e segue sem o resumo, e a opção fica oculta na ajuda do `pipeline` (quem sonda a ajuda não tem falso positivo; caso de fetchers com `build_default_commands=False`).
- Ajustes em comandos de uso interno da equipe, removidos do pacote na 0.28.0.

## [0.26.0] - 2026-11-16

### Alterado
- O extra `lake` exige `quantilica-analytics>=0.13.0`.

### Adicionado
- Ajustes em comandos de uso interno da equipe, removidos do pacote na 0.28.0.

### Alterado
- Verificação de tipos com `pyright` (`[tool.pyright]`, modo `basic`) zerada em `src`.

## [0.25.0] - 2026-11-16
### Alterado

- Piso de `quantilica-core` sobe para `>=0.25.0` (`HttpClient.share_host_state` e `max_concurrency` em `stream()`, de que o `download_datasets` depende para compartilhar a política por host entre as threads).

### Corrigido

- `FetcherApp.download_datasets` respeita a política por host do client do app (`HttpClient.host_policies`): os clients das threads passam a compartilhar as políticas e o estado do limitador (`min_interval`, pausa de `429` com `Retry-After`, `max_concurrency`) com o client do app, com `HttpClient.share_host_state`. Antes cada thread criava um client sem política e com limitador próprio, e o host recebia N vezes o ritmo configurado com N `--workers`; o fetcher precisava sobrescrever `download_datasets` para contornar. Sem política por host nada muda (clients independentes, mesmo paralelismo). Com a política, o teto de simultâneas vale também no `GET` do arquivo (`stream` do core), então quem declara só `min_interval` fica, pelo padrão `max_concurrency=4`, com no máximo 4 downloads simultâneos por host.
- Ao fim de `download_datasets` o `self.client` volta sempre ao client do app. Antes, com threads concorrentes, podia ficar um client de thread (já fechado) no lugar dele.


## [0.24.0] - 2026-11-15
### Alterado
- Piso de `quantilica-core` sobe para `>=0.24.0` (granularidades semestral, trimestral e diária do perfil de colunas).
- Ajustes em comandos de uso interno da equipe, removidos do pacote na 0.28.0.

## [0.23.0] - 2026-11-15
### Adicionado
- Ajustes em comandos de uso interno da equipe, removidos do pacote na 0.28.0.

### Alterado
- Piso de `quantilica-core` sobe para `>=0.23.0` (o perfil de colunas usa `quantilica.core.lake_profile`).
- Ajustes em comandos de uso interno da equipe, removidos do pacote na 0.28.0.

### Corrigido
- Ajustes em comandos de uso interno da equipe, removidos do pacote na 0.28.0.
- CI: o pyproject declara o PyPI antes do índice Quantilica (`[[tool.uv.index]]`), e o workflow perde `--index` e `--index-strategy`. Com a estratégia padrão `first-index`, o `uv sync` só consulta o índice para o que não está no PyPI (`quantilica-analytics`) e deixa de receber o 503 intermitente que o GitHub Pages devolve a caminhos inexistentes.

## [0.22.0] - 2026-11-14

### Adicionado

- `quantilica registry export` exporta o registro v2: `module` (do entry point),
  `repo` (de `[project.urls] Repository`/`Source`; ausente, assume
  `https://github.com/Quantilica/<distribuição>` e avisa no stderr), `version`
  e `lake_entry_point`, mais o `sha256` do conteúdo. Os campos da v1 seguem com
  o mesmo nome e formato.
- `registry export --ecossistema registro.toml` junta a camada dos fatos do
  ecossistema (`docs_pasta`, `vitrine`, `ci_integracao`, `json_leve`, `mascote`,
  `health_url`, `historico`), validada por
  `quantilica.core.registry.carrega_registro_ecossistema`.
- `registry export --strict` também falha com distribuição fora da regra
  `<id>-fetcher` que o `historico` não explica e, com `--ecossistema`, com
  fetcher sem seção no arquivo.
- `registro_publico()`: baixa `index.quantilica.com/registry.json`, confere o
  `sha256` e guarda em `~/.cache/quantilica/registry.json` (validade de 24 h;
  vencido e sem rede, vale o cache). `--refresh` em `install`, `uninstall` e
  `doctor` ignora o cache. A escrita é atômica (arquivo temporário único e
  `os.replace`). Depois de uma falha de rede, um marcador `registry.fail` ao
  lado do cache evita nova tentativa por 10 min, para que cada processo (em
  especial o `quantilica health`) não espere o timeout de 5 s; `--refresh`
  ignora o marcador.
- O registro público só é aceito com `version` 1 ou 2; qualquer outra conta como
  "sem registro" (vale o cache e, depois, a reserva offline).

### Alterado

- Piso de dependência `quantilica-core>=0.21.0` (e no extra `docs`): o cli importa
  `IdentidadePacote` e o registro v2 do core 0.21.0.
- `resolve_dist` consulta, nesta ordem, o fetcher instalado, o registro público
  (id, apelidos e ids do `historico`) e a reserva offline. `SOURCES_REGISTRY`
  virou `_RESERVA_OFFLINE` (o nome antigo segue como alias), congelada: não
  recebe entradas novas.
- `resolve_dist` de um nome antigo de distribuição renomeada (`sidra-fetcher`)
  agora resolve para a nova (`ibge-sidra-fetcher`), com aviso no stderr. Antes
  passava como veio, e `install` e `doctor` discordavam (ambos migram para a
  nova). As wheels congeladas continuam no índice para reprodução.
- `DISTRIBUICOES_RENOMEADAS` passa a ser a reserva; os renomes vêm do
  `historico` do registro público (`distribuicoes_renomeadas()`).
- `quantilica health` sonda os `health_url` do registro público (nome da sonda =
  id do fetcher); `HEALTH_SOURCES` é a reserva, usada sem registro ou quando ele
  não declara nenhuma sonda.

## [0.21.4] - 2026-11-14

### Alterado

- Ajustes em comandos de uso interno da equipe, removidos do pacote na 0.28.0.

## [0.21.3] - 2026-11-13

### Corrigido

- Ajustes em comandos de uso interno da equipe, removidos do pacote na 0.28.0.

## [0.21.2] - 2026-11-13

### Corrigido

- Ajustes em comandos de uso interno da equipe, removidos do pacote na 0.28.0.

## [0.21.1] - 2026-11-13

### Corrigido

- Ajustes em comandos de uso interno da equipe, removidos do pacote na 0.28.0.

## [0.21.0] - 2026-11-13

### Alterado

- O fetcher do SIDRA passa a se chamar `ibge-sidra-fetcher` (id `ibge-sidra`): `quantilica sources install sidra` e `ibge` resolvem para a distribuição nova (apelidos na tabela manual, para valer mesmo sem o fetcher instalado); `ibge-sidra` segue a regra `<id>-fetcher`. O nome antigo `sidra-fetcher` continua aceito como distribuição, apontando para as wheels congeladas do índice.

### Corrigido

- `quantilica sources install` não re-executa mais em laço sem fim para fonte pedida por apelido: a fonte vale como instalada se o nome responde por entry point, por id/apelido declarado no `FetcherInfo` ou se a distribuição está instalada. Valia para `sidra`, `ibge`, `bcb` e `rfb`, cujo entry point tem o id (`ibge-sidra`, `bcb-sgs`, `rfb-cnpj`). `doctor` usa a mesma regra e deixou de reinstalar fonte presente só por apelido.
- Migração de distribuição renomeada (`DISTRIBUICOES_RENOMEADAS`, `sidra-fetcher` -> `ibge-sidra-fetcher`): `install sidra` com o `sidra-fetcher` antigo instalado instala o novo, remove o antigo e grava o novo no `state.toml`; `doctor` traduz entradas antigas do estado em vez de reinstalar o antigo; `uninstall` remove o antigo se for ele o instalado.

## [0.20.0] - 2026-11-12

### Alterado

- Ajustes em comandos de uso interno da equipe, removidos do pacote na 0.28.0.
- `quantilica sources install` consulta o índice da Quantilica antes do PyPI (uv: `--default-index` PyPI + `--index` Quantilica + `first-index`), e recusa instalar o que esse índice não publica, fechando o risco de dependency confusion; o erro de instalação informa quando o nome digitado foi lido como `<nome>-fetcher`.
- `quantilica sources install/uninstall` deixou de depender de uma lista de
  fetchers escrita à mão: o nome curto vira `<id>-fetcher` (regra do registro),
  então uma fonte nova é aceita sem editar o código. A tabela `SOURCES_REGISTRY`
  guarda só o que foge da regra (`sql` e apelidos antigos como `bcb`, `rfb`,
  `td`). Os nomes aceitos antes continuam levando à mesma distribuição.

### Corrigido

- Ajustes em comandos de uso interno da equipe, removidos do pacote na 0.28.0.

## [0.19.0] - 2026-11-11

### Adicionado

- `--workers` do `sync` e do `pipeline` aceita a variável de ambiente
  `QUANTILICA_SYNC_WORKERS` (`SYNC_WORKERS_ENVVAR`). A flag explícita vence a
  variável, que vence o padrão do comando (4, ou o que o fetcher definir). Serve
  a quem agenda a coleta e não pode acrescentar argumentos à linha de comando.
  O valor mínimo é 1: `0` ou negativo (pela flag ou pela variável) dá erro de uso
  (código 2) em vez de traceback, e o `--help` mostra o padrão do fetcher e a variável.

### Corrigido

- Ajustes em comandos de uso interno da equipe, removidos do pacote na 0.28.0.
- `sync` de todo fetcher construído com `FetcherApp` não sai mais com código 0
  quando algum arquivo falha. Se ao menos um arquivo foi baixado e outros
  falharam, sai com o código `3` (`EXIT_SYNC_PARTIAL`, "download parcial": o que
  baixou está íntegro em disco); se nada foi baixado, sai com `1`. Antes saía
  com `0` listando os erros, e quem automatiza a coleta (agendador, integração contínua) considerava a
  execução bem-sucedida. **Mudança de contrato:** scripts que tratam
  qualquer código diferente de 0 como falha total devem tratar o `3` como
  parcial. O `pipeline` converte o que baixou mesmo com download parcial e
  devolve `3` ao final; com falha total, não converte e sai com `1`.

## [0.18.0] - 2026-11-10

### Adicionado

- `quantilica registry export` inclui `redistribuicao` e `restricao_nota` de
  cada fetcher (e a coluna `Redistrib.` na tabela). `--strict` não falha por
  `redistribuicao` ausente: `None` significa "não avaliada". Requer
  `quantilica-core` com o campo (`>=0.20.0`).

### Alterado

- O subcomando visível de cada fetcher que declara `info` passa a ser o id
  canônico (`quantilica tesouro-direto`). O nome do entry point (`td`) e os
  apelidos de `info.aliases` continuam funcionando como subcomandos ocultos
  para o mesmo app, então `quantilica td sync` produz os mesmos caminhos,
  `source_id` e telemetria. Apelido que colide com comando embutido, com id ou
  entry point de outro plugin, ou reivindicado por dois plugins, não é montado
  e sai um aviso em stderr. Plugin sem `info` segue com o nome do entry point.

## [0.17.0] - 2026-11-10

### Adicionado

- `FetcherApp(info=FetcherInfo(...))`: o fetcher declara os fatos da fonte
  (id canônico, apelidos, órgão, licença, página, cadência). Sem `info`, um
  `FetcherInfo` mínimo é derivado de `name` e `info_declared` fica `False`;
  `source_id` segue como antes.
- `quantilica registry export [--json] [--strict]`: descobre os entry points
  `quantilica.fetchers` e `quantilica.lake` e monta o registro (info,
  `freshness_policy`, `default_output`, grupos, `lake` e `lake_source_id`).
  `--strict` falha se algum fetcher não declarar `info`, não carregar ou houver
  id/apelido duplicado.

### Alterado

- `quantilica install` e afins: para fetchers instalados que declaram `info`,
  id e apelidos vêm do `FetcherInfo`; `SOURCES_REGISTRY` fica como reserva
  para instalar fontes ausentes. Teste garante que os dois não se contradizem.

## [0.16.0] - 2026-11-08

### Adicionado

- `quantilica docs`: ferramentas da norma de documentação dos dados dos fetchers. `quantilica docs check <repo> [--source]` verifica a pasta `docs/` (a fonte e os datasets vêm do conversor `quantilica.lake` instalado ou, sem ele, das páginas em `docs/datasets/`) e sai com 1 se houver erro; `quantilica docs schema <fonte> --lake <dir> --out <docs/datasets> [--dataset ...]` grava os esquemas de referência lendo o lake; `quantilica docs update <repo>` reescreve a ficha técnica das páginas.
- Os comandos `quantilica docs` exigem o `quantilica-core` com o extra `docs` (`pip install "quantilica-core[docs]"`); sem ele, falham com a instrução de instalação.

## [0.15.1] - 2026-11-06

### Alterado

- `quantilica lake build --profile`: a ajuda passa a citar os perfis `batch` e `monolithic`; `96gb-batch` e `96gb-monolithic` continuam aceitos (depreciados no `quantilica-analytics`). O extra `lake` passa a exigir `quantilica-analytics>=0.11.0`.

## [0.15.0] - 2026-11-03

### Adicionado

- Ajustes em comandos de uso interno da equipe, removidos do pacote na 0.28.0.
- `quantilica lake build --profile` e `--dataset`: `--profile` aplica um perfil de memória (`96gb-batch` ou `96gb-monolithic`) e `--dataset` limita a conversão aos datasets pedidos. Exigem o extra `lake` com `quantilica-analytics>=0.9.0`.
- SDK dos coletores: `FetcherApp.command_backfill()` registra um subcomando `backfill` de carga histórica com ponto de retomada em `<saída>/.backfill/<nome>.json` (`--resume`/`--restart`, e as opções `--rateio` e `--regional` repassadas à fonte que as declara).
- SDK dos coletores: `FetcherApp(freshness_policy=...)` aplica a política de frescura (`quantilica.core.sync.FreshnessPolicy`). Com `remote_only` não há sonda `HEAD` e o download ativa a deduplicação por SHA-256 do `quantilica-core`.
- SDK dos coletores: o download infere o formato esperado pela extensão (`expected_format`, também aceito em `download_entry`) e repassa a conferência de assinatura do conteúdo ao `quantilica-core` quando o cliente de download a suporta.
- Fontes novas no mapa de comandos: `antt`, `bcb-microdados`, `capes`, `ipeadata`, `loterias`, `ons`, `pgfn`, `infosiga`, `sigtap` (também `datasus-sigtap`) e `transparencia-sp`.

### Alterado

- Exige `quantilica-core>=0.16.0`; o extra `lake` exige `quantilica-analytics>=0.9.0`.
- O caminho de destino dos arquivos baixados e o `dataset_id` gravado no manifesto passam a vir do `quantilica-core` (`path_for_entry`), os mesmos usados pelos coletores.
- `quantilica lake build`: a ajuda descreve a retomada como ela funciona a partir do `quantilica-analytics` 0.9.0 (só a execução interrompida é retomada; `--retry-errors` refaz as tarefas que falharam na execução mais recente).

### Corrigido

- `make_resolve_groups` aceita alias com valor `str` (por exemplo `all` para `exp`). Antes o valor era expandido caractere a caractere e a sincronização padrão ou completa falhava com "Grupo desconhecido".
- Com `freshness_policy=remote_only`, a deduplicação por SHA-256 só é repassada ao cliente de download que a aceita; antes o `FtpClient` recebia o argumento e a sincronização falhava com `TypeError`.
- Ajustes em comandos de uso interno da equipe, removidos do pacote na 0.28.0.
- Os testes de `--help` do `lake` não dependem mais de cor forçada no CI.

## [0.14.0] - 2026-10-30

### Adicionado

- `quantilica lake select|build|audit`: monta e audita o lake a partir de um bruto local. `select` cria a visão com a versão vigente de cada arquivo (`--mode hardlink|symlink|copy`, `--exclude ARQ` com `sha256` ou caminhos); `build` converte a visão em Parquet por fonte e dataset, em processos separados e com retomada (`--sources`, `--workers`, `--memory`, `--threads`, `--scratch`, `--force`, `--retry-errors`, `--no-disk-check`, `--allow-sleep`), e sai com código 1 se houver erro e 130 se for interrompido; `audit` confere rodapés, proveniência, cobertura, estrutura e leitores (`--input`, `--ledger`, `--sources`, `--no-readers`, `--no-integrity`, `--exceptions`, `--rehash`, `--workers`, `--json`, `--json-file`) e sai com código 1 se houver achados. O ledger é opcional.
- Extra `lake` (`pip install "quantilica-cli[lake]"`): traz o `quantilica-analytics`, que `build` e `audit` carregam só quando rodam; sem ele, avisam o que instalar e saem com código 1. `select` só precisa do `quantilica-core` (a partir da versão que traz `materialize_view`).
- CI: o job de testes também roda no Windows (Python 3.12).

## [0.13.0] - 2026-10-27

### Adicionado

- `convert`: novas opções `--lake` (raiz do lake de destino; padrão `lake_root()` de `quantilica.core.lake`, ou `default_output` se o core não tiver o módulo), `--dataset` (repetível) e `--force`. `-o/--output` continua aceito como alias de `--lake`. O conversor é chamado como `func(input, lake)` e recebe `dataset=` e `force=` por keyword só quando a assinatura os aceita (ou tem `**kwargs`); pedir `--dataset`/`--force` a um conversor que não os aceita sai com código 2.
- `convert` e `pipeline`: se o conversor devolver um objeto (ou dicionário) com `converted`, `skipped` e `errors`, o sumário é exibido, e `errors > 0` sai com código 1.
- `pipeline --lake` (com `--parquet-dir` mantido como alias), repassado ao conversor.
- `quantilica doctor`: informa, por fonte, se há conversor do lake registrado no entry point `quantilica.lake`.

### Alterado

- `pipeline`: o destino da conversão passa a ser `lake_root()` por padrão, em vez de igual a `--output`.

## [0.12.0] - 2026-10-19

### Adicionado

- `FetcherApp(source_id=...)`: `source_id` explícito, gravado nos manifests de download. Sem ele, continua derivado de `name` sem o sufixo `-fetcher`, e o `default_output` padrão passa a ser `/data/{source_id}`.

### Corrigido

- `check`: o probe `GET Range` tenta de novo (com backoff) em 429/5xx e em erros de transporte (`DEFAULT_RETRY_EXCEPTIONS`: timeout, reset de conexão) antes de desistir. Antes, uma falha transitória virava 404 e a URL saía como indisponível. Quando o probe desiste, a causa é logada em `WARNING` (`[check] probe Range falhou para <url> após N tentativa(s): ...`), e não mais em `DEBUG`.
- `check`: uma exceção inesperada em uma entrada (por exemplo, `OSError` ao montar o caminho local) não aborta mais o `check` inteiro com código 1. A entrada é verificada de novo uma vez e, se falhar outra vez, vira `download` com `reason=check-error: ...`, e o plano segue cobrindo as demais.

## [0.11.0] - 2026-10-14

### Adicionado

- `sync --force` (e `force` keyword-only em `download_datasets`, `download_entry` e `_download_file`, repassado ao cliente só quando `True`): baixa mesmo com o local atualizado.
- `check --out PATH`: grava o plano JSON de forma atômica e imprime só um resumo; `OSError` sai com código 1.
- `check`: `HEAD` com 403 ou 405 passa a um probe `GET` com `Range: bytes=0-0` e `Accept-Encoding: identity` (tamanho via `Content-Range`, corpo nunca lido); URL que dá 404 no `HEAD` e no probe vira a ação `skip-unavailable`, aceita por `CheckPlan.from_dict`.
- `FetcherApp.entry_from_plan`: gancho para fetchers que serializam objetos ricos na entrada do plano.
- `default_client` lê `QUANTILICA_HTTP_MAX_RESUMES` (opcional), repassado como `max_resumes` ao `HttpClient`.
- `quantilica install <fonte> --extra <nome>` (`-e`, repetível, aceita lista separada por vírgula): instala `<dist>[<extra>]` no ambiente da CLI, por exemplo `quantilica install pdet --extra analysis` para habilitar `convert` e `pipeline`. Funciona também em fonte já instalada. O estado continua registrando só a distribuição, e o re-exec pós-instalação não repete `--extra`, para não reinstalar em laço. Nomes de extra inválidos saem com código 2.

### Alterado

- Piso de `quantilica-core` elevado para `>=0.11.0` (símbolo usado: `max_resumes` em `HttpClient`).

### Removido

- `quantilica.cli.progress` (`file_progress`, `batch_progress`): módulo morto que nunca importou. Fazia `from .http import ProgressCallback` (não existe em `quantilica.cli`; o tipo vive em `quantilica.core.http`) e usava `tqdm`, que não é dependência do pacote. Nenhum fetcher o importava; o progresso real é Rich (`quantilica.cli.ui.make_download_progress`, `make_batch_progress`, `ProgressPool`).

### Corrigido

- `install_package` imprimia `Instalando pdet-fetcher...` sem o `[analysis]`: o Rich tratava o colchete como marcação. Agora o nome é escapado.
- `sdk`: a dica de extra ausente em `convert`, `archive` e `pipeline` mandava `pip install <fetcher>[analysis]`, que não funciona para fetchers do Fluxo B (fora do PyPI). Agora imprime `quantilica install <chave> --extra analysis`, com a chave de registro resolvida pelo entry point (por exemplo `td` para `tesouro-direto-fetcher`).
- `sdk`: `quantilica <fonte> list` (e o rótulo de partição do `check`/`sync`) terminava com `ValueError: Unknown format code 'd' for object of type 'str'` quando o catálogo traz `month` como string, caso do PDET (grupo capturado de regex). O mês e o semestre agora passam por `int()` antes do `:02d`, em `_partition_label`, `default_path_builder` e `list`; o `list` reutiliza `_partition_label` em vez de duplicar a lógica.

## [0.10.1] - 2026-10-08

### Corrigido

- `sdk`: `check_entry` considera `local.exists() or sidecar.exists()`, preservando
  o status de `manifest-fresh` em ambientes sem retenção local dos arquivos sem forçar
  re-download redundante quando o dado bruto já foi espelhado.

## [0.10.0] - 2026-10-07

### Adicionado

- `FetcherApp`: comando `check` — verificação remoto × local (HEAD por
  entrada) com plano de freshness, sem baixar; `--json` emite plano
  consumível por `sync --from-plan`.
- `FetcherApp.sync`: opção `--from-plan <arquivo.json>` — baixa somente as
  entradas com ação `download` do plano.
- SDK: `CheckPlan`/`CheckPlanItem` (tabela Rich + round-trip JSON) e
  `default_client()` com overrides via ambiente (`QUANTILICA_CA_BUNDLE`,
  `QUANTILICA_SSL_VERIFY`, `QUANTILICA_HTTP_ATTEMPTS/TIMEOUT/RETRY_DELAY`).

### Alterado

- Piso de `quantilica-core` elevado para `>=0.10.0` (símbolos usados:
  `is_remote_more_recent`, `resolve_verify_from_env`).
- Workers internos do `download_datasets` propagam o `transport` customizado
  do client canônico.

## [0.9.1] - 2026-10-04

Correção de escape inválido introduzido na v0.8.0 (extensões do SDK).

### Corrigido
- `SyntaxWarning: invalid escape sequence '\['` nas mensagens de `convert`,
  `archive` e `pipeline` do `FetcherApp` (`quantilica/cli/sdk.py`): as três
  f-strings passaram a raw (`rf"..."`), preservando o texto enviado ao Rich
  (`\[analysis]` escapado). O warning aparecia na saída de **todo**
  `quantilica <fonte> --help` e hoje também é `SyntaxError` em Python ≥ 3.14.
- Novo teste de higiene (`tests/test_package_hygiene.py`) que compila todos os
  módulos do pacote com `SyntaxWarning` convertido em erro, fechando a porta
  para regressões da mesma classe (o ruff não cobre escapes inválidos com o
  conjunto de regras `E,F,I,UP,B`).

## [0.9.0] - 2026-10-04

Registra o `cvm-fetcher` como fonte instalável sob demanda, após a v0.1.0 do
fetcher (wheel no GitHub Releases, entrada no índice PEP 503 do ecossistema).

### Adicionado
- Fonte `cvm` em `SOURCES_REGISTRY` (`quantilica install cvm`), apontando
  para a distribuição `cvm-fetcher`.

## [0.8.0] - 2026-10-03

Padronização do SDK e consolidação dos fetchers —
decorators de ciclo de vida no SDK (`quantilica.cli.sdk`) e abstração de
pré-visualização tabular de sincronização.

### Adicionado
- `FetcherApp.command_convert(func)`: decorator que registra o subcomando
  `convert` com flags canônicas (`-i/--input`, `-o/--output`, `--verbose`,
  padrões derivados de `default_output`). Configura logging Rich, trata
  `ImportError` graciosamente (sugerindo `pip install {nome}[analysis]`,
  saída com código 1) e exibe confirmação com check verde.
- `FetcherApp.command_pipeline(func)`: decorator que registra o subcomando
  `pipeline` encadeando sincronização (passo 1/2, via `sync`) e conversão
  analítica (passo 2/2, via `func`). Opções: grupos, `--output`,
  `--parquet-dir`, `--workers`, `--dry-run` (interrompe antes do passo 2) e
  `--verbose`.
- `FetcherApp.command_archive(func)`: decorator que registra o subcomando
  `archive` para arquivamento histórico, com o mesmo padrão de flags e
  tratamento gracioso de `ImportError`.
- `SyncPlanItem`/`SyncPlan`: dataclasses (imutáveis) para planejamento de
  sincronização, com `SyncPlan.render_table(console=None)` que renderiza uma
  tabela Rich (`Dataset | Partição | Arquivo | URL`) e o sumário `Total: X
  arquivos planejados. Y ignorados fora de cobertura.` Importados do
  `quantilica.cli.sdk`.
- `quantilica health`: subcomando de diagnóstico que faz sondas HTTP leves
  (HEAD com fallback para GET, timeout padrão 5s) contra as fontes canônicas
  do ecossistema — BCB SGS, SIDRA, Tesouro Direto, Comex e INMET — em
  paralelo, com saída em tabela Rich (`Fonte | Estado | Latência | HTTP`) ou
  em JSON estruturado via `--json`. Usa `quantilica.core.http` para o probe.

## [0.7.0] - 2026-10-02

Extensões do SDK (`quantilica.cli.sdk`) para eliminação de
boilerplate nos fetchers (decisão
`2026-10-02-padronizacao-e-deduplicacao-fetchers`).

### Adicionado
- `DataRepository` canônico no SDK (baseado em `StampedDataRepository` do core)
  com `path_for_entry(entry, last_modified=...)`, estabelecendo a convenção
  única de layout: `{dataset_id}/{slug}[@{partition}]@{YYYYMMDD}.{ext}`.
- `default_path_builder(output_dir, entry, last_modified)`: path builder
  canônico para fetchers que não fornecem um próprio.
- `FetcherApp.attach_command(cmd_func, name=None, **kwargs)`: registro limpo de
  subcomandos customizados (`convert`, `pipeline`, `archive`) sem subclassificar
  e sobrescrever `_build_commands`.
- `FetcherApp(build_default_commands=False)`: instancie o app sem os comandos
  padrão `sync`/`list` (fim do padrão `def _build_commands(): pass`).
- `make_resolve_groups(groups_dict, aliases_dict)`: helper que constrói
  resolver de grupos/aliases para comandos customizados (dedup, ordem
  declarada, erro em grupos desconhecidos); o comando `sync` padrão agora o
  usa.
- Commit `feat(sdk)`: `default_client()` já com `emulate_browser` e pooling
  keep-alive por worker em `download_datasets` (anteriomente não documentado).

### Alterado
- `path_builder` no `FetcherApp` é agora opcional (default:
  `default_path_builder`).

## [0.3.2] - 2026-08-22

### Corrigido
- **Crítico:** wheels publicados desde a 0.3.0 vinham **sem os módulos do pacote** — o diretório `quantilica/cli/` não era incluído no build por configuração incorreta do hatchling (`sources` na seção global e `packages` apontando para o subpacote). Instalações via pip/uv reportavam sucesso, mas `import quantilica.cli` falhava em qualquer ambiente não-editable. Configuração realinhada ao padrão dos pacotes irmãos (`packages = ["src/quantilica"]` dentro de `[tool.hatch.build.targets.wheel]`).

## [0.3.1] - 2026-08-22

### Corrigido
- Ajustes em comandos de uso interno da equipe, removidos do pacote na 0.28.0.
- `install`/`uninstall` agora mesclam o registro remoto (`sources.json`) com o registro local, resolvendo também nomes canônicos do índice (ex.: `tesouro-direto`, além de `td`).

## [0.3.0] - 2026-08-10

### Adicionado
- Extensão da `FetcherApp` (`sdk.py`) com suporte opcional para `FtpClient`.
- Exposição do método `download_datasets` na `FetcherApp` para uso por comandos Typer customizados nos plugins.
- Aceitação e passagem do parâmetro `aliases_dict` para personalização total dos subcomandos por fetcher.

### Alterado
- Padrão de metadados do pacote portado integralmente para a PEP 639 (licença) e PEP 561 (tipagem estática).

## [0.2.2] - 2026-07-28
*(Release retroativo não documentado)*

## [0.2.0] - 2026-07-15
*(Release retroativo não documentado)*

## [0.1.0] - 2026-06-04

Primeira entrada em formato Keep a Changelog; documenta o estado do pacote nesta
versão.

### Adicionado

- CLI unificada `quantilica` que descobre e monta os fetchers instalados via
  entry points `quantilica.fetchers`, sem depender diretamente dos pacotes de
  fetcher.
- Comando `list-sources` e montagem automática dos sub-apps Typer de cada fetcher
  instalado (`quantilica <fonte> ...`).

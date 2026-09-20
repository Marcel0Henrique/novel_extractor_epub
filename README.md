# Novel Extractor -> EPUB

Ferramenta para baixar novels de sites de leitura e gerar um arquivo EPUB pronto para envio ao Kindle (Send to Kindle / e-mail / USB). Tem uma interface de linha de comando (uma novel por vez) e uma interface gráfica (fila com várias novels).

## Funcionalidades

- Busca automaticamente título, autor, sinopse, capa e lista de capítulos da novel.
- Download de capítulos em paralelo (quando o site permite) ou sequencial (seguindo o link de "próximo capítulo").
- Seleção de quais capítulos baixar: todos, um único, um intervalo (`10-100`) ou uma combinação (`1,5,20-30`).
- Tradução opcional para português (endpoint gratuito do Google Translate), gerando um segundo EPUB `output/<slug>.pt.epub`. A tradução roda em paralelo com o download dos capítulos.
- Download resumível: se o processo for interrompido (erro, `Ctrl+C`, bloqueio do site), o progresso é salvo e o mesmo comando continua de onde parou.
- Geração do EPUB final a partir dos capítulos já baixados, sem precisar baixar tudo de novo.
- Suporte a bypass básico de proteção Cloudflare via `cloudscraper` (quando instalado), com detecção de páginas de desafio anti-bot devolvidas como HTTP 200 — elas são re-tentadas com espera em vez de virarem capítulos vazios.
- Reparo automático: antes de gerar o EPUB, capítulos que tenham sido salvos sem conteúdo (por bloqueio do site) são baixados novamente e retraduzidos.
- Capítulos pagos/bloqueados (ex.: capítulos premium do Webnovel, capítulos de acesso antecipado do Royal Road) não travam o download da novel inteira: são simplesmente ignorados (não entram no EPUB nem são traduzidos), e o resto é baixado normalmente.
- Novels com volumes/livros (ex.: Royal Road) geram um EPUB por volume automaticamente (`output/<slug>-01-nome-do-volume.epub`, etc.) em vez de um único arquivo gigante.

## Sites suportados

| Site | Domínio |
|---|---|
| Novel Fire | `novelfire.net` |
| Webnovel | `webnovel.com` |
| Royal Road | `royalroad.com` |
| FanFiction.net | `fanfiction.net` (via [fichub.net](https://fichub.net), já que o site em si bloqueia scraping com um desafio Cloudflare interativo) |

Para adicionar suporte a um novo site, crie um extractor em `novelextractor/extractors/` implementando a interface de `BaseExtractor` e registre-o em `novelextractor/extractors/__init__.py`.

## Requisitos

- Python 3.9+

## Instalação

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## Como executar

### CLI (uma novel por vez)

```bash
# modo interativo: pede o link da novel
python main.py

# ou passando o link direto
python main.py https://novelfire.net/book/<slug>
```

### GUI (fila com várias novels)

```bash
python gui_main.py
```

Cole vários links (um por linha) para enfileirar; as novels são baixadas uma por vez em segundo plano. Itens pendentes/falhos da fila são salvos e restaurados ao reabrir o app. A seleção de capítulos é um alternador "Todos os capítulos" / "Capítulos específicos" — o campo de intervalo só aparece quando você escolhe a segunda opção, então baixar tudo não exige digitar nada.

A fila aceita dois tipos de item, misturados livremente:
- **Link de novel** (o de sempre): cole a URL, escolhe capítulos/tradução, baixa e monta o EPUB.
- **Arquivo do computador**: clique em **📁 Adicionar arquivo(s) para traduzir...** e escolha um ou mais `.epub` já existentes no seu computador (pode selecionar vários de uma vez) — eles entram na fila como itens de "só tradução". Ao clicar em "Iniciar fila", cada um é traduzido inteiro e salvo como `<nome>.pt.epub` do lado do arquivo original, mesmo que ele não esteja mais na biblioteca do app (por exemplo, se você já moveu o arquivo).

A GUI também tem dois botões de manutenção:
- **🔍 Verificar traduções** — audita os itens da fila conferindo o estado real em disco (capítulos baixados/traduzidos e se o epub existe em `output/`, ou o `.pt.epub` ao lado do arquivo no caso dos itens de arquivo avulso), útil se você mover/renomear os arquivos depois.
- **🌐 Traduzir baixados** — marque o checkbox das novels da fila (links, não arquivos avulsos) que já foram baixadas mas não totalmente traduzidas, e clique aqui para reenfileirá-las só para tradução (não baixa nada de novo).

A GUI exige um Python com Tk 8.6+ funcional. No macOS, se `import tkinter` falhar ou travar, instale via `brew install python-tk@3.12` e recrie o `.venv` com esse Python.

O programa vai:

1. Buscar as informações da novel (título, autor, sinopse, capa, total de capítulos).
2. Perguntar quais capítulos você quer baixar (Enter ou `todos` para baixar tudo).
3. Baixar os capítulos (em paralelo, quando possível).
4. Gerar o EPUB em `output/<slug>.epub`.

Se o download for interrompido, basta rodar `python main.py <mesmo-link>` novamente — o programa detecta o progresso salvo e pergunta se deseja continuar de onde parou.

### Variáveis de ambiente

- `NOVEL_EXTRACTOR_WORKERS`: número máximo de downloads em paralelo no modo de download por número de capítulo (padrão: `6`).
- `NOVEL_EXTRACTOR_TRANSLATE_WORKERS`: número máximo de traduções simultâneas contra o endpoint gratuito do Google Translate (padrão: `6`).

## Onde os dados ficam

- `library/<slug>/` — dados brutos por novel: `meta.json`, `progress.json`, capa (`cover.*`) e capítulos individuais em `chapters/` (capítulos traduzidos ficam em arquivos `*.pt.json` ao lado dos originais).
- `output/<slug>.epub` — o EPUB final gerado (`output/<slug>.pt.epub` para a versão traduzida).

Essas pastas são geradas em tempo de execução e não fazem parte do controle de versão.

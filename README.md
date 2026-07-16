# Novel Extractor -> EPUB

Ferramenta de linha de comando para baixar novels de sites de leitura e gerar um arquivo EPUB pronto para envio ao Kindle (Send to Kindle / e-mail / USB).

## Funcionalidades

- Busca automaticamente título, autor, sinopse, capa e lista de capítulos da novel.
- Download de capítulos em paralelo (quando o site permite) ou sequencial (seguindo o link de "próximo capítulo").
- Seleção de quais capítulos baixar: todos, um único, um intervalo (`10-100`) ou uma combinação (`1,5,20-30`).
- Download resumível: se o processo for interrompido (erro, `Ctrl+C`, bloqueio do site), o progresso é salvo e o mesmo comando continua de onde parou.
- Geração do EPUB final a partir dos capítulos já baixados, sem precisar baixar tudo de novo.
- Suporte a bypass básico de proteção Cloudflare via `cloudscraper` (quando instalado).

## Sites suportados

| Site | Domínio |
|---|---|
| Novel Fire | `novelfire.net` |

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

```bash
# modo interativo: pede o link da novel
python main.py

# ou passando o link direto
python main.py https://novelfire.net/book/<slug>
```

O programa vai:

1. Buscar as informações da novel (título, autor, sinopse, capa, total de capítulos).
2. Perguntar quais capítulos você quer baixar (Enter ou `todos` para baixar tudo).
3. Baixar os capítulos (em paralelo, quando possível).
4. Gerar o EPUB em `output/<slug>.epub`.

Se o download for interrompido, basta rodar `python main.py <mesmo-link>` novamente — o programa detecta o progresso salvo e pergunta se deseja continuar de onde parou.

### Variáveis de ambiente

- `NOVEL_EXTRACTOR_WORKERS`: número máximo de downloads em paralelo no modo de download por número de capítulo (padrão: `4`).

## Onde os dados ficam

- `library/<slug>/` — dados brutos por novel: `meta.json`, `progress.json`, capa (`cover.*`) e capítulos individuais em `chapters/`.
- `output/<slug>.epub` — o EPUB final gerado.

Essas pastas são geradas em tempo de execução e não fazem parte do controle de versão.

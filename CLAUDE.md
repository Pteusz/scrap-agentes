# scrapagentes

Acervo de posts de redes sociais (começando pelo Instagram) que guarda conteúdo, contexto informado pelo operador e métricas ao longo do tempo, e entrega um **pacote final** para uma IA externa. O sistema em si é determinístico: a IA só consome o pacote.

Domínio: `scrapagentes.khoral.com.br`
Repositório: `https://github.com/Pteusz/scrap-agentes.git`. O acesso ao GitHub já está configurado na VPS; a etapa 01 estuda como.

## Antes de qualquer trabalho
1. Leia este arquivo, `docs/SPEC.md` e **apenas** o arquivo da etapa em curso em `docs/etapas/`.
2. Consulte `docs/progresso.md` para saber qual é a etapa atual e quais insumos dependem do Mateus.
3. Trabalhe em **uma etapa por vez**. Não antecipe etapas futuras nem amplie o escopo.

## Regras fixas
- Núcleo agnóstico de rede. Tudo específico de uma rede mora no adaptador dessa rede (ver SPEC, seção 4).
- Nenhuma classificação por IA. Nicho e subnichos vêm da request. A IA só recebe o pacote.
- Métrica nunca sobrescreve: cada coleta cria linhas novas. Não existe recoleta automática; só por chamada própria.
- Nomes de tabelas, campos e rotas em português sem acento, exatamente como no SPEC. Documentação e mensagens em português.
- Segredos (chave de API, credenciais de proxy) só em variáveis de ambiente. Nunca no repositório, nem em logs.
- Git: um commit (ou poucos) por etapa, com mensagem em português. Nunca `push --force`. Não reescreva histórico. O primeiro push exige confirmação do Mateus. Nunca imprima chaves SSH nem tokens.
- A VPS pode hospedar outros serviços. **Não altere nem pare nada que já exista.** Qualquer mudança na VPS (instalar pacote, abrir porta, mexer em proxy, firewall ou DNS) exige confirmação explícita do Mateus antes.
- Nunca desative verificação TLS nem contorne bloqueios de rede; se algo for bloqueado, relate.
- Um job pesado por vez (transcrição e extração de frames). A VPS é simples.

## Como uma etapa termina
Cada etapa tem uma seção "Pronto quando" com checagens que você mesmo roda. Só marque a etapa como concluída quando os comandos de teste e validação passarem e você tiver colado a saída como evidência em `docs/progresso.md`. "Parece pronto" não conta.

Se uma tentativa falhar 3 vezes pelo mesmo motivo, pare e relate o que tentou e o que viu. Não continue em ciclo.

## Comandos
Rodar a partir da raiz do projeto (na VPS: `~/scrapagentes`, venv em `.venv`).

```bash
# instalar dependências (produção: requirements.txt; testes: requirements-dev.txt)
.venv/bin/pip install -r requirements-dev.txt

# testes (um comando só; gera as fixtures com ffmpeg do imageio-ffmpeg)
.venv/bin/python -m pytest

# API em desenvolvimento (porta 8200; a 8100 é do serviço mínimo da etapa 01, não mexer)
SCRAPAGENTES_DADOS=/tmp/sa-dev SCRAPAGENTES_CHAVE_API=<chave de desenvolvimento> SCRAPAGENTES_DOCS=1 \
  .venv/bin/uvicorn --factory scrapagentes.api:criar_app_do_ambiente --host 127.0.0.1 --port 8200

# worker (processo separado da API, mesmas variáveis de ambiente; consome a tabela `job`, um job por vez).
# A API só enfileira: sem o worker rodando, os jobs ficam `pendente`. --uma-vez esvazia a fila e sai.
SCRAPAGENTES_DADOS=/tmp/sa-dev .venv/bin/python -m scrapagentes.trabalhador [--uma-vez]

# backup do banco e da mídia (--verificar PASTA restaura em pasta temporária e confere)
.venv/bin/python -m scrapagentes.backup --destino /tmp/sa-backup

# gerar as fixtures de mídia à mão
.venv/bin/python -m scrapagentes.fixtures /tmp/fixtures
```

```bash
# inspecionar uma URL do Instagram (baixa, mostra o relatório e apaga a mídia); --dados mostra só os dados lidos
.venv/bin/python -m scrapagentes.adaptadores.instagram <url>

# ingerir um vídeo numa pasta temporária e imprimir o pacote (transcrição real)
.venv/bin/python -m scrapagentes.mostrar_pacote <video>

# frames de um vídeo (--folha grava a folha de contato)
.venv/bin/python -m scrapagentes.frames <video> --saida /tmp/frames --folha /tmp/folha.jpg

# transcrever um arquivo (--referencia calcula o WER)
.venv/bin/python -m scrapagentes.transcricao <arquivo> --modelo small

# testes reais contra o Instagram (rede de verdade; fora do pytest padrão)
SCRAPAGENTES_TESTES_REAIS=1 .venv/bin/python -m pytest tests_reais -m real -p no:cacheprovider
```

Variáveis de ambiente: `SCRAPAGENTES_DADOS` (pasta do banco e da mídia, padrão `dados`), `SCRAPAGENTES_CHAVE_API` (sem ela toda rota exceto `/saude` responde 401), `SCRAPAGENTES_DOCS=1` (liga `/docs`; fica desligado por padrão), `SCRAPAGENTES_FFMPEG` (caminho do ffmpeg, opcional), `SCRAPAGENTES_PROXY` (só o adaptador Instagram lê; ex. `socks5h://127.0.0.1:1080`, pode ter credenciais, nunca em log), `SCRAPAGENTES_IG_INTERVALO_S` (intervalo mínimo entre consultas ao Instagram, padrão 5), `SCRAPAGENTES_WHISPER_MODELO` (padrão `small`), `SCRAPAGENTES_IDIOMA` (padrão `pt`), `SCRAPAGENTES_WHISPER_BEAM` (busca do Whisper, padrão 5; 1 é mais rápido e um pouco menos preciso), `SCRAPAGENTES_WHISPER_PARTES` (padrão 1; 4 transcreve o áudio em 4 partes ao mesmo tempo, ~4x mais rápido, ~2,3 GiB de RAM), `SCRAPAGENTES_WHISPER_THREADS` (CPU por parte; padrão 4 dividido pelas partes), `SCRAPAGENTES_FRAMES_<NOME>` (parâmetros da seleção de frames, ver `docs/decisoes.md`), `SCRAPAGENTES_UPLOAD_MAX_MIB` (corpo máximo, padrão 200), `SCRAPAGENTES_REQUISICOES_POR_MIN` (por chave, padrão 120), `SCRAPAGENTES_PRAZO_CORPO_S` (padrão 300), `SCRAPAGENTES_BACKUP` (pasta dos backups, padrão `backups`).

Em produção na VPS (etapa 09): API e worker como unidades `systemd --user`; operação em `docs/VPS.md`, seção 5. Ainda não existem: testes reais contra as demais redes (etapa 10).

## Mapa
- `docs/SPEC.md` — modelo de dados, contrato do adaptador, API, regras. É o contrato do projeto.
- `docs/etapas/` — uma etapa por arquivo. O molde está em `00-modelo-de-etapa.md`.
- `docs/progresso.md` — estado das etapas, evidências e insumos pendentes do Mateus.
- `docs/VPS.md` — criado na etapa 01: inventário e decisões de deploy da VPS.
- `docs/decisoes.md` — decisões técnicas tomadas ao longo das etapas (criado na etapa 05, usado depois).
- `docs/viabilidade-<rede>.md` — testes de viabilidade de cada rede (etapas 03 e 10).

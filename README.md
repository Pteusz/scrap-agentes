# scrapagentes

Acervo de posts de redes sociais (hoje, Instagram) que guarda o conteúdo, o contexto que você informa (nicho e subnichos) e as métricas ao longo do tempo, e entrega um **pacote final** para uma IA externa. O sistema é determinístico: nenhuma IA classifica nada; a IA só consome o pacote.

- API em produção: `https://scrapagentes.khoral.com.br`
- Repositório: `https://github.com/Pteusz/scrap-agentes.git`
- Contrato completo: `docs/SPEC.md`. Operação da VPS: `docs/VPS.md`. Estado do projeto: `docs/progresso.md`.

## Como funciona

1. Você envia um post (`POST /itens`) com a URL e o nicho. A API responde na hora com um `job_id`.
2. Um worker, em processo separado, baixa o post, transcreve o áudio (vídeos), escolhe os frames e grava tudo. Um job pesado roda por vez.
3. Você acompanha o job (`GET /jobs/{id}`) até `concluido`.
4. Depois disso, busca (`GET /itens`) e pega o pacote (`GET /itens/{id}/pacote`).

## Autenticação

Toda rota, exceto `/saude`, exige a chave no cabeçalho `X-API-Key`. Sem chave ou com chave errada: `401`.

```bash
export SA=https://scrapagentes.khoral.com.br
export SA_KEY=<sua chave>
```

A chave fica na VPS em `~/.config/scrapagentes/ambiente`. Para lê-la: `ssh vps2 'grep CHAVE ~/.config/scrapagentes/ambiente'`. Não a coloque em repositório, mensagem ou log.

Limites: 120 requisições por minuto por chave (acima disso, `429` com `Retry-After`), corpo de até 200 MiB (`413`) e 300 s para receber o corpo (`408`). `/saude` não conta no limite. Em Windows, use o `curl.exe` do sistema.

## Rotas

| rota | função |
|---|---|
| `GET /saude` | sem autenticação; só diz que o serviço está no ar |
| `POST /itens` | adiciona um post; devolve `202` com `job_id` |
| `GET /jobs/{id}` | estado do job |
| `GET /itens` | busca paginada com filtros |
| `GET /itens/{id}/pacote` | pacote final para a IA |
| `GET /itens/{id}/imagens/{ordem}` | arquivo da imagem (autenticado) |
| `PATCH /itens/{id}/subnichos` | adiciona, remove ou substitui subnichos, sem reprocessar |
| `POST /itens/{id}/coletas` | coleta de métricas sob demanda; devolve `202` com `job_id` |

Erros de uso voltam como `{"detail": "..."}` com `422` (entrada inválida), `404` (item inexistente) ou `401`.

## 1. Adicionar um post

### Por URL (Instagram)

```bash
curl -sS -X POST "$SA/itens" -H "X-API-Key: $SA_KEY" -H "content-type: application/json" \
  -d '{"rede":"instagram","url":"https://www.instagram.com/p/Cyn3G8FLV1v/","nicho":"marketing","subnichos":["design","humor"]}'
# {"job_id":3,"item_id":null}
```

Campos do corpo JSON:

| campo | obrigatório | descrição |
|---|---|---|
| `rede` | sim | `instagram` ou `manual` |
| `url` | sim (Instagram) | link do post, do reel ou do carrossel |
| `nicho` | sim | nicho do post (texto livre, vem de você) |
| `subnichos` | não | lista de tags |
| `reprocessar` | não | `true` refaz um item que já existe |

Se a URL já foi ingerida, o item existente é reaproveitado, a menos que você passe `reprocessar`. Hoje `item_id` vem `null` para itens novos; o id aparece no job concluído.

### Manual (você manda os arquivos)

Use `rede=manual` com `multipart/form-data`. Serve para posts de qualquer rede, com a mídia e o contexto fornecidos por você:

```bash
curl -sS -X POST "$SA/itens" -H "X-API-Key: $SA_KEY" \
  -F rede=manual -F url=manual:exemplo-1 -F nicho=marketing -F subnichos=design \
  -F conta=minhaconta -F formato=foto -F data_publicacao=2026-11-01T12:00:00+00:00 \
  -F legenda="Texto da legenda" -F curtidas=120 -F comentarios=8 \
  -F arquivos=@foto.jpg
```

- `formato`: `video`, `foto` ou `carrossel`. Em carrossel, envie vários `-F arquivos=@...` (a ordem do envio é a ordem das imagens). Em vídeo, envie um arquivo de vídeo e, se quiser, `duracao_s`.
- Métricas opcionais no formulário: `curtidas`, `comentarios`, `visualizacoes`, `compartilhamentos`, `seguidores_conta`. Em JSON, elas vão dentro de `metricas`.

## 2. Acompanhar o job

```bash
curl -sS -H "X-API-Key: $SA_KEY" "$SA/jobs/3"
# {"id":3,"item_id":3,"tipo":"ingestao","estado":"concluido","tentativas":1,"erro":null,...}
```

`estado`: `pendente` → `executando` → `concluido` ou `erro`. Quando termina, `item_id` traz o id do item. Em `erro`, o campo `erro` explica o motivo. Falhas temporárias são tentadas de novo (no máximo 3 execuções); erros definitivos (`nao_encontrado`, `formato_nao_suportado`, `exige_login`, `entrada_invalida`) não são repetidos. Um vídeo com transcrição leva alguns minutos; fotos e carrosséis, segundos.

Um laço simples de espera:

```bash
until curl -sS -H "X-API-Key: $SA_KEY" "$SA/jobs/3" | grep -Eq '"estado":"(concluido|erro)"'; do sleep 10; done
```

## 3. Buscar itens

```bash
curl -sS -H "X-API-Key: $SA_KEY" "$SA/itens?nicho=marketing&subnicho=design&formato=carrossel&pagina=1&tamanho=20"
# {"total":1,"pagina":1,"tamanho":20,"itens":[{"id":3,"rede":"instagram","url":"...","conta":"...", ...}]}
```

Os filtros se combinam:

| parâmetro | efeito |
|---|---|
| `rede`, `conta`, `nicho`, `formato` | igualdade |
| `subnicho` | pode repetir (`subnicho=a&subnicho=b`) |
| `modo_subnicho` | `todos` (padrão: o item tem todas as tags) ou `qualquer` |
| `publicado_de`, `publicado_ate` | intervalo da data de publicação |
| `metrica`, `min`, `max` | filtra pelo valor mais recente da métrica (ex.: `metrica=curtidas&min=1000`) |
| `q` | texto livre sobre a legenda e o texto falado |
| `pagina`, `tamanho` | paginação (`tamanho` de 1 a 100, padrão 20) |

## 4. Pegar o pacote

```bash
curl -sS -H "X-API-Key: $SA_KEY" "$SA/itens/3/pacote"
```

O pacote tem quatro partes:

- **`contexto`**: `rede`, `link`, `conta`, `nicho`, `subnichos`, `formato`, `data_publicacao`, `legenda`, `duracao_s`.
- **`metricas`**: a coleta mais recente, com `coletado_em` e `valores` (por nome).
- **`texto`**: só em vídeo; lista de trechos com `inicio_s`, `fim_s` e `texto`. Em foto e carrossel é `null`.
- **`imagens`**: em ordem; cada uma com `ordem` e `rota`. Em vídeo, também `segundo`, `marcador` (`comeco`, `meio` ou `fim`) e `fala_proxima` (o trecho de fala daquele instante).

Exemplo (foto):

```json
{
  "contexto": {"rede": "instagram", "link": "https://www.instagram.com/p/DfSJbEzDXf5/", "conta": "rockstargames",
               "nicho": "teste-producao", "subnichos": ["e2e"], "formato": "foto",
               "data_publicacao": "2026-11-03T14:56:42+00:00", "legenda": "...", "duracao_s": null},
  "metricas": {"coletado_em": "2026-11-03T21:19:53.840081+00:00", "valores": {"comentarios": 9957.0, "curtidas": 1181263.0}},
  "texto": null,
  "imagens": [{"ordem": 1, "rota": "/itens/2/imagens/1"}]
}
```

Para baixar uma imagem (a rota exige a chave):

```bash
curl -sS -H "X-API-Key: $SA_KEY" "$SA/itens/2/imagens/1" -o imagem1.jpg
```

## 5. Atualizar subnichos

Sem reprocessar o post. Use um ou mais campos: `adicionar`, `remover`, `substituir`.

```bash
curl -sS -X PATCH "$SA/itens/3/subnichos" -H "X-API-Key: $SA_KEY" -H "content-type: application/json" \
  -d '{"adicionar":["tendencia"],"remover":["humor"]}'
# {"item_id":3,"subnichos":["design","tendencia"]}
```

## 6. Coletar métricas de novo

Métrica nunca sobrescreve: cada coleta cria linhas novas, e o pacote usa a mais recente. **Não existe recoleta automática**; ela só acontece quando você chama a rota.

```bash
curl -sS -X POST "$SA/itens/3/coletas" -H "X-API-Key: $SA_KEY"
# {"job_id":4,"item_id":3}
```

Acompanhe o `job_id` como em qualquer job. Em itens `manual` não há como buscar a métrica na rede; envie os valores no corpo:

```bash
curl -sS -X POST "$SA/itens/5/coletas" -H "X-API-Key: $SA_KEY" -H "content-type: application/json" \
  -d '{"metricas":{"curtidas":340,"comentarios":12}}'
```

## Rodar localmente

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest

# API (porta 8200) e worker, em dois terminais
SCRAPAGENTES_DADOS=/tmp/sa-dev SCRAPAGENTES_CHAVE_API=<chave de desenvolvimento> SCRAPAGENTES_DOCS=1 \
  .venv/bin/uvicorn --factory scrapagentes.api:criar_app_do_ambiente --host 127.0.0.1 --port 8200
SCRAPAGENTES_DADOS=/tmp/sa-dev .venv/bin/python -m scrapagentes.trabalhador
```

Com `SCRAPAGENTES_DOCS=1`, a documentação interativa abre em `/docs` (em produção ela fica desligada). Sem o worker rodando, os jobs ficam `pendente`. A lista de variáveis de ambiente e os demais comandos estão em `CLAUDE.md`.

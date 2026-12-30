# Transição do Projeto para Antigravity

## 1. Objetivo

Este documento apresenta o estado conhecido do **Sistema de Gestão de Prebendas** para continuidade em outro agente/ambiente. Ele descreve a aplicação, os robôs de envio e sincronização com Clicksign, importações, PDFs, relatórios, banco de dados, execução local, testes já feitos e limitações para produção.

O projeto organiza competências mensais, importa valores de prebendas, gera recibos em PDF, envia documentos para assinatura eletrônica pelo Clicksign e sincroniza o resultado das assinaturas de volta para o banco.

## 2. Estado Atual

- A interface ativa já está conectada às APIs e ao banco configurado pelo servidor.
- O fluxo de geração de recibos em PDF e a fila de envio estão implementados.
- O robô de envio usa Playwright e o Chrome local conectado via CDP.
- O robô de sincronização abre o relatório de documentos do Clicksign, mantém as datas padrão do formulário, escolhe `5000 linhas`, gera e baixa CSV, e usa o conteúdo para atualizar os status da competência.
- Foi realizado um teste real de assinatura e sincronização. O painel exibiu um documento assinado, um aguardando assinatura e nenhum com erro; o log indicou um item atualizado.
- Os logs de teste registraram `Turso HTTP Pipeline status: 200`. Isso é evidência de acesso ao pipeline Turso naquela execução, mas não substitui uma consulta independente aos registros do banco.
- A próxima validação operacional planejada é gradual: um envio supervisionado, depois um lote de cinco, e sincronização dos status após assinatura.
- Não existe ainda um worker hospedado 24/7. O worker atual depende do Chrome local/CDP e de arquivos PDF presentes no computador.
- Não há suíte de testes automatizados identificada no `package.json`; as validações feitas até agora foram manuais e de sintaxe.

## 3. Arquitetura

```mermaid
flowchart LR
  UI[Interface index.html] --> API[API Node local]
  API --> DB[(Turso/libSQL ou local.db)]
  API --> RUNNER[Runner de worker]
  RUNNER --> PY[worker.py / Playwright]
  PY --> CHROME[Chrome local via CDP :9222]
  CHROME --> CLICK[Clicksign]
  PY --> CSV[CSV temporário do relatório]
  PY --> DB
  API --> PDF[PDFKit]
  PDF --> FILES[recibos/ local]
  PDF --> DB
```

- **Frontend:** `index.html`, HTML com JavaScript sem framework, Tailwind via CDN, Lucide e SheetJS para leitura de planilhas no navegador.
- **Servidor/API local:** `dev-server.js`, adaptador Node HTTP para servir a interface e expor os handlers de `api/`.
- **Persistência:** `api/_db.js` usa `@libsql/client`; as URLs remotas usam Turso e a configuração local padrão é `file:local.db`.
- **Automação Clicksign:** `worker.py`, Python, Playwright Sync API e conexão ao Chrome via CDP.
- **Relatórios PDF:** `api/_pdf.js` com PDFKit.
- **Arquivos:** os PDFs são gravados em `recibos/<Mês>-<Ano>/`; o CSV da sincronização é temporário e não é mantido como relatório histórico.

## 4. Funcionalidades da Interface

### Operação e disparos

- Seleção e configuração de competência: mês, ano, data do recibo, pasta/URL Clicksign, observador, assunto e mensagem.
- Importação de planilha mensal da Controladoria.
- Geração dos PDFs da competência.
- Resumo da fila: total, pendentes, aguardando assinatura, assinados e erros.
- Busca e filtro por status.
- Configuração do limite de linha, comportamento em erro, modo visível e cadastro automático do signatário.
- Ações para iniciar/pausar envios, reprocessar erros e sincronizar assinaturas.
- Visualização/abertura do PDF, edição de contato e atalho de WhatsApp quando houver número.
- Polling da API de controle para atualizar status e a fila sem recarregar toda a página.

### Cadastro geral

- Lista paginada de missionários, busca e edição rápida de contatos.
- Cadastro de missionário e vínculo com missão.
- Preferência para não enviar por padrão e situação ativo/inativo.

### Protótipo legado

O `index.html` ainda contém uma seção `script type="text/plain"` com um protótipo anterior de contratos/demonstração. Ela não é executada. A aplicação ativa é inicializada no script principal que monta as telas de operação e cadastro de prebendas. As rotas/tabela `contratos` também permanecem no código, mas não são o fluxo principal atual.

## 5. Robôs

### Robô 1: envio de recibos para assinatura

**Entrada:** itens da competência com status `PENDENTE`, PDF registrado e missionário ativo, não marcado para não enviar.

**Fluxo implementado:**

1. Lê a fila por ordem/linha e respeita o limite configurado no painel.
2. Valida caminho e existência do PDF dentro de `recibos/`.
3. Navega no Clicksign e envia o PDF por file chooser.
4. Seleciona signatário existente na agenda por e-mail/nome ou, se permitido, cadastra novo signatário.
5. Configura autenticação por e-mail, papel de assinatura, lembretes, assunto e mensagem.
6. Pode incluir observador configurado na competência e receber o documento finalizado.
7. Aguarda confirmação visual/submissão e grava referência do envelope e data de envio.
8. Atualiza o item para `AGUARDANDO_ASSINATURA`; erros ficam registrados com código, mensagem, instrução e tentativas.

**Controles:** até três tentativas por item; continuar a fila ou parar no primeiro erro; parar após linha informada; modo visível do navegador; habilitar/desabilitar cadastro automático do signatário.

**Limitação importante:** a API `_worker-runner.js` inicia o Python como processo separado no computador local e impede início no Vercel. O Python se conecta ao Chrome já aberto em `localhost:9222`; portanto, este não é um worker cloud/serverless pronto.

### Robô 2: sincronização de assinaturas

**Fluxo implementado:**

1. Resolve a competência selecionada.
2. Abre o dashboard Clicksign da conta; existe seleção de conta quando o Clicksign redireciona para `/accounts`.
3. Abre o Relatório de Documentos, mantendo o intervalo padrão apresentado pelo Clicksign.
4. Seleciona `5000 linhas`, confirma o valor no controle e clica em `Gerar relatório`.
5. Aguarda o botão de download e baixa somente CSV para diretório temporário.
6. Lê CSV com detecção de delimitador `;` ou `,` e normalização de cabeçalhos/acentos.
7. Cruza os documentos do relatório com itens da competência e atualiza a conexão configurada.

**Mapeamento de status implementado:**

| Clicksign | Aplicação |
| --- | --- |
| Documento finalizado | `ASSINADO`, com data de assinatura quando informada |
| Documento em processo | `AGUARDANDO_ASSINATURA` |
| Documento cancelado ou com assinatura recusada | `ERRO`, com código/mensagem de cancelamento/recusa |

O match prioriza nome do documento/arquivo PDF e nome do missionário. O e-mail é usado como fallback apenas se o relatório não trouxer nome de documento; isso evita vincular um documento errado só por e-mail numa conta Clicksign compartilhada.

## 6. PDFs e Relatórios

### Recibo PDF

- Um recibo por item da competência.
- Caminho: `recibos/<Mês>-<Ano>/<Nome>_<Mês>-<Ano>.pdf`.
- O caminho relativo é gravado em `prebendas_mensais.caminho_pdf`.
- O PDF inclui identificação do missionário, competência, valores e área de assinatura digital Clicksign.
- O valor líquido no código do PDF é calculado como `valor_sustento + valor_ferias_outros - irrf`.
- A interface mostra confirmação de quantos PDFs foram gerados e quantos falharam.

### Relatório Clicksign CSV

- Gerado sob demanda dentro da tela de relatório Clicksign, com limite configurado em `5000 linhas`.
- O worker baixa CSV e o processa em memória/arquivo temporário para atualizar status.
- Não é um relatório histórico arquivado no projeto: após terminar a função, a pasta temporária é removida.
- Não há importação manual de CSV para executar a sincronização; a origem é o download automatizado do Clicksign.

### Indicadores da interface

O dashboard agrega a fila por competência e status. A tela não guarda uma exportação histórica própria desses indicadores; ela consulta os dados atuais da API/banco.

## 7. Planilhas e Importações

Há dois fluxos diferentes; não confundir:

1. **Importação mensal pela interface:** botão `Importar planilha`, leitura `.xlsx` no navegador, aba `Cadastro de Pessoas`, cabeçalho na linha 3. A UI faz prévia, normaliza CPF e valores, calcula componentes quando o total não está válido e envia registros para `POST /api/prebendas`. A API cria/atualiza missionário e cria/atualiza a prebenda da competência.
2. **Carga de base (`scripts/importar-base.mjs`):** script de manutenção que procura planilhas `.xlsx` no diretório raiz, importa/atualiza missões e missionários a partir de abas esperadas. Não é o fluxo de sincronização Clicksign e não importa status de assinatura. Os arquivos `.xlsx` são ignorados pelo Git e não fazem parte desta transição. O script CLI não carrega `.env` por conta própria; suas variáveis precisam estar no ambiente do processo. Ele usa `TURSO_DATABASE_URL` ou cai em `file:local.db`.

`npm run gerar-pdfs [competencia_id]` existe como script auxiliar, porém `scripts/gerar-pdfs.mjs` força `file:local.db`. Para geração que precisa atingir o banco configurado no servidor da aplicação, use o botão da UI/API `/api/gerar-pdfs`; não presuma que o script CLI usa Turso.

## 8. Banco e Modelo de Dados

Tabelas principais criadas por `api/_db.js`:

| Tabela | Finalidade |
| --- | --- |
| `missoes` | Missões, casas/localidade, país e indicação de fundo de missões |
| `missionarios` | Cadastro e contatos; CPF único; ativo/não enviar |
| `competencias` | Mês/ano, data do recibo, pasta Clicksign, observador, assunto e mensagem |
| `prebendas_mensais` | Valores da competência, PDF, status, tentativas, envelope e datas de envio/assinatura |
| `controle_robo` | Estado do worker, competência, limite, modo de erro, solicitação pendente e mensagem operacional |
| `contratos` | Tabela/rotas legadas; não é a tabela principal do fluxo atual de prebendas |

**Escolha da base:** Node usa `TURSO_URL`, depois `TURSO_DATABASE_URL`, e se nenhuma existe usa `file:local.db`. `worker.py` usa a URL Turso configurada e o token; sem URL remota, cai no SQLite local. O log de teste com `Turso HTTP Pipeline status: 200` confirma que a execução de teste usou o pipeline remoto, mas não é uma auditoria independente do conteúdo do banco.

`local.db`, PDFs, planilhas, `.env`, logs e lock estão no `.gitignore`. Não copiar `.env`, tokens, bases locais ou dados pessoais para o Antigravity.

## 9. APIs Locais

Handlers registrados por `dev-server.js`:

| Rota | Responsabilidade |
| --- | --- |
| `/api/contratos` | CRUD legado de contratos |
| `/api/controle` | Ler/alterar estado do robô e iniciar envio |
| `/api/missoes` | Listar missões |
| `/api/missionarios` | Listar, buscar, criar, editar, inativar/remover missionário |
| `/api/competencias` | Listar, criar e editar competências; inclui contagens de status |
| `/api/prebendas` | Ler fila/contagens; importar, editar, remover e reprocessar erros |
| `/api/gerar-pdfs` | Gerar PDFs para a competência selecionada |
| `/api/sincronizar` | Registrar solicitação e iniciar worker de sincronização |

O servidor também serve PDFs por `/recibos/...` com validação de caminho. A aplicação é projetada para execução local; antes de expor qualquer rota na internet, revisar autenticação, autorização, proteção de dados, CORS, rate limits e armazenamento.

## 10. Estrutura de Arquivos

```text
index.html                         Interface ativa e lógica frontend
dev-server.js                      Servidor HTTP local e roteamento das APIs
worker.py                          Robôs Playwright: envio e sincronização
iniciar_chrome_clicksign.bat       Inicia Chrome com CDP na porta 9222
requirements.txt                   Dependências Python
package.json                       Scripts e dependências Node
api/_db.js                         Cliente libSQL/Turso e schema/migrações
api/_worker-runner.js              Spawn do worker e lock contra duplicidade
api/_pdf.js                        Renderização/gravação de PDFs
api/controle.js                    Controle/acionamento do robô de envio
api/sincronizar.js                 Acionamento do robô de status
api/prebendas.js                   API da fila e importação mensal
api/competencias.js                CRUD de competência e resumo por status
api/missionarios.js                Cadastro/contato de missionários
api/missoes.js                     Listagem de missões
api/gerar-pdfs.js                  Endpoint de geração de PDF
api/contratos.js                   API legada
scripts/importar-base.mjs          Carga auxiliar de base via XLSX
scripts/gerar-pdfs.mjs             Gerador auxiliar forçado para local.db
.env.example                       Nomes das variáveis, sem credenciais
ANTIGRAVITY_HANDOFF.md             Este documento
```

## 11. Execução Local

Pré-requisitos: Node.js, Python, Chrome e acesso à conta Clicksign. O worker usa o Chrome local já autenticado, não um browser cloud.

1. Instalar dependências Node: `npm install`.
2. Instalar dependências Python: `python -m pip install -r requirements.txt`.
3. Criar `.env` local a partir de `.env.example` e preencher credenciais/URLs sem compartilhar esse arquivo.
4. Iniciar o Chrome com `iniciar_chrome_clicksign.bat` e autenticar na conta Clicksign.
5. Iniciar o servidor com `npm run dev` (porta padrão `3000`; pode ser configurada por `PORT`).
6. Abrir a interface local, selecionar competência e operar importação, geração, envio ou sincronização.

Variáveis relevantes pelo nome: `TURSO_URL`/`TURSO_DATABASE_URL`, `TURSO_TOKEN`/`TURSO_AUTH_TOKEN`, `CLICKSIGN_URL`, `CLICKSIGN_EMAIL`, `CLICKSIGN_PASSWORD`, `CLICKSIGN_ACCOUNT_ID`, `CLICKSIGN_ACCOUNT_NAME`, `CHROME_CDP_URL`, `PYTHON` e `PORT`. O `.env.example` contém apenas alguns nomes; os valores reais permanecem privados.

## 12. Verificações Já Feitas e Próxima Bateria

**Verificações técnicas anteriores:** `python -m py_compile worker.py`, `node --check` nos módulos JavaScript alterados e `git diff --check` passaram. Os avisos observados foram sobre conversão LF/CRLF no Windows.

**Teste funcional conhecido:** um documento de teste foi assinado no Clicksign; após clicar em sincronizar, o dashboard mostrou um item assinado e o log mostrou um item atualizado.

**Plano de teste de produção supervisionado:**

1. Uma competência de teste e um missionário autorizado; conferir os dados importados e o PDF antes de enviar.
2. Enviar um documento, confirmar que o Clicksign recebeu o arquivo e que a fila passa a aguardando assinatura.
3. Assinar o documento e sincronizar; confirmar no painel que passa a assinado e que a quantidade atualizada é coerente.
4. Repetir com cinco missionários autorizados, verificando duplicidade, erro, tentativas, e-mail/observador e pausa.
5. Só depois avaliar lotes maiores. Não enviar documentos a pessoas reais sem autorização e coordenação operacional.

## 13. Pendências para Operação 24/7

O estado atual **não está pronto para hospedagem autônoma**. Para Oracle Cloud, Render, Fly.io ou outra plataforma, avaliar e projetar separadamente:

- Substituir CDP do Chrome desktop por Playwright/browser gerenciado no worker.
- Definir autenticação Clicksign suportada em ambiente headless, sessão, MFA e rotação segura de credenciais.
- Separar UI/API de um worker persistente; o runner atual cria subprocesso local e depende de filesystem/lock local.
- Mover PDFs para storage persistente/objeto e rever links e a limpeza local de arquivos.
- Criar agendamento confiável para sincronização várias vezes ao dia e lock distribuído/idempotência.
- Configurar secrets e observabilidade sem registrar credenciais ou dados pessoais.
- Adicionar testes automatizados unitários para parser CSV, matching de documentos, mapeamento de status, fila e limites.
- Revisar segurança das rotas HTTP antes de expor o painel/API publicamente.
- Comparar custo e políticas: um Background Worker sempre ativo ou VM pode ser mais compatível que função serverless curta; nenhum provedor foi validado até agora.

## 14. Instrução Inicial para Antigravity

> Leia `ANTIGRAVITY_HANDOFF.md` e inspecione o código atual antes de propor mudanças. Preserve o fluxo local de importação, geração de PDF, envio Clicksign e sincronização que já passou no teste de um documento. Não leia, imprima, copie nem altere `.env`, `local.db`, planilhas privadas, PDFs reais ou dados pessoais. Não inicie envio nem sincronização sem autorização explícita. Primeiro ajude a conduzir os testes supervisionados de um e depois cinco documentos; em uma fase separada, desenhe a migração para worker 24/7 com storage persistente, segurança, observabilidade e agendamento. Não trate o deploy cloud como concluído.

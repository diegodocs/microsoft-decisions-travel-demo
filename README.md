# Demonstração de orquestração hospedada no Foundry

Um agente hospedado no Foundry direciona pedidos de viagem para especialistas em voos, carros, hotéis, serviços adicionais ou serviço ao consumidor. O Microsoft-Decision-1.1 avalia cada especialidade e o GPT-5 responde em português. A interface local mostra as rotas utilizadas, as probabilidades, o histórico e um carrinho de recomendações aceitas.

Esta é uma demonstração: os especialistas são conjuntos de instruções em um único serviço, não agentes implantados separadamente. Não há consultas a fornecedores, preços ou disponibilidade em tempo real, reservas ou outras transações. A interface envia até 20 mensagens anteriores como contexto. Usuários entram com código enviado por e-mail; conversas e planos são separados por conta e armazenados em SQLite localmente ou PostgreSQL quando configurado. É possível excluir uma conversa e seu plano pelo histórico. O protocolo hospedado continua aceitando pedidos independentes.

O Decision fornece probabilidades independentes (`noul`) para cada rota. Rotas com probabilidade a partir de 50% são usadas, juntamente com a rota principal de `choice`; esse limite é ilustrativo e não foi calibrado. A escolha de atendimento ao consumidor para pedidos gerais não é uma alternativa em caso de erro. A classificação pode estar errada. As recomendações dependem do modelo e só entram no carrinho quando o usuário as aceita.

## Pré-requisitos

- Uma assinatura do Azure e permissão para criar recursos e atribuições de função, além de acesso de Foundry Project Manager para implantar o agente. Consulte a [referência de permissões](https://learn.microsoft.com/en-us/azure/foundry/agents/concepts/hosted-agent-permissions).
- Azure CLI, [Azure Developer CLI](https://learn.microsoft.com/en-us/azure/developer/azure-developer-cli/install-azd) 1.36 ou posterior, e as extensões atuais `azure.ai.agents` e `azure.ai.projects`. Instale o pacote de extensão do Foundry com `azd extension install microsoft.foundry`.
- Uma região e cota com suporte a agentes hospedados do Foundry, Microsoft-Decision-1.1 e GPT-5. Verifique a [disponibilidade dos modelos](https://learn.microsoft.com/en-us/azure/foundry/foundry-models/concepts/models-sold-directly-by-azure-region-availability) e os [limites de agentes hospedados](https://learn.microsoft.com/en-us/azure/foundry/agents/concepts/limits-quotas-regions). Revise versões de modelo, SKUs e capacidade em `azure.yaml` antes de provisionar.
- A criação de recursos do Azure, computação do agente, inferência de modelo, registro e monitoramento podem gerar custos. `GlobalStandard` pode processar inferência fora da região do recurso. Esta amostra não é uma configuração de segurança ou rede de produção.

## Implantar quando estiver pronto

A configuração já versionada provisiona um **novo** projeto do Foundry, as duas implantações de modelo e um agente hospedado baseado em contêiner. Nenhum recurso é criado até que esses comandos sejam executados. No diretório do repositório:

```powershell
az login
azd auth login
azd env new foundry-orchestration-demo
azd provision
```

Escolha a assinatura e a região pretendidas quando solicitado. Verifique se o projeto tem o Application Insights conectado antes da primeira invocação remota, seguindo o [guia rápido de agente hospedado](https://learn.microsoft.com/en-us/azure/foundry/agents/quickstarts/quickstart-hosted-agent). Revise os recursos provisionados e os custos antes de implantar:

```powershell
azd deploy
azd ai agent show
azd ai agent invoke "Quero planejar um voo de São Paulo para Lisboa."
azd ai agent invoke "Como escolher um carro para alugar durante minha viagem?"
azd ai agent invoke "Preciso de ajuda com uma reclamação sobre minha viagem."
```

O terceiro exemplo pode selecionar serviço ao consumidor, mas as respostas do modelo não são determinísticas. O `azd deploy` compila e envia a imagem para um registro, cria a versão do agente hospedado e configura sua identidade. O endpoint do projeto é injetado pelo Foundry; não coloque credenciais no contêiner ou no `azure.yaml`. A API de decisão usa o endpoint de **recurso** do Foundry derivado desse endpoint de projeto. Se a inferência retornar 403, verifique se a identidade do agente tem permissão para inferência de decisão tanto no nível do projeto quanto no nível do recurso; veja [autenticação do modelo de decisão](https://learn.microsoft.com/en-us/azure/foundry/foundry-models/how-to/use-foundry-models-microsoft-decision) e conceda apenas a função necessária.

Os nomes das implantações são `decision-1-1` e `gpt-5`. Para usar nomes diferentes ou um modelo de chat diferente, atualize as entradas correspondentes de implantação e de agente em `azure.yaml` juntas. A versão do modelo e o SKU devem estar disponíveis na região selecionada. A implantação de decisão deve permanecer Microsoft-Decision-1.1.

## Desenvolvimento local

Recomenda-se Python 3.13 ou posterior. No PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python -m unittest discover -s tests -v
```

Os testes simulam o Azure e não exigem credenciais nem provisionam recursos. Os testes da interface usam SQLite por padrão. Para testá-los contra PostgreSQL, defina `ROTA_TEST_DATABASE_URL` para um banco **de teste** dedicado; o usuário precisa criar e excluir esquemas temporários. Não use credenciais ou banco de produção nos testes.

Para uma execução local ativa, defina o endpoint do projeto a partir do portal do Foundry e autentique-se com `az login`; sua identidade precisa de acesso de inferência a ambas as implantações:

```powershell
$env:FOUNDRY_PROJECT_ENDPOINT = "https://<resource>.services.ai.azure.com/api/projects/<project>"
$env:DECISION_MODEL_DEPLOYMENT = "decision-1-1"
$env:CHAT_MODEL_DEPLOYMENT = "gpt-5"
.\.venv\Scripts\python main.py
```

Para iniciar a interface local, configure as mesmas variáveis e autenticação acima, uma chave JWT de pelo menos 32 bytes e um servidor SMTP real. Por exemplo:

```powershell
$env:JWT_SECRET = "<chave-aleatoria-de-pelo-menos-32-bytes>"
$env:ROTA_DB_PATH = "C:\dados\rota.sqlite3"
$env:SMTP_HOST = "<servidor-smtp>"
$env:SMTP_PORT = "587"
$env:SMTP_SECURITY = "starttls"
$env:SMTP_FROM = "<remetente-autorizado>"
$env:SMTP_USERNAME = "<usuario-smtp>"
$env:SMTP_PASSWORD = "<senha-smtp>"
.\.venv\Scripts\python web.py
```

Crie o diretório do banco antes de iniciar. Guarde a chave e as credenciais fora do repositório; use uma chave aleatória estável entre reinícios. O SMTP aceita `starttls` (padrão) ou `ssl`; `none` só é permitido para um servidor local de teste. Usuário e senha SMTP podem ser omitidos juntos quando o servidor não os exigir.

Como alternativa ao SMTP, configure `EMAIL_PROVIDER=azure`, `AZURE_COMMUNICATION_ENDPOINT` e `AZURE_COMMUNICATION_SENDER` para usar Azure Communication Services Email com uma identidade Azure autorizada e domínio verificado. O serviço deve confirmar a operação antes de o aplicativo informar que o código foi enviado. A Microsoft anunciou a [descontinuação do ACS Email em 30 de setembro de 2028](https://learn.microsoft.com/azure/communication-services/acs-retirement-and-breaking-changes-guide); planeje a migração.

Abra `http://127.0.0.1:8080`. A interface chama Azure diretamente pelo servidor local, não pelo endpoint hospedado; mantenha o servidor vinculado ao localhost. O login cria a conta após verificar o código de seis dígitos, válido por 10 minutos. As sessões JWT expiram após 12 horas. Os dados antigos do navegador não são importados automaticamente, pois não possuem um proprietário autenticado. Ao selecionar uma recomendação ela é adicionada ao plano da conversa atual, sem efetuar qualquer reserva. Clique no diagrama para ver as probabilidades retornadas pelo Decision.

Para o Azure Container Apps, configure `ROTA_DATABASE_URL` com a URL PostgreSQL em um segredo do aplicativo, `ROTA_COOKIE_SECURE=true`, `ROTA_PUBLIC_ORIGIN` com a origem HTTPS pública exata, entrega de e-mail e uma chave JWT protegida e estável. A conexão PostgreSQL exige TLS com verificação de certificado e nome do servidor. As réplicas devem usar o mesmo banco e chave JWT. Use uma conta de banco dedicada e restrinja o acesso de rede; provisionar o banco gera custos.

Em Container Apps com ingress HTTP direto, `ROTA_TRUST_CONTAINER_APPS_PROXY=true` usa o endereço mais à direita de `X-Forwarded-For` para limitar pedidos de código. Ative essa opção apenas quando todas as solicitações chegarem pelo ingress do Container Apps; entradas anteriores do cabeçalho podem ser fornecidas pelo cliente e não são confiáveis. Sem ela, o limite usa o endereço da conexão direta, que pode ser compartilhado pelo proxy.

Sem `ROTA_DATABASE_URL`, o aplicativo usa SQLite. Não use o sistema de arquivos efêmero de um Container App para persistir dados nem compartilhe SQLite entre réplicas por Azure Files sem validar a confiabilidade das travas.

Em outro terminal:

```powershell
$body = @{ input = "Como escolher um hotel para minha viagem?"; stream = $false } | ConvertTo-Json
Invoke-RestMethod -Uri http://localhost:8088/responses -Method Post -ContentType "application/json" -Body $body
```

A execução ativa chama o Azure e gera custos de inferência. Também é um teste de fumaça para a implantação hospedada: invoque os mesmos pedidos com `azd ai agent invoke` e confirme que cada resposta inclui `Selected agent:` e um texto útil do especialista. Inspecione erros e `azd ai agent monitor --follow` se uma chamada falhar. O monitoramento pode conter conteúdo do cliente; restrinja o acesso e evite entradas de demonstração sensíveis.

## Limpeza

Ao terminar, inspecione o ambiente `azd` ativo e seus recursos, e só então execute `azd down` se pretender excluir os recursos criados por ele. Isso pode excluir todo o grupo de recursos associado e seu conteúdo. Verifique a exclusão no portal do Azure. Consulte a [referência do azure.yaml](https://learn.microsoft.com/en-us/azure/foundry/agents/concepts/azure-yaml-reference) para detalhes do ciclo de vida.
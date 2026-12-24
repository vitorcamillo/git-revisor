# git-revisor

**Português** · [English](README.en.md)

[![CI](https://github.com/vitorcamillo/git-revisor/actions/workflows/ci.yml/badge.svg)](https://github.com/vitorcamillo/git-revisor/actions/workflows/ci.yml) ![MIT](https://img.shields.io/badge/licen%C3%A7a-MIT-green) ![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white) ![Git](https://img.shields.io/badge/Git-hooks-F05032?logo=git&logoColor=white)

O `git-revisor` adiciona revisão automatizada de commits por IA aos hooks do Git. Ele atende desenvolvedores que querem barrar pushes com defeito antes de enviar, e combina checks determinísticos com revisão de diff e correção isolada em worktree.

![Demonstração do git-revisor](docs/demo.png)

*O git-revisor barrando um push: os testes falham e o commit fica reprovado até ser corrigido.*

## Sumário

- [Recursos](#recursos)
- [Início rápido](#início-rápido)
- [Uso](#uso)
- [Configuração](#configuração)
- [Como funciona](#como-funciona)
- [Limitações e uso responsável](#limitações-e-uso-responsável)
- [Contribuição](#contribuição)
- [Licença](#licença)

## Recursos

- Bloqueia o push de commits reprovados antes que o defeito chegue ao remoto.
- Roda testes e lint em worktrees do commit, sem tocar na árvore de trabalho.
- Detecta comandos de teste de projetos pytest, Maven, npm, Go e Cargo.
- Encaminha a correção a um worker externo em worktree isolado quando há reprovação.
- Submete toda correção aos mesmos checks e a uma nova revisão antes de aceitar.
- Libera mudanças só de documentação e arquivos gerados sem chamar a IA.
- Expõe estado e relatórios por `git revisor status` para auditoria posterior.

## Início rápido

Requisitos:

- Linux com Python 3.10 ou mais recente e Git.
- Bash, `readlink` e `flock` disponíveis no `PATH`.
- Wrappers externos de IA instalados e configurados no `PATH`: `codex-ask`, `claude-ask`, `muse-ask` e `zcode-worker` como revisores, na ordem da lista `~/.config/git-revisor/ordem.json` (a mesma do painel e da correção), e, em sequência de fallback, `zcode-worker`, `muse-ask`, `codex-ask` e `claude-ask` como workers. Wrappers disponíveis em [worker-ask-router](https://github.com/vitorcamillo/worker-ask-router).

Clone e prepare o ambiente:

```bash
git clone https://github.com/vitorcamillo/git-revisor.git
cd git-revisor
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
```

Para instalar os hooks e o comando `git revisor`:

> **Atenção:** `instalar` configura `core.hooksPath` na configuração global do Git e cria links para os hooks e para `~/.local/bin/git-revisor`. Se `core.hooksPath` global já estiver configurado para outro caminho, a instalação para sem sobrescrevê-lo.

```bash
python3 git_revisor.py instalar
```

Confira a instalação e o estado no repositório:

```bash
export PATH="$HOME/.local/bin:$PATH"
git revisor status
```

Para desligar o revisor apenas no repositório atual:

```bash
git revisor desligar
```

## Uso

Todos os comandos usam a forma `git revisor <subcomando>`, resolvida pelo executável `git-revisor` instalado em `~/.local/bin`.

| Comando | Efeito |
| --- | --- |
| `revisar <sha>` | Revisa o commit (e o lote pendente) imediatamente. |
| `revisar-adiado <sha>` | Aguarda o debounce e revisa, ignorando commits já cobertos por um commit mais novo. |
| `corrigir <sha>` | Executa o fluxo de correção do worker em primeiro plano. |
| `corrigir-push <sha>` | Executa a correção de um push em segundo plano. |
| `retentar-push <sha>` | Aguarda a máquina liberar e reenvia um push segurado por infra ou lock. |
| `retomar [--todos]` | Retoma retentativas de push e correções em segundo plano cujo processo morreu (reinício, travamento): até 3 vezes; correção só com menos de 24 h, branch no mesmo commit e remoto parado. `--todos` cobre todos os repositórios conhecidos. |
| `suite-completa <sha>` | Roda a suíte completa da árvore em segundo plano. |
| `qa <sha>` | Roda o QA cliente de um sha já empurrado. |
| `pendentes` | Re-revisa os commits que ficaram inconclusivos. |
| `status [<sha>]` | Mostra o resumo do repositório ou o relatório de um commit. |
| `ligar` | Ativa o revisor neste repositório (`revisor.enabled=true`). |
| `desligar` | Desativa o revisor neste repositório (`revisor.enabled=false`). |
| `instalar` | Instala os hooks globais e o comando `git-revisor`. |
| `desinstalar` | Remove os hooks e o comando criados pelo `instalar`. |
| `limpar` | Arquiva as branches `revisor/*` e apaga tentativas antigas. |

Exemplos:

```bash
git revisor revisar HEAD
git revisor status
git revisor status abc1234
REVISOR_PULAR=1 git push
```

## Configuração

Os comandos externos de IA podem ser substituídos por variáveis de ambiente `REVISOR_CMD_*`. Não coloque tokens ou segredos em arquivos versionados.

| Variável | Padrão | Efeito |
| --- | --- | --- |
| `REVISOR_CMD_REVISAR` | — (segue a lista) | Sem a variável, a revisão percorre as famílias na ordem de `correcao` em `~/.config/git-revisor/ordem.json`, com o modelo e o esforço de `modelos` (sem o arquivo: codex → claude → muse → glm). Família sem cota ou sem wrapper no `PATH` é pulada; cota (75) ou timeout (124) passa para a próxima; outro erro para. Com a variável, usa só esse comando (`<cmd> --mode review`). `git revisor modelos` mostra o que vale. |
| `REVISOR_CMD_WORKER` | `zcode-worker --model GLM-5.4 --effort max --timeout 1500` | Primeiro worker da cadeia de correção. |
| `REVISOR_CMD_WORKER_MUSE` | `muse-ask --model muse-wonder-1.0 --effort max --timeout 1500` | Worker seguinte na cadeia de correção. |
| `REVISOR_CMD_GITLEAKS` | `gitleaks` | Detector de segredos; sem ele no `PATH`, o pre-push segue. |
| `REVISOR_PULAR` | — | Com `1`, envia o push sem revisão. |
| `REVISOR_ENSAIO` | — | Com `1`, trata o push como ensaio: revisa, mas não agenda reenvio, não corrige e não roda QA. O `--dry-run` (ou `-n`, inclusive por alias) já é reconhecido pela linha de comando do Git; use a variável, junto com `--dry-run`, quando outro programa chama o hook. Sozinha ela não impede o envio. |
| `REVISOR_SEM_CORRECAO` | — | Com `1`, o push interno não corrige de novo. |
| `REVISOR_TEMPO_REVISOR` | `1500` | Timeout em segundos das chamadas ao revisor. |
| `REVISOR_TEMPO_WORKER` | `1800` | Timeout em segundos das chamadas ao worker. |

Os checks determinísticos e o comportamento por repositório saem da configuração local do Git (`git config`). Sem `revisor.check` configurado, a detecção automática procura projetos pytest, Maven, npm, Go e Cargo.

| Chave | Padrão | Efeito |
| --- | --- | --- |
| `revisor.enabled` | `true` | Com `false`, desliga tudo neste repositório. |
| `revisor.check` | — | Comandos determinísticos (vários valores), rodados em worktree do commit; falha reprova a mudança. |
| `revisor.checkTimeout` | `1200` | Segundos por comando de check. |
| `revisor.checkRapido` | `true` | Filtro rápido antes da IA; com `false`, o filtro é desligado. |
| `revisor.checkFinal` | `completo` | Com `selecionado`, o check final roda só os testes ligados ao diff. |
| `revisor.envioRapidoHerdado` | `true` | Push só com commits de aprovação reaproveitada (rebase sem mudança) roda o check final selecionado e envia; a suíte completa da árvore nova roda em fundo e, se falhar, o próximo push roda a completa. Com `false`, segue `revisor.checkFinal`. |
| `revisor.travaPorBranch` | `false` | Com `true`, revisões de branches diferentes do mesmo repositório rodam ao mesmo tempo, e a mesma branch entra em fila; checks continuam limitados por `revisor.vagasChecks`; push com várias refs e `pendentes` usam a trava do repositório inteiro. |
| `revisor.autoCheck` | `true` | Com `false`, desliga a detecção automática de testes. |
| `revisor.ordem` | `ia-primeiro` | Com `check-primeiro`, o check completo roda antes da IA. |
| `revisor.autopush` | `false` | Com `true`, empurra sozinho após aprovar ou aplicar a correção. |
| `revisor.segundoPlano` | `false` | Com `true`, cada commit é revisado ao ser criado; senão, só no push. |
| `revisor.qa` | `true` | Com `false`, desliga o QA cliente neste repositório. |
| `revisor.qaCorrigir` | `true` | Com `false`, desliga a correção automática do QA. |
| `revisor.baixoRisco` / `revisor.altoRisco` | — | Globs extras que se somam às listas internas de triagem por risco. |
| `revisor.rodadas` | `2` | Máximo de tentativas de correção do worker. |
| `revisor.ancora` | `true` | Com `false`, o push seguinte a uma reprovação volta a revisar o intervalo inteiro do zero, sem o relatório anterior. |

Exemplos:

```bash
git config --add revisor.check "pytest -q"
git config revisor.checkTimeout 600
git config revisor.checkFinal selecionado
git config revisor.autopush true
```

`revisor.aprovacaoPorPatch` (padrão `true`): commit rebaseado sem mudança de conteúdo herda a aprovação do sha anterior (impressão do patch + mensagem, mais estrita que `git patch-id`); gitleaks e checks rodam de novo; conflito resolvido à mão muda a impressão e é revisado de novo; registro em `.git/revisor/relatorios/<sha>.md` e no log. A mesma impressão reaproveita a reprovação: push cujos commits novos são idênticos (patch e mensagem) aos de um push já reprovado recebe o mesmo relatório sem nova revisão e segue para a correção; mudar o código ou a mensagem volta à revisão normal.

## Como funciona

- Os hooks de commit e push chamam o revisor. No push, os commits ainda não aprovados são revisados antes do envio; uma reprovação bloqueia o push.
- Checks determinísticos, como testes e lint, rodam em worktrees do commit. Por padrão, o projeto tenta detectar testes conhecidos; também é possível configurar comandos por repositório. Uma falha de check reprova a mudança.
- Mudanças classificadas como baixo risco podem passar sem revisão de IA, mas os checks configurados ou detectados continuam sendo considerados.
- Quando há reprovação, o worker prepara uma correção isolada em worktree. A correção também passa pelos checks e por uma revisão independente antes de ser aceita.
- Revisão ancorada: toda reprovação da IA (push, grupo ou rodada de correção) fica registrada por par de árvores em `.git/revisor/ancoras/`. O push seguinte que ainda contém o commit reprovado, sobre a mesma base, é revisado com o relatório anterior e a lista das linhas alteradas desde ele: reprova só por achado anterior não resolvido, problema novo nas linhas alteradas ou ALTA em qualquer ponto, e cobra o `Aceite:` apenas dos commits posteriores. Sem registro, com outra base ou com mudança grande demais, a revisão é completa.
- O pre-push também bloqueia o envio quando o `gitleaks` encontra possível segredo no histórico do push.
- Critérios de aceite: uma seção `Aceite:` no corpo da mensagem do commit (cabeçalho sozinho na linha, itens `1.`, `1)`, `-` ou `*`, linha em branco encerra) é entregue ao revisor de IA. Critério não atendido pelo diff reprova o push e o relatório traz `ACEITE: atendidos/conferidos` (critério que o revisor não consegue conferir não vira achado). Limites: mudança só de baixo risco não passa pela IA, e em diff dividido em várias partes uma conferência final confere no repositório os critérios que nenhuma parte reprovou.
- Commits grandes demais para revisão automática exigem revisão manual. Consulte `git revisor status` para ver o estado e os relatórios disponíveis.
- Push que espera mais de 30 s pelo lock de revisão ou de checks reconfere o remoto antes de revisar ou rodar check: commit já no remoto (igual ou ancestral) libera sem check; remoto que andou e deixou o push não fast-forward imprime `PUSH_OBSOLETO` e bloqueia sem gravar reprovação nem disparar correção; `PUSH_SUBSTITUIDO` indica que a branch da retentativa andou e o próximo push cobre. O `retentar-push` reconhece esses marcadores, e `git revisor status` lista a fila do lock de checks (posição, pid, tempo de espera, repositório e se está esperando o lock ou rodando check).

## QA cliente

Após um push aprovado, o revisor pode rodar um QA que usa o produto como cliente (navegador sem janela, API, erros forçados). Ele lê os critérios `Aceite:` dos commits e devolve achados com prova; um verificador independente reexecuta as provas e só o confirmado vale. Nunca bloqueia o push e é ligado por padrão.

O roteiro do QA vem, nesta ordem: `.revisor/qa.md` versionado no commit; senão `.revisor/qa/roteiro.md` local (editável à mão); senão é gerado automaticamente lendo o repositório (alvos do próprio produto, jornadas sem login, proibições e linha `ESPERA:`) e gravado nesse arquivo local. Os arquivos antigos de `.git/revisor/qa/roteiro.md` e `.git/revisor/qa/armadilhas.md` são migrados na primeira leitura. Para sobrescrever, edite o arquivo local ou commite `.revisor/qa.md` (que tem prioridade); o conteúdo gerado nunca é executado como shell (o `LOCAL_SUBIR` de um roteiro gerado só roda se a linha aparece literalmente num arquivo versionado do commit, fora de `.revisor/`; para aceitar outra, apague o cabeçalho de gerado do `.revisor/qa/roteiro.md`). Se o repositório não tem produto usável de fora (biblioteca, script, CLI sem servidor), a geração responde `SEM_ALVO:` e o QA sai PULADO, com marcador local de 30 dias (enquanto vivo, nem dispara; `git revisor status` mostra `qa: sem alvo`).

A pasta `.revisor/qa/` guarda, na árvore de trabalho (nunca é adicionada ao índice nem commitada): `roteiro.md` (roteiro gerado ou escrito à mão), `armadilhas.md` (falsos positivos aprendidos) e `comportamentos.md` (bugs que escaparam, ver `qa escapou`). Relatórios, `baixa.md`, `sem-alvo` e marcadores continuam em `.git/revisor/qa/`.

Quando o roteiro traz o bloco `LOCAL_*`, o QA sobe uma instância local do próprio commit (exportado com `git archive` para uma cópia temporária, nunca um worktree) e a mantém viva durante o QA e o verificador:

```
LOCAL_SUBIR: <linha de shell que sobe o produto>
LOCAL_URL: http://localhost:<porta>
LOCAL_PRONTO: <URL local que responde quando pronto>   (opcional; padrão LOCAL_URL)
LOCAL_CONTA: <arquivo do repositório e campo da conta de teste>   (opcional)
LOCAL_BLOQUEAR: <regex de caminho proibido além de pagamento>     (opcional)
```

O host precisa ser `localhost`, `127.0.0.1` ou `[::1]`; caso contrário o bloco é ignorado. A instância segura o lock global de checks (uma por máquina, espera `REVISOR_QA_LOCAL_LOCK`), grava a saída em `.git/revisor/qa/local-<sha7>.log` (teto de 5 MB) e é encerrada por inteiro (SIGTERM, depois SIGKILL) ao fim do `cmd_qa`, inclusive em erro ou timeout. Pronta, o relatório registra `LOCAL: <url> (pronta em <n> s)` e o QA e o verificador recebem a URL, a conta de teste e `LOCAL_FONTE` (caminho da cópia do commit, onde está o arquivo citado em `LOCAL_CONTA`); sem prontidão, o QA segue com a parte pública e o relatório registra `LOCAL: indisponível (<motivo>)`.

Guarda de pagamento: o QA e o verificador nunca recebem a porta da aplicação. Recebem a de uma guarda do revisor, que repassa tudo e recusa com 403 a ação de pagamento: método de escrita cujo caminho fale de pagamento (`pagar`, `pagamento`, `pay`, `checkout`, `pix`, `boleto`, `cobran`, `charge`, `purchase`, `billing`, `stripe`, `cartão`, `card`) ou case `LOCAL_BLOQUEAR`, e GET/HEAD que, além disso, tenha verbo de ação (`gerar`, `criar`, `confirm`, `finaliz`, `captur`, `process`, `submit`, `approve`...): `/pix/gerar` cai, `/checkout` passa. Em qualquer alvo, dado de cartão na query ou no corpo (13 a 19 dígitos com 1º dígito de bandeira e dígito verificador válido, ou campo `cvv`, `cvc`, `card_number`, `numero_cartao`, `security_code`) também cai, o que pega pagamento cujo caminho não diz nada. A guarda de alvo público é somente leitura: só GET/HEAD/OPTIONS passam, `Authorization` é recusado e query com campo ou valor sensível (senha, token, CPF formatado, e-mail, telefone, cartão) também; o relatório grava só o caminho, sem a query. Há uma guarda para a instância local e outra para cada origem http(s) do roteiro (até 5); destino https público é verificado por certificado. A guarda reescreve `Location`, `Set-Cookie` (sem `Domain`), `Origin`/`Referer` e a origem absoluta em corpo texto/JSON/JS/XML. Tetos de memória: corpo de requisição acima de 10 MiB recebe 413 (pagamento grande ainda é registrado), resposta do destino acima de 64 MiB vira 502 e conexão parada por 30 s é fechada. Ao fechar, a guarda derruba as conexões ainda abertas (cliente e destino) e espera as threads por até 12 s; conexão com o destino tem 10 s para abrir. No roteiro passado ao agente, a origem real é trocada pela da guarda, e a guarda de alvo público é marcada como produção no prompt. Cada tentativa barrada (do QA ou do verificador, mesmo com o QA falhando) vira `VIOLAÇÃO: ...` no relatório, com log e notificação, e o QA deve confessar o que fez de proibido numa linha `AVISO:`, que também vai ao relatório. O veredito não muda.

Rede fechada: `claude-ask --mode qa` roda cada comando Bash do agente no `qa-shell` (worker-ask), via `CLAUDE_CODE_SHELL_PREFIX`: um `bwrap --unshare-net` onde só existem as guardas, publicadas em 127.0.0.1 e ::1 por socket Unix (`REVISOR_QA_ALVOS=PORTA=/caminho.sock,...`). A porta real da aplicação, outros hosts e a internet ficam fechados (provado ao vivo com curl e com Chrome headless). O comando roda sob `qa-seccomp`: todo `connect()` é feito por um supervisor fora do filtro, e socket Unix por caminho só conecta se o inode estiver entre os sockets do namespace de rede do sandbox (`NETLINK_SOCK_DIAG`); socket do host, como docker.sock, IPC de agentes ou dbus, recebe EACCES mesmo se criado, renomeado ou com hardlink depois do início. Nome abstrato e socket criado dentro do sandbox continuam funcionando. O filtro também nega datagrama Unix, famílias fora de UNIX/INET/INET6/NETLINK, ptrace, `process_vm_*`, `pidfd_getfd`, io_uring, listener seccomp aninhado e syscalls x32. Nada é montado por cima de caminho do host; `/run` vira tmpfs vazio com só os alvos religados, como defesa extra. Alvo sem servidor ou ferramenta ausente faz o `qa-shell` sair 1 sem rodar o comando. Antes do primeiro QA de cada versão do Claude CLI, o `claude-ask` roda uma sonda (haiku roda `true`) e só aprova a versão se o comando passou pelo `qa-shell`; caso contrário sai 75 sem rodar o QA. A API do próprio CLI segue nativa, sem proxy. Limites: só x86_64; a sonda confere a versão, não cada execução; conexão da guarda presa em resolução DNS não entra no prazo de encerramento; número de 13 a 19 dígitos com dígito verificador válido é tratado como cartão.

A correção automática do QA é ligada por padrão: um achado ALTA/MEDIA confirmado aciona a correção, que precisa trazer um teste automatizado que reproduza o defeito, e o novo push passa por revisão e novo QA (até `REVISOR_QA_RODADAS`). Só `git config revisor.qaCorrigir false` desliga.

Para registrar um bug que escapou para o cliente (o QA seguinte tenta reproduzi-lo):

```bash
git revisor qa escapou "botão de salvar some no celular"
```

O texto é acrescentado a `.revisor/qa/comportamentos.md` com a data e o caminho é impresso; texto vazio sai com código 2.

Para desligar:

```bash
git config revisor.qa false
```

(`REVISOR_QA=0` no ambiente também desliga.)

A espera pelo remoto conter o commit vale sempre (teto `REVISOR_QA_ESPERA`). Sem `revisor.qaPronto`, depois dela aplica-se o restante da linha `ESPERA: <segundos>` do roteiro, contada do início da execução; com `qaPronto`, espera-se também a prontidão (e o `ESPERA:` não conta).

Opcional: `.revisor/qa-armadilhas.md` versionado lista falsos positivos conhecidos; o QA aprende outros sozinho em `.revisor/qa/armadilhas.md`.

| Variável | Padrão | Efeito |
| --- | --- | --- |
| `REVISOR_CMD_QA` | `claude-ask --mode qa --model haiku` | Agente que usa o produto como cliente (escolhido por medição com bugs plantados em 28/11: haiku 5/5, sonnet 4/5, codex 1/5). |
| `REVISOR_CMD_QA2` | `claude-ask --mode qa --model sonnet` | Agente reserva (outro modelo, mesma rede fechada) quando o principal está sem cota ou sem veredito. O Codex fica fora do QA: não aceita prefixo de shell e rede fechada exigiria proxy. |
| `REVISOR_CMD_QA_VERIFICAR` | `claude-ask --mode qa` | Verificador independente das provas. |
| `REVISOR_CMD_QA_ROTEIRO` | `codex-ask --mode plan` | Gerador do roteiro quando não há versionado nem local. |
| `REVISOR_CMD_QA_ROTEIRO2` | `claude-ask --mode plan` | Reserva do gerador quando o principal está sem cota (saída 75). |
| `REVISOR_QA_TIMEOUT` | `1500` | Timeout em segundos de cada chamada do QA. |
| `REVISOR_QA_ESPERA` | `1200` | Teto em segundos da espera (`ESPERA:` do roteiro ou remoto + `revisor.qaPronto`). |
| `REVISOR_QA_INTERVALO` | `20` | Intervalo em segundos entre sondagens da espera. |
| `REVISOR_QA_RODADAS` | `2` | Limite de rodadas de correção automática por cadeia. |
| `REVISOR_QA_LOCAL_TIMEOUT` | `900` | Teto em segundos da prontidão da instância local (`LOCAL_*`). |
| `REVISOR_QA_LOCAL_LOCK` | `1800` | Espera pelo lock global de checks antes de desistir da instância local. |
| `REVISOR_QA` | — | Com `0`, desliga o QA (ligado por padrão). |

Limites conhecidos: uma execução por repositório (push novo encerra a anterior de outro sha); `revisor.qaPronto` (linha de shell rodada em `sh -c` com `REVISOR_QA_SHA`, exit 0 libera) segura o QA até o ambiente ficar pronto; a correção automática é ligada por padrão (`git config revisor.qaCorrigir false` desliga; a correção passa por revisão e novo QA, até o limite de rodadas); só achado BAIXA confirmado vai para `.git/revisor/qa/baixa.md`, sem notificar.

As proibições do QA (pagamento, senha ou dado pessoal fora de host local, CAPTCHA, site de terceiros) valem por prompt, por rodar em diretório vazio e pela rede fechada acima; senha e dado pessoal em alvo público continuam só por prompt. A conta de teste só pode vir de seed/fixture/exemplo do próprio repositório, e a instância local é o único lugar onde o QA pode criar conta, entrar e enviar formulários; ela não herda variáveis do ambiente com cara de segredo (TOKEN, SECRET, SENHA, PASSW, API_KEY, CREDENTIAL, PRIVATE, COOKIE, `*_KEY`). A correção automática foi provada ao vivo num repositório de teste em 28/11/2026. Na rodada 0 o QA confirmou 7 achados. O worker corrigiu com teste, a revisão aprovou e o push saiu sozinho. A revalidação achou 2 novos e a rodada 1 corrigiu esses também. Na rodada 2 o limite (`REVISOR_QA_RODADAS`, padrão 2) parou a correção e só notificou.


## Limitações e uso responsável

- O git-revisor depende dos wrappers externos para revisão e correção por IA: não fornece modelos locais gratuitos nem funciona sem um revisor externo disponível.
- O uso pode enviar diffs e contexto do repositório ao provedor configurado e pode gerar custos conforme a conta, o modelo e as políticas desse provedor. Verifique as condições de privacidade e cobrança antes de habilitar os hooks.
- As decisões automáticas não substituem a revisão humana. Confira o diff, os resultados dos checks e qualquer correção proposta antes de considerar a mudança pronta.
- Mudanças grandes demais para revisão automática não são aprovadas pela ferramenta; revise manualmente ou envie com `REVISOR_PULAR=1 git push`.
- A configuração é local ao repositório e pode executar comandos do próprio projeto nos worktrees. Revise esses comandos antes de habilitar checks em código que não conhece.
- Antes de publicar logs, relatórios ou diffs, remova tokens, URLs privadas, nomes de clientes e dados pessoais.

## Contribuição

Contribuições são bem-vindas: veja [CONTRIBUTING.md](CONTRIBUTING.md) para preparar o ambiente, executar a suíte com `python -m pytest -q` e abrir issues e pull requests.

## Licença

Distribuído sob a [licença MIT](LICENSE).

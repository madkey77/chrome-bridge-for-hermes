# Chrome Bridge for Hermes Agent

**Não oficial: sem afiliação com a Nous Research.** (Unofficial — not affiliated with Nous Research.)

Deixe o seu Hermes Agent usar o seu próprio Chrome, com as contas em que você já está logado. Você
pede pelo celular (Telegram, app, web) ou pelo terminal; o Hermes mostra um card de aprovação no
mesmo chat; você responde **Só esta vez** ou **Nesta sessão**; e aí ele abre, lê, clica e digita nas
suas abas.

English: [README.md](README.md)

```
Hermes + este plugin                                      seu computador
  ferramentas chrome_* --> ponte  <===== WebSocket =====  extensão do Chrome
  card de aprovação no seu chat                           (a extensão é quem disca;
                                                           nada no seu computador escuta
                                                           na rede)
```

São duas partes:

- uma **extensão do Chrome** (`extension/`), que guarda as suas regras e as aplica; e
- um **plugin do Hermes** (`plugin/`), que dá ao Hermes as ferramentas `chrome_*`, roda a ponte e pede
  a sua aprovação.

O Hermes só consegue **apertar** as regras (colocar um site na lista de bloqueio). Afrouxar, ou
desligar a aprovação, só você faz, na página de configurações da extensão. O [SECURITY.md](SECURITY.md)
(em inglês) explica o que isso protege e o que não protege.

## Instalação

Três passos. Você precisa do Hermes Agent com suporte a plugins e do Chrome 116 ou mais novo.

1. **Instale a extensão.** Baixe `chrome-bridge-for-hermes-extension-<versão>.zip` da
   [última release](https://github.com/madkey77/chrome-bridge-for-hermes/releases/latest) e descompacte
   numa pasta onde ela possa ficar (o Chrome lê os arquivos dessa pasta; não apague). Abra
   `chrome://extensions`, ligue o **Modo do desenvolvedor**, clique em **Carregar sem compactação**
   (*Load unpacked*, no Chrome em inglês) e escolha a pasta descompactada.
2. **Instale o plugin.** Na máquina em que o Hermes roda:

   ```
   hermes plugins install madkey77/chrome-bridge-for-hermes#plugin
   ```

   Depois ative o plugin como o Hermes indicar (`hermes plugins`) e reinicie o Hermes.
3. **Peça ao Hermes para configurar o Chrome.** Em qualquer chat: *"configura o meu Chrome"*. O Hermes
   pergunta onde o Chrome está (abaixo), sobe a ponte e mostra um endereço e um código de uso único.
   Digite os dois no popup da extensão. Em seguida o Hermes faz um teste em `example.com` para você
   ver o card de aprovação, o aviso na página e o selo.

A extensão começa **desligada** e sem pareamento: nada alcança o seu navegador até você parear.

### Onde está o Chrome?

O Hermes pergunta, e você escolhe um destes três cenários.

| Cenário | Use quando | A ponte escuta em |
|---|---|---|
| **Mesmo computador** (padrão) | Chrome e Hermes no mesmo computador | `127.0.0.1` |
| **Outro computador, ou fora de casa** | O Chrome está em outra máquina | no endereço **Tailscale** da máquina do Hermes (`100.x.y.z`). Recomendado: é criptografado. Um endereço da rede de casa também funciona, com aviso: o pareamento e o login funcionam, mas o conteúdo das páginas trafega sem criptografia na rede de casa, e quem gravar o pareamento pode, com muito esforço, descobrir a chave fora da rede (veja o [SECURITY.md](SECURITY.md)) |
| **Hermes em Docker** | O Hermes roda num container | dentro do container, em todos os endereços; você publica a porta no host **só** em `127.0.0.1` ou no endereço Tailscale do host, com a linha `ports:` que o Hermes mostra. Nunca publique como `0.0.0.0` |

Abrir porta no roteador não é suportado, e a ponte se recusa a escutar em `0.0.0.0` ou `::` sem a opção
`--allow-any-address`. Só a configuração Docker passa essa opção, e antes confere que o Hermes roda mesmo num container.

## O que você vê

- **O card de aprovação**, no canal em que você está conversando. Ele diz os sites e o que o Hermes
  pretende fazer. *Só esta vez* vale para a tarefa (acaba após 20 minutos sem uso, 4 horas no máximo).
  *Nesta sessão* vale para a conversa, 24 horas no máximo. *Sempre* funciona como *Nesta sessão*.
  *Negar* diz não.
- **Um aviso na página** (*O Hermes está usando esta aba*, com o botão **Parar**) enquanto o Hermes
  trabalha numa aba, mais a barra "está depurando este navegador" do próprio Chrome.
- **Um selo** no ícone da extensão: conectado, erro ou desligado.
- **O popup**: liga/desliga, **Pausar** e **Retomar**, quantas conversas têm acesso, as últimas ações e
  **Nova versão X** quando há uma release nova.

O Hermes abre as próprias abas num grupo azul **Hermes**. Pausar, o botão Parar e cancelar a barra de
depuração do Chrome interrompem tudo na hora.

## Regras e onde mudar

Todas as regras ficam na extensão (**Configurações** no popup). O Hermes não abre essa página e não
consegue enfraquecer as regras.

| Configuração | Opções (a primeira é o padrão) |
|---|---|
| **Pedir permissão antes de o Hermes usar um site** | **Sempre**: cada tarefa ou conversa pede antes, inclusive para ler. **Só para ações**: ler é livre; clicar, digitar, navegar e abrir abas pedem. **Nunca** (pede confirmação): sites liberados não pedem aprovação |
| **Quais sites o Hermes pode usar** | **Todos, menos os bloqueados**: tudo, exceto a lista de bloqueio. **Só os sites liberados**: só os que você listar |
| **Regras de sites** | Por site: **Liberado**, **Pedir sempre** (toda tarefa pede; "nesta sessão" não é oferecido) ou **Bloqueado**. Vale também para subdomínios; `host:porta` limita a uma porta |
| **Aprovar no navegador** | Desligado. Ligado: o acesso só é dado por um clique numa janela que a extensão abre, nunca pelo chat do Hermes. Nenhum card aparece no chat, e nada aparece lá enquanto o pedido espera (até uns 5 minutos): você precisa estar no computador para responder |
| **Permitir em tarefas agendadas** | Desligado. Tarefas agendadas não têm ninguém para perguntar, então são recusadas. Ligado: **todo** caso sem ninguém para responder um card recebe acesso sem ele, só "só esta vez": tarefas agendadas, mas também chats em YOLO, `approvals.mode: off`, execuções `chat -q` de uma tacada e turnos de webhook ou API |
| **Procurar versões novas** | Ligado: uma vez por dia a extensão pergunta ao GitHub qual é a última release e avisa no popup. Nada é instalado sozinho |

De fábrica ficam bloqueadas as versões web dos apps de chat para onde o Hermes pode mandar os cards
de aprovação (Telegram Web, WhatsApp Web, `discord.com`, `app.slack.com`, Teams, `chat.google.com`,
`app.element.io` e Google Mensagens), para o Hermes nunca poder apertar **Aprovar** no próprio card
pelo seu navegador; também ficam bloqueados os endereços do próprio computador (`localhost`,
`127.0.0.1`, `[::1]`), e `accounts.google.com` fica em *Pedir sempre*. Na configuração, o Hermes vê
com quais apps de chat ele está configurado, pergunta em qual você responde os cards e bloqueia o
endereço web desse app (para um app hospedado por você, como o Mattermost, ele pergunta o endereço),
além do endereço do seu webapp do Hermes. Se você usa um desses sites e quer o Hermes nele, libere-o
na página de configurações, mas nunca o app onde você responde os cards do Hermes.

**O Gmail não fica bloqueado**, mas o Google Chat fica dentro dele: se você responde o Hermes pelo
Google Chat ou por e-mail no Gmail, liberar `mail.google.com` deixa o Hermes alcançar esses cards.
Marque `mail.google.com` como *Pedir sempre* (ou bloqueie).

Uma liberação vale para cada site do pedido e seus subdomínios (`github.com` também cobre
`gist.github.com`), e o card diz isso. Liberar um final de domínio inteiro, como `com.br` ou `co.uk`,
é recusado.

Travas fixas, que nenhuma configuração desliga: qualquer coisa que não seja `http` ou `https`
(`chrome://`, `file://`, `chrome-extension://`...), a Chrome Web Store e endereços IP de loopback ou
"qualquer endereço".

A lista **Acessos ativos** da página de configurações mostra qual conversa tem quais sites e por
quanto tempo, com um botão **Revogar** para cada um. O acesso nunca passa para outra conversa, para
uma tarefa agendada ou para um site que não estava no pedido. Um site em que o Hermes cai por
redirecionamento no meio da tarefa, fora do que você aprovou, é recusado (`APPROVAL_REQUIRED` no comando seguinte) e o
que ele já tinha lido daquela página é descartado. Se uma página que você abriu ou para a qual navegou
cai num site assim, o Hermes recebe de volta só o domínio.

**CAPTCHAs.** Por padrão o Hermes para e pede que você resolva o CAPTCHA no Chrome. Se você disser na
conversa que ele pode resolver ("pode resolver captchas"), ele tenta, no máximo duas vezes por CAPTCHA,
nos sites já liberados para a tarefa, e pede a você se não conseguir. Essa permissão vale só para
aquela conversa, e ele nunca usa serviço de quebra de CAPTCHA.

## As ferramentas

`chrome_status`, `chrome_tabs`, `chrome_open`, `chrome_close`, `chrome_navigate`, `chrome_read`,
`chrome_click`, `chrome_type`, `chrome_screenshot`, `chrome_wait`, `chrome_request_access` (o card
de aprovação), `chrome_block_site`, `chrome_pair` e `chrome_setup` (só durante a configuração, com a
sua confirmação). O plugin traz uma skill, `chrome-bridge`, que ensina o Hermes a usá-las. O protocolo
está em [docs/PROTOCOL.md](docs/PROTOCOL.md) (em inglês).

## Solução de problemas

| O que aparece | O que significa e o que fazer |
|---|---|
| O popup diz *Esperando a ponte* | O Hermes não está rodando, o endereço está errado ou (outro computador) os dois não estão na mesma rede Tailscale. Peça ao Hermes para rodar `chrome_status`. Depois de reiniciar o Hermes a extensão reconecta sozinha, sem parear de novo |
| *Esse código não confere* / *Esse código expirou ou já foi usado* / *Muitas tentativas erradas* | O código vale uma vez, por 10 minutos, e cinco erros o cancelam. Peça um novo ao Hermes (`chrome_pair`). Minúsculas, espaços e hífen faltando não atrapalham |
| *Protocol mismatch* | A extensão e o plugin são de versões diferentes. Atualize os dois para a mesma release |
| O Hermes diz `NO_EXTENSION` | O Chrome está fechado, ou a extensão está desligada ou sem pareamento. Abra o Chrome e ligue a extensão no popup |
| `APPROVAL_REQUIRED` | Normal: o Hermes precisa da sua aprovação para aquele site nesta conversa e mostra um card. O acesso de uma conversa nunca vale para outra |
| Nenhum card aparece e o Hermes diz que foi recusado | Ninguém podia responder um card (tarefa agendada, `chat -q` de uma tacada, webhook, ou aprovações do Hermes em off ou YOLO). Rode de um chat em que você está, ou ligue **Permitir em tarefas agendadas** na extensão se quiser sem supervisão |
| `BLOCKED_SITE` | O site está bloqueado pelas suas regras ou por uma trava fixa. Mude a regra na página de configurações se quiser; o Hermes não consegue |
| `BROWSER_APPROVAL_ON` / o Hermes espera por você | **Aprovar no navegador** está ligado: responda na janela que a extensão abriu (ou na notificação). Ela desiste em 5 minutos. Veja a nota do tempo limite abaixo |
| `PAUSED` | Você apertou Parar ou Pausar, ou cancelou a barra de depuração do Chrome. Aperte **Retomar** no popup |
| `CDP_ERROR`: *Another debugger is already attached* | O DevTools está aberto naquela aba. Feche-o |
| A captura de tela de uma aba escondida falha | Vá para a aba, ou o Hermes tenta de novo com `activate: true` |
| No Docker, a extensão não conecta | A porta do container precisa estar publicada no host: adicione a linha `ports:` que o Hermes mostrou e recrie o container. Com `network_mode: host`, use *mesmo computador* ou *Tailscale* |

O log da ponte é `bridge.log` na pasta de dados do plugin, `plugin-data/chrome-bridge/` dentro da
pasta do seu Hermes. Tokens e códigos de pareamento nunca são gravados nele.

## Limites conhecidos

- **`plugins.isolation: host`.** Se você roda os plugins do Hermes num processo separado, um
  **`/yolo` só daquele chat** não é visto pelo plugin, então o card de aprovação é aprovado
  automaticamente naquele chat. Não use `/yolo` junto com este plugin nesse arranjo, ou ligue
  **Aprovar no navegador** para a resposta não poder vir do Hermes. (`--yolo`, `approvals.mode: off` e
  execuções de uma tacada são detectados e recusados.)
- **"Sempre" no card.** Cada resposta *Sempre* acrescenta uma entrada `plugin_rule:chrome:...` em
  `command_allowlist` na configuração do Hermes. É inofensivo: ela nomeia uma conversa e um conjunto de
  sites mais um valor aleatório que nunca é reutilizado depois de 24 horas, então não casa com nada
  depois. Para limpar, apague essas linhas de `command_allowlist`.
- **Aprovar no navegador e o tempo limite das ferramentas do Hermes.** A janela de aprovação espera
  até 5 minutos, então o tempo limite por ferramenta do Hermes (as configurações `timeouts.tools.sequential_call` e
  `timeouts.tools.concurrent_batch`; o padrão de lote de 420 s, que também vem de
  `HERMES_CONCURRENT_TOOL_TIMEOUT_S`, serve) precisa ficar acima de uns 330 segundos, senão o Hermes desiste antes de você responder.
- **Nomes que apontam para o seu computador.** A trava dos endereços do seu computador confere o
  endereço escrito na URL. Um nome que resolve para ele (`localtest.me`, `*.nip.io`, DNS rebinding)
  não é pego, então não libere esses nomes.
- **Pareamento numa rede de casa comum.** Sem Tailscale, quem gravar o pareamento pode, com muito
  esforço, descobrir a chave fora da rede. Se suspeitar disso, pareie de novo. O Tailscale evita isso.
- **Riscos aceitos.** A extensão é instalada sem compactação, de uma pasta no seu disco, e o Hermes
  roda com o mesmo usuário que você. Qualquer coisa que escreva nessa pasta ou rode comandos como você
  pode alterar a extensão. O [SECURITY.md](SECURITY.md) diz o que isso significa e como reduzir.

## Atualização

A extensão avisa no popup quando há uma release nova; ela nunca instala nada. Para atualizar, baixe o
zip novo, substitua os arquivos da pasta que você carregou e aperte o botão de recarregar em
`chrome://extensions`. Atualize o plugin com `hermes plugins update`. Mantenha os dois na mesma
release.

## Desenvolvimento

```
./scripts/test.sh                      # suítes de Python e JS, e um teste de ponta a ponta no Chrome headless
bash scripts/check-private.sh          # procura dados pessoais na árvore
bash scripts/build-release.sh          # dist/chrome-bridge-for-hermes-extension-<versão>.zip, a partir do HEAD
```

O plugin e a ponte usam só a biblioteca padrão do Python (3.11 ou mais novo); a extensão não tem
dependências nem etapa de build. As notas sobre a API de plugins do Hermes que isto usa estão em
[docs/HERMES-PLUGIN-API-NOTES.md](docs/HERMES-PLUGIN-API-NOTES.md).

Licença MIT-0. Veja [LICENSE](LICENSE). Relatos de segurança: [SECURITY.md](SECURITY.md).

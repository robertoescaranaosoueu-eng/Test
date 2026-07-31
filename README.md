# Robux Monitor 24h

Aplicação desktop em Python que monitora os **Robux ganhos no dia**, os **Robux
pendentes** e o **saldo atual** dos seus grupos, usando os dados do Creator
Dashboard do Roblox — com interface moderna em CustomTkinter, histórico em
SQLite, gráficos e exportação.

Suporta **várias contas ao mesmo tempo**: cada cookie vira uma conta com os seus
próprios grupos, e todas são coletadas juntas na mesma atualização.

Também **avisa sozinho** (notificação do Windows ou Discord) quando cai uma venda
grande, quando a meta é batida ou quando o Roblox libera Robux pendentes — e roda
minimizado na bandeja enquanto isso.

Existem **dois modos de contagem**, selecionáveis nas configurações:

| Modo | Como funciona | Quando usar |
|---|---|---|
| **Diário** (padrão) | Do último reinício até agora. **Zera** todo dia no horário configurado (**21:00** por padrão). | Quer acompanhar "quanto ganhei hoje" e ver o contador recomeçar do zero à meia-noite. |
| **Rolante** | `agora − N horas` até `agora`, sempre. Atravessa a virada do dia sem zerar. | Quer sempre as últimas 24 h corridas, independente de que dia é. |

### Por que 21:00 e não meia-noite

O Roblox vira o dia em **UTC**. No horário de Brasília (UTC−3), isso acontece às
**21:00**. Zerar à meia-noite local deixaria a contagem do app três horas fora
de sincronia com o que o Creator Dashboard mostra — você veria um número e o
Roblox outro, sem motivo aparente.

Com o padrão em 21:00, o período do app começa exatamente em `00:00 UTC` e bate
com o dia do Roblox. Quem preferir outro horário muda em Configurações; quem já
usava o app com 00:00 é migrado automaticamente (com aviso na tela) e o
histórico é refeito com o novo limite.

O **rótulo do dia** vem do meio do período, não do início: o período que vai das
21:00 de 24/07 às 21:00 de 25/07 passa 21 das 24 horas dentro do dia 25, então é
chamado de 25/07 — a mesma data que o Roblox usa.

Às 20:59 o total é o do dia inteiro; um minuto depois, às 21:00, ele volta a
zero e a contagem recomeça. O app detecta a virada em até **1 segundo**: zera os
cartões e já dispara uma coleta nova, sem você precisar clicar em nada. Um
contador no cabeçalho mostra quanto falta (`Zera em 03:24:12`).

No modo **rolante**, se agora for 24/07/2026 15:37 (Brasília), o programa
considera de 23/07/2026 15:37 até 24/07/2026 15:37.

Em nenhum dos dois o código usa `date.today()` para filtrar: tudo passa por uma
única função (`AppSettings.current_window`) e é comparado por instante absoluto.

---

## A interface

Cinco seções numa barra lateral fixa. A anterior empilhava cabeçalho, faixa
comparativa, meta, sete cartões e **oito abas** na mesma tela — tudo visível ao
mesmo tempo, com nada em destaque. Agora só a seção escolhida ocupa o espaço.

```
┌──────────────┬────────────────────────────────────────────────────────────┐
│              │  Início                          Última atualização: 14:32 │
│ Robux Monitor│  Como está o seu dia                  [ Atualizar agora ]  │
│ Dia · zera   │ ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━ │
│   às 21:00   │  24 vendas · 12.430 Robux (desde 21:00).                   │
│              │ ┌────────────────────────────────────────────────────────┐ │
│ ▌  Início    │ │ DESDE 21:00                                            │ │
│    Vendas    │ │ 12.430  ▲ 22%                    Dia: 26/07 21:00  →   │ │
│    Gráficos  │ │ R$ 255,06                             27/07 14:32      │ │
│    Saldos    │ │ ▲ 22% vs 10.180                                        │ │
│    Ajustes   │ └────────────────────────────────────────────────────────┘ │
│              │  Meta: 12.430 de 20.000 (62%) ▁▁▁▁▁▁▁▁▁▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓  │
│              │ ┌──────────────┐┌──────────────┐┌───────────────────────┐ │
│              │ │ ONTEM        ││ ATÉ ESTA HORA││ PROJEÇÃO DO DIA       │ │
│              │ │ 6.025  25/07 ││ 10.180       ││ 18.400  ▲ 43% vs ontem│ │
│              │ └──────────────┘└──────────────┘└───────────────────────┘ │
│              │ ┃ SALDO         ┃ PENDENTES     ┃ VENDAS                  │
│              │ ┃ 11.993        ┃ 64.096        ┃ 24                      │
│ ─────────────│ ┃ R$ 246,10     ┃ R$ 1.315      ┃ 18 novas da API         │
│ SALDO        │ ┃ MÉDIA/VENDA   ┃ MAIOR VENDA   ┃ MENOR VENDA             │
│ 11.993       │ ┃ 518           ┃ 500           ┃ 25                      │
│ R$ 246,10    │ ┌────────────────────────────────────────────────────────┐ │
│              │ │ ÚLTIMAS VENDAS                            ver todas  → │ │
│ Zera em      │ │ 14:32  Chapéu Dourado Raro      UGC              250   │ │
│  03:24:12    │ │ 14:18  Game Pass VIP            Game Pass        500   │ │
└──────────────┴────────────────────────────────────────────────────────────┘
```

### Como as seções se organizam

| Seção | O que tem dentro | Antes eram |
|---|---|---|
| **Início** | O número do dia em destaque, meta, comparação com ontem, seis cartões e as últimas vendas | a faixa + os cartões, espremidos acima das abas |
| **Vendas** | Lista · Ranking · Por tipo | 3 abas separadas |
| **Gráficos** | Do dia · Dia a dia · Mapa de calor | 2 abas separadas |
| **Saldos** | Por grupo · Comparar · Coletas | 2 abas separadas |
| **Ajustes** | Contas, site, alertas, resumo, dinheiro, diagnóstico e arquivos | 1 aba |

Abaixo do menu fica o seletor **MOSTRANDO**, que recorta todas as seções para um
grupo só — veja [Ver um grupo de cada vez](#ver-um-grupo-de-cada-vez).

Trocar de sub-aba não recria widget nenhum: a tabela mantém filtro, ordenação
e posição de rolagem ao ir e voltar. E os gráficos continuam nascendo só no
primeiro clique — seis figuras do matplotlib custam caro para desenhar, e não
faz sentido pagar isso por quem nunca abre a seção.

### O que mudou no visual

- **Um número manda na tela.** O total do dia aparece em 46 px, com o valor em
  dinheiro logo abaixo. Antes ele era o terceiro de sete cartões idênticos.
- **Cartões com barra colorida à esquerda** em vez de números coloridos: com
  seis lado a lado, colorir o valor inteiro virava arco-íris e todos gritavam
  ao mesmo tempo.
- **Menu com dois sinais de seleção** — bloco à esquerda e fundo azulado. Só a
  cor do texto seria fraco demais num tema escuro.
- **Tabelas mais respiráveis**: linhas de 31 px (eram 27), fonte um ponto
  maior, listras alternadas em todas elas e cabeçalho sem relevo.
- **O saldo fica no rodapé da barra lateral**, visível em qualquer seção — é o
  único número que continua valendo fora do Início.
- **A barra de progresso virou uma linha de 3 px** colada na divisória, em vez
  de ocupar uma faixa do cabeçalho.
- **O Início rola** quando a tela é pequena, então nada aparece cortado pela
  metade em notebook nenhum. Em tela grande a barra de rolagem nem aparece.

Os tons continuam sendo os mesmos do módulo de gráficos, de propósito: assim a
figura do matplotlib se funde ao cartão que a contém, em vez de aparecer como
um retângulo de cor ligeiramente diferente colado no meio da tela.

### A faixa de comparação

Três cartões respondem às perguntas do dia a dia sem exigir nenhum clique:

- **Ontem (dia completo)** — o total do período de 21:00 a 21:00, ou seja, o dia
  que o Roblox fechou. Não é um recorte de meia-noite a meia-noite, que não
  existiria em lugar nenhum.
- **Até esta hora, ontem** — a base justa de comparação: se agora são 15h, é
  quanto ontem tinha rendido até as 15h.
- **Projeção do dia** — onde o dia termina se o ritmo se mantiver, e como isso
  se compara com ontem. Nas duas primeiras horas do período ela não aparece:
  uma venda grande logo após o reinício projetaria um dia irreal.
- Cada um traz também o valor **em dinheiro**, pela taxa do DevEx (ver
  [Quanto isso vale em dinheiro](#quanto-isso-vale-em-dinheiro-devex)).

---

## Sumário

- [A interface](#a-interface)
- [Ver do celular (o site)](#ver-do-celular-o-site)
- [Painel 24 horas na nuvem](#painel-24-horas-na-nuvem)
- [Instalação](#instalação)
- [Como pegar o cookie](#como-pegar-o-cookie)
- [Primeiro uso](#primeiro-uso)
- [Várias contas ao mesmo tempo](#várias-contas-ao-mesmo-tempo)
- [Grupos grandes e o limite do Roblox](#grupos-grandes-e-o-limite-do-roblox)
- [Ver um grupo de cada vez](#ver-um-grupo-de-cada-vez)
- [Saldo dos grupos](#saldo-dos-grupos)
- [Alertas](#alertas)
- [Mapa de calor: quando você vende](#mapa-de-calor-quando-você-vende)
- [Ficha do item](#ficha-do-item)
- [Resumo automático](#resumo-automático)
- [Quanto isso vale em dinheiro (DevEx)](#quanto-isso-vale-em-dinheiro-devex)
- [Diagnóstico da API](#diagnóstico-da-api)
- [Ranking e comparativo](#ranking-e-comparativo)
- [Executável e bandeja do sistema](#executável-e-bandeja-do-sistema)
- [Uso pelo terminal](#uso-pelo-terminal)
- [Como funciona a coleta](#como-funciona-a-coleta)
- [Tratamento de datas](#tratamento-de-datas)
- [Banco de dados](#banco-de-dados)
- [Arquitetura](#arquitetura)
- [Configurações](#configurações)
- [Erros comuns](#erros-comuns)
- [Testes](#testes)
- [Segurança](#segurança)

---

## Ver do celular (o site)

O aplicativo publica o mesmo painel numa página web, pensada para tela de
celular. Ligue em **Ajustes → Site**, defina uma senha e pronto.

```
┌──────────────────────────────┐
│ Robux Monitor    [Atualizar] │
│ Contagem desde 21:00         │
├──────────────────────────────┤
│  DESDE 21:00                 │
│  2.625                       │
│  R$ 53,87                    │
│  ontem, até esta hora: 2.175 │
│                      ▲ 21%   │
├──────────────────────────────┤
│  META DO PERÍODO             │
│  ▓▓▓░░░░░░░░░░░░░░░░░░░░░░   │
│  2.625 de 20.000             │
├───────┬─────────┬────────────┤
│ ONTEM │ ATÉ ESTA│ PROJEÇÃO   │
│16.875 │  2.175  │  17.779    │
│       │  ontem  │ ▲5% ontem  │
├───────┴────┬────┴────────────┤
│ SALDO      │ PENDENTES       │
│ 14.133     │ 72.396          │
├────────────┴─────────────────┤
│  ROBUX POR HORA              │
│   ▁▃█▂▅█▇▃  ──── ontem       │
├──────────────────────────────┤
│  Últimas vendas          ⌃   │
│  23:37 Asas de Cristal    25 │
│  23:08 Passe Temporada    25 │
└──────────────────────────────┘
```

Tudo numa página só: destaque do dia, meta, comparação com ontem, saldo,
gráfico por hora com a curva de ontem por cima, últimas vendas, quebra por
tipo, últimos 30 dias e saldo por grupo. Atualiza sozinha a cada minuto e
sempre que você volta para a aba.

Nada é baixado de fora: estilo, script e gráficos estão embutidos na própria
página. Ela abre no 4G sem depender de CDN nenhum.

### Os dois endereços

| | Onde funciona | O que precisa |
|---|---|---|
| **Rede local** | Celular no mesmo Wi-Fi | Nada. Ligue o site e pronto. |
| **Endereço público** | Qualquer lugar, inclusive 4G | O `cloudflared` na pasta do projeto. |

O endereço público usa o **túnel do Cloudflare**. Ele faz uma conexão de dentro
para fora e a mantém aberta; quem acessa fala com a Cloudflare, que devolve o
tráfego por essa conexão. Nada é aberto no roteador, e nenhuma porta sua fica
exposta à internet.

Para ligar:

1. Baixe o `cloudflared` em
   [github.com/cloudflare/cloudflared/releases](https://github.com/cloudflare/cloudflared/releases/latest)
   — no Windows, o arquivo `cloudflared-windows-amd64.exe`.
2. Renomeie para `cloudflared.exe` e coloque na pasta do Robux Monitor, ao lado
   do `run.bat`.
3. Em **Ajustes → Site**, marque **Abrir para a internet**.

O app mostra o endereço na tela, com botões para **copiar o link** e ver um
**QR Code** — apontar a câmera do celular é mais rápido que digitar. Depois de
entrar, use "Adicionar à tela de início" e o site vira um ícone que abre sem a
barra do navegador.

> O endereço do túnel gratuito é **sorteado a cada vez que o site sobe**. Para
> um endereço fixo é preciso uma conta gratuita na Cloudflare e um domínio;
> nesse caso, use `--tunel-nome NOME` com um túnel já configurado na sua conta.
>
> O QR Code precisa de `pip install qrcode`. Sem ele, o app mostra o endereço
> em texto e continua funcionando.

### Sem abrir a janela

```bash
python -m app.main --web            # site na rede local
python -m app.main --web --tunel    # com endereço público
```

Ou clique duas vezes em **`site.bat`**. Este modo **também coleta**: dá para
deixar rodando minimizado e acompanhar tudo pelo celular, sem a janela aberta.

### O site fica no ar enquanto o computador estiver ligado

Não há servidor na nuvem neste modo: quem serve a página é a sua máquina. Com o
PC desligado o endereço para de responder — e a página avisa "Não consegui falar
com o computador" em vez de mostrar números velhos disfarçados de atuais.

Para um painel que continua no ar com o computador desligado, veja
[Painel 24 horas na nuvem](#painel-24-horas-na-nuvem).

### Segurança

- **A senha é obrigatória.** Sem ela, o servidor se recusa a subir. Não existe
  modo "sem senha".
- A sessão é um **cookie assinado com HMAC-SHA256** sobre um segredo aleatório
  gerado na primeira execução e guardado no banco. Não dá para forjar um cookie
  sem esse segredo, e a senha é comparada em tempo constante.
- O site é **só de leitura**: não existe nenhuma rota que mude configuração, e o
  cookie do Roblox nunca aparece na página nem na API.
- As páginas pedem `noindex` — o endereço do túnel não vai parar em buscador.
- Use uma senha de verdade. Com o túnel ligado, o endereço é público: qualquer
  pessoa que o descubra chega na tela de login.

---

## Painel 24 horas na nuvem

O modo acima depende do seu computador estar ligado. Este não.

A coleta passa a rodar num agendador do **GitHub Actions**, a cada 5 minutos, e
o painel é publicado no **GitHub Pages**. O celular abre um endereço fixo que
responde sempre — inclusive com o PC desligado por dias.

**O passo a passo completo está em [NUVEM.md](NUVEM.md).** Custo zero, sem
cartão, uns 20 minutos.

Antes de subir o projeto, rode `python preparar_nuvem.py`: ele monta a pasta
`_para_o_github` com só o que a nuvem precisa e **relê cada arquivo copiado
procurando a assinatura de um cookie do Roblox**, apagando tudo se achar. O
repositório é público e o `config.json` guarda o seu cookie — confiar em
lembrar de não arrastar aquele arquivo é um jeito ruim de proteger uma
credencial que dá acesso à conta sem senha e sem verificação em duas etapas.

```
A CADA 5 MINUTOS, MESMO COM O PC DESLIGADO
──────────────────────────────────────────────────────────
 GitHub liga uma máquina temporária
      ↓  recupera o banco do histórico (do cache, cifrado)
      ↓  consulta o Roblox com o cookie do segredo
      ↓  cifra o painel com a SUA senha
      ↓  publica no Pages e desliga a máquina
 Você abre no celular — e o SEU aparelho decifra
```

> **Sobre a pontualidade.** O GitHub não garante horário em execuções
> agendadas: em horário de pico, um "a cada 5 minutos" costuma sair a cada
> 5–15. Nada se perde por isso — a coleta é incremental e busca tudo o que
> apareceu desde a última.

### O painel do navegador faz tudo o que o aplicativo faz

Não é um resumo do aplicativo: é o aplicativo, em cinco seções na barra de
baixo.

| Seção | O que tem |
|---|---|
| **Início** | O número do período em destaque, meta, ontem, até esta hora, projeção, saldo, pendentes, vendas, média, maior venda, o gráfico por hora comparado com ontem e as últimas vendas |
| **Vendas** | Lista completa com **busca por nome**, filtro por tipo, três ordenações e três períodos · ranking de itens (período atual, 24 h, 48 h, 90 dias) · divisão por tipo |
| **Gráficos** | Dia a dia com veredito, comparações de 7 e 30 dias, gráfico de barras e tabela de 40 dias · mapa de calor dia-da-semana × hora · evolução do saldo e dos pendentes |
| **Grupos** | Saldo de cada grupo com participação · tabela **Comparar** (período atual, 7, 30 e 90 dias) · itens que pararam de vender |
| **Ajustes** | Moeda, cotação, taxa do DevEx, meta e contar pendentes · histórico das últimas coletas · o que está resumido |

Tocar em qualquer venda ou item do ranking abre a **ficha do item**: total de 90
dias, total recente, preço médio, gráfico por dia, últimas vendas e o link para
o Roblox.

### Por que o navegador consegue fazer tudo isso sem servidor

Porque ele não recebe números prontos — recebe **as vendas**.

O arquivo publicado traz as vendas dos últimos 2 dias uma a uma, mais o
histórico resumido de 90 dias, o mapa de calor, o ranking longo e a série de
saldo. Todo o resto (totais, comparações, projeção, ranking de qualquer
período, conversão para dinheiro) é calculado **no seu aparelho**, na hora.

Duas consequências práticas:

- **Os ajustes valem na hora e para todo o histórico.** Trocar de real para
  dólar, mudar a cotação, corrigir a taxa do DevEx ou a meta é instantâneo e
  recalcula tudo, inclusive os dias antigos — porque nada disso estava embutido
  nos números.
- **Cada aparelho tem os seus ajustes.** Eles ficam guardados no navegador, não
  no servidor. O celular pode mostrar em real e o computador em dólar.

O que **não** dá para mudar pelo navegador é o que muda a coleta em si: quais
grupos são monitorados, o cookie, o horário de reinício do dia e a frequência.
Esses continuam no repositório — é lá que a coleta roda.

### O tamanho do arquivo

Mandar dados crus custaria caro se fosse feito do jeito ingênuo. Três decisões
seguram o tamanho:

| Decisão | Efeito |
|---|---|
| Formato colunar (`[epoch, robux, grupo, item, pendente]`) em vez de objetos com chave | as chaves repetidas chegavam a pesar mais que os dados |
| Dicionário de itens à parte, referenciado por índice | "Chapéu Dourado Raro" aparece uma vez, não mil |
| Comprimir **antes** de cifrar | cerca de um quinto do tamanho — na ordem inversa não funcionaria, porque dado cifrado é indistinguível de ruído e ruído não comprime |

Um dia com **3.000 vendas** e dois grupos dá cerca de **100 KB** no total
(painel + dados), o equivalente a uma foto pequena. Se algum dia o período
passar de 20.000 vendas detalhadas, o painel corta as mais antigas do detalhe —
e **diz isso na tela**, em Ajustes. Os totais por dia continuam completos.

### Nada é commitado no repositório

Isto foi um problema real, e a correção importa: a versão anterior gravava o
painel e o banco cifrado **dentro do repositório**, a cada rodada. Parecia
inofensivo. Não era — o banco cifrado tem alguns megabytes e muda inteiro toda
vez (dado cifrado não gera diferença nem comprime), então o histórico do git
crescia cerca de **1,7 GB por dia**. Em poucos dias o repositório estouraria.

Agora cada coisa vai para o lugar certo:

- **o painel** é publicado direto no Pages, como artefato — não entra no git;
- **o banco** vive no cache do Actions — não entra no git.

O repositório volta a guardar só o código. Se você já tinha a versão antiga
rodando, veja em [NUVEM.md](NUVEM.md) como trocar (é uma opção em
Settings → Pages e apagar a pasta `docs/` do repositório).

### Tudo o que é publicado vai cifrado

O GitHub Pages gratuito exige repositório **público**. Publicar faturamento em
texto puro seria expor a receita para qualquer um que passasse por ali.

Então nada sai legível: o painel é cifrado com **AES-256-GCM**, chave derivada
da senha por PBKDF2-SHA256 (**600 mil iterações**, a recomendação atual da
OWASP). O que fica hospedado é um bloco
de bytes sem sentido; quem decifra é o **seu navegador**, com a `WebCrypto` que
já vem nele — nada de biblioteca de criptografia baixada de CDN, que seria
justamente o pior lugar para confiar código que enxerga a sua senha.

A senha não é enviada para lugar nenhum: nem para o GitHub, nem para mim. E como
o GCM é autenticado, alterar um byte do arquivo faz a decifragem **falhar** em
vez de devolver dado adulterado.

**O código ser público não enfraquece nada.** Ele descreve a fechadura, não
guarda a chave: o cookie mora nos segredos do GitHub e a senha mora no seu
aparelho. Toda criptografia séria é auditável em público — é assim que se sabe
que ela funciona.

O risco que **existe de verdade** é outro, e vale entender: como o arquivo
cifrado pode ser baixado por qualquer um, quem quiser pode testar senhas
offline, sem limite de tentativas e sem servidor para bloquear. Duas defesas
respondem a isso — as 600 mil iterações (cerca de meio segundo **por palpite**,
na máquina de quem tenta) e um mínimo de **12 caracteres** na senha, verificado
antes de publicar. Uma frase de 20 caracteres torna a busca impraticável; uma
senha de 6 cairia mesmo com um milhão de iterações. É por isso que o comprimento
é exigido e o símbolo não.

### O que isso custa em segurança

Para coletar sem o seu PC, o `.ROBLOSECURITY` precisa ficar guardado fora da sua
máquina — nos segredos do GitHub, cifrados em repouso e expostos só ao processo
do job. É o mesmo mecanismo usado para chaves de produção, mas continua sendo
uma cópia do seu cookie fora do seu computador.

Esse cookie dá acesso à conta **sem senha e sem a verificação em duas etapas**.
Duas medidas reduzem muito o risco, e o NUVEM.md insiste nelas:

- **Usar uma conta secundária do Roblox**, convidada ao grupo com um cargo que
  só veja a receita. Se o cookie vazar, o que se perde é uma conta vazia.
- **Ativar a verificação em duas etapas no GitHub**, que é o cadeado do segredo.

### Quando a sessão cair, você fica sabendo

Uma sessão vencida na nuvem é silenciosa por natureza: o site continua no ar
mostrando o último número que deu certo. Sem aviso, dá para passar dias olhando
um valor congelado achando que as vendas pararam.

Por isso a coleta na nuvem promove esse caso a falha explícita, em três lugares
ao mesmo tempo: a execução fica **vermelha** na lista do GitHub, o painel mostra
uma **tarja no topo do celular**, e um **aviso vai para o Discord** se o webhook
estiver configurado. A seção **Ajustes → Coletas recentes** também mostra as
últimas doze execuções, com o motivo de cada aviso.

> **Sobre a estabilidade da sessão.** Os servidores do GitHub ficam nos EUA e
> usam um endereço diferente a cada execução. O Roblox às vezes derruba um
> cookie usado de um lugar muito diferente do habitual, então pode ser que ele
> caia com alguma frequência. Se acontecer demais, o mesmo comando roda igual
> num servidor de endereço fixo — a migração é trocar onde ele é executado, não
> reescrever nada.

### Grupos grandes também na nuvem

A coleta da nuvem usa os mesmos cursores e o mesmo controle de atraso do
aplicativo de mesa (veja [Grupos grandes](#grupos-grandes-e-o-limite-do-roblox)).
Isso importa mais aqui do que no PC: sem os cursores, cada rodada repaginaria o
período inteiro e um grupo grande bateria no rate limit **sempre**, publicando
um total menor que o real sem nunca alcançar. O banco viaja entre as execuções
justamente para carregar esse estado.

### O que continua só no aplicativo de mesa

Três coisas, e as três por um motivo concreto e não por preguiça:

| Só no PC | Por quê |
|---|---|
| **Alertas na área de trabalho** | não existe área de trabalho num servidor. Os alertas do **Discord** funcionam na nuvem normalmente |
| **Exportar CSV/JSON/Excel** | o navegador mostra tudo, mas gerar arquivo depende de onde os dados estão. A lista completa com busca cobre a maioria dos usos |
| **Diagnóstico da API** e **mudar quais grupos/cookie** | são ações de escrita, e o painel publicado é um arquivo estático — não há servidor para atendê-las |

### Os dois modos convivem

O aplicativo no PC continua funcionando. Os bancos são separados: cada lado
coleta as mesmas vendas por conta própria e nenhum atrapalha o outro.

---

## Instalação

Requer **Python 3.10 ou superior** (usa `zoneinfo`, `match`-friendly typing e
dataclasses com `slots`).

```bash
# 1. Entre na pasta do projeto
cd robux_monitor

# 2. (Recomendado) crie um ambiente virtual
python -m venv .venv
# Windows:
.venv\Scripts\activate
# Linux/macOS:
source .venv/bin/activate

# 3. Instale as dependências
pip install -r requirements.txt

# 4. (Opcional, mas recomendado) navegador para o fallback
playwright install chromium
```

No **Linux**, o Tkinter costuma vir separado:

```bash
sudo apt install python3-tk
```

Para iniciar:

```bash
python -m app.main
```

Ou use os atalhos incluídos: `run.bat` (Windows) e `run.sh` (Linux/macOS).

---

## Como pegar o cookie

A aplicação usa a **sua sessão autenticada** — o mesmo cookie que o navegador
usa. Há duas formas:

### Opção A — Importação automática (mais fácil)

1. Faça login em `roblox.com` no Chrome, Edge, Brave, Firefox ou Opera.
2. **Feche o navegador** (alguns bloqueiam o arquivo de cookies enquanto aberto).
3. Na aba **Configurações**, no cartão da conta, clique em
   **Importar do navegador**.
4. Clique em **Salvar configurações**.

Requer a dependência opcional `browser-cookie3` (já está no `requirements.txt`).

### Opção B — Colar manualmente

1. Abra `https://create.roblox.com/dashboard/transactions?tab=virtual` logado.
2. Pressione `F12` → aba **Application** (ou **Armazenamento**) → **Cookies** →
   `https://www.roblox.com`.
3. Copie o valor **inteiro** de `.ROBLOSECURITY`
   (começa com `_|WARNING:-DO-NOT-SHARE-THIS...`).
4. Cole no campo **Cookie** do cartão da conta e salve.

> Também é possível usar variáveis de ambiente, que têm prioridade sobre o valor
> salvo — útil para rodar em servidor ou agendador:
> `ROBLOSECURITY` (aplica-se à primeira conta) ou
> `ROBLOSECURITY_<ACCOUNT_ID>` (para uma conta específica).

---

## Primeiro uso

1. Abra o app e vá em **Configurações**.
2. Clique em **+ Adicionar conta** e dê um apelido a ela (ex.: `Principal`).
3. Cole o cookie no campo **Cookie** e clique em **Testar** — deve aparecer
   `'Principal': conectado como SeuNome (ID 12345)`.
4. Clique em **Carregar grupos desta conta**.
5. Marque os grupos que quer monitorar (e/ou "Incluir vendas da conta pessoal").
6. Clique em **Salvar configurações**.
7. Volte para **Vendas** e clique em **Atualizar agora**.

A partir daí a coleta se repete sozinha no intervalo configurado (padrão: 5 min).

> **Permissão necessária para grupos:** só é possível ler as finanças e o saldo
> de um grupo se a sua função tiver a permissão *"Ver finanças do grupo"* (dono
> ou admin com esse poder). Grupos sem permissão aparecem como aviso e são
> ignorados, sem interromper os demais.

---

## Várias contas ao mesmo tempo

Um cookie `.ROBLOSECURITY` só enxerga os grupos da conta a que pertence. Por
isso a configuração é organizada em **contas**: cada uma tem o seu cookie, o seu
apelido e a sua própria lista de grupos.

Na aba **Configurações**, cada conta é um cartão com:

| Controle | O que faz |
|---|---|
| **Ativa** | Desliga a conta sem apagar a configuração dela |
| **Apelido** | Nome que aparece na coluna "Conta" e nos filtros |
| **Cookie** | O `.ROBLOSECURITY` daquela conta (escondido por padrão) |
| **Testar** | Valida o cookie e mostra de qual conta ele é |
| **Importar do navegador** | Traz o cookie da conta logada no navegador |
| **Carregar grupos desta conta** | Lista os grupos que aquele cookie enxerga |
| **Remover** | Apaga a conta da configuração (as vendas no banco continuam) |

O botão **Testar todas as contas** valida todas de uma vez e devolve um relatório
linha a linha.

### Como fica na coleta

Todas as contas ativas são coletadas **na mesma rodada, em paralelo**. Os cartões
do topo mostram os totais somados, e a tabela ganha as colunas **Origem** (grupo)
e **Conta**, além de um filtro **Origem** no formato `Conta › Grupo` para isolar
uma delas quando quiser.

Uma conta com cookie expirado vira **aviso** e não derruba as outras — o app
mostra `Conta 'X': Sessão expirada` no status e segue com as demais.

### Importando o cookie de uma segunda conta

O botão "Importar do navegador" só consegue trazer a conta que está logada no
navegador naquele momento. Para uma segunda conta:

- faça login nela em **outro navegador** (ex.: primeira no Chrome, segunda no
  Firefox) e importe de lá; **ou**
- copie o cookie manualmente pelo DevTools, como descrito na
  [Opção B](#opção-b--colar-manualmente).

Em servidor/automação dá para usar variáveis de ambiente:
`ROBLOSECURITY_<ACCOUNT_ID>` (o `account_id` aparece em
`python -m app.main --list-groups`).

---

## Grupos grandes e o limite do Roblox

Um grupo que rende muito tem **milhares** de vendas por dia. A API do Roblox
entrega isso em páginas de 100, então ler um dia inteiro pode custar dezenas de
requisições — e o Roblox corta com **HTTP 429** (rate limit) bem antes do fim.

Isso não tem conserto do lado de cá: o limite é do servidor. O que dá para
consertar é o que o aplicativo faz **quando** é cortado.

### O que era, e por que nunca fechava

A varredura era tudo-ou-nada. Um 429 na 8ª página virava exceção, e as 700
vendas das sete primeiras iam para o lixo junto — a tela mostrava "rate limit" e
zero. Cinco minutos depois a coleta seguinte recomeçava **do topo**, batia no
limite mais ou menos na mesma página, e descartava tudo de novo.

Nenhuma quantidade de tentativas resolvia, porque nenhuma delas guardava
progresso. Clicar em "Atualizar agora" só piorava: mais requisições, mesmo teto.

### O que é agora

Cinco mudanças, e as três primeiras são as que fazem o número aparecer:

1. **O que foi lido, fica.** Uma interrupção no meio da paginação não descarta
   as páginas já baixadas. Leu 700 vendas antes do corte? As 700 vão para o
   banco.
2. **Continua de onde parou.** O ponto exato da interrupção é guardado, e a
   próxima atualização retoma **daquela página** em vez de recomeçar do topo. É
   isto que faz o total convergir: cada atualização avança um pedaço.
3. **Nunca em rajada.** Cada atualização gasta no máximo 12 páginas por grupo,
   mesmo quando o Roblox aceitaria mais. A primeira coleta de um grupo grande
   tentava engolir 40 páginas de uma vez — que é a receita do 429, não uma
   vítima dele. Grupos pequenos não sentem: quem cabe em 12 páginas termina de
   uma vez, como sempre.
4. **O ritmo aprende.** Cada 429 dobra o intervalo entre requisições (até um
   teto), e depois de um tempo sem incidentes ele volta a encolher. Antes, o
   aplicativo esperava o `Retry-After` e voltava exatamente ao ritmo que causou
   o problema.
5. **Saldo primeiro.** Saldo e pendentes são 2 requisições contra dezenas da
   paginação, e são os números mais visíveis da tela. Consultados **antes** das
   vendas, eles aparecem mesmo quando a varredura é cortada — antes, o
   orçamento já tinha acabado quando chegava a vez deles.

### Como isso aparece na tela

Enquanto falta varrer, a barra de status fica **laranja** (e não vermelha — não
é erro, é trabalho em andamento):

> 600 vendas · 27.000 Robux (desde 21:00) — o Roblox limita o quanto dá para ler
> de uma vez; buscando o restante automaticamente (1 grupo(s) faltando).

E o aplicativo **acelera sozinho**: enquanto há atraso, a próxima coleta sai em
90 segundos em vez de 5 minutos. Quando fecha, o ritmo normal volta.

Num grupo de 3 000 vendas no dia, com o Roblox aceitando 8 requisições por vez,
o total sobe assim — sem nenhum clique:

| Atualização | Total na tela | Saldo | Vendas |
|---|---|---|---|
| 1 | 27.000 | 118.430 | 600 |
| 2 | 49.500 | 118.430 | 1.100 |
| 3 | 72.000 | 118.430 | 1.600 |
| 4 | 94.500 | 118.430 | 2.100 |
| 5 | 117.000 | 118.430 | 2.600 |
| 6 | **135.000** | 118.430 | **3.000** |

A partir daí a coleta incremental assume: cada atualização lê só uma página, o
que apareceu de novo.

> **O que você faz:** nada. Só deixe o aplicativo aberto. Clicar em "Atualizar
> agora" repetidamente é contraproducente — cada clique gasta requisições do
> mesmo orçamento que o aplicativo está tentando administrar.

### Se ainda assim demorar

Vale mexer nestas chaves, nesta ordem:

| Chave | Efeito |
|---|---|
| `min_request_interval` | Aumente para `0.8` ou `1.0`. Cada coleta fica mais lenta, mas leva menos 429 — costuma sair na frente no fim |
| `page_size` | Já é `100`, o máximo. Não diminua: menos por página é mais páginas |
| `full_sweep_every` | Aumente (ex.: `48`). A varredura completa periódica é cara num grupo grande — ela já é adiada automaticamente enquanto houver atraso, mas espaçá-la ajuda |
| `parallel_workers` | Se você tem **vários** grupos grandes na mesma conta, reduza para `2`. Eles dividem o mesmo limite, e correr em paralelo só antecipa o teto |

---

## Ver um grupo de cada vez

Com duas contas acompanhando dois grupos, todo número da tela passa a ter duas
leituras possíveis: "isto é o total ou só um grupo?". A barra lateral responde
essa pergunta de uma vez, para o aplicativo inteiro.

Abaixo do menu há um seletor **MOSTRANDO**, com `Todos os grupos` e uma entrada
por grupo. A escolha vale em **todas** as seções ao mesmo tempo:

| Onde | O que muda |
|---|---|
| Início | Destaque do dia, meta, comparação com ontem, projeção, os seis cartões e as últimas vendas |
| Vendas | Lista, ranking, ficha do item e a quebra por tipo |
| Gráficos | Por hora, dia a dia, evolução do saldo e o mapa de calor |
| Saldos | A tabela por grupo e o saldo do rodapé da barra lateral |
| Exportações | CSV, JSON e Excel saem com o mesmo recorte que está na tela |

O grupo escolhido fica gravado na configuração: fechar e reabrir o aplicativo
mantém o recorte. E o cabeçalho passa a dizer `· somente <grupo>`, para um
número filtrado nunca ser confundido com o total.

> **Por que o seletor fica na barra lateral, e não em cada aba:** escolher um
> grupo em "Vendas" e voltar ao Início com outro recorte seria a forma mais
> rápida de ler um número errado.

### A aba "Comparar"

Filtrar mostra um grupo de cada vez. A pergunta oposta — *qual dos meus grupos
está puxando o resultado?* — precisa dos dois lado a lado, e é o que a aba
**Saldos › Comparar** faz:

| Coluna | O que diz |
|---|---|
| Robux / Valor | Quanto o grupo rendeu no período, em Robux e em dinheiro |
| Vendas / Preço médio | Volume e ticket médio — dois grupos com o mesmo total podem ter perfis opostos |
| % do total | A participação de cada um |
| Período anterior / Variação | Se subiu ou caiu em relação ao intervalo equivalente |
| Saldo atual | O caixa daquele grupo agora |

O período é escolhido na própria aba (`Período atual`, 7, 30 ou 90 dias), a
última linha soma tudo, e **duplo clique numa linha põe aquele grupo em foco**
no aplicativo inteiro.

Esta é a única tela que ignora o filtro da barra lateral, de propósito: filtrar
por um grupo aqui deixaria uma linha só, e a resposta que ela existe para dar
depende de ver todos juntos.

### No celular

O site tem a mesma divisão, numa fila de botões acima do destaque: `Todos`,
depois um por grupo. A troca acontece **no próprio navegador**, sem nova
requisição — o painel já chega com os dois recortes dentro. O grupo escolhido
fica guardado no aparelho, então o celular reabre no mesmo recorte.

### O que o filtro **não** muda

- **O histórico gravado.** A tabela `daily_stats` guarda o total do conjunto,
  e é ela que o aplicativo continua alimentando a cada coleta. Com um grupo em
  foco, a aba "Dia a dia" recalcula os dias a partir das vendas — mais lento, e
  limitado ao que ainda está na tabela `sales` (dias podados aparecem no total
  mas somem do recorte por grupo).
- **A coleta.** Todas as contas ativas continuam sendo consultadas em toda
  rodada. O filtro é de **exibição**: ele muda o que você vê, não o que o
  aplicativo busca — trocar de grupo é instantâneo e não gasta chamada à API.
- **Os alertas e o resumo automático.** Continuam falando do conjunto, porque
  rodam sozinhos, sem ninguém olhando para a tela. O resumo do Discord ganhou
  uma seção **"Por grupo"** com a participação e a variação de cada um — que só
  aparece quando há mais de um grupo.

---

## Saldo dos grupos

O Roblox mostra **dois números diferentes** na tela de receita do grupo, e o app
acompanha os dois:

| Na tela do Roblox | No app | De onde vem |
|---|---|---|
| **Community Funds** | Saldo disponível | `v1/groups/{id}/currency` |
| **Pending Robux** | Robux pendentes | `v1/groups/{id}/revenue/summary/Day` |

**Saldo disponível** é o que já dá para gastar ou sacar. **Pendentes** são vendas
já realizadas que o Roblox ainda segura (normalmente alguns dias) antes de
liberar — em grupos ativos esse número costuma ser bem maior que o disponível.

A cada coleta os dois são consultados em paralelo com as vendas, e aparecem em:

- dois cartões no topo: **Saldo disponível** (verde) e **Robux pendentes**
  (âmbar);
- a aba **Saldos**, com o detalhe por grupo — conta, disponível, pendente,
  total a receber, participação, horário da leitura e situação;
- o rodapé da aba, com `Disponível · Pendente · Total a receber`.

Para contas pessoais o pendente vem de
`v2/users/{id}/transaction-totals?timeFrame=Day&transactionType=summary`.

Cada leitura é gravada na tabela `balances` com os dois valores, então dá para
consultar a evolução do caixa ao longo do tempo — é o que alimenta o gráfico da
aba **Comparativo** e o alerta de [Robux liberados](#o-alerta-de-robux-liberados).

> **Por que o "Robux (24 h)" não bate com o saldo:** as vendas das últimas 24 h
> entram primeiro em *pendentes*, não no disponível. São medidas diferentes de
> coisas diferentes — e é justamente por isso que o app mostra as três.

Os dois endpoints falham de forma **independente**: se a sua função tem
permissão para ver o saldo mas não o resumo de receita (ou vice-versa), o app
mostra o que conseguiu ler e marca o outro em amarelo com o motivo, em vez de
descartar a linha inteira. Se quiser desligar a consulta, use a chave
**"Consultar o saldo atual dos grupos"** nas configurações.

---

## Alertas

Sem alertas, o app só informa quando você olha para ele. Com eles, dá para
deixar rodando minimizado e só reagir quando algo acontece.

Seis regras, todas opcionais, configuradas em **Ajustes → Alertas**:

| Regra | Dispara quando | Configuração |
|---|---|---|
| Venda grande | Uma venda passa do valor definido | `alert_sale_threshold` (0 = desligado) |
| Meta batida | O total do período atinge a meta | `daily_goal_robux` (0 = sem meta) |
| Robux liberados | O pendente cai — ou seja, o Roblox liberou | `alert_pending_released` + `alert_released_threshold` |
| Sessão perdida | Um cookie expira e a conta para de coletar | `alert_session_errors` |
| Queda anômala | O dia está muito abaixo do ritmo normal para esta hora | `alert_drop_enabled` + `alert_drop_percent` |
| Item parado | Um item que vendia com regularidade parou de vender | `alert_stalled_items` + `alert_stalled_days` |

### O alerta de queda anômala

As quatro primeiras regras reagem a um evento. Esta é a única que avisa sobre
algo que **não** aconteceu — e é justamente o problema que passa despercebido:
um item despublicado, o jogo fora do ar, uma das contas com o cookie vencido.
Nesses casos o app continua mostrando números, só que menores, e olhando um
valor isolado não dá para saber se o dia está fraco ou se algo quebrou.

A comparação **não** é contra o total de ontem — seria injusta às 10 h da
manhã. É contra o **acumulado esperado até esta mesma hora**, calculado a
partir da média dos últimos 7 dias hora a hora:

```
Média dos últimos 7 dias, acumulada até 6 h de dia:  4.000 Robux
Hoje, com 6 h de dia:                                  900 Robux
Queda de 77% -> alerta
```

A hora em curso entra proporcionalmente: às 6 h 30, a 7ª hora conta pela
metade. Sem isso, o esperado daria um salto a cada virada de hora e criaria
uma "queda" que não existe.

Três travas evitam alarme falso:

| Trava | Padrão | Por quê |
|---|---|---|
| `alert_drop_min_hours` | 4 h | Nas primeiras horas o acumulado é pequeno e qualquer atraso vira uma queda percentual enorme. |
| `alert_drop_min_expected` | 200 Robux | Sem uma base decente a média não diz nada — dois dias parados seguidos não devem gerar aviso. |
| Chave por hora do dia | — | No máximo um aviso por hora, mesmo com a coleta rodando de 5 em 5 minutos. |

### Canais

- **Notificação do Windows** — requer `pip install winotify` (já está no
  `requirements.txt`). Se não estiver instalada, os outros canais continuam
  funcionando.
- **Webhook do Discord** — cole a URL em Configurações. Vai como *embed*
  colorido, com título, descrição e link do item.

O botão **Testar alerta** dispara um aviso de mentira pelos canais ativos, para
você conferir antes de esperar uma venda de verdade.

### Cada aviso sai uma vez só

Como a coleta roda a cada 5 minutos, sem cuidado a mesma venda geraria uma
notificação a cada ciclo, para sempre. Cada alerta tem uma **chave** estável
(o `transaction_id` da venda, a data do período para a meta, grupo + instante
para a liberação) que é registrada na tabela `notifications` com um índice
`UNIQUE`. O teste e o registro acontecem na mesma instrução SQL, então nem
threads concorrentes conseguem enviar em duplicidade.

### O alerta de Robux liberados

Este é o que o dashboard oficial não te dá. Como o app grava disponível **e**
pendente a cada coleta, ele compara a leitura atual com a anterior: se o
pendente caiu, a diferença foi liberada.

```
10.000 pendentes → 7.000 pendentes  =  3.000 Robux liberados
```

Aumentos são ignorados (isso é venda nova entrando em pendência, não liberação).
A soma do período aparece na aba **Comparativo**.

---

## Mapa de calor: quando você vende

Os outros gráficos mostram *este* dia ou *cada* dia. Nenhum deles responde
**que horas eu vendo mais** — isso só aparece quando várias semanas são
empilhadas. Em **Gráficos → Mapa de calor**, uma grade de 7 × 24 mostra
exatamente isso.

```
        00 02 04 06 08 10 12 14 16 18 20 22
 Seg    ·  ·  ·  ·  ░  ░  ▒  ▒  ▒  █  █  ▒
 Ter    ·  ·  ·  ·  ░  ░  ▒  ▒  ▓  █  █  ▓
 Qua    ·  ·  ·  ·  ░  ▒  ▒  ▓  ▓  █  █  ▓
 Qui    ·  ·  ·  ·  ░  ░  ▒  ▒  ▓  █  █  ▒
 Sex    ·  ·  ·  ░  ▒  ▒  ▓  ▓  █  █  █  █
 Sáb    ░  ·  ·  ░  ▒  ▓  █  █  █  █  █  █
 Dom    ░  ·  ·  ░  ▒  ▓  █  █  █  ▓  ▒  ░

 Melhor faixa: Sáb 13h–17h — 7% de tudo · média de 1.844 Robux nessa faixa.
 Dia mais forte: Sáb (20% da semana).  Faixa mais fraca: Ter 02h–06h (0,0%).
```

Serve para escolher a hora de lançar um item, pagar um anúncio ou pôr em
promoção. Dá para alternar entre **Robux** e **número de vendas**, e entre 4, 8
e 12 semanas.

### Duas decisões que fazem o mapa não mentir

**Toda célula tem o mesmo divisor.** Os períodos são sempre múltiplos de 7 dias,
então cada dia da semana aparece o mesmo número de vezes. Num recorte de 30
dias, dois dias da semana teriam cinco ocorrências e os outros quatro — e os de
cinco pareceriam mais fortes só por causa do recorte, sem nenhum sinal disso na
tela.

**Horas sem venda contam como zero, e a hora em curso fica de fora.** Se só as
horas com venda entrassem na média, uma hora com uma única venda alta viraria a
"melhor" do mapa. E a hora atual, que mal começou, apareceria sempre fraca.

Os destaques em texto procuram a melhor **faixa contínua de 4 horas**, não a
melhor célula isolada — ninguém programa um lançamento para "sábado às 15h em
ponto". A busca dá a volta na meia-noite, então uma madrugada de sábado para
domingo é tratada como uma faixa só.

---

## Ficha do item

Duplo clique em qualquer linha do **Ranking** abre a história daquele item:

```
CHAPÉU DOURADO RARO                            UGC · Meu Grupo · ID 5512
──────────────────────────────────────────────────────────────────────────
⚠  Sem vendas há 10 dias. Vale conferir se o item continua publicado
   e à venda no catálogo.

   ▁▁▁▁█▁█▁██▁█▁██▁█▁██▁▁█▁█▁▁▁▁▁▁▁▁▁▁▁▁▁▁▁▁▁
   03/06                                    17/07

 90 DIAS      VENDAS    PREÇO MÉDIO   MELHOR DIA    ÚLTIMA VENDA
 19.750       62        319           1.250         17/07/2026
 R$ 405,27    2,1/dia   faixa 250–500 19/06/2026
```

O gráfico preenche com zero os dias sem venda — esse é o ponto. Um item que
vendeu nos dias 1, 2 e 20 desenhado só com os dias que existem vira três barras
coladas e parece saudável; com os zeros no meio, o buraco de dezessete dias
aparece.

O link para o Roblox continua a um clique, dentro da ficha. A troca é
proposital: o que você quer saber ao clicar num item do ranking quase nunca é
como é a página dele, e sim **se ele ainda está vendendo**.

### O alerta de item parado

O aviso de dia fraco enxerga o total; este enxerga um item. Com dez itens
vendendo, um deles sair do ar mal mexe no total do dia e passa despercebido —
mas é receita indo embora todo dia até alguém notar.

O critério tem duas partes, e as duas importam:

- **Vendia com regularidade** (`alert_stalled_min_sales`, padrão 6 vendas no
  período de referência) descarta o item que vendeu uma vez por acaso há três
  semanas. Esse não parou — ele nunca andou.
- **Está calado há N dias** (`alert_stalled_days`, padrão 5) é o sinal de fato.

A janela de referência exclui os dias de silêncio: senão as vendas recentes do
próprio item entrariam na contagem e o item que acabou de parar levaria mais
tempo para ser detectado. O aviso sai no máximo uma vez por dia por item.

---

## Resumo automático

Os alertas avisam sobre **eventos** — uma venda grande, a meta batida, um cookie
vencido. Nenhum deles conta como o dia foi. Em **Ajustes → Resumo automático**,
o app passa a mandar isso sozinho quando o período fecha:

```
Resumo de 26/07 (domingo)

9.825 Robux  ·  R$ 201,61
53 venda(s)  ·  média de 185
vs. o dia anterior: ▲ 42%  (antes: 6.900)
Melhor hora: 13:00 — 1.350 Robux

Itens que mais renderam
1. Game Pass VIP — 3.325 (15 vendas)
2. Camisa Preta — 1.900 (10 vendas)
3. Espada de Fogo — 1.700 (9 vendas)

Saldo: 11.993  ·  Pendente: 64.096

Período: 25/07 21:00 → 26/07 21:00 (America/Sao_Paulo)
```

Vai pelo mesmo webhook do Discord dos alertas (e/ou como notificação do
sistema). Diário ou semanal, com o dia da semana à sua escolha.

O resumo é **sempre do período já fechado**, nunca do que está em curso: um
resumo do dia pela metade compararia meio dia com um dia inteiro e daria a
impressão de queda todo santo dia. No modo diário isso é o dia que acabou de
virar às 21:00; no modo rolante, as últimas 24 h a partir do horário
configurado.

No resumo semanal, o "melhor dia" é recortado com o mesmo limite de 21:00 usado
no resto do app, e não por data de calendário — misturar os dois critérios faria
o melhor dia não bater com o total da semana logo acima dele.

O botão **Ver e enviar agora** mostra como o resumo do último período ficaria e
permite mandá-lo na hora, para testar o webhook sem esperar a virada do dia.

---

## Quanto isso vale em dinheiro (DevEx)

Ao lado de cada total em Robux o app mostra quanto aquilo vale em dinheiro pelo
programa **DevEx** (Developer Exchange), o único caminho oficial para converter
Robux ganhos em moeda de verdade. Aparece na faixa comparativa (ontem, hoje,
projeção), nos cartões de saldo e pendente, no cartão do total do dia, na
tabela de histórico diário e na exportação em CSV.

### A taxa fica configurável de propósito

O padrão é **US$ 380 por 100.000 Robux** (US$ 0,0038 por Robux), a taxa vigente
para Robux ganhos a partir de 05/09/2025. Ela não está cravada no código
porque:

- O Roblox já mudou esse número antes (era US$ 350 por 100 mil).
- Existem faixas diferentes por país e por idade — nos EUA, criadores 18+ têm
  uma taxa maior.
- Confira a sua no site do DevEx e ajuste em **Configurações → Conversão para
  dinheiro**. A prévia embaixo do campo mostra na hora quanto valem 100.000
  Robux com a taxa digitada.

### Em real

Escolha `BRL` na moeda e informe a cotação do dólar. A conversão é sempre
`Robux → USD → moeda escolhida`, porque a taxa do DevEx é publicada em dólar.
Nada aqui consulta a internet: a cotação é um campo que você controla, então o
número nunca fica travado esperando rede nem muda sozinho debaixo de você.

### O que este número não é

É uma **estimativa bruta**. Não desconta imposto, não desconta o spread do seu
banco no câmbio, não considera o mínimo de resgate do DevEx e não distingue
Robux ganhos (elegíveis) de Robux comprados (não elegíveis). Serve para dar
noção de grandeza — "esse dia rendeu uns R$ 250" —, não para planejamento
fiscal.

---

## Diagnóstico da API

Os 331 testes automáticos provam que o aplicativo faz a coisa certa **com o
formato de resposta que ele espera**. Eles não provam que o Roblox ainda usa
esse formato. Se um campo for renomeado ou uma rota mudar, nenhum teste acusa:
o app simplesmente passa a mostrar zero, sem explicar por quê.

O diagnóstico fecha essa lacuna. Ele usa o seu cookie de verdade, chama cada
endpoint de que o app depende e compara os campos que chegaram com os que o
parser precisa.

```bash
python -m app.main --diagnose
```

Ou o botão **Diagnosticar agora** em **Configurações → Diagnóstico da API**,
que abre o relatório numa janela com opção de copiar e salvar.

### O que é verificado

| Verificação | O que quebra se falhar |
|---|---|
| Cookie e autenticação | Tudo — sem sessão nada é coletado |
| Listagem de grupos | O botão "Carregar grupos" para de achar seus grupos |
| Transações | Todas as vendas. É a verificação mais importante |
| Tipo do item | Todo item de catálogo apareceria como "Item do Catálogo" |
| Saldo | O cartão de saldo disponível |
| Pendentes | O cartão de Robux pendentes e o alerta de liberação |
| Fechamento do dia | O horário de reinício (veja abaixo) |

Na verificação de transações o app não se limita a olhar os nomes dos campos:
ele roda o parser de verdade sobre uma transação real e mostra o resultado. Se
`Sale.from_api` conseguiu ler aquilo, o formato está bom.

### O fechamento do dia

Esta é a única verificação que confronta o número do app com um número que o
**próprio Roblox** calculou. O resumo de receita do Roblox usa a virada do dia
em UTC; o app zera às 21:00 de Brasília justamente para cair no mesmo instante.
Se os dois totais baterem, o limite está certo. Se divergirem muito e sempre,
o horário configurado está fora de sincronia — e nenhum outro teste conseguiria
perceber isso, porque os dois lados parecem plausíveis isoladamente.

Uma diferença de até 5% é tolerada: o resumo do Roblox é atualizado em lote e
costuma atrasar alguns minutos em relação às transações.

### Privacidade

Nada é enviado para lugar nenhum, e **o cookie nunca aparece no relatório** —
ele foi feito para poder ser colado num chat de suporte sem risco.

O código de saída é `0` quando tudo passa e `1` quando algo falhou, então dá
para agendar o `--diagnose` e ser avisado quando o Roblox mudar alguma coisa,
antes de o app começar a mostrar zero.

---

## Ranking e comparativo

### Aba Ranking

Itens que mais renderam, com seletor de período próprio (período atual, 7 dias,
30 dias ou tudo). Mostra Robux, quantidade de vendas, preço médio e origem; os
três primeiros ficam destacados e duplo clique abre o item no navegador.

O agrupamento é por `item_id` quando existe e pelo nome quando não existe —
produtos do desenvolvedor às vezes vêm sem id, e sem isso o mesmo produto
apareceria espalhado em várias linhas.

### Aba Comparativo

Responde direto à pergunta "estou vendendo mais?".

**No topo, um veredito em uma frase:**

```
Vendas em alta: os últimos 7 dias estão 23% acima da média de 30.
São 3 dias seguidos de alta.
```

O indicador por trás dele é o **impulso**: a média de 7 dias comparada com a de
30. É a leitura mais honesta de tendência, porque compara o ritmo recente com o
ritmo de fundo — um único dia excepcional não vira "as vendas dispararam".

**Três blocos de comparação**, cada um com valor, variação e diferença absoluta:

| Bloco | Compara com |
|---|---|
| Hoje vs ontem | O **mesmo intervalo de horas** de ontem |
| 7 dias vs 7 anteriores | Os 7 dias imediatamente anteriores |
| 30 dias vs 30 anteriores | Os 30 dias imediatamente anteriores |

O detalhe do "mesmo intervalo de horas" importa: às 15h, "hoje" tem 15 horas de
vendas. Comparar com o dia inteiro de ontem faria toda manhã parecer uma queda.
A janela inteira é deslocada, não só a data.

### Os gráficos do período agora mostram os outros dias

Na aba **Gráficos**, as três visões do dia ganharam a curva de comparação:

| Gráfico | O que sobrepõe |
|---|---|
| Robux por hora | A curva de **ontem inteiro** por cima das barras de hoje |
| Vendas por hora | Idem, com a contagem |
| Acumulado do dia | **Ontem** e a **média dos últimos 7 dias** contra a área de hoje |

O eixo cobre o dia anterior **completo**, não só as horas já decorridas hoje.
Assim a comparação responde duas perguntas de uma vez: *estou à frente ou
atrás neste horário?* e *como foi o resto do dia ontem?*

O acumulado é o mais direto dos três: quando a área azul está abaixo da linha
laranja no mesmo horário, o dia está rendendo menos que ontem — e a linha
verde-água mostra o ritmo típico, que é uma referência mais estável do que um
único dia anterior que pode ter sido atípico.

### Gráficos interativos

Todos os gráficos respondem ao mouse: ao passar o cursor, uma linha-guia marca a
posição e uma caixa mostra **quanto foi feito naquele ponto em cada série**.

```
25/07 às 14h
Hoje:  1.250 Robux
Ontem:   980 Robux
```

Nas horas que o dia ainda não alcançou, só a curva de ontem aparece — em vez de
inventar um zero para hoje. O redesenho só acontece quando o índice sob o cursor
muda; sem essa trava, cada pixel de movimento repintaria a figura inteira.

**Dois gráficos:** Robux por dia — com o valor escrito em cada barra, uma
linha de média do período e um seletor de **7 / 14 / 30 / 90 dias** — e a
evolução de saldo e pendentes num eixo só.

O título avisa que o último dia ainda está em curso. Sem isso, a leitura errada
mais comum destes gráficos é achar que hoje despencou, quando o dia
simplesmente ainda não acabou.

**E a tabela do histórico**, um registro por dia: Robux, variação vs o dia
anterior (verde/vermelho), vendas, média por venda, maior venda, tipo que mais
rendeu e saldo no fechamento. O dia corrente aparece marcado como *parcial*.

O botão **Exportar histórico diário** gera um CSV com tudo isso, para abrir no
Excel ou jogar numa planilha própria.

### Se o aplicativo ficou fechado

Este era um furo real: a coleta normal só olha o **período atual** e descarta
tudo que é mais antigo. Se o app estivesse fechado no fim do dia, aquelas vendas
nunca eram gravadas — o dia ficava com o total truncado para sempre, e nenhuma
atualização posterior corrigia.

Agora, ao abrir, o app compara o horário da última coleta com o de agora. Se a
lacuna passa de 20 minutos, ele **recupera** o período inteiro que ficou sem
cobertura (até `backfill_max_days`, 7 por padrão), grava as vendas e recalcula o
fechamento de todos os dias afetados — inclusive os já encerrados, que são
reabertos só nesse momento.

Também dá para pedir isso na mão, pelo botão **Recuperar dias anteriores** na
aba Comparativo — útil se você suspeitar que algum dia ficou incompleto.

### Como o histórico é guardado

Cada dia vira uma linha na tabela `daily_stats`, com o consolidado fechado.
Isso não é a mesma coisa que somar a tabela `sales` na hora, e a diferença
importa por três motivos:

- o número de um dia encerrado **não muda mais** — uma poda de vendas antigas
  não reescreve o passado;
- a API do Roblox não devolve histórico ilimitado: o que não for guardado agora
  se perde para sempre;
- comparar 90 dias vira a leitura de 90 linhas, em vez de somar dezenas de
  milhares de vendas a cada atualização de tela.

O dia corrente é reconsolidado a cada coleta (sobrescrevendo o parcial) e
**congelado na virada**, junto com o reinício diário. O "dia" segue o horário de
reinício configurado: quem zera às 06:00 tem dias que vão das 06:00 às 06:00.

Ao atualizar de uma versão anterior, o histórico é **reconstruído
automaticamente** a partir das vendas que já estão no banco — a aba não começa
vazia.

A comparação com ontem também aparece no cartão do total, na tela principal
(`▲ 23% vs 12.430`).

### Meta do período

Definindo `daily_goal_robux`, uma barra de progresso aparece abaixo do
cabeçalho mostrando quanto falta. Ao bater 100% ela fica verde e o alerta de
meta é disparado uma vez.

---

## Executável e bandeja do sistema

### Gerar o .exe

```bash
pip install pyinstaller
python build_exe.py
```

Ou dê duplo clique em **`build_exe.bat`** (usa o ambiente virtual do projeto).
O resultado sai em `dist/RobuxMonitor.exe` — arquivo único, abre com duplo
clique, não exige Python instalado.

O script de build resolve três armadilhas automaticamente: o backend
`backend_tkagg` do matplotlib (carregado por *string*, invisível para o
analisador estático), os temas `.json` do CustomTkinter (dados, não código) e as
dependências opcionais (só entram se estiverem instaladas).

A configuração e o banco continuam em `~/.robux_monitor`, então dá para mover o
executável de pasta sem perder nada.


### Por que existe um `robux_monitor.py` na raiz

É o ponto de entrada do executável, e ele resolve um problema que **só aparece
no `.exe` pronto**.

Os módulos dentro de `app/` usam importações relativas (`from . import
APP_NAME`), que é o correto para código dentro de um pacote. O PyInstaller,
porém, executa o arquivo de entrada como `__main__` — sem pacote ao redor. Se a
entrada fosse `app/main.py`, o executável abriria e morreria com:

```
ImportError: attempted relative import with no known parent package
```

E nada disso apareceria durante o desenvolvimento, porque `python -m app.main`
importa o módulo como parte do pacote `app` e as relativas funcionam
normalmente. O sintoma só existe depois de empacotar.

`robux_monitor.py` fica **fora** do pacote e faz `from app.main import main`.
Com isso `app` continua sendo um pacote de verdade e nada dentro dele muda.

Ele também dá conta de outro detalhe do `--windowed`: um executável sem console
tem `sys.stdout` valendo `None`, e aí qualquer `print` viraria `AttributeError`
— o aplicativo cairia por causa de uma mensagem de log. A saída é redirecionada
para `~/.robux_monitor/saida.log` antes de qualquer outra coisa carregar.

Os módulos incluídos no `.exe` são **descobertos na hora**, varrendo `app/*.py`.
Antes havia uma lista escrita à mão, que envelhecia em silêncio: módulos
importados dentro de funções (o site, o túnel, a nuvem, o diagnóstico) ficavam
de fora, e o erro só aparecia quando alguém abrisse a tela que os usava.

### O ícone

Um desenho só, usado em três lugares: o arquivo do executável (Explorador e
barra de tarefas), o canto da janela e a bandeja do sistema. O código vive em
`app/branding.py`, que é o mesmo módulo usado em execução — antes a bandeja
desenhava um "R" próprio e o `.exe` não tinha ícone nenhum.

```
python tools/gerar_icone.py     # regenera assets/icone.ico e icone.png
```

**Três barras ascendentes, brancas sobre azul, a última em verde.** A forma é
igual em todos os tamanhos: o que você vê em 256 px é exatamente o que aparece
em 16 px.

O desenho anterior era uma linha diagonal com pontos e uma moeda sobre fundo
escuro. Ficava bonito grande e virava um borrão cinza na barra de tarefas —
que é onde o ícone realmente vive. Três coisas explicam a troca:

- **Formas retangulares, não diagonais.** Uma linha inclinada fina não cai em
  cima da grade de pixels, e o antialiasing a espalha em tons intermediários.
  Barras verticais caem na grade e saem com a borda dura em qualquer resolução.
- **Fundo saturado, forma clara** — não o contrário. Fundo escuro desaparece
  contra a barra de tarefas do Windows 11, que também é escura.
- **Cada tamanho é desenhado do zero**, com as medidas arredondadas para pixel
  inteiro. Nada é reduzido, nem na hora de gerar o `.ico`, nem em execução para
  a bandeja — encolher um desenho grande traz o borrão de volta.

Os testes travam isso. O mais útil mede a proporção de pixels em **tom
intermediário** em 16 px (nem o azul do fundo, nem a barra clara): se passar de
12%, o ícone voltou a ficar sujo e o teste falha.

### Bandeja

Com `pystray` e `pillow` instalados, fechar a janela **esconde** em vez de sair:
a coleta continua rodando e os alertas continuam sendo enviados. O ícone mostra
o total do período ao passar o mouse, e o menu tem *Abrir*, *Atualizar agora* e
*Sair*.

Isso é opcional em dois níveis: sem as bibliotecas, o app funciona como antes;
com elas instaladas, dá para desligar em Configurações ("Ao fechar, minimizar
para a bandeja").

> Detalhe de implementação: o `pystray` tem o próprio laço de eventos, que não
> pode ser o do Tkinter. O ícone roda numa thread separada e todo clique de menu
> volta para a thread da interface via `root.after(0, …)` — a única forma segura
> de tocar em widgets Tk de fora.

---

## Uso pelo terminal

Além da interface, existe um modo sem janela — ideal para o Agendador de Tarefas
do Windows ou para o `cron`.

```bash
# Descobrir os IDs dos seus grupos
python -m app.main --list-groups

# Coletar uma vez e imprimir o relatório
python -m app.main --once

# Coletar e já exportar
python -m app.main --once --export xlsx --output vendas.xlsx

# Testar a integração contra a API real do Roblox
python -m app.main --diagnose

# Subir só o site (coleta em segundo plano, sem janela)
python -m app.main --web
python -m app.main --web --tunel --porta 8080

# Usar outro arquivo de configuração / outro banco
python -m app.main --config perfil2.json --db D:\dados\robux.db

# Log detalhado
python -m app.main --once -v
```

Saída do `--once`:

```
────────────────────────────────────────────────────────────────────
 Robux Monitor 24h — janela rolante de America/Sao_Paulo
 23/07/2026 15:37:04  →  24/07/2026 15:37:04
────────────────────────────────────────────────────────────────────
 Total de Robux ......... 16.430
 Quantidade de vendas ... 77
 Média por venda ........ 213
 Maior venda ............ 3.200  (Passe VIP)
 Menor venda ............ 5      (Chapéu Simples)
────────────────────────────────────────────────────────────────────
 Por tipo:
   UGC                                12.430 Robux   (51 vendas, 75.7%)
   Game Pass                           3.200 Robux   (8 vendas, 19.5%)
   Bundle                                800 Robux   (2 vendas, 4.9%)
────────────────────────────────────────────────────────────────────
```

---

## Como funciona a coleta

A página `create.roblox.com/dashboard/transactions?tab=virtual` é um SPA em
React: o HTML chega praticamente vazio e os dados vêm por XHR. Inspecionando o
**DevTools → Network** dá para ver quais endpoints internos ela consome — e é
exatamente esses que o app chama, **sem raspar HTML**:

| Endpoint | Para quê |
|---|---|
| `GET economy.roblox.com/v2/groups/{id}/transactions` | vendas do grupo |
| `GET economy.roblox.com/v2/users/{id}/transactions` | vendas da conta pessoal |
| `GET economy.roblox.com/v1/groups/{id}/currency` | saldo disponível do grupo |
| `GET economy.roblox.com/v1/groups/{id}/revenue/summary/Day` | **Robux pendentes** do grupo |
| `GET economy.roblox.com/v1/users/{id}/currency` | saldo disponível da conta |
| `GET economy.roblox.com/v2/users/{id}/transaction-totals` | **Robux pendentes** da conta |
| `GET economy.roblox.com/v2/assets/{id}/details` | descobrir o tipo real do item |
| `GET users.roblox.com/v1/users/authenticated` | validar o cookie |
| `GET groups.roblox.com/v1/users/{id}/groups/roles` | listar seus grupos |

Parâmetros usados: `transactionType=Sale`, `limit=100`, `cursor=<cursor>`,
`sortOrder=Desc`.

**Playwright é o plano B**, não o plano A. Se as chamadas diretas falharem (WAF,
bloqueio por fingerprint, mudança de domínio), o app sobe um Chromium headless e
refaz as **mesmas** requisições via `context.request` — continua lendo JSON, não
DOM. Selenium não é usado em nenhum momento.

### Otimizações aplicadas

| Requisito | Como foi resolvido |
|---|---|
| **Coleta incremental** | O id da transação mais recente vira um **cursor**: na próxima atualização a paginação para assim que reencontra território conhecido. As vendas antigas do período vêm do banco. A rede passa a custar proporcional ao que é **novo**, não ao tamanho do período |
| Evitar requisições desnecessárias | Cache de tipos de item **compartilhado entre todas as contas** e semeado a partir do banco: item já classificado antes não gera nova consulta |
| Reutilizar sessão autenticada | Uma `requests.Session` por conta, com keep-alive, viva enquanto o app roda |
| Parada antecipada | Além do cursor: quando uma página inteira sai do período, a paginação para |
| Carregar em paralelo | `ThreadPoolExecutor` para todos os alvos de todas as contas, para os saldos e para o enriquecimento de tipos |
| Não duplicar no banco | Índice `UNIQUE` em `transaction_id`; quando a API não manda ID, geramos um hash determinístico dos campos |
| Não reescrever o que não mudou | Impressão digital em memória por venda: numa recoleta, as inalteradas nem chegam ao SQLite |
| Rate limit | Intervalo mínimo entre requisições + leitura do `Retry-After` + backoff exponencial com jitter |

### O ganho da coleta incremental

Num grupo com ~5.000 vendas por dia, uma atualização precisava percorrer ~50
páginas de 100 itens. A cada 5 minutos, isso é **14.400 requisições por dia** —
o caminho mais curto para o rate limit do Roblox.

Com o cursor, depois da primeira coleta cada atualização busca **1 página**:
cerca de 288 requisições por dia, uma redução de ~50×.

A cada `full_sweep_every` coletas (padrão 12, ≈ 1 hora) o app faz uma varredura
completa de propósito, para reconciliar mudanças em transações antigas — uma
venda que estava pendente e foi liberada, por exemplo. É o equilíbrio entre
economizar requisições e nunca ficar com dado velho.

Dá para desligar em Configurações ("Coleta incremental"), caso queira o
comportamento antigo.

---

## Desempenho medido

O projeto tem um benchmark próprio, com volumes de um grupo movimentado
(5.000 vendas no período):

```bash
python tools/benchmark.py           # relatório legível
python tools/benchmark.py --json    # para comparar versões
```

Resultados da rodada de otimização (mediana de 5 execuções):

| Operação | Antes | Depois | |
|---|---:|---:|---|
| Gravação repetida (o caso de cada 5 min) | 68,7 ms | **1,0 ms** | 70× |
| Estatísticas do período | 63,1 ms | **2,4 ms** | 26× |
| Parsing de datas | 12,5 ms | **1,2 ms** | 10× |
| Consulta da janela | 61,8 ms | **31,2 ms** | 2× |
| Parsing das transações | 40,0 ms | **27,2 ms** | 1,5× |
| Gravação inicial (uma vez só) | 96,1 ms | 115,9 ms | −20% |

O que mudou, e por quê:

- **Gravação repetida** — cada venda ganha uma impressão digital em memória. Na
  recoleta, as que não mudaram nem chegam ao SQLite. Antes, todas as 5.000
  linhas eram reescritas a cada ciclo, sem nenhuma informação nova.
- **Estatísticas** — passaram a ser calculadas em SQL. Antes, o app carregava
  todas as vendas em objetos Python só para produzir sete números.
- **Parsing de datas** — `fromisoformat` direto como caminho rápido; a regex e
  as normalizações (formato .NET com 7 casas decimais) só entram quando ele
  falha. Antes, o caminho lento rodava sempre.
- **Consulta da janela** — leitura posicional em vez de acesso por nome de
  coluna, e a data reconstruída do epoch em vez de reinterpretada do texto.
- **Gravação inicial** ficou 20 ms mais lenta por causa de um índice de
  cobertura novo. É um custo único por venda, que se paga nas leituras
  conforme o histórico cresce — e que praticamente desaparece com a coleta
  incremental, já que os lotes de escrita ficam pequenos.

Do lado da interface, três mudanças que se sentem mais do que se medem:

- a busca da tabela tem **debounce** de 220 ms — antes, digitar "chapéu"
  reconstruía a tabela seis vezes, uma por letra;
- a tabela desenha no máximo **1.000 linhas** por vez (os totais continuam
  considerando tudo) — inserir no `Treeview` custa ~50 µs por linha;
- os painéis de gráfico só são **criados quando a aba é aberta**. Como
  instanciá-los puxa o matplotlib inteiro, a janela abre bem mais rápido para
  quem não usa essas abas — e gráfico invisível não é redesenhado a cada coleta.

---

## Tratamento de datas

Este é o ponto mais sensível do projeto, e a regra é única:

1. O Roblox devolve UTC em ISO-8601, às vezes com **7 casas decimais** (formato
   .NET) que o `datetime.fromisoformat` não aceita — o parser trunca para 6.
2. Todo timestamp vira um `datetime` **aware em UTC** assim que entra no app, e é
   assim que é gravado no banco.
3. A exibição converte para `America/Sao_Paulo` (ou o fuso configurado).
4. O filtro usa `created_ts` (epoch), então compara **instantes absolutos** — o
   fuso em que a janela foi construída é irrelevante, o que vale é o instante.

Quem decide o intervalo é sempre `AppSettings.current_window()`, que despacha
para uma de duas funções em `app/utils.py`:

```python
>>> from app.utils import daily_window, rolling_window
>>> from datetime import datetime
>>> from zoneinfo import ZoneInfo
>>> sp = ZoneInfo("America/Sao_Paulo")

# Modo diário: 23:59 tem o dia todo...
>>> ini, fim = daily_window("00:00", "America/Sao_Paulo",
...                         reference=datetime(2026, 7, 24, 23, 59, tzinfo=sp))
>>> (fim - ini).total_seconds()
86340.0

# ...e um minuto depois volta a zero.
>>> ini, fim = daily_window("00:00", "America/Sao_Paulo",
...                         reference=datetime(2026, 7, 25, 0, 0, tzinfo=sp))
>>> (fim - ini).total_seconds()
0.0

# Modo rolante: sempre 24 h, atravessando a virada do dia.
>>> ini, fim = rolling_window(24, "America/Sao_Paulo")
>>> (fim - ini).total_seconds()
86400.0
```

Nada no código usa `date.today()` para filtrar. O `.replace(hour=…)` que
reposiciona o horário de reinício é aplicado depois da aritmética de dias,
justamente para o horário de parede continuar certo mesmo com mudança de
horário de verão no meio.

---

## Banco de dados

SQLite em `~/.robux_monitor/robux_monitor.db` (configurável), modo WAL.

### `sales`

Uma linha por venda, com `transaction_id` `UNIQUE`. Guarda item, tipo, tipo
bruto, `AssetTypeId`, Robux, pendência, comprador, origem (usuário/grupo), link,
data em ISO e em epoch, além de `first_seen_utc` / `updated_utc`.

Reexecutar a coleta **não duplica** — apenas atualiza o que mudou (por exemplo,
uma venda que era pendente e foi liberada).

### `history`

Uma linha por coleta: janela analisada, vendas encontradas, quantas eram novas,
total de Robux, duração, estratégia (`api` ou `playwright`), status e mensagem.
É o que alimenta a aba **Histórico**.

Cada venda guarda também `account_id` / `account_label`, então dá para saber de
qual conta ela veio mesmo depois de remover a conta da configuração.

### `balances`

Uma linha por leitura, por grupo/conta: `robux` (disponível), `pending_robux`,
`captured_utc` e a conta de origem. É o que alimenta os cartões do topo, a aba
**Saldos** e o histórico de caixa. Como a coleta roda a cada 5 minutos, use
`Database.prune_balances(keep_days=90)` para não deixar a tabela crescer sem fim.

Uma leitura é gravada se **pelo menos um** dos dois números veio com sucesso —
gravar um zero de "sem permissão" estragaria os gráficos de evolução.

### `settings`

Chave/valor para estado de execução (`schema_version`, `last_collection_utc`).
As preferências do usuário ficam no JSON, porque o caminho do próprio banco é
uma delas.

Consultas prontas: `sales_between`, `stats_between`, `hourly_totals`,
`totals_by_type`, `daily_totals`, `history`, `asset_type_cache`,
`latest_balances`, `balance_history`.

### Migração automática

Bancos de versões anteriores são migrados sozinhos ao abrir, por `ALTER TABLE`:
v1 → v2 acrescenta as colunas de conta em `sales` e cria a tabela `balances`;
v2 → v3 acrescenta `balances.pending_robux`. Os dados antigos continuam
intactos, e a migração é idempotente.

---

## Arquitetura

```
robux_monitor/
├── app/
│   ├── __init__.py       versão e nome da aplicação
│   ├── main.py           ponto de entrada (GUI e CLI)
│   ├── ui.py             interface CustomTkinter + exportadores
│   ├── scraper.py        sessão HTTP, cliente da API, fallback Playwright
│   ├── database.py       SQLite (sales, daily_stats, balances, notifications…)
│   ├── models.py         Sale, BalanceSnapshot, SaleStats, parser da API
│   ├── charts.py         agregações + gráficos (sem dependência de janela)
│   ├── chart_views.py    widgets Tk que embutem os gráficos
│   ├── notifications.py  regras de alerta, toast do Windows e Discord
│   ├── tray.py           ícone na bandeja (opcional)
│   ├── crypto.py         proteção dos cookies via DPAPI do Windows
│   ├── settings.py       configuração persistente, contas e cookies
│   ├── utils.py          janelas, timezone, formatação, rate limit, logging
│   └── exceptions.py     hierarquia de erros com mensagem amigável
├── tests/
│   ├── conftest.py
│   ├── test_utils.py     janelas (diária e rolante), datas, formatação
│   ├── test_models.py    parser da API, tipos, estatísticas
│   ├── test_settings.py  contas múltiplas, migração da config, cookies
│   ├── test_scraper.py   paginação, parada antecipada, saldo, multi-conta
│   ├── test_database.py  deduplicação, janelas, agregações, ranking, saldos
│   ├── test_daily.py     fechamento diário, comparativos e tendência
│   ├── test_notifications.py  as 4 regras de alerta e a trava de envio único
│   ├── test_crypto.py    proteção dos cookies e compatibilidade
│   └── test_migration.py bancos antigos abrindo nas versões novas
├── requirements.txt
├── build_exe.py / build_exe.bat   geração do executável
├── run.bat / run.sh
└── README.md
```

### Modelo de concorrência

Tkinter não é thread-safe. A coleta roda numa thread separada que **nunca** toca
em widgets — ela publica mensagens numa `queue.Queue`, e a thread da interface
drena essa fila a cada 120 ms dentro de `after()`:

```
thread de coleta ──(fila)──> thread da UI (loop after) ──> widgets
```

É o que mantém a janela responsiva e a barra de progresso andando de verdade.

### Sobre os gráficos

São quatro, todos na janela rolante atual:

1. **Robux por hora** — barras, uma por hora (horas sem venda aparecem como zero).
2. **Vendas por hora** — barras com a contagem.
3. **Distribuição por tipo** — barras horizontais ordenadas. Foi escolhida em vez
   de pizza/rosca porque compara valores próximos com muito mais precisão e
   aguenta mais de 6 categorias (acima de 8 tipos, a cauda vira "Outros").
4. **Evolução do total** — área acumulada.

Cada gráfico é uma série só, então usa uma cor só — azul para Robux, verde-água
para quantidade. Sem gradiente por valor (isso duplicaria a informação que o
tamanho da barra já dá), grade em fio sólido discreto e rótulo direto apenas
onde importa: a hora de pico e o total final.

As figuras são construídas pela API orientada a objetos do matplotlib (sem
`pyplot`), o que evita estado global — obrigatório dentro do Tk.

---

## Configurações

Arquivo: `~/.robux_monitor/config.json` (permissão `600`).

| Chave | Padrão | O que faz |
|---|---|---|
| `refresh_interval_minutes` | `5` | Intervalo da atualização automática |
| `window_mode` | `"daily"` | `"daily"` (zera no horário) ou `"rolling"` (últimas N h) |
| `daily_reset_time` | `"21:00"` | Horário em que a contagem diária zera |
| `window_hours` | `24.0` | Tamanho da janela — só no modo `rolling` |
| `timezone` | `America/Sao_Paulo` | Fuso de exibição e da janela |
| `auto_refresh_enabled` | `true` | Liga/desliga a atualização automática |
| `accounts` | `[]` | Lista de contas (ver abaixo) |
| `fetch_balances` | `true` | Consultar o saldo atual dos grupos |
| `encrypt_cookies` | `true` | Cifrar os cookies em disco com a DPAPI |
| `desktop_notifications` | `true` | Notificação nativa do sistema |
| `discord_webhook_url` | `""` | Webhook do Discord (vazio = desligado) |
| `alert_sale_threshold` | `0` | Avisar em venda acima deste valor |
| `daily_goal_robux` | `0` | Meta do período (0 = sem meta) |
| `alert_pending_released` | `true` | Avisar quando pendentes forem liberados |
| `alert_released_threshold` | `100` | Liberação mínima que gera aviso |
| `alert_session_errors` | `true` | Avisar quando um cookie expirar |
| `alert_drop_enabled` | `true` | Avisar quando o dia estiver muito abaixo do normal |
| `alert_drop_percent` | `50` | Quanto abaixo do esperado dispara o aviso |
| `alert_drop_min_hours` | `4` | Horas de dia antes de o aviso poder sair |
| `alert_drop_baseline_days` | `7` | Dias que entram na média de referência |
| `alert_drop_min_expected` | `200` | Piso de Robux esperados para valer o aviso |
| `alert_stalled_items` | `true` | Avisar quando um item parar de vender |
| `alert_stalled_days` | `5` | Dias de silêncio até o item contar como parado |
| `alert_stalled_min_sales` | `6` | Vendas mínimas para o item "contar" antes de parar |
| `report_frequency` | `off` | Resumo automático: `off`, `daily` ou `weekly` |
| `report_weekday` | `0` | Dia do resumo semanal (0 = segunda) |
| `report_time` | `09:00` | Horário do resumo no modo rolante |
| `report_top_items` | `5` | Itens no ranking do resumo |
| `web_enabled` | `false` | Subir o site junto com o aplicativo |
| `web_port` | `8000` | Porta do site |
| `web_password` | `""` | Senha do site (obrigatória para ele subir) |
| `web_tunnel` | `false` | Abrir o endereço público com o cloudflared |
| `web_host` | `0.0.0.0` | `0.0.0.0` aceita a rede local; `127.0.0.1` só a máquina |
| `focus_source_id` | `0` | Grupo em foco na tela (`0` = todos somados) |
| `show_money` | `true` | Mostrar o valor em dinheiro ao lado dos totais |
| `devex_usd_per_100k` | `380.0` | Taxa do DevEx em US$ por 100.000 Robux |
| `money_currency` | `BRL` | Moeda exibida (`BRL` ou `USD`) |
| `usd_to_brl` | `5.40` | Cotação do dólar (usada quando a moeda é `BRL`) |
| `minimize_to_tray` | `true` | Fechar a janela minimiza para a bandeja |
| `start_minimized` | `false` | Já abrir minimizado |
| `database_path` | `~/.robux_monitor/robux_monitor.db` | Caminho do banco |
| `export_directory` | `~/Documents` | Pasta sugerida na exportação |
| `page_size` | `100` | Itens por página (10, 25, 50 ou 100) |
| `max_pages` | `40` | Teto de segurança de uma varredura inteira. Cada **atualização** gasta no máximo 12 páginas por alvo; o resto continua na seguinte |
| `parallel_workers` | `6` | Threads em paralelo |
| `min_request_interval` | `0.35` | Segundos mínimos entre requisições. É o **piso**: a cada 429 o aplicativo desacelera sozinho a partir daqui |
| `incremental_collection` | `true` | Buscar só as vendas novas a cada atualização |
| `full_sweep_every` | `12` | A cada N coletas, faz uma varredura completa |
| `backfill_on_start` | `true` | Ao abrir, recuperar o período em que ficou fechado |
| `backfill_max_days` | `7` | Quantos dias o backfill volta no tempo |
| `enrich_asset_types` | `true` | Separar UGC de Camisa/Calça/T-Shirt |
| `include_pending` | `true` | Contar vendas pendentes |
| `use_playwright_fallback` | `true` | Usar o navegador se a API falhar |
| `request_timeout` | `20.0` | Timeout HTTP em segundos |

Cada item de `accounts` tem:

| Chave | Padrão | O que faz |
|---|---|---|
| `account_id` | gerado | Identificador interno (usado nas variáveis de ambiente) |
| `label` | `"Nova conta"` | Apelido exibido na interface |
| `cookie` | `""` | `.ROBLOSECURITY` desta conta |
| `enabled` | `true` | Contas desligadas ficam salvas mas não são coletadas |
| `monitor_user_account` | `false` | Incluir as vendas da conta pessoal |
| `group_ids` | `[]` | IDs dos grupos monitorados nesta conta |
| `group_names` | `{}` | Cache `id → nome`, preenchido por "Carregar grupos" |

---

## Erros comuns

| Situação | O que o app faz | O que você faz |
|---|---|---|
| Cookie vazio/mal formatado | `InvalidCookieError` com instrução na tela | Cole o valor completo do `.ROBLOSECURITY` |
| Sessão expirada de uma conta (401) | Vira **aviso** daquela conta; as outras contas seguem normalmente | Faça login de novo e reimporte o cookie dela |
| Sem permissão no grupo (403) | Vira **aviso**; os outros grupos continuam | Peça a permissão "Ver finanças do grupo" |
| Saldo ou pendente indisponível | Linha amarela na aba Saldos com o motivo; os dois valores falham de forma independente e o total soma só o que deu certo | Verifique a permissão financeira |
| Sem internet / DNS | 4 tentativas com backoff, depois mensagem clara | Verifique a conexão |
| Rate limit (429) | Guarda o que já leu, desacelera, e continua de onde parou na próxima atualização — veja [Grupos grandes](#grupos-grandes-e-o-limite-do-roblox) | Nada. Deixe o aplicativo aberto |
| API mudou de formato | Transações inválidas são puladas com log; domínios alternativos são tentados | Abra o log em `~/.robux_monitor/robux_monitor.log` |
| Chamada direta bloqueada | Cai automaticamente no Playwright | `playwright install chromium` |
| `ZoneInfoNotFoundError` no Windows | Mensagem explicando | `pip install tzdata` |

Nada disso derruba a aplicação: erros por alvo viram avisos, e a próxima coleta
automática continua sendo agendada.

---

## Testes

```bash
pip install pytest
pytest tests -v
```

555 testes cobrindo o que mais importa:

- o **pacote publicado**, verificado pela regra que o torna útil: **ele leva
  dados, não conclusões**. Testes fixam que as vendas vão venda a venda (para
  qualquer período ser recalculável no navegador), que nenhum valor chega com
  moeda aplicada (`"R$"` no pacote quebra o teste — senão trocar de moeda no
  celular não valeria para o histórico), que nada é duplicado por grupo, e que
  somar os grupos dá o total. Mais: `item_id = 0` não pode duplicar no
  dicionário de itens (`0` é falso em Python e o SQL usa `IS NULL` — a confusão
  criava duas entradas para o mesmo produto), o truncamento é anunciado, as
  vendas mais recentes sobrevivem ao corte, e um dia de 3.200 vendas continua
  cabendo comprimido em menos de 400 KB;
- a **compressão antes da cifra**: ida e volta, e a garantia de que ela ainda
  encolhe pela metade — se parar de valer, o painel fica lento sem avisar;
- a **resistência a força bruta offline**, que é o ataque que de fato se aplica
  a um arquivo cifrado hospedado em endereço público: as iterações do PBKDF2
  seguem a recomendação atual (600 mil), um arquivo gravado com o número antigo
  **continua abrindo** (senão o histórico da nuvem seria descartado como
  corrompido em silêncio, na primeira execução após a mudança), e senhas fracas
  são recusadas antes de publicar — com a explicação do motivo, não só da regra;
- o **preparo da cópia para o GitHub**, que é onde um erro custa caro: o
  repositório da nuvem é público e o `config.json` guarda o cookie do Roblox.
  Os testes plantam um cookie de formato real em cada caminho possível — no
  `config.json`, dentro de um arquivo permitido, escondido numa pasta funda — e
  exigem que ele não chegue do outro lado; no caso do arquivo permitido, que a
  cópia inteira seja **apagada**. E que o código do próprio projeto, que cita a
  marca do cookie em comentários, não dispare alarme falso — porque a saída
  natural para um alarme falso seria desligar a verificação;

- o **grupo grande cortado por rate limit**, verificado por convergência e não
  por "tratou o 429": depois de N atualizações o grupo está **inteiro** no
  banco, mesmo que nenhuma delas sozinha tenha conseguido percorrê-lo — e
  nenhuma rodada pode ficar sem progresso (que é a diferença entre "vai
  demorar" e "nunca termina"). Também: as páginas lidas antes do corte
  sobrevivem, o ponto de retomada aponta para a página certa, a coleta **não**
  abre um segundo buraco quando falha com atraso pendente, o saldo é consultado
  antes das transações, a varredura periódica não apaga o progresso, e a
  primeira coleta de um grupo grande não sai em rajada. Cada uma dessas
  correções foi conferida por mutação — desfazê-la no código quebra o teste
  correspondente;

- o **filtro por grupo**, verificado por uma propriedade em vez de um valor
  fixo: **a soma dos recortes tem de dar exatamente o total**, em cada consulta
  (período, vendas, série por hora, tipos, ranking, dia a dia, saldo e o mapa de
  calor, célula a célula). Se um dia alguma consulta esquecer o `WHERE`, ou
  contar uma venda em dois grupos, o teste quebra antes de virar um número
  errado na tela. Também: o histórico por grupo respeitando o reinício das 21:00
  (20:30 e 22:30 do mesmo dia caem em dias diferentes), um item de mesmo nome em
  dois grupos não se misturando na ficha, e o grupo recém-adicionado — que ainda
  só tem saldo, nenhuma venda — aparecendo no seletor;

- a **janela de ontem**: encaixa exatamente onde hoje começa, começa em
  00:00 UTC e uma venda às 22h pertence ao dia seguinte, não a ontem;
- o **limite de dia às 21:00**: o período começa exatamente em 00:00 UTC, o
  rótulo segue o dia dominante, e a migração respeita quem escolheu outro
  horário ou usa outro fuso;
- o **tooltip do mouse**: índice mais próximo, série mais curta que a outra,
  eixo horizontal e o esconder ao sair do gráfico;
- as **séries de comparação** dos gráficos: horas sem venda viram zero (para
  as curvas de dois dias ficarem alinhadas posição a posição) e a média por
  hora usa a janela certa de cada dia — um teste pegou um deslocamento de um
  dia aí, que no gráfico teria passado despercebido;
- o **histórico diário**: um dia encerrado não pode ser reescrito nem por uma
  poda de vendas antigas, o dia é nomeado pelo fuso local (03:00 UTC é dia 25
  em Brasília, não 24), e a comparação com ontem usa o mesmo intervalo de horas;
- a **coleta incremental**: parar ao reencontrar o cursor, cursor desconhecido
  não travando a paginação, e o período ficando completo ao juntar o que veio
  da rede com o que já estava no banco (com o dado fresco vencendo);
- os **alertas**: as cinco regras, e principalmente a trava de envio único —
  recoletar a mesma venda cinco vezes gera exatamente um aviso;
- o **alerta de queda anômala**: dia fraco avisa, dia normal não, a hora em
  curso entra interpolada, as travas de hora mínima e base mínima seguram o
  alarme falso, e o perfil histórico é consultado uma vez só por período;
- a **conversão para dinheiro**: valores conferidos na mão (não recalculados
  com a mesma fórmula que está sendo testada), taxa configurável, e moeda
  inválida ou real sem cotação caindo para dólar em vez de mentir na tela;
- o **diagnóstico da API**: cada campo sumido é apontado pelo nome, um endpoint
  sem permissão não interrompe os demais, um payload que o parser não lê é
  reportado como tal, o resumo aponta a causa provável — e o cookie não aparece
  no relatório;
- o **mapa de calor**: toda célula com o mesmo divisor (o que torna a média
  comparável), horas sem venda contando como zero, a hora em curso ficando de
  fora, e a melhor faixa atravessando a meia-noite sem virar duas metades;
- a **ficha do item**: agrupamento igual ao do ranking (inclusive para itens sem
  `item_id`), histórico em ordem e preço mínimo/máximo;
- a **detecção de item parado**: o item ativo não entra, o que vendeu uma vez
  por acaso também não, e aumentar a tolerância deixa de acusar;
- o **resumo automático**: o período é sempre o já fechado, o semanal só sai no
  dia escolhido e cobre sete períodos, a chave muda a cada período (cinco
  coletas geram um resumo só) e o envio forçado ignora a trava;
- o **controle de acesso do site**, contra um servidor de verdade: `/` e
  `/api/dados` sem sessão, senha errada não criando sessão, cookie forjado
  recusado, sessão vencida recusada, "sair" apagando o cookie e o servidor se
  recusando a subir sem senha — é o teste que mais importa, porque com o túnel
  ligado o endereço é público;
- a **captura do endereço do túnel** a partir da saída real do cloudflared;
- a **criptografia do painel publicado**: ida e volta, senha errada recusada,
  um byte alterado recusado, IV e sal nunca repetindo, e — o teste que mais
  importa — a garantia de que **nenhum termo legível** (nome de item, total,
  nome do grupo) sobra no arquivo que vai para um repositório público;
- a **detecção de cookie vencido na nuvem**: a coleta trata falha de uma conta
  como aviso, não como exceção, e na nuvem esse aviso é a única pista de que o
  painel congelou — os testes fixam quais avisos contam e quais não;
- a **sobrevivência do banco** entre execuções, cifrado, e o que fazer quando
  ele não existe ou está corrompido (recomeçar, nunca travar o agendador);
- a **detecção de Robux liberados**: queda do pendente vira alerta, aumento não,
  e a primeira leitura (sem base de comparação) não dispara nada;
- a **criptografia**: ida e volta, idempotência, texto puro passando intacto e o
  objeto em memória nunca sendo corrompido pelo que vai para o disco;
- o **ranking** e os totais por dia **no fuso local** (uma venda às 23h de
  Brasília não pode cair no dia seguinte);

- o **reinício diário**: 23:59 com o dia inteiro, 00:00 zerado, horário de
  reinício customizado antes/depois de ter passado, e a garantia de que a janela
  nunca fica negativa em nenhuma das 24 horas do dia;
- a **janela rolante de 24 h** (incluindo a virada do dia e o caso "não pode ser
  meia-noite");
- o **parser de datas** do Roblox (sufixo `Z`, offset explícito, 7 casas
  decimais do formato .NET, epoch);
- o parser de transações com campos ausentes e a geração determinística de IDs
  sintéticos;
- a **paginação com parada antecipada** e o comportamento quando a API inverte a
  ordem;
- **múltiplas contas**: alvos separados por conta, totais somados, e uma conta
  com cookie expirado não derrubando as outras;
- a **migração** da configuração antiga (cookie único → conta "Principal") e do
  banco v1 → v2 → v3;
- o **saldo e os pendentes**, incluindo cada um falhando sozinho sem levar o
  outro junto, e "sem permissão" virando aviso em vez de exceção;
- a deduplicação do banco em reexecuções.

---

## Segurança

Cada cookie `.ROBLOSECURITY` **dá acesso total à conta correspondente**. Neste
projeto eles:

- ficam **cifrados em disco** com a DPAPI do Windows (ver abaixo);
- ficam salvos apenas no seu computador, em `~/.robux_monitor/config.json` com
  permissão `600`;
- nunca são enviados para lugar nenhum além de `*.roblox.com`;
- aparecem mascarados nos logs (`_|WARN…3f8a (742 chars)`);
- são exibidos como `••••` na interface, com botão para revelar.

### Criptografia dos cookies (DPAPI)

A permissão do arquivo impede outros usuários do sistema de ler, mas não protege
contra o arquivo ser **copiado** — backup na nuvem, pendrive, ou um infostealer,
que é exatamente o tipo de malware que caça esse cookie.

A DPAPI (*Data Protection API*) do Windows resolve isso sem senha nenhuma: o
sistema cifra com uma chave derivada da sua conta de usuário, e o valor **só
volta a ser legível pelo mesmo usuário, na mesma máquina**. Copiar o
`config.json` para outro computador não adianta.

No arquivo, um cookie protegido aparece como `dpapi:<base64>`. O prefixo permite
reconhecer o que já está cifrado, migrar automaticamente na primeira gravação e
voltar atrás desligando a opção. A implementação usa `ctypes` chamando
`crypt32.dll` direto — **zero dependência externa**.

Fora do Windows a proteção não existe: o app registra um aviso e grava em texto
puro, em vez de fingir uma segurança que não está lá.

Nunca compartilhe esses valores, nem cole prints da tela com eles visíveis. Se
suspeitar de vazamento, faça logout de todas as sessões em
`roblox.com/my/account#!/security` — isso invalida o cookie na hora.

---

*Projeto independente, sem vínculo com a Roblox Corporation. Usa as mesmas APIs
internas que o Creator Dashboard usa no navegador, com a sua própria sessão.*

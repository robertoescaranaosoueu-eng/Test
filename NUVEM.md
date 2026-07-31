# Painel 24 horas — passo a passo

Este guia coloca o painel no ar de forma permanente: ele continua atualizando
**com o seu computador desligado**, porque quem coleta passa a ser um servidor
do GitHub, não a sua máquina.

Custo: **zero**. Não precisa de cartão.
Tempo: **uns 20 minutos**, quase tudo copiando e colando.

---

## Antes de começar: leia isto

Para coletar sem o seu PC, o cookie `.ROBLOSECURITY` precisa ficar guardado
fora da sua máquina. Esse cookie **não é uma senha comum**:

- Quem tem ele entra na sua conta do Roblox **sem senha** e **sem a verificação
  em duas etapas**.
- Dá acesso a Robux, itens, grupos e configurações.

No GitHub ele fica num "segredo": cifrado em repouso, invisível nos registros,
exposto só ao processo que roda a coleta. É o mesmo mecanismo que empresas usam
para guardar chaves de produção. Mas continua sendo uma cópia do seu cookie fora
do seu computador — se a sua conta do GitHub for invadida, ele vai junto.

**Duas coisas que reduzem muito o risco:**

1. **Use uma conta secundária do Roblox**, não a principal. Convide ela para o
   grupo com um cargo que só permita ver a receita. Se o cookie vazar, o que se
   perde é o acesso a uma conta vazia — e não à sua.
2. **Ative a verificação em duas etapas na sua conta do GitHub.** É o cadeado
   que protege o segredo.

Se em algum momento você quiser desligar tudo: apague o segredo `ROBLOSECURITY`
no GitHub e clique em "Sair de todas as sessões" no Roblox
(Configurações → Segurança). O cookie guardado vira inútil na hora.

> **Sobre a estabilidade da sessão.** O Roblox às vezes derruba um cookie usado
> de um lugar muito diferente do habitual, e os servidores do GitHub ficam nos
> Estados Unidos com endereço diferente a cada execução. Pode ser que o cookie
> caia com alguma frequência. O app **avisa no Discord** quando isso acontece, e
> o painel mostra o alerta na tela — você não vai descobrir por acaso. Se
> acontecer demais, dá para mudar de casa: o mesmo comando roda igual num
> servidor de endereço fixo, e a migração é trocar onde ele é executado.

---

## 1. Criar a conta no GitHub

Se você já tem, pule.

1. Vá em [github.com/signup](https://github.com/signup)
2. Crie a conta com um e-mail seu
3. **Ative a verificação em duas etapas**: clique na sua foto (canto superior
   direito) → Settings → Password and authentication → Two-factor
   authentication → Enable

---

## 2. Criar o repositório

1. Clique no **+** no canto superior direito → **New repository**
2. Nome: `robux` (ou o que preferir)
3. Deixe em **Public**

   > Público é necessário porque o GitHub Pages só é gratuito assim. **Não tem
   > problema**: tudo o que este projeto publica está criptografado com a sua
   > senha. Quem abrir o repositório vê um bloco de letras embaralhadas.

4. Marque **Add a README file**
5. **Create repository**

---

## 3. Descobrir os IDs dos seus grupos

O jeito mais rápido: **abra a página do grupo no Roblox e olhe o endereço**.

```
roblox.com/groups/1234567/Nome-Do-Seu-Grupo
                  ^^^^^^^ é este número
```

Anote um por grupo. Você vai precisar deles no passo 5.

> Se preferir a lista completa do que aquele cookie enxerga, no **seu
> computador**, na pasta `robux_monitor` do Desktop, abra o Prompt de Comando
> ali dentro (clique na barra de endereço do Explorador, escreva `cmd` e dê
> Enter) e rode:
>
> ```
> .venv\Scripts\python.exe -m app.main --list-groups
> ```

---

## 4. Preparar e enviar o projeto

### 4a. Montar a cópia limpa

A sua pasta tem um arquivo que **nunca** pode ir para um repositório público: o
`config.json`, que guarda o seu cookie do Roblox. Em vez de confiar em lembrar
disso na hora de arrastar arquivos, rode:

```
.venv\Scripts\python.exe preparar_nuvem.py
```

Ele cria a pasta **`_para_o_github`** com só o que a nuvem precisa, e antes de
terminar lê cada arquivo copiado procurando a assinatura de um cookie. Se achar
qualquer coisa parecida, apaga tudo e para — a mensagem vai ser bem clara.

De quebra ele deixa de fora o que só faria peso: o `cloudflared.exe` (55 MB), a
pasta `.venv`, o banco de dados e os executáveis já construídos. A cópia fica
com cerca de 1,3 MB.

### 4b. Arrastar para o GitHub

Na página do repositório recém-criado:

1. **Add file** → **Upload files**
2. Abra a pasta `_para_o_github`, selecione **tudo o que está dentro dela**
   (Ctrl+A) e arraste para a página

   > É o **conteúdo**, não a pasta. Depois de subir, a raiz do repositório tem
   > que mostrar `app` e `.github` — se mostrar `_para_o_github`, apague e
   > arraste de novo por dentro.
   >
   > Se a pasta `.github` não aparecer para selecionar, ela está oculta: no
   > Explorador do Windows, aba **Exibir** → marque **Itens ocultos**.

3. Escreva qualquer coisa em "Commit changes" e confirme

> **Quando for atualizar depois**, é o mesmo caminho: rode `preparar_nuvem.py`
> de novo e arraste o conteúdo por cima. O GitHub substitui o que mudou.

---

## 5. Cadastrar os segredos

No repositório: **Settings** → (menu da esquerda) **Secrets and variables** →
**Actions** → botão **New repository secret**.

Crie um de cada vez:

| Name | Secret |
|---|---|
| `ROBLOSECURITY` | O cookie da conta. Cole o valor **inteiro**, começando em `_\|WARNING:-DO-NOT-SHARE-THIS...` |
| `ROBUX_SENHA` | Uma senha que **você inventa agora** — mínimo 12 caracteres. É a que abre o painel no celular, e a única coisa protegendo os seus números. Prefira uma **frase** que você lembre (`minha loja vende chapeu`) a uma senha curta e complicada: contra quem testa senhas por força bruta, comprimento vale muito mais que símbolo. O script recusa senhas fracas antes de publicar. |
| `ROBUX_GRUPOS` | Os IDs do passo 3, separados por vírgula. Ex.: `1234567,7654321`. Pode até colar a URL do grupo inteira — ele extrai o número. **Sem este segredo a coleta falha**, e é o erro mais comum. |
| `DISCORD_WEBHOOK` | *(opcional)* A URL do seu webhook, para ser avisado se o cookie cair |

> **Onde pegar o cookie:** no navegador, com a conta logada no Roblox, aperte
> **F12** → aba **Application** (ou *Armazenamento*) → **Cookies** →
> `https://www.roblox.com` → clique em `.ROBLOSECURITY` → copie o **Value**
> inteiro.
>
> O aplicativo no seu PC também mostra: Ajustes → a conta → botão **Mostrar**.

---

## 6. Ligar o GitHub Pages

**Settings** → **Pages** (menu da esquerda):

- **Source:** `GitHub Actions`  ← **não** é "Deploy from a branch"
- pronto, não há mais nada para escolher

O endereço do seu painel aparece ali no topo, algo como:

```
https://SEU-USUARIO.github.io/robux/
```

> **Se você já tinha isso rodando na versão antiga**, ela usava
> `Deploy from a branch` + pasta `/docs`. Troque para `GitHub Actions` e apague
> a pasta `docs/` do repositório (ela virou lixo — o painel agora é publicado
> direto, sem passar pelo git). O motivo está no README, em
> *Nada é commitado no repositório*: a pasta antiga fazia o repositório crescer
> cerca de 1,7 GB por dia.

---

## 7. Rodar a primeira coleta

A coleta roda sozinha a cada 5 minutos, mas na primeira vez vale forçar:

1. Aba **Actions** (no topo do repositório)
2. Se aparecer um aviso verde perguntando se você quer habilitar os workflows,
   clique em **I understand my workflows, go ahead and enable them**
3. Na esquerda, clique em **Coletar Robux**
4. Botão **Run workflow** → **Run workflow**

Espere um minuto e recarregue a página. A execução aparece com:

- **✅ verde** — deu certo
- **❌ vermelho** — clique nela para ver o erro. As causas comuns são um segredo
  faltando, ou o cookie inválido — e a mensagem diz qual.

---

## 8. Abrir no celular

Abra `https://SEU-USUARIO.github.io/robux/` no celular.

Ele pede a senha (a do `ROBUX_SENHA`). Marque **Lembrar neste aparelho** e você
não precisa digitar de novo.

Depois: no navegador do celular, menu → **Adicionar à tela de início**. Vira um
ícone que abre sem a barra do navegador, igual a um aplicativo.

### O que tem lá dentro

Cinco seções, na barra de baixo:

| Seção | O que é |
|---|---|
| **Início** | O número do período, meta, ontem, projeção, saldo, pendentes e o gráfico por hora comparado com ontem |
| **Vendas** | Lista completa com busca · ranking de itens · divisão por tipo |
| **Gráficos** | Dia a dia com veredito · mapa de calor · evolução do saldo |
| **Grupos** | Saldo de cada um · tabela Comparar · itens parados |
| **Ajustes** | Moeda, cotação, taxa do DevEx, meta · coletas recentes |

Toque em qualquer venda para abrir a **ficha do item**.

Se você acompanha mais de um grupo, os botões no topo (`Todos`, e um por grupo)
recortam **tudo** — inclusive os gráficos.

### Primeira coisa a fazer nos Ajustes

Confira a **cotação do dólar** e a **taxa do DevEx**. Elas mudam com o tempo, e
o valor em reais depende das duas. Mexer ali recalcula todo o histórico na hora,
inclusive os dias antigos.

---

## Como fica funcionando

```
A CADA 5 MINUTOS, MESMO COM O SEU PC DESLIGADO
───────────────────────────────────────────────────────────
 GitHub liga uma máquina temporária
      ↓
 Recupera o banco do histórico (do cache, cifrado)
      ↓
 Consulta o Roblox com o cookie do segredo
      ↓
 Cifra o painel com a sua senha
      ↓
 Publica no GitHub Pages, desliga a máquina
      ↓
 Você abre no celular e o SEU aparelho decifra
```

A senha nunca sai do seu celular. O GitHub guarda os dados sem conseguir lê-los.

---

## Perguntas que vão aparecer

**Preciso deixar o app aberto no PC?**
Não, e o painel do celular não é mais um resumo: ele tem as mesmas telas do
aplicativo — lista completa com busca, ranking, ficha do item, mapa de calor,
dia a dia, comparar grupos, itens parados. Só ficam de fora três coisas, todas
por impedimento real: alertas na área de trabalho (não existe área de trabalho
num servidor — os do Discord funcionam), exportar arquivos, e mudar quais
grupos/cookie (o painel publicado é estático; não há servidor para atender).

**Os dois vão brigar entre si?**
Não. São bancos separados — o do seu PC e o da nuvem. Cada um coleta as mesmas
vendas por conta própria.

**O repositório é público. As pessoas não vão ver tudo?**
Elas vão ver o **código** — e isso não dá acesso a nada.

Separe três coisas:

| O que | Quem vê | Por quê |
|---|---|---|
| O código | qualquer um | é só o programa. Saber como a fechadura funciona não abre a porta — toda criptografia séria é pública e continua funcionando |
| O seu cookie do Roblox | ninguém | ele não está no código. Fica nos **segredos** do GitHub: cifrado em repouso, escondido nos registros, e o `preparar_nuvem.py` impede que ele vá junto por engano |
| Os seus números | quem tiver a **senha** | o `dados.json` é público, sim — mas é um bloco AES-256-GCM. Sem a senha é ruído |

O risco real, e o único que importa aqui: como o arquivo cifrado pode ser
**baixado por qualquer um**, quem quiser pode testar senhas no computador dele,
sem limite de tentativas e sem ninguém para barrar. Num site normal o servidor
travaria depois de 5 erros; aqui não existe servidor.

Duas coisas tornam isso inviável, e as duas já estão no lugar:

- cada palpite custa **600.000 iterações de PBKDF2** (a recomendação atual da
  OWASP) — cerca de meio segundo por tentativa, no computador de quem tenta;
- a senha precisa ter **no mínimo 12 caracteres**, e a coleta se recusa a
  publicar se for fraca.

Com uma frase de 20 caracteres, meio segundo por palpite vira mais tempo que a
idade do universo. Com "robux123", cairia numa tarde — por isso a regra existe.

**Quero que nem o código fique público.**
Dá, mas custa: o GitHub Pages só publica de repositório privado nos planos
pagos (GitHub Pro, ~US$ 4/mês). No plano gratuito, Pages exige repositório
público. Se preferir esse caminho, me avise que eu ajusto — não muda nada no
programa, só onde ele mora.

**Esqueci a senha.**
Troque o segredo `ROBUX_SENHA` no GitHub e rode o workflow de novo. O histórico
antigo se perde (estava cifrado com a senha velha) e um novo começa.

**De quanto em quanto tempo atualiza?**
A cada 5 minutos, que é o intervalo mínimo que o GitHub aceita. Ele não garante
pontualidade em tarefas agendadas: em horário de pico costuma sair a cada 5–15
minutos. Nada se perde nisso — a coleta é incremental e busca tudo o que
apareceu desde a última. Para mudar, edite a linha `cron` em
`.github/workflows/coletar.yml`.

**Dá para mudar a moeda, a meta ou a taxa do DevEx pelo celular?**
Sim — seção **Ajustes**, e vale na hora para todo o histórico, inclusive os dias
antigos. Isso funciona porque o painel recebe os Robux crus e converte no seu
aparelho; a conversão nunca esteve embutida nos números. Cada aparelho guarda os
seus ajustes: o celular pode mostrar em real e o computador em dólar.

**E mudar quais grupos são monitorados?**
Isso não dá pelo celular. Grupos, cookie, horário de reinício do dia e
frequência da coleta ficam no repositório, porque é lá que a coleta roda —
`config.nuvem.json` e os segredos.

**O painel não vai ficar pesado com muitas vendas?**
Um dia com 3.000 vendas e dois grupos dá cerca de 100 KB no total, o equivalente
a uma foto pequena. Se o período passar de 20.000 vendas detalhadas, o painel
corta as mais antigas do detalhe e **avisa na tela**, em Ajustes — os totais por
dia continuam completos.

**O cookie caiu. E agora?**
Gere um novo (passo 5) e atualize o segredo `ROBLOSECURITY`. O painel volta a
atualizar na execução seguinte. Se cair com frequência, me avise que a gente
troca para um servidor de endereço fixo.

**O repositório vai crescer sem parar?**
Não. Nada é gravado nele pela coleta: o painel é publicado direto no Pages, como
artefato, e o banco fica no cache do Actions. A versão anterior commitava os
dois e crescia ~1,7 GB por dia — por isso o passo 6 mudou.

**Como desligo tudo?**
Apague o repositório, ou só o segredo `ROBLOSECURITY`. E, por garantia, saia de
todas as sessões no Roblox (Configurações → Segurança) para invalidar o cookie
que estava guardado.

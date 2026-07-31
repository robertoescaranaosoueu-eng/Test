"""As páginas do painel, montadas a partir de peças compartilhadas.

Existem duas versões da mesma tela:

``PAGE_HTML``
    Servida pelo aplicativo em :mod:`app.web`. Busca os dados em
    ``/api/dados``, protegida pela sessão do servidor.

``STATIC_HTML``
    Publicada num host estático (GitHub Pages) pelo modo nuvem. Não existe
    servidor do outro lado: ela baixa ``dados.json`` — que está **cifrado** —
    e decifra no próprio navegador com a senha que você digita.

As duas compartilham estilo, marcação e todo o código de desenho. O que muda é
só a **fonte dos dados**: um bloco de JavaScript trocado no fim do arquivo. Sem
essa separação, qualquer ajuste visual precisaria ser feito duas vezes e as
telas divergiriam com o tempo.

O navegador calcula, o servidor só entrega
------------------------------------------
Esta página não recebe números prontos: ela recebe as vendas (veja
:mod:`app.web_data`) e calcula tudo — totais, comparações, ranking, mapa de
calor, conversão para dinheiro. É o que a torna completa mesmo publicada como
arquivo estático, onde não há para quem perguntar.

Consequência prática: **os ajustes de exibição moram no aparelho**. Trocar a
moeda, a cotação, a taxa do DevEx ou a meta é instantâneo e não depende de
mexer em nada no servidor, porque nada disso estava embutido nos números.

Sem arquivos externos e sem bibliotecas
---------------------------------------
Tudo — estilo, script e os gráficos — está embutido. São duas razões práticas:
o servidor não precisa de uma rota de estáticos, e o aplicativo empacotado como
``.exe`` continua sendo um arquivo só. Os gráficos são SVG desenhado à mão a
partir dos dados; puxar uma biblioteca de gráficos custaria centenas de
kilobytes baixados no 4G a cada visita.

A decifragem usa a **WebCrypto**, que já vem em todo navegador moderno — nada
de biblioteca de criptografia baixada de CDN, que seria justamente o pior lugar
para confiar código que enxerga a sua senha.

Pensada para o celular
----------------------
Uma coluna, alvos de toque grandes, barra de seções fixa embaixo (onde o polegar
alcança), ``viewport-fit=cover`` para respeitar o recorte da tela e
``apple-mobile-web-app-capable`` para que "adicionar à tela de início" gere um
ícone que abre sem a barra do navegador.
"""

from __future__ import annotations

from typing import Final

__all__ = ["PAGE_HTML", "STATIC_HTML"]

_CSS: Final[str] = r"""
:root{
  color-scheme: dark;
  --page:#0d0d0d; --surface:#1a1a19; --elev:#242423; --hover:#2e2e2c;
  --border:#2c2c2a; --ink:#fff; --ink2:#c3c2b7; --muted:#898781;
  --accent:#3987e5; --soft:#1c2c3f; --good:#0ca30c; --warn:#fab219;
  --bad:#d03b3b; --pend:#d95926;
  --pad: max(14px, env(safe-area-inset-left));
  --barra: calc(56px + env(safe-area-inset-bottom));
}
*{box-sizing:border-box; -webkit-tap-highlight-color:transparent}
html,body{margin:0; background:var(--page); color:var(--ink);
  font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;
  font-size:16px; line-height:1.4; -webkit-font-smoothing:antialiased}
body{padding-bottom: calc(var(--barra) + 14px)}

header{position:sticky; top:0; z-index:10; background:rgba(13,13,13,.92);
  backdrop-filter:blur(12px); border-bottom:1px solid var(--border);
  padding: calc(10px + env(safe-area-inset-top)) var(--pad) 10px;
  display:flex; align-items:center; gap:10px}
header h1{font-size:15px; margin:0; font-weight:700; letter-spacing:.2px}
header .per{font-size:11px; color:var(--muted); margin-top:1px}
header .sp{flex:1}
#recarregar{background:var(--elev); border:0; color:var(--ink2); font-size:13px;
  padding:9px 13px; border-radius:9px; font-weight:600}
#recarregar:active{background:var(--hover)}
#recarregar.on{color:var(--accent)}

main{padding:14px var(--pad) 0; max-width:820px; margin:0 auto}
.card{background:var(--surface); border-radius:16px; padding:18px; margin-bottom:12px}
.rot{font-size:10.5px; font-weight:700; color:var(--muted); letter-spacing:.7px;
  text-transform:uppercase}
h2.sec{font-size:13px; font-weight:700; color:var(--ink2); margin:22px 0 10px;
  letter-spacing:.3px}
h2.sec:first-child{margin-top:0}

/* barra de seções, fixa embaixo: é onde o polegar alcança no celular */
nav.abas{position:fixed; left:0; right:0; bottom:0; z-index:20;
  background:rgba(13,13,13,.96); backdrop-filter:blur(12px);
  border-top:1px solid var(--border); display:flex;
  padding-bottom:env(safe-area-inset-bottom)}
nav.abas button{flex:1; background:none; border:0; color:var(--muted);
  font-size:10.5px; font-weight:600; padding:8px 2px 9px; display:flex;
  flex-direction:column; align-items:center; gap:3px}
nav.abas button i{font-style:normal; font-size:17px; line-height:1}
nav.abas button.on{color:var(--accent)}
section.tela{display:none}
section.tela.on{display:block}

/* sub-abas */
.sub{display:flex; gap:8px; overflow-x:auto; margin:0 0 12px; scrollbar-width:none}
.sub::-webkit-scrollbar{display:none}
.sub button{flex:0 0 auto; background:var(--surface); border:1px solid var(--border);
  color:var(--ink2); font-size:13px; font-weight:600; padding:8px 14px;
  border-radius:999px; white-space:nowrap}
.sub button.on{background:var(--soft); border-color:var(--accent); color:var(--ink)}
.subtela{display:none}
.subtela.on{display:block}

/* seletor de grupo */
.grupos{display:flex; gap:8px; overflow-x:auto; margin:0 0 12px;
  scrollbar-width:none; -webkit-overflow-scrolling:touch}
.grupos::-webkit-scrollbar{display:none}
.grupos button{flex:0 0 auto; background:var(--surface); border:1px solid var(--border);
  color:var(--ink2); font-size:13px; font-weight:600; padding:8px 14px;
  border-radius:999px; white-space:nowrap}
.grupos button.on{background:var(--soft); border-color:var(--accent); color:var(--ink)}
.grupos[hidden]{display:none}

/* destaque */
.hero .val{font-size:clamp(40px,13vw,58px); font-weight:800; color:var(--accent);
  line-height:1.02; margin-top:4px; letter-spacing:-1px}
.hero .din{font-size:17px; font-weight:700; color:var(--good); margin-top:2px}
.hero .cmp{font-size:13px; color:var(--ink2); margin-top:8px}
.chip{display:inline-block; font-size:13px; font-weight:700; padding:3px 9px;
  border-radius:8px; margin-left:9px; vertical-align:middle}
.chip.up{background:#12301a; color:var(--good)}
.chip.down{background:#3a1414; color:var(--bad)}
.chip.flat{background:var(--elev); color:var(--ink2)}

/* meta */
.bar{height:9px; border-radius:5px; background:var(--elev); overflow:hidden; margin-top:9px}
.bar>i{display:block; height:100%; background:var(--good); border-radius:5px;
  transition:width .5s ease}

/* grades */
.grid{display:grid; gap:10px; margin-bottom:12px}
.g3{grid-template-columns:repeat(3,1fr)}
.g2{grid-template-columns:repeat(2,1fr)}
.mini{background:var(--surface); border-radius:14px; padding:13px 12px}
.mini .rot{font-size:9.5px}
.mini .v{font-size:clamp(18px,5.4vw,23px); font-weight:800; margin-top:3px;
  letter-spacing:-.4px}
.mini .s{font-size:11px; color:var(--muted); margin-top:3px; overflow:hidden;
  text-overflow:ellipsis; white-space:nowrap}
.mini .s.up{color:var(--good); font-weight:700}
.mini .s.down{color:var(--bad); font-weight:700}
.mini .s.flat{color:var(--ink2); font-weight:700}
.mini.acc{border-left:3px solid var(--accent)}
.mini.gd{border-left:3px solid var(--good)}
.mini.pd{border-left:3px solid var(--pend)}
.mini.wr{border-left:3px solid var(--warn)}

/* gráfico */
.chart{width:100%; height:150px; display:block; overflow:visible}
.leg{display:flex; gap:14px; font-size:11px; color:var(--muted); margin-top:8px;
  flex-wrap:wrap}
.leg i{display:inline-block; width:9px; height:9px; border-radius:2px;
  margin-right:5px; vertical-align:-1px}

/* listas */
.lista{margin:0; padding:0; list-style:none}
.lista li{display:flex; align-items:center; gap:11px; padding:11px 0;
  border-top:1px solid var(--border); font-size:14px}
.lista li:first-child{border-top:0}
.lista .h{color:var(--muted); font-size:12.5px; font-variant-numeric:tabular-nums;
  min-width:41px}
.lista .n{flex:1; min-width:0; overflow:hidden; text-overflow:ellipsis;
  white-space:nowrap}
.lista .n small{display:block; color:var(--muted); font-size:11.5px}
.lista .r{font-weight:700; color:var(--good); font-variant-numeric:tabular-nums;
  white-space:nowrap; text-align:right}
.lista .r small{display:block; color:var(--muted); font-weight:400; font-size:11px}
.lista a{color:inherit; text-decoration:none}
.lista li.clic:active{background:var(--elev)}
.pend{color:var(--pend)}
.pos{color:var(--muted); font-size:12px; font-weight:700; min-width:22px;
  text-align:right; font-variant-numeric:tabular-nums}

/* barras horizontais (por tipo) */
.tipo{padding:9px 0; border-top:1px solid var(--border)}
.tipo:first-child{border-top:0}
.tipo .top{display:flex; justify-content:space-between; font-size:13.5px;
  margin-bottom:5px}
.tipo .top b{font-weight:700; font-variant-numeric:tabular-nums}
.tipo .top span{color:var(--muted); font-size:12px}
.tipo .tb{height:6px; border-radius:3px; background:var(--elev); overflow:hidden}
.tipo .tb>i{display:block; height:100%; border-radius:3px}

/* busca e filtros */
.busca{display:flex; gap:8px; margin-bottom:10px}
.busca input, .busca select{flex:1; min-width:0; background:var(--elev);
  border:1px solid var(--border); color:var(--ink); border-radius:10px;
  padding:11px 12px; font-size:14px}
.busca select{flex:0 0 auto; max-width:42%}
.contagem{color:var(--muted); font-size:12px; margin:0 0 10px}

/* tabela rolável (dia a dia, comparar) */
.tab{overflow-x:auto; -webkit-overflow-scrolling:touch}
table{border-collapse:collapse; width:100%; font-size:13px; white-space:nowrap}
th{color:var(--muted); font-size:10px; font-weight:700; letter-spacing:.5px;
  text-transform:uppercase; text-align:right; padding:0 0 8px 14px}
th:first-child{text-align:left; padding-left:0}
td{padding:9px 0 9px 14px; text-align:right; border-top:1px solid var(--border);
  font-variant-numeric:tabular-nums}
td:first-child{text-align:left; padding-left:0}
tbody tr:active{background:var(--elev)}
td.up{color:var(--good); font-weight:700}
td.down{color:var(--bad); font-weight:700}
tr.total td{color:var(--ink2); font-weight:700; border-top:2px solid var(--border)}

/* mapa de calor — as 24 horas cabem na largura do celular de propósito.
   Rolar de lado para ver "o resto do dia" destruiria a leitura: o valor do
   mapa está justamente em enxergar a semana inteira de uma vez. */
/* `minmax(0,1fr)`, e não `1fr`: o padrão é `minmax(auto,1fr)`, e o `auto`
   respeita a largura mínima do conteúdo — os rótulos "12h" empurravam as
   colunas e o mapa vazava para fora do cartão. */
.mapa{display:grid; grid-template-columns:22px repeat(24,minmax(0,1fr)); gap:1.5px}
.mapa .rotdia{font-size:9px; color:var(--muted); display:flex;
  align-items:center; justify-content:flex-end; padding-right:4px}
.mapa .cel{aspect-ratio:1; border-radius:2px; background:var(--elev)}
.mapa .hora{font-size:8px; color:var(--muted); text-align:center;
  overflow:visible; white-space:nowrap}

/* dica de rolagem, só quando a tabela realmente não cabe */
.desliza{color:var(--muted); font-size:11px; margin:6px 0 0; display:none}
.desliza.on{display:block}

/* ajustes */
.campo{display:flex; align-items:center; justify-content:space-between; gap:12px;
  padding:13px 0; border-top:1px solid var(--border)}
.campo:first-child{border-top:0}
.campo label{font-size:14px}
.campo label small{display:block; color:var(--muted); font-size:11.5px}
.campo input, .campo select{background:var(--elev); border:1px solid var(--border);
  color:var(--ink); border-radius:9px; padding:9px 11px; font-size:14px;
  width:130px; text-align:right}
.campo select{width:auto; text-align:left}
.botao{width:100%; margin-top:14px; padding:13px; font-size:14px; font-weight:700;
  border:0; border-radius:11px; background:var(--elev); color:var(--ink2)}
.botao.perigo{background:#3a1414; color:#ffb4b4}

/* ficha do item */
#ficha{position:fixed; inset:0; z-index:40; background:rgba(0,0,0,.6);
  display:none; align-items:flex-end; justify-content:center}
#ficha.on{display:flex}
#ficha .painel{background:var(--surface); width:min(560px,100%);
  max-height:88vh; overflow-y:auto; border-radius:18px 18px 0 0;
  padding:20px var(--pad) calc(24px + env(safe-area-inset-bottom))}
#ficha h3{margin:0 0 2px; font-size:18px}
#ficha .sub2{color:var(--muted); font-size:12.5px; margin-bottom:16px}
#ficha .fechar{position:sticky; top:0; float:right; background:var(--elev);
  border:0; color:var(--ink2); border-radius:9px; padding:7px 12px; font-size:13px}

footer{text-align:center; color:var(--muted); font-size:12px; padding:22px 0 8px}
footer a{color:var(--muted)}

#aviso{display:none}
#erro{display:none; background:#3a1414; color:#ffb4b4; border-radius:12px;
  padding:13px 15px; font-size:13.5px; margin-bottom:12px}
.nota{background:var(--elev); color:var(--ink2); border-radius:11px;
  padding:11px 13px; font-size:12.5px; margin-bottom:12px}
.vazio{color:var(--muted); font-size:13.5px; padding:10px 0}
@media (min-width:640px){ .g3{gap:12px} main{padding-top:18px} }
"""

_CSS_TRAVA: Final[str] = r"""
/* tela de senha (só na versão publicada) */
#trava{position:fixed; inset:0; z-index:50; background:var(--page);
  display:none; align-items:center; justify-content:center; padding:20px}
#trava.on{display:flex}
#trava form{background:var(--surface); padding:30px 24px; border-radius:16px;
  width:min(360px,92vw)}
#trava h2{font-size:19px; margin:0 0 4px}
#trava p{color:var(--muted); font-size:13px; margin:0 0 20px}
#trava input{width:100%; padding:14px; font-size:16px; border-radius:10px;
  border:1px solid var(--border); background:var(--elev); color:var(--ink)}
#trava button{width:100%; margin-top:12px; padding:14px; font-size:15px;
  font-weight:700; border:0; border-radius:10px; background:var(--accent);
  color:#fff}
#trava .lembrar{display:flex; align-items:center; gap:8px; margin-top:14px;
  color:var(--ink2); font-size:13px}
#trava .lembrar input{width:auto; padding:0}
#trava .ruim{color:var(--bad); font-size:13px; font-weight:600; margin:0 0 12px;
  display:none}
#trava .ruim.on{display:block}
#aviso{display:none; background:#3a2f12; color:#ffd98a; border-radius:12px;
  padding:13px 15px; font-size:13.5px; margin-bottom:12px; font-weight:600}
"""

_BODY: Final[str] = r"""

<header>
  <div>
    <h1>Robux Monitor</h1>
    <div class="per" id="periodo">carregando…</div>
  </div>
  <div class="sp"></div>
  <button id="recarregar" type="button">Atualizar</button>
</header>

<main>
  <div id="erro"></div>
  <div id="aviso"></div>
  <div class="grupos" id="grupos" hidden></div>

  <!-- ====================================================== INÍCIO -->
  <section class="tela on" id="tela-inicio">
    <div class="card hero">
      <div class="rot" id="rotHero">Hoje</div>
      <div class="val" id="hoje">—</div>
      <div class="din" id="hojeDin"></div>
      <div class="cmp" id="hojeCmp"></div>
    </div>

    <section class="card" id="cardMeta" hidden>
      <div class="rot">Meta do período</div>
      <div class="bar"><i id="metaBar" style="width:0"></i></div>
      <div class="cmp" id="metaTxt" style="margin-top:8px"></div>
    </section>

    <div class="grid g3">
      <div class="mini"><div class="rot">Ontem</div>
        <div class="v" id="ontem">—</div><div class="s" id="ontemDin"></div></div>
      <div class="mini"><div class="rot">Até esta hora</div>
        <div class="v" id="ontemAgora">—</div><div class="s">ontem</div></div>
      <div class="mini wr"><div class="rot">Projeção</div>
        <div class="v" id="proj">—</div><div class="s" id="projVar"></div></div>
    </div>

    <div class="grid g2">
      <div class="mini gd"><div class="rot">Saldo</div>
        <div class="v" id="saldo">—</div><div class="s" id="saldoDin"></div></div>
      <div class="mini pd"><div class="rot">Pendentes</div>
        <div class="v" id="pend">—</div><div class="s" id="pendDin"></div></div>
    </div>

    <div class="grid g3">
      <div class="mini acc"><div class="rot">Vendas</div>
        <div class="v" id="qtd">—</div><div class="s">no período</div></div>
      <div class="mini"><div class="rot">Média</div>
        <div class="v" id="media">—</div><div class="s">por venda</div></div>
      <div class="mini"><div class="rot">Maior</div>
        <div class="v" id="maior">—</div><div class="s" id="maiorItem"></div></div>
    </div>

    <section class="card">
      <div class="rot">Robux por hora</div>
      <svg class="chart" id="grafico" preserveAspectRatio="none"></svg>
      <div class="leg">
        <span><i style="background:#3987e5"></i>hoje</span>
        <span><i style="background:#d95926"></i>ontem</span>
      </div>
    </section>

    <section class="card">
      <div class="rot">Últimas vendas</div>
      <ul class="lista" id="recentes" style="margin-top:6px"></ul>
    </section>
  </section>

  <!-- ====================================================== VENDAS -->
  <section class="tela" id="tela-vendas">
    <div class="sub" id="sub-vendas">
      <button data-s="lista" class="on">Lista</button>
      <button data-s="ranking">Ranking</button>
      <button data-s="tipos">Por tipo</button>
    </div>

    <div class="subtela on" id="sv-lista">
      <div class="busca">
        <input id="q" type="search" placeholder="Buscar item…" autocomplete="off">
        <select id="ordem">
          <option value="t">Mais recentes</option>
          <option value="r">Maior valor</option>
          <option value="n">Nome</option>
        </select>
      </div>
      <div class="busca">
        <select id="filtroTipo"><option value="">Todos os tipos</option></select>
        <select id="periodoLista">
          <option value="0">Período atual</option>
          <option value="1">Últimas 24 h</option>
          <option value="2">Últimas 48 h</option>
        </select>
      </div>
      <p class="contagem" id="contagem"></p>
      <div class="card"><ul class="lista" id="vendas"></ul></div>
      <button class="botao" id="maisVendas" hidden>Mostrar mais</button>
    </div>

    <div class="subtela" id="sv-ranking">
      <div class="sub" id="sub-ranking">
        <button data-p="atual" class="on">Período atual</button>
        <button data-p="24">24 h</button>
        <button data-p="48">48 h</button>
        <button data-p="90">90 dias</button>
      </div>
      <p class="contagem" id="rankResumo"></p>
      <div class="card"><ul class="lista" id="ranking"></ul></div>
    </div>

    <div class="subtela" id="sv-tipos">
      <div class="card" id="tipos"></div>
    </div>
  </section>

  <!-- ==================================================== GRÁFICOS -->
  <section class="tela" id="tela-graficos">
    <div class="sub" id="sub-graficos">
      <button data-s="dias" class="on">Dia a dia</button>
      <button data-s="mapa">Mapa de calor</button>
      <button data-s="caixa">Saldo</button>
    </div>

    <div class="subtela on" id="sg-dias">
      <div class="card" id="veredito" style="padding:15px 18px"></div>
      <div class="grid g3" id="comparativos"></div>
      <section class="card">
        <div class="rot">Robux por dia</div>
        <svg class="chart" id="graficoDias" style="height:150px"
             preserveAspectRatio="none"></svg>
      </section>
      <section class="card">
        <div class="rot" style="margin-bottom:10px">Histórico</div>
        <div class="tab"><table id="tabelaDias"></table></div>
        <p class="desliza">Deslize a tabela para o lado para ver todas as colunas.</p>
      </section>
    </div>

    <div class="subtela" id="sg-mapa">
      <div class="sub" id="sub-mapa">
        <button data-m="robux" class="on">Robux</button>
        <button data-m="vendas">Vendas</button>
      </div>
      <section class="card">
        <div class="rot">Quando você vende</div>
        <div style="margin-top:12px"><div class="mapa" id="mapa"></div></div>
        <div class="leg" id="mapaLeg"></div>
      </section>
      <div class="card" id="mapaResumo" style="padding:15px 18px"></div>
    </div>

    <div class="subtela" id="sg-caixa">
      <section class="card">
        <div class="rot">Evolução do saldo (30 dias)</div>
        <svg class="chart" id="graficoSaldo" style="height:170px"
             preserveAspectRatio="none"></svg>
        <div class="leg">
          <span><i style="background:#0ca30c"></i>disponível</span>
          <span><i style="background:#d95926"></i>pendente</span>
        </div>
      </section>
    </div>
  </section>

  <!-- ====================================================== GRUPOS -->
  <section class="tela" id="tela-grupos">
    <div class="sub" id="sub-grupos">
      <button data-s="saldos" class="on">Saldos</button>
      <button data-s="comparar">Comparar</button>
      <button data-s="parados">Parados</button>
    </div>

    <div class="subtela on" id="sr-saldos">
      <div class="card"><ul class="lista" id="fontes"></ul></div>
    </div>

    <div class="subtela" id="sr-comparar">
      <div class="sub" id="sub-comparar">
        <button data-p="atual" class="on">Período atual</button>
        <button data-p="7">7 dias</button>
        <button data-p="30">30 dias</button>
        <button data-p="90">90 dias</button>
      </div>
      <section class="card">
        <div class="tab"><table id="tabelaComparar"></table></div>
        <p class="desliza">Deslize a tabela para o lado para ver todas as colunas.</p>
      </section>
      <p class="contagem" id="notaComparar"></p>
    </div>

    <div class="subtela" id="sr-parados">
      <div class="card"><ul class="lista" id="parados"></ul></div>
      <p class="contagem">Itens que vendiam com regularidade e ficaram calados.</p>
    </div>
  </section>

  <!-- ===================================================== AJUSTES -->
  <section class="tela" id="tela-ajustes">
    <h2 class="sec">Como os valores aparecem</h2>
    <div class="card" style="padding:6px 18px">
      <div class="campo">
        <label>Moeda<small>Em que unidade mostrar o dinheiro</small></label>
        <select id="ajMoeda">
          <option value="BRL">Real (R$)</option>
          <option value="USD">Dólar (US$)</option>
          <option value="OFF">Não mostrar</option>
        </select>
      </div>
      <div class="campo">
        <label>Cotação do dólar<small>Quantos reais vale 1 US$</small></label>
        <input id="ajUsd" type="number" step="0.01" min="0" inputmode="decimal">
      </div>
      <div class="campo">
        <label>Taxa do DevEx<small>US$ por 100.000 Robux</small></label>
        <input id="ajDevex" type="number" step="1" min="0" inputmode="decimal">
      </div>
      <div class="campo">
        <label>Meta do período<small>Em Robux. 0 esconde a barra</small></label>
        <input id="ajMeta" type="number" step="100" min="0" inputmode="numeric">
      </div>
      <div class="campo">
        <label>Contar pendentes<small>Vendas que o Roblox ainda segura</small></label>
        <select id="ajPend">
          <option value="1">Contar</option>
          <option value="0">Não contar</option>
        </select>
      </div>
    </div>

    <h2 class="sec">Coletas recentes</h2>
    <div class="card"><ul class="lista" id="coletas"></ul></div>

    <h2 class="sec">Sobre este painel</h2>
    <div class="card" id="sobre" style="font-size:13px; color:var(--ink2)"></div>
    <button class="botao perigo" id="sair2">Esquecer a senha neste aparelho</button>
  </section>

  <footer>
    <div id="rodape">—</div>
  </footer>
</main>

<nav class="abas" id="abas">
  <button data-t="inicio" class="on"><i>◉</i>Início</button>
  <button data-t="vendas"><i>≡</i>Vendas</button>
  <button data-t="graficos"><i>▥</i>Gráficos</button>
  <button data-t="grupos"><i>◧</i>Grupos</button>
  <button data-t="ajustes"><i>⚙</i>Ajustes</button>
</nav>

<div id="ficha"><div class="painel">
  <button class="fechar" id="fecharFicha" type="button">Fechar</button>
  <div id="fichaCorpo"></div>
</div></div>

"""

_HTML_TRAVA: Final[str] = r"""
<div id="trava">
  <form id="formSenha" autocomplete="on">
    <h2>Robux Monitor</h2>
    <p>Este painel está criptografado. Digite a senha para abrir.</p>
    <p class="ruim" id="senhaRuim">Senha incorreta.</p>
    <input type="password" id="campoSenha" placeholder="Senha"
           autocomplete="current-password" inputmode="text">
    <label class="lembrar">
      <input type="checkbox" id="lembrar" checked>
      Lembrar neste aparelho
    </label>
    <button type="submit">Abrir</button>
  </form>
</div>
"""

# ---------------------------------------------------------------------------
# Núcleo: utilidades, preferências e cálculo
# ---------------------------------------------------------------------------

_JS_BASE: Final[str] = r""""use strict";
const $ = (id) => document.getElementById(id);
const $$ = (sel, raiz) => Array.from((raiz || document).querySelectorAll(sel));
const NF = new Intl.NumberFormat("pt-BR");
const fmt = (n) => (n === null || n === undefined) ? "—" : NF.format(Math.round(n));
const clamp = (n, a, b) => Math.max(a, Math.min(b, n));

let D = null;              // pacote recebido (veja app/web_data.py)
let atualizadoEm = null;   // Date do último sucesso
let reiniciaEm = null;     // segundos restantes até zerar
let ultimo = null;         // compatibilidade: "já temos algum dado?"

/* ---------- preferências, guardadas no aparelho ----------
   Estas moram aqui e não no servidor de propósito: são decisões de exibição,
   e o painel publicado é um arquivo estático — não há para quem mandá-las. Em
   compensação, cada aparelho pode ver do jeito que preferir.                */
const CHAVE_PREFS = "robux_prefs";
let P = {
  moeda: "BRL", usd: 5.4, devex: 380, meta: 0, pendentes: 1,
  grupo: "", secao: "inicio",
};

function lerPrefs() {
  try {
    const guardado = JSON.parse(localStorage.getItem(CHAVE_PREFS) || "{}");
    P = Object.assign({}, P, guardado);
  } catch (e) { /* modo privado, ou lixo no armazenamento */ }
}
function gravarPrefs() {
  try { localStorage.setItem(CHAVE_PREFS, JSON.stringify(P)); }
  catch (e) { /* modo privado */ }
}

/* Na primeira visita as preferências vêm do que a coleta usou, para o painel
   nascer parecido com o aplicativo em vez de com valores neutros.           */
function semearPrefs(cfg) {
  if (!cfg) return;
  let guardado = {};
  try { guardado = JSON.parse(localStorage.getItem(CHAVE_PREFS) || "{}"); } catch (e) {}
  if (guardado.moeda === undefined)
    P.moeda = cfg.mostrar_dinheiro === false ? "OFF" : (cfg.moeda || "BRL");
  if (guardado.usd === undefined) P.usd = cfg.usd_brl || 5.4;
  if (guardado.devex === undefined) P.devex = cfg.devex_usd_por_100k || 380;
  if (guardado.meta === undefined) P.meta = cfg.meta || 0;
  if (guardado.pendentes === undefined) P.pendentes = cfg.incluir_pendentes ? 1 : 0;
}

/* ---------- dinheiro ----------
   Sempre calculado a partir dos Robux crus. É por isso que trocar a moeda no
   celular vale para o histórico inteiro, e não só para os dados novos.      */
function dinheiro(robux) {
  if (P.moeda === "OFF" || !robux) return "";
  const usd = (robux / 100000) * (Number(P.devex) || 0);
  if (P.moeda === "USD")
    return "US$ " + usd.toLocaleString("pt-BR", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const brl = usd * (Number(P.usd) || 0);
  return "R$ " + brl.toLocaleString("pt-BR", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

/* ---------- texto ---------- */
function escapar(t) {
  return String(t == null ? "" : t).replace(/[&<>"']/g,
    (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function plural(n, um, muitos) { return `${fmt(n)} ${n === 1 ? um : muitos}`; }

/* Datas no fuso da COLETA, não no do aparelho. Quem viaja, ou usa o celular
   com fuso automático, veria as vendas em outra hora — e o "dia" do Roblox
   deixaria de bater com o dia do painel.                                    */
let fmtHora = null, fmtDataHora = null, fmtDia = null;
function prepararFormatos(fuso) {
  const op = { timeZone: fuso || "UTC" };
  fmtHora = new Intl.DateTimeFormat("pt-BR", Object.assign({ hour: "2-digit", minute: "2-digit" }, op));
  fmtDataHora = new Intl.DateTimeFormat("pt-BR", Object.assign(
    { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" }, op));
  fmtDia = new Intl.DateTimeFormat("pt-BR", Object.assign({ day: "2-digit", month: "2-digit" }, op));
}
const hora = (t) => fmtHora ? fmtHora.format(new Date(t * 1000)) : "";
const dataHora = (t) => fmtDataHora ? fmtDataHora.format(new Date(t * 1000)) : "";
const diaCurto = (iso) => {
  const p = String(iso).split("-");
  return p.length === 3 ? `${p[2]}/${p[1]}` : iso;
};
"""

_JS_CALC: Final[str] = r"""
/* ---------- cálculo ----------
   Tudo aqui parte das mesmas duas fontes: `D.vendas.linhas` (venda a venda,
   dos últimos dias) e `D.dias` (um registro por dia por grupo, para o
   histórico longo). Nenhum número é recebido pronto.                        */

const V_T = 0, V_ROBUX = 1, V_GRUPO = 2, V_ITEM = 3, V_PEND = 4;
const I_NOME = 0, I_TIPO = 1, I_ID = 2, I_URL = 3;
const DIA_ROTULO = 0, DIA_GRUPO = 1, DIA_ROBUX = 2, DIA_VENDAS = 3,
      DIA_MAIOR = 4, DIA_ITENS = 5, DIA_SALDO = 6, DIA_PEND = 7, DIA_FECHADO = 8;

const grupoAtual = () => P.grupo === "" ? null : Number(P.grupo);

/** Vendas de um intervalo, já respeitando grupo e "contar pendentes". */
function vendasEntre(t0, t1) {
  const g = grupoAtual(), linhas = (D.vendas && D.vendas.linhas) || [];
  const out = [];
  for (let i = 0; i < linhas.length; i++) {
    const v = linhas[i];
    if (v[V_T] < t0 || v[V_T] > t1) continue;
    if (g !== null && v[V_GRUPO] !== g) continue;
    if (!P.pendentes && v[V_PEND]) continue;
    out.push(v);
  }
  return out;
}

function somar(vendas) {
  let robux = 0, maior = null;
  for (const v of vendas) {
    robux += v[V_ROBUX];
    if (!maior || v[V_ROBUX] > maior[V_ROBUX]) maior = v;
  }
  return {
    robux, n: vendas.length,
    media: vendas.length ? robux / vendas.length : 0,
    maior: maior ? maior[V_ROBUX] : 0,
    maiorItem: maior ? D.itens[maior[V_ITEM]][I_NOME] : "",
  };
}

/** Janela atual e a equivalente do dia anterior, em epoch. */
function janelas() {
  const ini = Math.floor(new Date(D.periodo.inicio).getTime() / 1000);
  const fim = Math.floor(new Date(D.periodo.fim).getTime() / 1000);
  const dur = fim - ini;
  return { ini, fim, dur, iniOntem: ini - 86400, fimOntem: fim - 86400 };
}

/** Baldes de uma hora entre t0 e t1 — horas sem venda entram como zero.
    Sem isso as curvas de hoje e de ontem ficariam desalinhadas, e o gráfico
    diria que às 14h houve o que na verdade aconteceu às 15h.                */
function porHora(t0, t1) {
  const base = t0 - (t0 % 3600), fim = t1 - (t1 % 3600);
  const baldes = [];
  for (let h = base; h <= fim; h += 3600) baldes.push({ t: h, robux: 0, n: 0 });
  const indice = new Map(baldes.map((b, i) => [b.t, i]));
  for (const v of vendasEntre(t0, t1)) {
    const i = indice.get(v[V_T] - (v[V_T] % 3600));
    if (i !== undefined) { baldes[i].robux += v[V_ROBUX]; baldes[i].n++; }
  }
  return baldes;
}

function porTipo(vendas) {
  const mapa = new Map();
  for (const v of vendas) {
    const tipo = D.itens[v[V_ITEM]][I_TIPO] || "—";
    const atual = mapa.get(tipo) || { tipo, robux: 0, n: 0 };
    atual.robux += v[V_ROBUX]; atual.n++;
    mapa.set(tipo, atual);
  }
  return Array.from(mapa.values()).sort((a, b) => b.robux - a.robux);
}

/** Ranking de um intervalo, calculado das vendas (períodos curtos). */
function rankingEntre(t0, t1) {
  const mapa = new Map();
  for (const v of vendasEntre(t0, t1)) {
    const atual = mapa.get(v[V_ITEM]) || { item: v[V_ITEM], robux: 0, n: 0, ultima: 0 };
    atual.robux += v[V_ROBUX]; atual.n++;
    if (v[V_T] > atual.ultima) atual.ultima = v[V_T];
    mapa.set(v[V_ITEM], atual);
  }
  return Array.from(mapa.values()).sort((a, b) => b.robux - a.robux);
}

/** Ranking longo: vem pronto do pacote, porque 90 dias de vendas não cabem. */
function rankingLongo() {
  const g = grupoAtual(), mapa = new Map();
  for (const linha of (D.ranking || [])) {
    if (g !== null && linha[1] !== g) continue;
    const atual = mapa.get(linha[0]) || { item: linha[0], robux: 0, n: 0, ultima: 0 };
    atual.robux += linha[2]; atual.n += linha[3];
    if (linha[4] > atual.ultima) atual.ultima = linha[4];
    mapa.set(linha[0], atual);
  }
  return Array.from(mapa.values()).sort((a, b) => b.robux - a.robux);
}

/** Histórico diário do recorte atual (soma os grupos quando não há filtro). */
function dias() {
  const g = grupoAtual(), mapa = new Map();
  for (const linha of (D.dias || [])) {
    if (g !== null && linha[DIA_GRUPO] !== g) continue;
    const rotulo = linha[DIA_ROTULO];
    const atual = mapa.get(rotulo) || {
      dia: rotulo, robux: 0, n: 0, maior: 0, itens: 0,
      saldo: null, pendente: null, fechado: 1,
    };
    atual.robux += linha[DIA_ROBUX];
    atual.n += linha[DIA_VENDAS];
    atual.maior = Math.max(atual.maior, linha[DIA_MAIOR]);
    atual.itens += linha[DIA_ITENS];
    if (linha[DIA_SALDO] !== null) atual.saldo = (atual.saldo || 0) + linha[DIA_SALDO];
    if (linha[DIA_PEND] !== null) atual.pendente = (atual.pendente || 0) + linha[DIA_PEND];
    atual.fechado = Math.min(atual.fechado, linha[DIA_FECHADO]);
    mapa.set(rotulo, atual);
  }
  return Array.from(mapa.values()).sort((a, b) => a.dia < b.dia ? -1 : 1);
}

/** Totais de um período em dias corridos, usando o histórico resumido. */
function totalDeDias(quantos) {
  const lista = dias().filter((d) => d.fechado);
  const fatia = quantos ? lista.slice(-quantos) : lista;
  return fatia.reduce((acc, d) => ({ robux: acc.robux + d.robux, n: acc.n + d.n }),
                      { robux: 0, n: 0 });
}

/** Veredito e comparações — a leitura de "estou vendendo mais?". */
function tendencia() {
  const j = janelas();
  const hoje = somar(vendasEntre(j.ini, j.fim));
  const ontemAgora = somar(vendasEntre(j.iniOntem, j.iniOntem + j.dur));
  const ontem = somar(vendasEntre(j.iniOntem, j.fimOntem));

  const fechados = dias().filter((d) => d.fechado);
  const ultimos = (n) => fechados.slice(-n);
  const media = (lista) => lista.length
    ? lista.reduce((s, d) => s + d.robux, 0) / lista.length : 0;

  const semana = { atual: media(ultimos(7)), anterior: media(fechados.slice(-14, -7)) };
  const mes = { atual: media(ultimos(30)), anterior: media(fechados.slice(-60, -30)) };
  const melhor = fechados.reduce((a, d) => (!a || d.robux > a.robux) ? d : a, null);

  // Sequência de altas ou quedas seguidas, contada de trás para frente.
  let seq = 0;
  for (let i = fechados.length - 1; i > 0; i--) {
    const dir = Math.sign(fechados[i].robux - fechados[i - 1].robux);
    if (dir === 0) break;
    if (seq === 0) seq = dir;
    else if (Math.sign(seq) !== dir) break;
    else seq += dir;
  }
  return { hoje, ontem, ontemAgora, semana, mes, melhor, seq,
           dias: fechados.length, j };
}

function variacao(atual, anterior) {
  if (!anterior) return null;
  return (atual - anterior) / anterior * 100;
}

/** Mapa de calor: soma as matrizes dos grupos do recorte. */
function matrizDoMapa(metrica) {
  const g = grupoAtual(), fonte = D.mapa || {};
  const soma = Array.from({ length: 7 }, () => new Array(24).fill(0));
  for (const chave of Object.keys(fonte)) {
    if (g !== null && Number(chave) !== g) continue;
    const m = fonte[chave][metrica] || [];
    for (let d = 0; d < 7; d++)
      for (let h = 0; h < 24; h++) soma[d][h] += (m[d] && m[d][h]) || 0;
  }
  return soma;
}

/** Série de saldo do recorte, somando os grupos hora a hora. */
function serieDeSaldo() {
  const g = grupoAtual(), mapa = new Map();
  for (const [t, grupo, robux, pendente] of (D.saldo_serie || [])) {
    if (g !== null && grupo !== g) continue;
    const atual = mapa.get(t) || { t, robux: 0, pendente: 0 };
    atual.robux += robux; atual.pendente += pendente;
    mapa.set(t, atual);
  }
  return Array.from(mapa.values()).sort((a, b) => a.t - b.t);
}

/** Saldos do recorte. */
function saldosDoRecorte() {
  const g = grupoAtual();
  return (D.saldos || []).filter((s) => g === null || s.grupo === g);
}
"""

# ---------------------------------------------------------------------------
# Gráficos em SVG
# ---------------------------------------------------------------------------

_JS_GRAFICOS: Final[str] = r"""
/* ---------- gráficos ----------
   SVG montado à mão. Uma biblioteca daria mais recursos e custaria centenas de
   kilobytes baixados no 4G a cada visita — para desenhar barras e uma linha. */

function barras(svg, dados, opcoes) {
  const op = opcoes || {};
  const W = 300, H = 100, base = H - 12, topo = 6;
  if (!dados.length) { svg.innerHTML = ""; return; }
  const max = Math.max(1, ...dados.map((d) => Math.max(d.v || 0, d.v2 || 0)));
  const passo = W / dados.length;
  const largura = Math.max(1.2, passo * 0.62);
  let saida = "";

  // Grade: três linhas discretas dão noção de escala sem competir com os dados.
  for (let i = 1; i <= 3; i++) {
    const y = topo + (base - topo) * (i / 4);
    saida += `<line x1="0" y1="${y}" x2="${W}" y2="${y}" stroke="#2c2c2a" stroke-width=".5"/>`;
  }
  dados.forEach((d, i) => {
    const x = i * passo + (passo - largura) / 2;
    const h = ((d.v || 0) / max) * (base - topo);
    if (h > 0)
      saida += `<rect x="${x.toFixed(2)}" y="${(base - h).toFixed(2)}" `
        + `width="${largura.toFixed(2)}" height="${h.toFixed(2)}" rx="1" `
        + `fill="${op.cor || "#3987e5"}"/>`;
  });
  if (dados.some((d) => d.v2 !== undefined)) {
    const pontos = dados.map((d, i) =>
      `${(i * passo + passo / 2).toFixed(2)},${(base - ((d.v2 || 0) / max) * (base - topo)).toFixed(2)}`);
    saida += `<polyline points="${pontos.join(" ")}" fill="none" stroke="#d95926" stroke-width="1.2"/>`;
  }
  // Rótulos só de tantos em tantos: 24 horas ou 90 dias não cabem legíveis.
  const salto = Math.ceil(dados.length / 8);
  dados.forEach((d, i) => {
    if (i % salto) return;
    saida += `<text x="${(i * passo + passo / 2).toFixed(2)}" y="${H - 1}" `
      + `font-size="5.5" fill="#898781" text-anchor="middle">${escapar(d.r)}</text>`;
  });
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  svg.innerHTML = saida;
}

function areaDupla(svg, pontos) {
  const W = 300, H = 110, base = H - 12, topo = 6;
  if (pontos.length < 2) { svg.innerHTML = ""; return; }
  const max = Math.max(1, ...pontos.map((p) => Math.max(p.robux, p.pendente)));
  const x = (i) => (i / (pontos.length - 1)) * W;
  const y = (v) => base - (v / max) * (base - topo);
  const linha = (campo, cor) => {
    const d = pontos.map((p, i) => `${x(i).toFixed(2)},${y(p[campo]).toFixed(2)}`).join(" ");
    return `<polyline points="${d}" fill="none" stroke="${cor}" stroke-width="1.4"/>`;
  };
  let saida = "";
  for (let i = 1; i <= 3; i++) {
    const yy = topo + (base - topo) * (i / 4);
    saida += `<line x1="0" y1="${yy}" x2="${W}" y2="${yy}" stroke="#2c2c2a" stroke-width=".5"/>`;
  }
  saida += linha("robux", "#0ca30c") + linha("pendente", "#d95926");
  const rot = (i) => diaCurto(new Date(pontos[i].t * 1000).toISOString().slice(0, 10));
  [0, Math.floor(pontos.length / 2), pontos.length - 1].forEach((i) => {
    saida += `<text x="${clamp(x(i), 12, W - 12).toFixed(2)}" y="${H - 1}" `
      + `font-size="5.5" fill="#898781" text-anchor="middle">${rot(i)}</text>`;
  });
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  svg.innerHTML = saida;
}

const DIAS_SEMANA = ["Seg", "Ter", "Qua", "Qui", "Sex", "Sáb", "Dom"];

/* Escala do mapa de calor: uma rampa do azul de fundo até o azul de destaque.
   Uma única matiz, variando só a intensidade, é o que faz "mais escuro = menos"
   ser lido sem consultar legenda — arco-íris obrigaria a decorar a ordem.   */
function corDoMapa(valor, max) {
  if (!valor) return "#242423";
  const f = Math.pow(valor / max, 0.65);  // raiz suaviza o domínio de um pico
  const r = Math.round(36 + (57 - 36) * f);
  const g = Math.round(36 + (135 - 36) * f);
  const b = Math.round(35 + (229 - 35) * f);
  return `rgb(${r},${g},${b})`;
}

function desenharMapa(alvo, matriz) {
  const max = Math.max(1, ...matriz.flat());
  let saida = '<div></div>';
  // Um rótulo a cada 4 horas: 24 números lado a lado em tela de celular viram
  // uma faixa cinza ilegível, e a hora exata sai do toque em cada célula.
  for (let h = 0; h < 24; h++)
    saida += `<div class="hora">${h % 4 === 0 ? h + "h" : ""}</div>`;
  for (let d = 0; d < 7; d++) {
    saida += `<div class="rotdia">${DIAS_SEMANA[d]}</div>`;
    for (let h = 0; h < 24; h++) {
      const v = matriz[d][h];
      saida += `<div class="cel" style="background:${corDoMapa(v, max)}" `
        + `title="${DIAS_SEMANA[d]} ${String(h).padStart(2, "0")}h: ${fmt(v)}"></div>`;
    }
  }
  alvo.innerHTML = saida;
  return max;
}
"""

# ---------------------------------------------------------------------------
# Telas
# ---------------------------------------------------------------------------

_JS_TELAS: Final[str] = r"""
/* ---------- Início ---------- */
function telaInicio() {
  const t = tendencia(), j = t.j;
  $("rotHero").textContent = D.periodo.descricao || "Hoje";
  $("hoje").textContent = fmt(t.hoje.robux);
  $("hojeDin").textContent = dinheiro(t.hoje.robux);
  const varHoje = variacao(t.hoje.robux, t.ontemAgora.robux);
  $("hojeCmp").innerHTML = (varHoje === null
    ? "<span style='color:#898781'>ainda sem base de comparação</span>"
    : `ontem, até esta hora: ${fmt(t.ontemAgora.robux)}`) + chip(varHoje);

  if (P.meta > 0) {
    const f = Math.min(1, t.hoje.robux / P.meta);
    $("cardMeta").hidden = false;
    $("metaBar").style.width = (f * 100).toFixed(1) + "%";
    $("metaBar").style.background = f >= 1 ? "#0ca30c" : "#3987e5";
    $("metaTxt").textContent = f >= 1
      ? `Meta batida: ${fmt(t.hoje.robux)} de ${fmt(P.meta)}`
      : `${fmt(t.hoje.robux)} de ${fmt(P.meta)} · faltam ${fmt(P.meta - t.hoje.robux)}`;
  } else { $("cardMeta").hidden = true; }

  $("ontem").textContent = fmt(t.ontem.robux);
  $("ontemDin").textContent = dinheiro(t.ontem.robux) || "dia completo";
  $("ontemAgora").textContent = fmt(t.ontemAgora.robux);

  // Projeção com piso de duas horas: antes disso uma venda grande projetaria
  // um dia irreal, e o número assustaria sem significar nada.
  const decorrido = j.fim - j.ini;
  const total = D.config.modo === "daily" ? 86400 : (D.config.janela_horas || 24) * 3600;
  const proj = decorrido >= 7200 ? Math.round(t.hoje.robux * total / decorrido) : null;
  $("proj").textContent = proj === null ? "—" : fmt(proj);
  const pv = proj === null ? null : variacao(proj, t.ontem.robux);
  const el = $("projVar");
  if (proj === null) { el.className = "s"; el.textContent = "cedo demais"; }
  else if (pv === null) { el.className = "s"; el.textContent = "no ritmo atual"; }
  else {
    el.className = "s " + (pv > 0.5 ? "up" : (pv < -0.5 ? "down" : "flat"));
    el.textContent = `${seta(pv)} ${Math.abs(pv).toFixed(0)}% vs ontem`;
  }

  const saldos = saldosDoRecorte();
  const disp = saldos.reduce((s, x) => s + (x.robux || 0), 0);
  const pend = saldos.reduce((s, x) => s + (x.pendente || 0), 0);
  $("saldo").textContent = fmt(disp);
  $("saldoDin").textContent = dinheiro(disp) || "disponível";
  $("pend").textContent = fmt(pend);
  $("pendDin").textContent = dinheiro(pend) || "aguardando";

  $("qtd").textContent = fmt(t.hoje.n);
  $("media").textContent = fmt(t.hoje.media);
  $("maior").textContent = fmt(t.hoje.maior);
  $("maiorItem").textContent = (t.hoje.maiorItem || "").slice(0, 22);

  const hj = porHora(j.ini, j.fim), on = porHora(j.iniOntem, j.iniOntem + j.dur);
  barras($("grafico"), hj.map((b, i) => ({
    r: hora(b.t).slice(0, 2), v: b.robux, v2: on[i] ? on[i].robux : 0,
  })));

  const recentes = vendasEntre(j.ini, j.fim)
    .sort((a, b) => b[V_T] - a[V_T]).slice(0, 12);
  $("recentes").innerHTML = recentes.length
    ? recentes.map((v) => linhaDeVenda(v)).join("")
    : `<li class="vazio">Nenhuma venda no período ainda.</li>`;
  ligarFichas($("recentes"));
}

function seta(p) { return p > 0.5 ? "▲" : (p < -0.5 ? "▼" : "="); }
function chip(pct, sufixo) {
  if (pct === null || pct === undefined) return "";
  const cls = pct > 0.5 ? "up" : (pct < -0.5 ? "down" : "flat");
  return `<span class="chip ${cls}">${seta(pct)} ${Math.abs(pct).toFixed(0)}%${sufixo || ""}</span>`;
}

function linhaDeVenda(v) {
  const item = D.itens[v[V_ITEM]];
  return `<li class="clic" data-item="${v[V_ITEM]}">
    <span class="h">${hora(v[V_T])}</span>
    <span class="n">${escapar(item[I_NOME])}
      <small>${escapar(item[I_TIPO])}${nomeDoGrupo(v[V_GRUPO]) ? " · " + escapar(nomeDoGrupo(v[V_GRUPO])) : ""}</small></span>
    <span class="r${v[V_PEND] ? " pend" : ""}">${fmt(v[V_ROBUX])}
      <small>${dinheiro(v[V_ROBUX])}</small></span></li>`;
}

function nomeDoGrupo(id) {
  const g = (D.grupos || []).find((x) => x.id === id);
  return g ? g.nome : "";
}

/* ---------- Vendas ---------- */
let mostrando = 60;

function telaVendas() {
  listaDeVendas();
  telaRanking();
  telaTipos();
}

function intervaloDaLista() {
  const j = janelas(), agora = Math.floor(Date.now() / 1000);
  const modo = $("periodoLista").value;
  if (modo === "1") return [agora - 86400, agora];
  if (modo === "2") return [agora - 172800, agora];
  return [j.ini, j.fim];
}

function listaDeVendas() {
  const [t0, t1] = intervaloDaLista();
  const termo = ($("q").value || "").trim().toLowerCase();
  const tipo = $("filtroTipo").value;
  let vendas = vendasEntre(t0, t1);

  if (tipo) vendas = vendas.filter((v) => D.itens[v[V_ITEM]][I_TIPO] === tipo);
  if (termo) vendas = vendas.filter((v) =>
    D.itens[v[V_ITEM]][I_NOME].toLowerCase().includes(termo));

  const ordem = $("ordem").value;
  vendas.sort(ordem === "r" ? (a, b) => b[V_ROBUX] - a[V_ROBUX]
    : ordem === "n" ? (a, b) => D.itens[a[V_ITEM]][I_NOME].localeCompare(D.itens[b[V_ITEM]][I_NOME])
    : (a, b) => b[V_T] - a[V_T]);

  const soma = somar(vendas);
  $("contagem").textContent =
    `${plural(soma.n, "venda", "vendas")} · ${fmt(soma.robux)} Robux`
    + (dinheiro(soma.robux) ? ` · ${dinheiro(soma.robux)}` : "");

  const fatia = vendas.slice(0, mostrando);
  $("vendas").innerHTML = fatia.length
    ? fatia.map((v) => linhaDeVenda(v)).join("")
    : `<li class="vazio">Nada encontrado neste filtro.</li>`;
  ligarFichas($("vendas"));
  $("maisVendas").hidden = vendas.length <= mostrando;
  $("maisVendas").textContent = `Mostrar mais (${fmt(vendas.length - mostrando)} restantes)`;
}

function telaRanking() {
  const modo = ($$("#sub-ranking button.on")[0] || {}).dataset;
  const escolha = modo ? modo.p : "atual";
  const j = janelas(), agora = Math.floor(Date.now() / 1000);
  let itens, rotulo;
  if (escolha === "90") { itens = rankingLongo(); rotulo = "90 dias"; }
  else if (escolha === "24") { itens = rankingEntre(agora - 86400, agora); rotulo = "24 h"; }
  else if (escolha === "48") { itens = rankingEntre(agora - 172800, agora); rotulo = "48 h"; }
  else { itens = rankingEntre(j.ini, j.fim); rotulo = D.periodo.descricao || "período atual"; }

  const total = itens.reduce((s, x) => s + x.robux, 0);
  $("rankResumo").textContent = itens.length
    ? `${plural(itens.length, "item", "itens")} · ${fmt(total)} Robux (${rotulo})`
    : `Sem vendas em ${rotulo}.`;

  $("ranking").innerHTML = itens.length ? itens.slice(0, 60).map((x, i) => {
    const item = D.itens[x.item];
    return `<li class="clic" data-item="${x.item}">
      <span class="pos">${i + 1}</span>
      <span class="n">${escapar(item[I_NOME])}
        <small>${escapar(item[I_TIPO])} · ${plural(x.n, "venda", "vendas")}</small></span>
      <span class="r">${fmt(x.robux)}<small>${dinheiro(x.robux)}</small></span></li>`;
  }).join("") : `<li class="vazio">Sem vendas neste período.</li>`;
  ligarFichas($("ranking"));
}

function telaTipos() {
  const j = janelas();
  const lista = porTipo(vendasEntre(j.ini, j.fim));
  const total = lista.reduce((s, x) => s + x.robux, 0) || 1;
  const cores = ["#3987e5", "#d95926", "#199e70", "#c98500", "#7c5cd6", "#0ca30c"];
  $("tipos").innerHTML = lista.length ? lista.map((t, i) => `
    <div class="tipo">
      <div class="top"><span>${escapar(t.tipo)} <span>· ${plural(t.n, "venda", "vendas")}</span></span>
        <b>${fmt(t.robux)}</b></div>
      <div class="tb"><i style="width:${(t.robux / total * 100).toFixed(1)}%;
        background:${cores[i % cores.length]}"></i></div>
    </div>`).join("") : `<div class="vazio">Sem vendas no período.</div>`;
}

/* ---------- Gráficos ---------- */
function telaGraficos() {
  telaDias();
  telaMapa();
  telaCaixa();
}

function telaDias() {
  const t = tendencia();
  const lista = dias();

  const dirSeq = t.seq > 0 ? "alta" : "queda";
  $("veredito").innerHTML = t.dias < 2
    ? `<b>Juntando histórico…</b> <span style="color:#898781">faltam alguns dias fechados para comparar.</span>`
    : `<b>${Math.abs(t.seq) >= 2 ? `${Math.abs(t.seq)} dias seguidos de ${dirSeq}` : "Ritmo estável"}</b>
       <span style="color:#898781"> · média de 7 dias: ${fmt(t.semana.atual)} Robux</span>`;

  const blocos = [
    ["Hoje vs ontem", t.hoje.robux, t.ontemAgora.robux],
    ["7 dias (média)", t.semana.atual, t.semana.anterior],
    ["30 dias (média)", t.mes.atual, t.mes.anterior],
  ];
  $("comparativos").innerHTML = blocos.map(([rot, atual, ant]) => {
    const v = variacao(atual, ant);
    const cls = v === null ? "flat" : (v > 0.5 ? "up" : (v < -0.5 ? "down" : "flat"));
    return `<div class="mini"><div class="rot">${rot}</div>
      <div class="v">${fmt(atual)}</div>
      <div class="s ${cls}">${v === null ? "sem base" : seta(v) + " " + Math.abs(v).toFixed(0) + "%"}</div></div>`;
  }).join("");

  barras($("graficoDias"), lista.slice(-30).map((d) => ({ r: diaCurto(d.dia), v: d.robux })),
         { cor: "#3987e5" });

  const linhas = lista.slice().reverse().slice(0, 40);
  $("tabelaDias").innerHTML = linhas.length ? `
    <thead><tr><th>Dia</th><th>Robux</th><th>Valor</th><th>Vendas</th>
      <th>Média</th><th>Maior</th><th>Saldo</th></tr></thead>
    <tbody>${linhas.map((d, i) => {
      const ant = linhas[i + 1];
      const v = ant ? variacao(d.robux, ant.robux) : null;
      const cls = v === null ? "" : (v >= 0 ? "up" : "down");
      return `<tr><td>${diaCurto(d.dia)}${d.fechado ? "" : " <span style='color:#898781'>(parcial)</span>"}</td>
        <td>${fmt(d.robux)}</td><td>${dinheiro(d.robux) || "—"}</td>
        <td>${fmt(d.n)}</td><td>${fmt(d.n ? d.robux / d.n : 0)}</td>
        <td>${fmt(d.maior)}</td>
        <td class="${cls}">${d.saldo === null ? "—" : fmt(d.saldo)}</td></tr>`;
    }).join("")}</tbody>` : `<tbody><tr><td class="vazio">Ainda não há histórico.</td></tr></tbody>`;
}

function telaMapa() {
  const metrica = (($$("#sub-mapa button.on")[0] || {}).dataset || {}).m || "robux";
  const matriz = matrizDoMapa(metrica);
  const max = desenharMapa($("mapa"), matriz);

  $("mapaLeg").innerHTML = `<span><i style="background:${corDoMapa(0, max)}"></i>nada</span>`
    + `<span><i style="background:${corDoMapa(max * 0.5, max)}"></i>metade</span>`
    + `<span><i style="background:${corDoMapa(max, max)}"></i>${fmt(max)}</span>`
    + `<span style="margin-left:auto">${D.limites.semanas_do_mapa} semanas</span>`;

  // Melhor faixa: soma janelas de 3 horas para achar o bloco mais forte, em vez
  // de apontar a hora isolada — uma hora sortuda não é um horário bom.
  let melhorDia = 0, melhorHora = 0, melhorValor = -1;
  for (let d = 0; d < 7; d++)
    for (let h = 0; h < 24; h++) {
      const soma = matriz[d][h] + matriz[d][(h + 1) % 24] + matriz[d][(h + 2) % 24];
      if (soma > melhorValor) { melhorValor = soma; melhorDia = d; melhorHora = h; }
    }
  const totalDia = matriz.map((linha) => linha.reduce((a, b) => a + b, 0));
  const top = totalDia.indexOf(Math.max(...totalDia));
  $("mapaResumo").innerHTML = melhorValor > 0
    ? `<b>Melhor faixa:</b> ${DIAS_SEMANA[melhorDia]} das ${String(melhorHora).padStart(2, "0")}h
       às ${String((melhorHora + 3) % 24).padStart(2, "0")}h ·
       <b>dia mais forte:</b> ${DIAS_SEMANA[top]}`
    : `<span style="color:#898781">Ainda não há vendas suficientes para um padrão.</span>`;
}

function telaCaixa() {
  areaDupla($("graficoSaldo"), serieDeSaldo());
}

/* ---------- Grupos ---------- */
function telaGrupos() {
  const saldos = saldosDoRecorte();
  const somado = saldos.reduce((s, x) => s + (x.robux || 0) + (x.pendente || 0), 0) || 1;
  $("fontes").innerHTML = saldos.length ? saldos.map((f) => `
    <li><span class="n">${escapar(f.nome)}
      <small>${f.erro ? escapar(f.erro) : (f.conta ? escapar(f.conta) : "")}
        · ${(((f.robux || 0) + (f.pendente || 0)) / somado * 100).toFixed(0)}% do total</small></span>
      <span class="r">${f.robux === null ? "—" : fmt(f.robux)}
        <small class="pend">${f.pendente === null ? "" : fmt(f.pendente) + " pend."}</small></span></li>`).join("")
    : `<li class="vazio">Saldo ainda não consultado.</li>`;

  telaComparar();
  telaParados();
}

function telaComparar() {
  const escolha = (($$("#sub-comparar button.on")[0] || {}).dataset || {}).p || "atual";
  const j = janelas();
  const porGrupo = new Map();
  const registra = (id, robux, n) => {
    const atual = porGrupo.get(id) || { id, robux: 0, n: 0, antes: 0 };
    atual.robux += robux; atual.n += n;
    porGrupo.set(id, atual);
  };
  const registraAntes = (id, robux) => {
    const atual = porGrupo.get(id) || { id, robux: 0, n: 0, antes: 0 };
    atual.antes += robux;
    porGrupo.set(id, atual);
  };

  if (escolha === "atual") {
    // Do detalhe: respeita o horário de reinício, que o resumo por dia já
    // embutiu mas não permite recortar por hora.
    for (const v of (D.vendas.linhas || [])) {
      if (!P.pendentes && v[V_PEND]) continue;
      if (v[V_T] >= j.ini && v[V_T] <= j.fim) registra(v[V_GRUPO], v[V_ROBUX], 1);
      else if (v[V_T] >= j.iniOntem && v[V_T] <= j.fimOntem) registraAntes(v[V_GRUPO], v[V_ROBUX]);
    }
  } else {
    const quantos = Number(escolha);
    const porDia = new Map();
    for (const linha of (D.dias || [])) {
      const lista = porDia.get(linha[DIA_GRUPO]) || [];
      lista.push(linha);
      porDia.set(linha[DIA_GRUPO], lista);
    }
    for (const [id, lista] of porDia) {
      lista.sort((a, b) => a[DIA_ROTULO] < b[DIA_ROTULO] ? -1 : 1);
      const fechados = lista.filter((l) => l[DIA_FECHADO]);
      for (const l of fechados.slice(-quantos)) registra(id, l[DIA_ROBUX], l[DIA_VENDAS]);
      for (const l of fechados.slice(-quantos * 2, -quantos)) registraAntes(id, l[DIA_ROBUX]);
    }
  }

  const linhas = Array.from(porGrupo.values()).sort((a, b) => b.robux - a.robux);
  const total = linhas.reduce((s, x) => s + x.robux, 0) || 1;
  const totalN = linhas.reduce((s, x) => s + x.n, 0);
  const saldoDe = (id) => {
    const s = (D.saldos || []).find((x) => x.grupo === id);
    return s && s.robux !== null ? s.robux : null;
  };

  $("tabelaComparar").innerHTML = linhas.length ? `
    <thead><tr><th>Grupo</th><th>Robux</th><th>Valor</th><th>Vendas</th>
      <th>% total</th><th>Antes</th><th>Variação</th><th>Saldo</th></tr></thead>
    <tbody>${linhas.map((l) => {
      const v = variacao(l.robux, l.antes);
      const cls = v === null ? "" : (v >= 0 ? "up" : "down");
      return `<tr data-grupo="${l.id}"><td>${escapar(nomeDoGrupo(l.id) || l.id)}</td>
        <td>${fmt(l.robux)}</td><td>${dinheiro(l.robux) || "—"}</td>
        <td>${fmt(l.n)}</td><td>${(l.robux / total * 100).toFixed(1)}%</td>
        <td>${l.antes ? fmt(l.antes) : "—"}</td>
        <td class="${cls}">${v === null ? "novo" : seta(v) + " " + Math.abs(v).toFixed(0) + "%"}</td>
        <td>${saldoDe(l.id) === null ? "—" : fmt(saldoDe(l.id))}</td></tr>`;
    }).join("")}
    <tr class="total"><td>TODOS</td><td>${fmt(total)}</td><td>${dinheiro(total) || "—"}</td>
      <td>${fmt(totalN)}</td><td>100%</td><td></td><td></td><td></td></tr></tbody>`
    : `<tbody><tr><td class="vazio">Sem vendas neste período.</td></tr></tbody>`;

  $("notaComparar").textContent =
    "Esta tabela sempre mostra todos os grupos — é para isso que ela existe. Toque numa linha para focar aquele grupo.";
  $$("#tabelaComparar tr[data-grupo]").forEach((tr) => {
    tr.addEventListener("click", () => { P.grupo = tr.dataset.grupo; gravarPrefs(); desenhar(); });
  });
}

function telaParados() {
  const g = grupoAtual();
  const lista = (D.parados || []).filter((p) =>
    g === null || p.grupo === (nomeDoGrupo(g) || p.grupo));
  $("parados").innerHTML = lista.length ? lista.map((p) => `
    <li><span class="n">${escapar(p.nome)}
      <small>${escapar(p.tipo)} · ${plural(p.vendas, "venda", "vendas")} antes de parar</small></span>
      <span class="r" style="color:#fab219">${p.dias_parado}d
        <small>${fmt(p.robux)} Robux</small></span></li>`).join("")
    : `<li class="vazio">Nenhum item parado. 🎉</li>`.replace(" 🎉", "");
}

/* ---------- Ajustes ---------- */
function telaAjustes() {
  $("ajMoeda").value = P.moeda;
  $("ajUsd").value = P.usd;
  $("ajDevex").value = P.devex;
  $("ajMeta").value = P.meta;
  $("ajPend").value = String(P.pendentes);

  // Doze é o bastante para responder "a nuvem está viva?" sem virar rolagem.
  const coletas = (D.coletas || []).slice(0, 12);
  $("coletas").innerHTML = coletas.length ? coletas.map(([t, achadas, novas, robux, status, msg]) => `
    <li><span class="h">${dataHora(t)}</span>
      <span class="n">${status === "ok" ? "sem avisos" : escapar(msg || "com avisos")}
        <small>${plural(achadas, "venda", "vendas")} · ${fmt(novas)} nova(s)</small></span>
      <span class="r" style="color:${status === "ok" ? "#0ca30c" : "#fab219"}">${status === "ok" ? "ok" : "!"}</span></li>`).join("")
    : `<li class="vazio">Nenhuma coleta registrada ainda.</li>`;

  const v = D.vendas || {};
  const partes = [
    `Dados de <b>${escapar(D.fuso)}</b>, gerados em ${dataHora(Math.floor(new Date(D.gerado_em).getTime() / 1000))}.`,
    `Detalhe venda a venda dos últimos <b>${D.limites.dias_detalhados} dias</b> (${fmt(v.linhas ? v.linhas.length : 0)} vendas);`
    + ` histórico resumido de <b>${D.limites.dias_de_historico} dias</b>.`,
  ];
  if (v.truncado) {
    partes.push(`<span style="color:#fab219">Atenção: o período tem ${fmt(v.total_no_periodo)} vendas`
      + ` e o painel carrega no máximo ${fmt(v.teto)}. As mais antigas ficaram de fora do detalhe —`
      + ` os totais por dia continuam completos.</span>`);
  }
  partes.push(`O reinício do dia (<b>${escapar(D.config.reinicio || "—")}</b>), os grupos monitorados`
    + ` e a frequência da coleta são definidos onde a coleta roda, não aqui.`);
  $("sobre").innerHTML = partes.map((p) => `<p style="margin:0 0 10px">${p}</p>`).join("");
}

/* ---------- ficha do item ---------- */
function ligarFichas(raiz) {
  $$("li[data-item]", raiz).forEach((li) => {
    li.addEventListener("click", () => abrirFicha(Number(li.dataset.item)));
  });
}

function abrirFicha(indice) {
  const item = D.itens[indice];
  if (!item) return;
  const agora = Math.floor(Date.now() / 1000);
  const vendas = vendasEntre(0, agora).filter((v) => v[V_ITEM] === indice);
  const soma = somar(vendas);
  const longo = (D.ranking || []).filter((l) => l[0] === indice);
  const robuxLongo = longo.reduce((s, l) => s + l[2], 0);
  const vendasLongo = longo.reduce((s, l) => s + l[3], 0);

  // Por dia, a partir do detalhe — só cobre os dias detalhados, e a tela diz.
  const porDia = new Map();
  for (const v of vendas) {
    const dia = new Date(v[V_T] * 1000).toISOString().slice(0, 10);
    porDia.set(dia, (porDia.get(dia) || 0) + v[V_ROBUX]);
  }
  const serie = Array.from(porDia.entries()).sort();

  $("fichaCorpo").innerHTML = `
    <h3>${escapar(item[I_NOME])}</h3>
    <div class="sub2">${escapar(item[I_TIPO])}${item[I_ID] ? " · #" + item[I_ID] : ""}</div>
    <div class="grid g3" style="margin-bottom:14px">
      <div class="mini"><div class="rot">90 dias</div><div class="v">${fmt(robuxLongo)}</div>
        <div class="s">${plural(vendasLongo, "venda", "vendas")}</div></div>
      <div class="mini"><div class="rot">Recente</div><div class="v">${fmt(soma.robux)}</div>
        <div class="s">${D.limites.dias_detalhados} dias</div></div>
      <div class="mini"><div class="rot">Preço médio</div>
        <div class="v">${fmt(vendasLongo ? robuxLongo / vendasLongo : soma.media)}</div>
        <div class="s">por venda</div></div>
    </div>
    ${serie.length > 1 ? `<svg class="chart" id="fichaGrafico" style="height:110px"
        preserveAspectRatio="none"></svg>` : ""}
    <div class="rot" style="margin:16px 0 4px">Últimas vendas</div>
    <ul class="lista">${vendas.slice(0, 15).map((v) => `
      <li><span class="h">${hora(v[V_T])}</span>
        <span class="n">${escapar(nomeDoGrupo(v[V_GRUPO]) || "—")}
          <small>${dataHora(v[V_T])}</small></span>
        <span class="r${v[V_PEND] ? " pend" : ""}">${fmt(v[V_ROBUX])}
          <small>${dinheiro(v[V_ROBUX])}</small></span></li>`).join("")
      || `<li class="vazio">Sem vendas nos últimos dias.</li>`}</ul>
    ${item[I_URL] ? `<a class="botao" style="display:block; text-align:center;
       text-decoration:none; margin-top:14px" target="_blank" rel="noopener"
       href="${escapar(item[I_URL])}">Abrir no Roblox</a>` : ""}`;

  if (serie.length > 1)
    barras($("fichaGrafico"), serie.map(([dia, robux]) => ({ r: diaCurto(dia), v: robux })),
           { cor: "#3987e5" });
  $("ficha").classList.add("on");
}

$("fecharFicha").addEventListener("click", () => $("ficha").classList.remove("on"));
$("ficha").addEventListener("click", (e) => {
  if (e.target.id === "ficha") $("ficha").classList.remove("on");
});
"""

# ---------------------------------------------------------------------------
# Navegação, render e relógio
# ---------------------------------------------------------------------------

_JS_APP: Final[str] = r"""
/* ---------- navegação ---------- */
function mostrarSecao(nome) {
  P.secao = nome; gravarPrefs();
  $$("section.tela").forEach((s) => s.classList.toggle("on", s.id === "tela-" + nome));
  $$("#abas button").forEach((b) => b.classList.toggle("on", b.dataset.t === nome));
  window.scrollTo(0, 0);
}
$$("#abas button").forEach((b) =>
  b.addEventListener("click", () => { mostrarSecao(b.dataset.t); desenhar(); }));

function ligarSubAbas(idBarra, aoTrocar) {
  const barra = $(idBarra);
  if (!barra) return;
  barra.addEventListener("click", (e) => {
    const botao = e.target.closest("button");
    if (!botao) return;
    $$("button", barra).forEach((b) => b.classList.toggle("on", b === botao));
    aoTrocar(botao.dataset);
  });
}

ligarSubAbas("sub-vendas", (d) => {
  ["lista", "ranking", "tipos"].forEach((s) =>
    $("sv-" + s).classList.toggle("on", s === d.s));
});
ligarSubAbas("sub-graficos", (d) => {
  ["dias", "mapa", "caixa"].forEach((s) =>
    $("sg-" + s).classList.toggle("on", s === d.s));
});
ligarSubAbas("sub-grupos", (d) => {
  ["saldos", "comparar", "parados"].forEach((s) =>
    $("sr-" + s).classList.toggle("on", s === d.s));
});
ligarSubAbas("sub-ranking", () => telaRanking());
ligarSubAbas("sub-mapa", () => telaMapa());
ligarSubAbas("sub-comparar", () => telaComparar());

/* ---------- filtro de grupo ---------- */
function fileiraDeGrupos() {
  const grupos = D.grupos || [], caixa = $("grupos");
  caixa.hidden = grupos.length < 2;
  if (caixa.hidden) { caixa.innerHTML = ""; return; }
  if (P.grupo !== "" && !grupos.some((g) => String(g.id) === String(P.grupo))) P.grupo = "";

  caixa.innerHTML = [{ id: "", nome: "Todos" }].concat(grupos).map((g) => {
    const id = String(g.id === undefined ? "" : g.id);
    return `<button type="button" data-g="${escapar(id)}"
      class="${id === String(P.grupo) ? "on" : ""}">${escapar(g.nome || id)}</button>`;
  }).join("");
  $$("button", caixa).forEach((b) => b.addEventListener("click", () => {
    P.grupo = b.dataset.g || ""; gravarPrefs(); desenhar();
  }));
}

/* ---------- ajustes ---------- */
function ligarAjustes() {
  const liga = (id, chave, converte) => {
    const el = $(id);
    if (!el) return;
    el.addEventListener("change", () => {
      P[chave] = converte(el.value);
      gravarPrefs();
      desenhar();
    });
  };
  liga("ajMoeda", "moeda", (v) => v);
  liga("ajUsd", "usd", Number);
  liga("ajDevex", "devex", Number);
  liga("ajMeta", "meta", (v) => Math.max(0, Number(v) || 0));
  liga("ajPend", "pendentes", (v) => Number(v) ? 1 : 0);
}

/* ---------- lista: busca e paginação ---------- */
["q", "ordem", "filtroTipo", "periodoLista"].forEach((id) => {
  const el = $(id);
  if (el) el.addEventListener("input", () => { mostrando = 60; listaDeVendas(); });
});
$("maisVendas").addEventListener("click", () => { mostrando += 120; listaDeVendas(); });

/* ---------- render ---------- */
function render(pacote) {
  if (!pacote || pacote.versao !== 2) {
    $("erro").style.display = "block";
    $("erro").textContent = "Este painel é mais novo que os dados publicados. "
      + "Rode a coleta de novo (ou atualize o aplicativo) para os dois voltarem a combinar.";
    return;
  }
  D = pacote; ultimo = pacote;
  semearPrefs(D.config);
  prepararFormatos(D.fuso);
  fileiraDeGrupos();

  // O filtro de tipo é montado do que existe, não de uma lista fixa.
  const tipos = Array.from(new Set((D.itens || []).map((i) => i[I_TIPO]))).sort();
  const escolhido = $("filtroTipo").value;
  $("filtroTipo").innerHTML = `<option value="">Todos os tipos</option>`
    + tipos.map((t) => `<option value="${escapar(t)}">${escapar(t)}</option>`).join("");
  $("filtroTipo").value = escolhido;

  mostrarSecao(P.secao || "inicio");
  desenhar();

  reiniciaEm = D.periodo.segundos_ate_reiniciar;
  atualizadoEm = new Date();
  tique();
}

/** A dica de rolagem só aparece quando a tabela de fato não cabe.
    Mostrar sempre seria ruído em tela grande; nunca mostrar esconderia
    colunas inteiras no celular sem nenhum sinal de que existem. */
function ajustarDicasDeRolagem() {
  $$(".tab").forEach((caixa) => {
    const dica = caixa.parentElement.querySelector(".desliza");
    if (dica) dica.classList.toggle("on", caixa.scrollWidth > caixa.clientWidth + 4);
  });
}

/** Redesenha tudo com o recorte e as preferências atuais. */
function desenhar() {
  if (!D) return;
  $("periodo").textContent = (D.periodo.descricao ? "Contagem " + D.periodo.descricao : "")
    + (P.grupo !== "" ? " · " + nomeDoGrupo(Number(P.grupo)) : "");
  try {
    telaInicio();
    telaVendas();
    telaGraficos();
    telaGrupos();
    telaAjustes();
    ajustarDicasDeRolagem();
  } catch (e) {
    $("erro").style.display = "block";
    $("erro").textContent = "Erro ao montar a tela: " + (e && e.message ? e.message : e);
    throw e;
  }
}

/* ---------- rodapé que anda sozinho ---------- */
function tique() {
  const partes = [];
  if (atualizadoEm) {
    const s = Math.round((Date.now() - atualizadoEm) / 1000);
    partes.push(s < 10 ? "atualizado agora"
      : (s < 60 ? `atualizado há ${s}s`
      : `atualizado há ${Math.floor(s / 60)} min`));
  }
  if (reiniciaEm !== null && reiniciaEm !== undefined && atualizadoEm) {
    const r = Math.max(0, reiniciaEm - Math.round((Date.now() - atualizadoEm) / 1000));
    const hh = String(Math.floor(r / 3600)).padStart(2, "0");
    const mm = String(Math.floor((r % 3600) / 60)).padStart(2, "0");
    partes.push(`zera em ${hh}:${mm}`);
  }
  $("rodape").textContent = partes.join(" · ");
}
setInterval(tique, 1000);

lerPrefs();
ligarAjustes();
"""

#: Fonte de dados da versão servida pelo aplicativo.
_FONTE_SERVIDOR: Final[str] = r"""/* ---------- busca ---------- */
let buscando = false;
async function buscar(manual) {
  if (buscando) return;
  buscando = true;
  const botao = $("recarregar");
  if (manual) botao.classList.add("on");
  try {
    const r = await fetch("/api/dados", { cache: "no-store" });
    if (r.status === 401) { location.href = "/login"; return; }
    if (!r.ok) throw new Error("resposta " + r.status);
    render(await r.json());
    $("erro").style.display = "none";
  } catch (e) {
    $("erro").style.display = "block";
    $("erro").textContent = ultimo
      ? "Sem conexão com o computador. Mostrando os últimos dados recebidos."
      : "Não consegui falar com o computador. Ele precisa estar ligado com o app aberto.";
  } finally {
    buscando = false;
    if (manual) setTimeout(() => botao.classList.remove("on"), 400);
  }
}

$("sair2").addEventListener("click", () => location.href = "/sair");

$("recarregar").addEventListener("click", () => buscar(true));
// Voltar para a aba deve mostrar dado fresco, não o de meia hora atrás.
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") buscar(false);
});
setInterval(() => { if (document.visibilityState === "visible") buscar(false); }, 60000);
buscar(false);
"""

#: Fonte de dados da versão publicada (arquivo cifrado + WebCrypto).
_FONTE_ESTATICA: Final[str] = r"""/* ---------- busca: arquivo cifrado + WebCrypto ---------- */
/* Não existe servidor do outro lado. O arquivo publicado é um bloco cifrado
   com AES-256-GCM; a chave sai da senha por PBKDF2 e a decifragem acontece
   AQUI, no aparelho. A senha nunca é enviada para lugar nenhum.            */

const GUARDA = "robux_senha";
let senhaAtual = localStorage.getItem(GUARDA) || "";

async function derivar(senha, sal, iteracoes) {
  const bruta = await crypto.subtle.importKey(
    "raw", new TextEncoder().encode(senha), "PBKDF2", false, ["deriveKey"]);
  return crypto.subtle.deriveKey(
    { name: "PBKDF2", salt: sal, iterations: iteracoes, hash: "SHA-256" },
    bruta, { name: "AES-GCM", length: 256 }, false, ["decrypt"]);
}

const deB64 = (t) => Uint8Array.from(atob(t), (c) => c.charCodeAt(0));

/* O pacote é comprimido ANTES de ser cifrado — na outra ordem não adiantaria,
   porque dado cifrado é indistinguível de ruído e ruído não comprime. Na
   prática o arquivo cai para cerca de um quinto, que é o que faz um painel de
   milhares de vendas abrir rápido no 4G.                                    */
async function inflar(bytes) {
  if (typeof DecompressionStream !== "function")
    throw new Error("navegador sem suporte a descompressão");
  const fluxo = new Blob([bytes]).stream().pipeThrough(new DecompressionStream("deflate"));
  return new Uint8Array(await new Response(fluxo).arrayBuffer());
}

async function decifrar(envelope, senha) {
  if (envelope.v !== 1) throw new Error("formato desconhecido");
  const chave = await derivar(senha, deB64(envelope.sal), envelope.iter);
  let claro = new Uint8Array(await crypto.subtle.decrypt(
    { name: "AES-GCM", iv: deB64(envelope.iv) }, chave, deB64(envelope.dados)));
  if (envelope.z === "deflate") claro = await inflar(claro);
  return JSON.parse(new TextDecoder().decode(claro));
}

function pedirSenha(erro) {
  document.getElementById("trava").classList.add("on");
  document.getElementById("senhaRuim").classList.toggle("on", !!erro);
  setTimeout(() => document.getElementById("campoSenha").focus(), 120);
}

document.getElementById("formSenha").addEventListener("submit", async (e) => {
  e.preventDefault();
  senhaAtual = document.getElementById("campoSenha").value;
  if (document.getElementById("lembrar").checked) {
    // Fica no aparelho, como uma senha salva no navegador. O botão nos Ajustes
    // apaga. Sem isso, seria preciso digitar a senha a cada visita.
    localStorage.setItem(GUARDA, senhaAtual);
  }
  const ok = await buscar(true);
  if (ok) document.getElementById("trava").classList.remove("on");
  else pedirSenha(true);
});

let buscando = false;
async function buscar(manual) {
  if (buscando) return false;
  if (!senhaAtual) { pedirSenha(false); return false; }
  buscando = true;
  const botao = document.getElementById("recarregar");
  if (manual) botao.classList.add("on");
  try {
    // `cache: no-store` importa: o GitHub Pages serve com cache agressivo, e
    // sem isso o celular mostraria o painel de uma hora atrás achando que é o
    // de agora.
    const r = await fetch("dados.json?t=" + Date.now(), { cache: "no-store" });
    if (!r.ok) throw new Error("arquivo " + r.status);
    const dados = await decifrar(await r.json(), senhaAtual);
    render(dados);
    document.getElementById("erro").style.display = "none";
    mostrarEstadoNuvem(dados.nuvem);
    return true;
  } catch (e) {
    // Erro de decifragem quase sempre é senha errada; erro de rede é outra
    // coisa. Separar os dois evita mandar a pessoa redigitar uma senha certa.
    const senhaErrada = (e && (e.name === "OperationError" || e.name === "InvalidAccessError"));
    if (senhaErrada) {
      localStorage.removeItem(GUARDA);
      senhaAtual = "";
      if (!manual) pedirSenha(true);
      return false;
    }
    document.getElementById("erro").style.display = "block";
    document.getElementById("erro").textContent = ultimo
      ? "Não consegui baixar a atualização. Mostrando os últimos dados."
      : "Não consegui baixar os dados. Verifique a sua conexão.";
    return false;
  } finally {
    buscando = false;
    if (manual) setTimeout(() => botao.classList.remove("on"), 400);
  }
}

/* A coleta acontece na nuvem: se ela falhar, o painel continua no ar com o
   último número conhecido — e precisa dizer isso, senão o valor de ontem passa
   por atual. */
function mostrarEstadoNuvem(nuvem) {
  const el = document.getElementById("aviso");
  if (!nuvem || nuvem.ok) { el.style.display = "none"; return; }
  el.style.display = "block";
  // Sessão vencida é o caso grave: a coleta parou e só volta com um cookie
  // novo. Os demais avisos costumam ser transitórios (rede, permissão de um
  // grupo) e não impedem o resto de funcionar — o texto separa os dois para
  // não transformar todo soluço de rede em alarme.
  el.textContent = nuvem.sessao_expirada
    ? "O cookie do Roblox na nuvem expirou. Os números pararam de atualizar — "
      + "gere um novo cookie e atualize o segredo ROBLOSECURITY."
    : ("A última coleta teve avisos: " + (nuvem.mensagem || "motivo desconhecido"));
}

document.getElementById("recarregar").addEventListener("click", () => buscar(true));
document.getElementById("sair2").addEventListener("click", () => {
  localStorage.removeItem(GUARDA);
  location.reload();
});
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") buscar(false);
});
setInterval(() => { if (document.visibilityState === "visible") buscar(false); }, 60000);
buscar(false);
"""

_MOLDE: Final[str] = r"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="robots" content="noindex, nofollow">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<meta name="theme-color" content="#0d0d0d">
<title>Robux Monitor</title>
<style>@@CSS@@</style>
</head>
<body>
@@OVERLAY@@@@BODY@@<script>
@@NUCLEO@@
@@FONTE@@
</script>
</body>
</html>
"""

#: O núcleo, na ordem em que precisa ser lido: base, cálculo, gráficos, telas,
#: aplicação. Está em pedaços por legibilidade — concatenado, é um script só.
_NUCLEO_JS: Final[str] = "\n".join(
    parte.rstrip() for parte in (_JS_BASE, _JS_CALC, _JS_GRAFICOS, _JS_TELAS, _JS_APP)
)


def _montar(fonte: str, *, trava: bool) -> str:
    """Monta uma página a partir das peças comuns e da fonte de dados dada."""
    return (
        _MOLDE.replace("@@CSS@@", _CSS + (_CSS_TRAVA if trava else ""))
        .replace("@@OVERLAY@@", _HTML_TRAVA if trava else "")
        .replace("@@BODY@@", _BODY)
        .replace("@@NUCLEO@@", _NUCLEO_JS.rstrip())
        .replace("@@FONTE@@", fonte.strip())
    )


#: Página servida pelo aplicativo (dados em ``/api/dados``, sessão no servidor).
PAGE_HTML: Final[str] = _montar(_FONTE_SERVIDOR, trava=False)

#: Página publicada num host estático (baixa ``dados.json`` cifrado e decifra
#: no navegador, com a senha pedida na própria tela).
STATIC_HTML: Final[str] = _montar(_FONTE_ESTATICA, trava=True)

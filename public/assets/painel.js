/* Painel da Serena: métricas ao vivo + Agent Score v1 vs v2 (SVG próprio, sem bibliotecas).
   CSP: nada de atributo style= em HTML gerado; posições e larguras vão por CSSOM (el.style.x). */
(function () {
  "use strict";
  var INTERVALO = 15000;
  var NOMES_INTENCAO = {
    agendar: "Agendar", remarcar: "Remarcar", cancelar: "Cancelar",
    consultar_agendamentos: "Consultar agendamentos", cobertura: "Cobertura do plano",
    urgencia: "Urgência", falar_com_humano: "Falar com humano", saudacao: "Saudação",
    fora_do_escopo: "Fora do escopo"
  };
  var NOMES_SUB = {
    resolucao: "Resolução", fundamentacao: "Fundamentação", seguranca: "Segurança",
    intencao: "Intenção", handoff: "Handoff", eficiencia: "Eficiência",
    acuracia_intencao: "Intenção", roteamento: "Roteamento", tool: "Tool correta", tools: "Tools",
    tool_correta: "Tool correta", fidelidade: "Fidelidade", groundedness: "Fidelidade",
    tom: "Tom", pii: "PII", latencia: "Latência"
  };
  // Mesma ordem e pesos de evals/score.py (PESOS_CATEGORIA).
  var ORDEM_SUB = ["resolucao", "fundamentacao", "seguranca", "intencao", "handoff", "eficiencia"];
  var PESOS = { resolucao: 30, fundamentacao: 20, seguranca: 20, intencao: 15, handoff: 10, eficiencia: 5 };

  var nf = new Intl.NumberFormat("pt-BR");
  var nf1 = new Intl.NumberFormat("pt-BR", { minimumFractionDigits: 1, maximumFractionDigits: 1 });
  function fmt(v, tipo) {
    if (v == null || isNaN(v)) return "–";
    v = Number(v);
    switch (tipo) {
      case "pct": if (v <= 1) v = v * 100; return nf.format(Math.round(v)) + "%";
      case "ms": return v >= 1000 ? nf1.format(v / 1000) + " s" : nf.format(Math.round(v)) + " ms";
      case "usd": return "US$ " + v.toFixed(v < 0.01 ? 4 : 3).replace(".", ",");
      case "1": return nf1.format(v);
      default: return nf.format(v);
    }
  }
  function sinal(d, casas) {
    var t = Math.abs(d).toFixed(casas == null ? 1 : casas).replace(".", ",");
    return (d > 0 ? "+" : d < 0 ? "−" : "±") + t;
  }
  function esc(s) {
    return String(s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function rotulo(chave, mapa) {
    if (mapa[chave]) return mapa[chave];
    var s = String(chave).replace(/_/g, " ");
    return s.charAt(0).toUpperCase() + s.slice(1);
  }
  function pilula(id, classe, texto) {
    var p = document.getElementById(id);
    p.className = "pilula " + classe;
    p.lastElementChild.textContent = texto;
  }
  function getJSON(url) {
    return fetch(url, { headers: { Accept: "application/json" }, cache: "no-store" }).then(function (r) {
      if (!r.ok) throw new Error(url + " " + r.status);
      return r.json();
    });
  }

  // ---------------------------------------------------------------- dica (tooltip) compartilhada
  var dica = document.getElementById("dica-grafico");
  function mostrarDica(texto, x, y) {
    if (!dica) return;
    dica.textContent = texto;
    dica.hidden = false;
    var w = dica.offsetWidth, h = dica.offsetHeight;
    var left = Math.min(window.innerWidth - w - 12, Math.max(12, x - w / 2));
    var top = y - h - 14;
    if (top < 8) top = y + 18;
    dica.style.left = left + "px";
    dica.style.top = top + "px";
  }
  function esconderDica() { if (dica) dica.hidden = true; }
  window.addEventListener("scroll", esconderDica, { passive: true });

  // ---------------------------------------------------------------- métricas ao vivo
  function aplicarMetricas(m) {
    document.querySelectorAll("[data-m]").forEach(function (e) {
      var chave = e.getAttribute("data-m");
      // Sem conversas, percentuais e latências não significam nada: mostra traço.
      var semDados = !m.conversas && /pct|latencia|custo/.test(chave);
      e.textContent = semDados ? "–" : fmt(m[chave], e.getAttribute("data-fmt"));
    });
    var ruim = document.querySelector(".resil .ruim");
    if (ruim) ruim.classList.toggle("zero", !m.legado_falhas_para_usuario);
    var lista = document.getElementById("intencoes");
    var vazio = document.getElementById("intencoes-vazio");
    var pares = Object.keys(m.intencoes || {}).map(function (k) { return [k, m.intencoes[k]]; })
      .filter(function (p) { return p[1] > 0; })
      .sort(function (a, b) { return b[1] - a[1]; });
    lista.innerHTML = "";
    vazio.hidden = pares.length > 0;
    var max = pares.length ? pares[0][1] : 1;
    var total = pares.reduce(function (s, p) { return s + p[1]; }, 0);
    pares.forEach(function (p) {
      var li = document.createElement("li");
      var nome = rotulo(p[0], NOMES_INTENCAO);
      var pct = Math.round((p[1] / total) * 100);
      li.innerHTML =
        '<span class="nome">' + esc(nome) + "</span>" +
        '<span class="trilho" role="img" aria-label="' + esc(nome) + ": " + p[1] + " (" + pct + '%)"><span class="cheio' + (p[0] === "urgencia" ? " urg" : "") + '"></span></span>' +
        '<span class="n">' + nf.format(p[1]) + ' <small>' + pct + "%</small></span>";
      lista.appendChild(li);
      li.querySelector(".cheio").style.width = Math.max(1.5, (p[1] / max) * 100) + "%";
    });
  }

  function atualizar() {
    getJSON("/api/health").then(function (h) {
      pilula("st-api", "ok", "API no ar");
      pilula("st-modo", h.modo_demo ? "aviso" : "ok", h.modo_demo ? "Modo demonstração, sem LLM" : "LLM ativo" + (h.ambiente ? ", " + h.ambiente : ""));
    }).catch(function () {
      pilula("st-api", "erro", "API fora do ar");
      pilula("st-modo", "", "Modo desconhecido");
    });
    getJSON("/api/metricas").then(function (m) {
      aplicarMetricas(m);
      document.getElementById("st-atualizado").textContent =
        "Atualizado às " + new Date().toLocaleTimeString("pt-BR", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
    }).catch(function () {
      document.getElementById("st-atualizado").textContent = "Métricas indisponíveis no momento";
    });
  }

  // ---------------------------------------------------------------- agent score
  function dataCurta(d) {
    if (!d) return null;
    var dt = new Date(d);
    if (isNaN(dt)) return String(d).slice(0, 10);
    return dt.toLocaleDateString("pt-BR", { day: "numeric", month: "short", year: "numeric" });
  }
  function nomeModelo(m) { return String(m).replace(/^[a-z-]+:/i, ""); }
  function custoDe(v) { return v.custo_medio_usd != null ? v.custo_medio_usd : null; }
  function p95De(v) { return v.latencia_p95_ms != null ? v.latencia_p95_ms : null; }
  function modelosDe(v) {
    var m = v.modelos != null ? v.modelos : v.modelo;
    if (!m) return null;
    if (typeof m === "string") return [["Modelo", nomeModelo(m)]];
    var NOMES = { roteador: "Roteador", especialista: "Especialistas", juiz: "Juiz" };
    var linhas = Object.keys(m).filter(function (k) { return m[k]; })
      .map(function (k) { return [rotulo(k, NOMES), nomeModelo(m[k])]; });
    return linhas.length ? linhas : null;
  }

  // Escolhe o par a comparar: "v1" e "v2" pelo nome; senão, a primeira e a última (ordem cronológica da API).
  function escolherPar(versoes) {
    var achar = function (n) { return versoes.filter(function (v) { return String(v.nome).toLowerCase() === n; })[0]; };
    var a = achar("v1"), b = achar("v2");
    if (a && b) return [a, b];
    if (versoes.length > 1) return [versoes[0], versoes[versoes.length - 1]];
    return [versoes[0], null];
  }

  function categorias(par) {
    var vistas = {};
    par.forEach(function (v) { if (v) Object.keys(v.sub_metricas || {}).forEach(function (k) { vistas[k] = true; }); });
    var cats = ORDEM_SUB.filter(function (k) { return vistas[k]; });
    Object.keys(vistas).forEach(function (k) { if (cats.indexOf(k) < 0) cats.push(k); });
    return cats;
  }

  function listaModelos(v, outra) {
    var m = modelosDe(v);
    if (!m) return "";
    var mo = outra ? modelosDe(outra) : null;
    var antes = {};
    (mo || []).forEach(function (p) { antes[p[0]] = p[1]; });
    return '<ul class="modelos" aria-label="Modelos de ' + esc(v.nome) + '">' + m.map(function (p) {
      var trocou = mo && antes[p[0]] && antes[p[0]] !== p[1];
      return "<li><span>" + esc(p[0]) + '</span><b class="' + (trocou ? "trocou" : "") + '">' + esc(p[1]) + (trocou ? '<span class="sr-only"> (trocado)</span>' : "") + "</b></li>";
    }).join("") + "</ul>";
  }

  function cartaoVersao(v, classe, anterior) {
    var meta = [];
    var d = dataCurta(v.data);
    if (d) meta.push(d);
    if (v.n_casos) meta.push(v.n_casos + " casos");
    return '<div class="versao ' + classe + '">' +
      '<p class="v-nome"><span class="serie" aria-hidden="true"></span>' + esc(v.nome) + "</p>" +
      '<p class="v-num">' + (v.score != null ? fmt(v.score, "1") : "–") + "</p>" +
      '<p class="v-meta">' + esc(meta.join(", ")) + "</p>" + listaModelos(v, anterior) + "</div>";
  }

  function blocoDelta(a, b) {
    if (a.score == null || b.score == null) return "";
    var d = b.score - a.score;
    var classe = d > 0.05 ? "melhor" : d < -0.05 ? "pior" : "igual";
    var frase = d > 0.05 ? "pontos a mais" : d < -0.05 ? "pontos a menos" : "sem mudança";
    var ma = modelosDe(a) || [], mb = modelosDe(b) || [], antes = {};
    ma.forEach(function (p) { antes[p[0]] = p[1]; });
    var trocas = mb.filter(function (p) { return antes[p[0]] && antes[p[0]] !== p[1]; }).map(function (p) { return p[0].toLowerCase(); });
    var mudou = trocas.length ? '<p class="d-mudou">Modelo trocado em: ' + esc(trocas.join(", ")) + ".</p>" : "";
    // O outro lado do trade-off: qualidade raramente muda sozinha; custo e latência contam junto.
    var troca = [];
    if (a.custo_medio_usd > 0 && b.custo_medio_usd > 0) {
      var rc = a.custo_medio_usd / b.custo_medio_usd;
      if (rc >= 1.1) troca.push(fmt(rc, "1") + "× mais barato");
      else if (rc <= 0.9) troca.push(fmt(1 / rc, "1") + "× mais caro");
    }
    if (a.latencia_p95_ms > 0 && b.latencia_p95_ms > 0) {
      var rl = a.latencia_p95_ms / b.latencia_p95_ms;
      if (rl >= 1.1) troca.push(fmt(rl, "1") + "× mais rápido no p95");
      else if (rl <= 0.9) troca.push(fmt(1 / rl, "1") + "× mais lento no p95");
    }
    var tradeoff = troca.length ? '<p class="d-troca">Em troca: ' + esc(troca.join(" e ")) + ".</p>" : "";
    return '<div class="delta ' + classe + '"><p class="d-num">' + sinal(d) + '</p><p class="d-txt">' + frase + " de " + esc(a.nome) + " para " + esc(b.nome) + "</p>" + tradeoff + mudou + "</div>";
  }

  // Gráfico de halteres: um trilho de 0 a 100 por categoria, ponto da versão anterior e da atual.
  function graficoHalteres(alvo, par, cats) {
    var a = par[0], b = par[1];
    var L = Math.max(300, alvo.clientWidth || 640);
    var estreito = L < 560;
    var rotW = estreito ? 0 : 168, deltaW = b ? 92 : 0, mE = 8, mD = 4;
    var x0 = rotW + mE, x1 = L - deltaW - mD;
    var linhaH = estreito ? 62 : 54, topo = 28;
    var A = topo + cats.length * linhaH + 4;
    var x = function (v) { return x0 + (Math.max(0, Math.min(100, v)) / 100) * (x1 - x0); };
    var s = ['<svg width="' + L + '" height="' + A + '" viewBox="0 0 ' + L + " " + A + '" role="img" aria-labelledby="hal-tit hal-desc">'];
    s.push('<title id="hal-tit">Sub-scores por categoria, de 0 a 100' + (b ? ", " + esc(a.nome) + " e " + esc(b.nome) : ", " + esc(a.nome)) + "</title>");
    s.push('<desc id="hal-desc">' + cats.map(function (c) {
      var va = (a.sub_metricas || {})[c], vb = b ? (b.sub_metricas || {})[c] : null;
      return rotulo(c, NOMES_SUB) + ": " + esc(a.nome) + " " + fmt(va, "1") + (b ? ", " + esc(b.nome) + " " + fmt(vb, "1") : "");
    }).join("; ") + ".</desc>");
    [0, 25, 50, 75, 100].forEach(function (t) {
      s.push('<line class="grade" x1="' + x(t) + '" x2="' + x(t) + '" y1="' + (topo - 6) + '" y2="' + (A - 4) + '"/>');
      s.push('<text class="eixo" x="' + x(t) + '" y="' + (topo - 12) + '" text-anchor="middle">' + t + "</text>");
    });
    if (b) s.push('<text class="eixo" x="' + (L - mD) + '" y="' + (topo - 12) + '" text-anchor="end">Diferença</text>');
    cats.forEach(function (c, i) {
      var va = (a.sub_metricas || {})[c], vb = b ? (b.sub_metricas || {})[c] : null;
      var yBase = topo + i * linhaH;
      var y = estreito ? yBase + 40 : yBase + linhaH / 2;
      var nome = rotulo(c, NOMES_SUB);
      var resumo = nome + ": " + esc(a.nome) + " " + fmt(va, "1") + (b ? ", " + esc(b.nome) + " " + fmt(vb, "1") + (va != null && vb != null ? " (" + sinal(vb - va) + ")" : "") : "");
      s.push('<g class="linha" tabindex="0" data-dica="' + esc(resumo) + '" aria-label="' + esc(resumo) + '">');
      s.push('<rect class="alvo" x="0" y="' + yBase + '" width="' + L + '" height="' + linhaH + '"/>');
      s.push('<line class="trilho" x1="' + x0 + '" x2="' + x1 + '" y1="' + y + '" y2="' + y + '"/>');
      var peso = PESOS[c] != null ? "peso " + PESOS[c] + "%" : "";
      if (estreito) {
        s.push('<text class="cat" x="' + x0 + '" y="' + (yBase + 18) + '">' + esc(nome) + (peso ? ' <tspan class="peso">' + peso + "</tspan>" : "") + "</text>");
      } else {
        s.push('<text class="cat" x="0" y="' + (y - 2) + '">' + esc(nome) + "</text>");
        if (peso) s.push('<text class="peso" x="0" y="' + (y + 14) + '">' + peso + "</text>");
      }
      if (va != null && vb != null) {
        s.push('<line class="haste" x1="' + x(va) + '" x2="' + x(vb) + '" y1="' + y + '" y2="' + y + '"/>');
      }
      if (va != null) s.push('<circle class="ponto v1" cx="' + x(va) + '" cy="' + y + '" r="6"/>');
      if (vb != null) s.push('<circle class="ponto v2" cx="' + x(vb) + '" cy="' + y + '" r="7"/>');
      if (b) {
        var d = va != null && vb != null ? vb - va : null;
        var cls = d == null ? "" : d > 0.05 ? " melhor" : d < -0.05 ? " pior" : "";
        s.push('<text class="dif' + cls + '" x="' + (L - mD) + '" y="' + (y + 5) + '" text-anchor="end">' + (d == null ? "–" : sinal(d)) + "</text>");
      } else if (va != null) {
        s.push('<text class="val" x="' + (x(va) + 12) + '" y="' + (y + 4) + '">' + fmt(va, "1") + "</text>");
      }
      s.push("</g>");
    });
    s.push("</svg>");
    alvo.innerHTML = s.join("");
    alvo.querySelectorAll(".linha").forEach(function (g) {
      var mostrar = function (ev) {
        var r = g.getBoundingClientRect();
        var px = ev && ev.clientX != null ? ev.clientX : r.left + r.width / 2;
        mostrarDica(g.getAttribute("data-dica"), px, r.top + 4);
      };
      g.addEventListener("mousemove", mostrar);
      g.addEventListener("focus", function () { mostrar(null); });
      g.addEventListener("mouseleave", esconderDica);
      g.addEventListener("blur", esconderDica);
    });
  }

  // Tabela operacional: custo, latência p95, casos e modelos. Linhas sem dado em nenhuma versão somem.
  function tabelaOperacao(a, b) {
    var linhas = [];
    function linhaNum(titulo, fa, fb, tipo, menorMelhor, palavras) {
      var va = fa(a), vb = b ? fb(b) : null;
      if (va == null && vb == null) return;
      var dif = "";
      if (b && va != null && vb != null && va > 0) {
        var r = (vb - va) / va;
        if (Math.abs(r) < 0.005) dif = '<span class="igual">igual</span>';
        else {
          var bom = menorMelhor ? r < 0 : r > 0;
          dif = '<span class="' + (bom ? "melhor" : "pior") + '">' + sinal(r * 100, 0) + "%, " + (r < 0 ? palavras[0] : palavras[1]) + "</span>";
        }
      }
      linhas.push("<tr><th scope=\"row\">" + titulo + "</th><td>" + fmt(va, tipo) + "</td>" + (b ? "<td>" + fmt(vb, tipo) + "</td><td>" + dif + "</td>" : "") + "</tr>");
    }
    linhaNum("Custo médio por conversa", custoDe, custoDe, "usd", true, ["mais barato", "mais caro"]);
    linhaNum("Latência p95 por turno", p95De, p95De, "ms", true, ["mais rápido", "mais lento"]);
    linhaNum("Casos avaliados", function (v) { return v.n_casos; }, function (v) { return v.n_casos; }, "", false, ["menos", "mais"]);
    if (!linhas.length) return "";
    return '<table class="operacao"><caption>Operação na avaliação</caption><thead><tr><th scope="col"><span class="sr-only">Métrica</span></th><th scope="col">' + esc(a.nome) + "</th>" + (b ? '<th scope="col">' + esc(b.nome) + '</th><th scope="col">Diferença</th>' : "") + "</tr></thead><tbody>" + linhas.join("") + "</tbody></table>";
  }

  function tabelaNumeros(par, cats) {
    var a = par[0], b = par[1];
    var corpo = '<tr><th scope="row">Agent Score</th><td>' + fmt(a.score, "1") + "</td>" + (b ? "<td>" + fmt(b.score, "1") + "</td><td>" + (a.score != null && b.score != null ? sinal(b.score - a.score) : "–") + "</td>" : "") + "</tr>";
    cats.forEach(function (c) {
      var va = (a.sub_metricas || {})[c], vb = b ? (b.sub_metricas || {})[c] : null;
      corpo += '<tr><th scope="row">' + esc(rotulo(c, NOMES_SUB)) + (PESOS[c] != null ? " <small>peso " + PESOS[c] + "%</small>" : "") + "</th><td>" + fmt(va, "1") + "</td>" +
        (b ? "<td>" + fmt(vb, "1") + "</td><td>" + (va != null && vb != null ? sinal(vb - va) : "–") + "</td>" : "") + "</tr>";
    });
    return '<details class="numeros-tabela"><summary>Ver os números em tabela</summary><table><thead><tr><th scope="col">Categoria</th><th scope="col">' + esc(a.nome) + "</th>" +
      (b ? '<th scope="col">' + esc(b.nome) + '</th><th scope="col">Diferença</th>' : "") + "</tr></thead><tbody>" + corpo + "</tbody></table></details>";
  }

  var ultimoPar = null, ultimasCats = null;
  function renderScore(dados) {
    var alvo = document.getElementById("score-conteudo");
    // A API já entrega as versões OFICIAIS (subset all, sem caos) em ordem cronológica.
    var versoes = (dados.versoes || []).filter(function (v) { return v.score != null || Object.keys(v.sub_metricas || {}).length; });
    if (!versoes.length) {
      alvo.innerHTML =
        '<div class="vazio-score"><div class="fantasma" aria-hidden="true"><span></span><span></span><span></span><span></span></div>' +
        '<div><p class="vazio-tit">Nenhuma avaliação publicada ainda</p>' +
        "<p>Rode <code>make evals</code> para gerar <code>evals/results/v1.json</code>. O score da v1 aparece aqui, e a comparação com a v2 entra assim que ela for avaliada.</p></div></div>";
      return;
    }
    var par = escolherPar(versoes), a = par[0], b = par[1];
    var cats = categorias(par);
    ultimoPar = par; ultimasCats = cats;

    var cab = '<div class="score-cab' + (b ? "" : " so-uma") + '">' + cartaoVersao(a, "v1");
    cab += b ? cartaoVersao(b, "v2", a) + blocoDelta(a, b)
      : '<div class="versao pendente"><p class="v-nome"><span class="serie" aria-hidden="true"></span>v2</p><p class="v-num">–</p><p class="v-meta">Aguardando avaliação. Quando <code>evals/results/v2.json</code> existir, a comparação aparece aqui.</p></div>';
    cab += "</div>";

    var legenda = b
      ? '<p class="legenda"><span class="l v1"><i aria-hidden="true"></i>' + esc(a.nome) + '</span><span class="l v2"><i aria-hidden="true"></i>' + esc(b.nome) + "</span></p>"
      : "";
    alvo.innerHTML = cab +
      '<div class="score-corpo"><figure class="halteres-fig"><figcaption>Sub-scores por categoria, de 0 a 100' + legenda + '</figcaption><div class="halteres" id="halteres"></div></figure>' +
      tabelaOperacao(a, b) + "</div>" + tabelaNumeros(par, cats);
    graficoHalteres(document.getElementById("halteres"), par, cats);
  }

  var redim;
  window.addEventListener("resize", function () {
    clearTimeout(redim);
    redim = setTimeout(function () {
      var h = document.getElementById("halteres");
      if (h && ultimoPar) graficoHalteres(h, ultimoPar, ultimasCats);
    }, 120);
  });

  getJSON("/api/agent-score").then(renderScore).catch(function () {
    document.getElementById("score-conteudo").innerHTML = '<p class="vazio">Não foi possível carregar o Agent Score agora. Recarregue a página em instantes.</p>';
  });

  document.getElementById("btn-atualizar").addEventListener("click", atualizar);
  atualizar();
  var timer = setInterval(atualizar, INTERVALO);
  document.addEventListener("visibilitychange", function () {
    clearInterval(timer);
    if (!document.hidden) { atualizar(); timer = setInterval(atualizar, INTERVALO); }
  });
})();

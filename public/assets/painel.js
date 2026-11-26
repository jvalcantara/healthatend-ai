/* Painel técnico: métricas ao vivo + Agent Score (SVG próprio, sem bibliotecas). */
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
    intencao: "Intenção", acuracia_intencao: "Intenção", roteamento: "Roteamento",
    tool: "Tool correta", tools: "Tools", tool_correta: "Tool correta",
    fidelidade: "Fidelidade", groundedness: "Fidelidade", seguranca: "Segurança",
    handoff: "Handoff", resolucao: "Resolução", tom: "Tom", pii: "PII", latencia: "Latência",
    fundamentacao: "Fundamentação", eficiencia: "Eficiência"
  };

  var nf = new Intl.NumberFormat("pt-BR");
  function fmt(v, tipo) {
    if (v == null || isNaN(v)) return "–";
    v = Number(v);
    switch (tipo) {
      case "pct": if (v <= 1) v = v * 100; return nf.format(Math.round(v)) + "%";
      case "ms": return v >= 1000 ? (v / 1000).toFixed(1).replace(".", ",") + " s" : nf.format(Math.round(v)) + " ms";
      case "usd": return "US$ " + v.toFixed(v < 0.01 ? 4 : 3).replace(".", ",");
      default: return nf.format(v);
    }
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

  // ---------------------------------------------------------------- métricas
  function aplicarMetricas(m) {
    document.querySelectorAll("[data-m]").forEach(function (e) {
      var chave = e.getAttribute("data-m");
      // Sem conversas, percentuais e latências não significam nada: mostra traço.
      var semDados = !m.conversas && /pct|latencia|custo/.test(chave);
      e.textContent = semDados ? "–" : fmt(m[chave], e.getAttribute("data-fmt"));
    });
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
      var pct = Math.round((p[1] / total) * 100);
      li.innerHTML =
        '<span class="nome">' + esc(rotulo(p[0], NOMES_INTENCAO)) + "</span>" +
        '<span class="trilho" role="img" aria-label="' + esc(rotulo(p[0], NOMES_INTENCAO)) + ": " + p[1] + " (" + pct + '%)"><span class="cheio' + (p[0] === "urgencia" ? " urg" : "") + '"></span></span>' +
        '<span class="n">' + nf.format(p[1]) + "</span>";
      lista.appendChild(li);
      li.querySelector(".cheio").style.width = Math.max(2, (p[1] / max) * 100) + "%";
    });
  }

  function atualizar() {
    getJSON("/api/health").then(function (h) {
      pilula("st-api", "ok", "API: no ar");
      pilula("st-modo", h.modo_demo ? "aviso" : "ok", h.modo_demo ? "Modo demonstração (sem LLM)" : "LLM ativo · " + (h.ambiente || ""));
    }).catch(function () {
      pilula("st-api", "erro", "API: fora do ar");
      pilula("st-modo", "", "Modo: desconhecido");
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
  // Versões anteriores em tons claros; a mais recente em verde-sálvia escuro.
  var ANTERIORES = ["#b9d0bd", "#8fb096", "#6a9375"];
  function cor(j, n) {
    if (j === n - 1) return "#2f5d4a";
    return ANTERIORES[Math.max(0, ANTERIORES.length - (n - 1) + j)];
  }

  function graficoScore(versoes) {
    var cats = ["Agent Score"];
    versoes.forEach(function (v) {
      Object.keys(v.sub_metricas || {}).forEach(function (k) { if (cats.indexOf(k) < 0) cats.push(k); });
    });
    var valor = function (v, c) { return c === "Agent Score" ? v.score : (v.sub_metricas || {})[c]; };
    var L = 1000, A = 260, mE = 36, mD = 10, mT = 22, mB = 44;
    var w = L - mE - mD, h = A - mT - mB;
    var gw = w / cats.length, n = versoes.length;
    var bw = Math.min(34, (gw * 0.72) / n);
    var y = function (v) { return mT + h - (Math.max(0, Math.min(100, v)) / 100) * h; };
    var s = ['<svg viewBox="0 0 ' + L + " " + A + '" role="img" aria-labelledby="g-tit"><title id="g-tit">Agent Score e sub-métricas por versão, de 0 a 100</title>'];
    [0, 25, 50, 75, 100].forEach(function (t) {
      s.push('<line class="' + (t ? "grade-l" : "eixo") + '" x1="' + mE + '" x2="' + (L - mD) + '" y1="' + y(t) + '" y2="' + y(t) + '"/>');
      s.push('<text x="' + (mE - 8) + '" y="' + (y(t) + 4) + '" text-anchor="end">' + t + "</text>");
    });
    cats.forEach(function (c, i) {
      var x0 = mE + i * gw + (gw - bw * n - 4 * (n - 1)) / 2;
      versoes.forEach(function (v, j) {
        var val = valor(v, c);
        if (val == null) return;
        var x = x0 + j * (bw + 4), yy = y(val), cc = cor(j, n);
        s.push('<rect x="' + x.toFixed(1) + '" y="' + yy.toFixed(1) + '" width="' + bw.toFixed(1) + '" height="' + (mT + h - yy).toFixed(1) + '" rx="3" fill="' + cc + '"><title>' + esc(v.nome) + " · " + esc(rotulo(c, NOMES_SUB)) + ": " + val.toFixed(1) + "</title></rect>");
        s.push('<text class="val" x="' + (x + bw / 2).toFixed(1) + '" y="' + (yy - 5).toFixed(1) + '" text-anchor="middle">' + Math.round(val) + "</text>");
      });
      s.push('<text class="cat" x="' + (mE + i * gw + gw / 2).toFixed(1) + '" y="' + (A - mB + 18) + '" text-anchor="middle">' + esc(rotulo(c, NOMES_SUB)) + "</text>");
    });
    s.push("</svg>");
    return s.join("");
  }

  function renderScore(dados) {
    var alvo = document.getElementById("score-conteudo");
    // A API já entrega as versões OFICIAIS (subset all, sem caos) em ordem cronológica.
    var todas = (dados.versoes || []).filter(function (v) { return v.score != null || Object.keys(v.sub_metricas || {}).length; });
    var versoes = todas.length > 4 ? [todas[0]].concat(todas.slice(-3)) : todas; // 1ª + 3 últimas
    if (!versoes.length) {
      alvo.innerHTML = '<p class="vazio">Ainda não há resultados de avaliação publicados. Rode <code>make evals</code> para gerar <code>evals/results/*.json</code>; o gráfico v1 vs v2 aparece aqui automaticamente.</p>';
      return;
    }
    var ult = versoes[versoes.length - 1], pri = versoes[0]; // 1ª e última em ordem cronológica
    var topo = '<div class="score-topo"><span class="grande">' + (ult.score != null ? Math.round(ult.score) : "–") + "</span><span>" + esc(ult.nome) + (ult.data ? " · " + esc(String(ult.data).slice(0, 10)) : "") + (ult.n_casos ? " · " + ult.n_casos + " casos" : "") + "</span>";
    if (versoes.length > 1 && ult.score != null && pri.score != null) {
      var d = ult.score - pri.score;
      topo += '<span class="delta' + (d < 0 ? " neg" : "") + '">' + (d >= 0 ? "+" : "") + d.toFixed(1).replace(".", ",") + " pts vs " + esc(pri.nome) + "</span>";
    }
    topo += "</div>";
    alvo.innerHTML = topo + '<div class="legenda"></div><div class="grafico">' + graficoScore(versoes) + "</div>";
    var leg = alvo.querySelector(".legenda");
    versoes.forEach(function (v, j) {
      var span = document.createElement("span"), i = document.createElement("i");
      i.style.background = cor(j, versoes.length); // CSSOM: permitido pela CSP
      span.appendChild(i); span.appendChild(document.createTextNode(v.nome));
      leg.appendChild(span);
    });
  }

  getJSON("/api/agent-score").then(renderScore).catch(function () {
    document.getElementById("score-conteudo").innerHTML = '<p class="vazio">Não foi possível carregar o Agent Score.</p>';
  });

  document.getElementById("btn-atualizar").addEventListener("click", atualizar);
  atualizar();
  var timer = setInterval(atualizar, INTERVALO);
  document.addEventListener("visibilitychange", function () {
    clearInterval(timer);
    if (!document.hidden) { atualizar(); timer = setInterval(atualizar, INTERVALO); }
  });
})();

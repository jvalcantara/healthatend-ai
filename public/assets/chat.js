/* Chat flutuante da Serena (HTML/CSS/JS puro, sem dependências). */
(function () {
  "use strict";

  var CHAVE_ID = "serena.conversa_id";
  var CHAVE_HIST = "serena.historico";
  var MAX_HIST = 60;

  // ---------- armazenamento tolerante (modo privado, cookies bloqueados etc.)
  var armazem = {
    ler: function (k) { try { return window.sessionStorage.getItem(k); } catch (e) { return null; } },
    gravar: function (k, v) { try { window.sessionStorage.setItem(k, v); } catch (e) { /* ignora */ } },
    remover: function (k) { try { window.sessionStorage.removeItem(k); } catch (e) { /* ignora */ } }
  };

  var $ = function (sel) { return document.querySelector(sel); };
  var lancador = $("#serena-lancador");
  var janela = $("#serena-janela");
  var msgs = $("#serena-msgs");
  var form = $("#serena-form");
  var campo = $("#serena-texto");
  var botaoEnviar = $("#serena-enviar");
  var sugestoes = $("#serena-sugestoes");
  if (!lancador || !janela) return;

  var conversaId = armazem.ler(CHAVE_ID);
  var historico = [];
  try { historico = JSON.parse(armazem.ler(CHAVE_HIST) || "[]") || []; } catch (e) { historico = []; }
  var enviando = false;
  var bloqueado = false;

  // ---------- markdown leve e seguro (escapa tudo antes de formatar)
  function escapar(s) {
    return String(s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function inline(s) {
    return s
      .replace(/`([^`]+)`/g, "<code>$1</code>")
      .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
      .replace(/(^|[\s(])\*([^*\s][^*]*)\*/g, "$1<em>$2</em>")
      .replace(/\[([^\]]+)\]\(([^\s)]*)\)/g, function (todo, rotulo, alvo) {
        // Só links internos ("/..." mas não "//host") e telefones de emergência (192, 188).
        // Qualquer outro destino (http, javascript:, //host...) fica como texto puro.
        if (/^\/(?!\/)[A-Za-z0-9\-._~\/#?=%]*$/.test(alvo) || /^tel:(192|188)$/.test(alvo)) {
          return '<a href="' + alvo + '">' + rotulo + "</a>";
        }
        return todo;
      });
  }
  function markdown(texto) {
    var linhas = escapar(texto).split(/\r?\n/);
    var html = [], lista = null, paragrafo = [];
    function fecharP() { if (paragrafo.length) { html.push("<p>" + inline(paragrafo.join("<br>")) + "</p>"); paragrafo = []; } }
    function fecharL() { if (lista) { html.push("</" + lista + ">"); lista = null; } }
    linhas.forEach(function (l) {
      var ul = l.match(/^\s*[-*•]\s+(.*)$/), ol = l.match(/^\s*\d+[.)]\s+(.*)$/);
      if (ul || ol) {
        fecharP();
        var tipo = ul ? "ul" : "ol";
        if (lista !== tipo) { fecharL(); html.push("<" + tipo + ">"); lista = tipo; }
        html.push("<li>" + inline((ul || ol)[1]) + "</li>");
      } else if (!l.trim()) {
        fecharP(); fecharL();
      } else {
        fecharL(); paragrafo.push(l.replace(/^#{1,4}\s+/, ""));
      }
    });
    fecharP(); fecharL();
    return html.join("");
  }

  function nomeFonte(f) {
    var s = String(f);
    if (s.indexOf("#") >= 0) s = s.split("#")[1] || s;
    if (!/\s/.test(s)) s = s.replace(/^(\d+(?:\.\d+)?)-/, "$1. ").replace(/-/g, " ");
    return s.charAt(0).toUpperCase() + s.slice(1);
  }

  // ---------- renderização
  function el(tag, cls, html) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (html != null) e.innerHTML = html;
    return e;
  }
  function rolar() { msgs.scrollTop = msgs.scrollHeight; }

  function renderizar(item) {
    var no;
    if (item.tipo === "usuario") {
      no = el("div", "msg usuario"); no.textContent = item.texto;
    } else if (item.tipo === "serena") {
      no = el("div", "msg serena", markdown(item.texto));
      if (item.fontes && item.fontes.length) {
        var f = el("div", "fontes", "<span>Fontes do manual:</span>");
        item.fontes.slice(0, 4).forEach(function (x) {
          var s = el("span", "f"); s.textContent = nomeFonte(x); s.title = String(x); f.appendChild(s);
        });
        no.appendChild(f);
      }
      if (item.meta) { var m = el("span", "meta"); m.textContent = item.meta; no.appendChild(m); }
    } else if (item.tipo === "handoff") {
      // Texto FIXO por prioridade: o motivo interno do ticket nunca chega ao navegador.
      var alta = item.prioridade === "alta";
      no = el("div", "handoff" + (alta ? " alta" : ""));
      no.setAttribute("role", "status");
      no.innerHTML =
        '<strong><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><circle cx="9" cy="8" r="4"/><path d="M2 21a7 7 0 0 1 14 0M19 8v6M16 11h6"/></svg>' +
        (alta ? "Prioridade máxima: um atendente vai falar com você agora" : "Um atendente vai continuar daqui") +
        '<span class="prio">Prioridade ' + (alta ? "alta" : "normal") + "</span></strong>" +
        "<p>Sua conversa foi encaminhada com um resumo, você não precisa repetir nada." +
        (item.ticket ? " <small>(protocolo " + escapar(item.ticket) + ")</small>" : "") + "</p>";
    } else if (item.tipo === "limite") {
      no = el("div", "limite");
      no.setAttribute("role", "status");
      no.innerHTML = "<strong>A demo atingiu o limite de hoje</strong>" + markdown(item.texto) +
        '<p><a href="/painel">Ver o painel técnico com as métricas</a></p>';
      var video = (window.HEALTHATEND_LINKS || {}).video;
      if (video && /^https:\/\//.test(video)) {
        var pv = el("p"), av = el("a"); av.href = video; av.rel = "noopener"; av.textContent = "Ver o vídeo da demonstração";
        pv.appendChild(av); no.appendChild(pv);
      }
    } else {
      no = el("div", "msg sistema"); no.textContent = item.texto;
    }
    msgs.appendChild(no);
    rolar();
  }

  function adicionar(item, salvar) {
    renderizar(item);
    if (salvar === false) return;
    historico.push(item);
    if (historico.length > MAX_HIST) historico = historico.slice(-MAX_HIST);
    armazem.gravar(CHAVE_HIST, JSON.stringify(historico));
  }

  function boasVindas() {
    renderizar({
      tipo: "serena",
      texto: "Olá! Eu sou a **Serena**, assistente virtual com inteligência artificial da HealthAtend.AI.\n\nPosso **marcar, remarcar ou cancelar consultas** e tirar **dúvidas sobre o seu plano**. Como posso ajudar?"
    });
  }

  var indicador = null;
  function mostrarDigitando(sim) {
    if (sim && !indicador) {
      indicador = el("div", "digitando", "<i></i><i></i><i></i>");
      indicador.setAttribute("role", "status");
      indicador.setAttribute("aria-label", "Serena está digitando…");
      msgs.appendChild(indicador); rolar();
    } else if (!sim && indicador) {
      indicador.remove(); indicador = null;
    }
  }

  function travar(sim) {
    enviando = sim;
    botaoEnviar.disabled = sim || bloqueado;
    campo.setAttribute("aria-busy", sim ? "true" : "false");
  }

  // ---------- envio
  function enviar(texto) {
    texto = (texto || "").trim();
    if (!texto || enviando || bloqueado) return;
    if (texto.length > 1000) texto = texto.slice(0, 1000);
    adicionar({ tipo: "usuario", texto: texto });
    sugestoes.hidden = true;
    campo.value = ""; autoAltura();
    travar(true);
    mostrarDigitando(true);

    var corpo = { mensagem: texto };
    if (conversaId) corpo.conversa_id = conversaId;

    fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(corpo)
    })
      .then(function (r) {
        return r.json().catch(function () { return {}; }).then(function (d) { return { status: r.status, dados: d }; });
      })
      .then(function (res) {
        mostrarDigitando(false);
        var d = res.dados || {};
        if (d.conversa_id) { conversaId = d.conversa_id; armazem.gravar(CHAVE_ID, conversaId); }

        if (res.status === 429 || d.limite_atingido) {
          bloqueado = true;
          campo.disabled = true;
          campo.placeholder = "Limite de mensagens atingido por hoje";
          adicionar({ tipo: "limite", texto: d.texto || "Volte amanhã para continuar testando." });
          return;
        }
        if (res.status === 422) {
          adicionar({ tipo: "sistema", texto: "Não consegui enviar essa mensagem. Ela pode estar vazia ou longa demais (máx. 1000 caracteres)." });
          return;
        }
        if (!d.texto) {
          adicionar({ tipo: "sistema", texto: "A Serena não respondeu agora. Tente de novo em instantes." });
          return;
        }
        var meta = [];
        if (d.modo_demo) meta.push("modo demonstração");
        else if (d.agente) meta.push("agente: " + d.agente);
        if (d.latencia_ms) meta.push((d.latencia_ms / 1000).toFixed(1).replace(".", ",") + " s");
        adicionar({ tipo: "serena", texto: d.texto, fontes: d.fontes || [], meta: meta.join(", ") });
        if (d.handoff) {
          adicionar({ tipo: "handoff", prioridade: d.handoff.prioridade, ticket: d.handoff.id });
        }
      })
      .catch(function () {
        mostrarDigitando(false);
        adicionar({ tipo: "sistema", texto: "Sem conexão com o servidor. Verifique sua internet e tente de novo." });
      })
      .then(function () { travar(false); if (!bloqueado) campo.focus(); });
  }

  // ---------- abrir / fechar
  var montado = false;
  function abrir() {
    janela.hidden = false;
    lancador.setAttribute("aria-expanded", "true");
    if (!montado) {
      montado = true;
      boasVindas();
      historico.forEach(function (i) { renderizar(i); });
      if (historico.some(function (i) { return i.tipo === "usuario"; })) sugestoes.hidden = true;
    }
    rolar();
    setTimeout(function () { campo.focus(); }, 30);
  }
  function fechar() {
    janela.hidden = true;
    lancador.setAttribute("aria-expanded", "false");
    lancador.focus();
  }
  function novaConversa() {
    conversaId = null; historico = [];
    armazem.remover(CHAVE_ID); armazem.remover(CHAVE_HIST);
    msgs.innerHTML = ""; sugestoes.hidden = false;
    if (!bloqueado) { campo.disabled = false; }
    boasVindas(); campo.focus();
  }

  function autoAltura() {
    campo.style.height = "auto";
    campo.style.height = Math.min(campo.scrollHeight, 120) + "px";
  }

  lancador.addEventListener("click", abrir);
  $("#serena-fechar").addEventListener("click", fechar);
  $("#serena-nova").addEventListener("click", novaConversa);
  document.querySelectorAll("[data-abrir-chat]").forEach(function (b) {
    b.addEventListener("click", function (ev) { ev.preventDefault(); abrir(); });
  });
  janela.addEventListener("keydown", function (ev) { if (ev.key === "Escape") fechar(); });
  form.addEventListener("submit", function (ev) { ev.preventDefault(); enviar(campo.value); });
  campo.addEventListener("keydown", function (ev) {
    if (ev.key === "Enter" && !ev.shiftKey && !ev.isComposing) { ev.preventDefault(); enviar(campo.value); }
  });
  campo.addEventListener("input", autoAltura);
  sugestoes.querySelectorAll("button").forEach(function (b) {
    b.addEventListener("click", function () { enviar(b.textContent); });
  });
  if (location.hash === "#chat") abrir();

  // ---------- extras da landing: menu móvel e borda do topo ao rolar
  var menuBtn = $(".menu-btn"), nav = $("#nav"), topo = $("#topo");
  if (menuBtn && nav) {
    menuBtn.addEventListener("click", function () {
      var aberto = nav.classList.toggle("aberto");
      menuBtn.setAttribute("aria-expanded", aberto ? "true" : "false");
    });
    nav.querySelectorAll("a").forEach(function (a) {
      a.addEventListener("click", function () { nav.classList.remove("aberto"); menuBtn.setAttribute("aria-expanded", "false"); });
    });
  }
  if (topo) {
    var aoRolar = function () { topo.classList.toggle("rolado", window.scrollY > 8); };
    window.addEventListener("scroll", aoRolar, { passive: true }); aoRolar();
  }
})();

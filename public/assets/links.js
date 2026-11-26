/* TROCAR: link do GitHub e do vídeo da demo. ÚNICO ponto de configuração dos links externos
   (index.html e painel.html leem daqui). Vazio = o link fica escondido (nada de link quebrado). */
window.HEALTHATEND_LINKS = {
  repo: "",  // ex.: "https://github.com/<usuario>/atende-saude"
  video: ""  // ex.: "https://www.youtube.com/watch?v=<id>" (aparece também no card de limite do chat)
};

(function () {
  "use strict";
  function aplicar() {
    var cfg = window.HEALTHATEND_LINKS || {};
    document.querySelectorAll("a[data-link]").forEach(function (a) {
      var url = cfg[a.getAttribute("data-link")];
      if (url && /^https:\/\//.test(url)) {
        a.href = url;
        a.hidden = false;
        var li = a.closest("li[hidden]");
        if (li) li.hidden = false;
      }
    });
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", aplicar);
  else aplicar();
})();

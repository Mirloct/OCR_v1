// Vigilante: si app.js se corta al cargar (botones sin conectar) lo dice en pantalla y lo deja en el registro, sin importar cuántos archivos haya.
(function () {
  const T = document.querySelector("meta[name=token]").content;
  function avisar(msg, donde) {
    const b = document.getElementById("fallo");
    b.hidden = false; b.textContent = "⚠ La página no cargó completa (" + msg + "). Pulsa Ctrl+F5; si sigue igual, revisa «5 · Diagnóstico» o el archivo data/logs/app.log. Los botones pueden no responder.";
    try { fetch("/api/error_pagina", {method: "POST", headers: {"X-Token": T}, body: JSON.stringify({mensaje: msg, donde: donde || "", agente: navigator.userAgent})}); } catch (e) {}
  }
  window.addEventListener("error", e => { if (!window.__listo) avisar(e.message, (e.filename || "").split("/").pop() + ":" + e.lineno); });
  setTimeout(() => { if (!window.__listo && document.getElementById("fallo").hidden) avisar("no terminó de iniciar", ""); }, 6000);
})();

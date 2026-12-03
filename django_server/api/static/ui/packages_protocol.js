(function () {
  "use strict";

  var root = document.getElementById("pkgProtocol");
  if (!root) return;

  var protocolInputs = Array.prototype.slice.call(
    root.querySelectorAll(
      "input[data-protocol-field], select[data-protocol-field], textarea[data-protocol-field]",
    ),
  );

  function dataInputFor(fieldId) {
    return document.querySelector(
      '#pkgForm input[data-field="' + fieldId + '"], #pkgForm select[data-field="' + fieldId + '"], #pkgForm textarea[data-field="' + fieldId + '"]',
    );
  }

  function displayValue(el) {
    if (!el) return "";
    if (el.tagName === "SELECT") {
      var opt = el.options[el.selectedIndex];
      if (opt && opt.value) return opt.textContent || opt.value;
      return "";
    }
    return el.value || "";
  }

  function setPreview(fieldId, value, label) {
    var nodes = root.querySelectorAll('[data-preview-for="' + fieldId + '"]');
    var text = label && String(label).trim() !== ""
      ? String(label)
      : (value && String(value).trim() !== "" ? String(value) : "—");
    nodes.forEach(function (n) { n.textContent = text; });
  }

  function syncToData(input) {
    var fid = input.getAttribute("data-sync-field");
    if (!fid) return;
    var target = dataInputFor(fid);
    if (!target) return;
    if (target.value !== input.value) {
      target.value = input.value;
      target.dispatchEvent(new Event("input", { bubbles: true }));
    }
  }

  function syncFromData(input) {
    var fid = input.getAttribute("data-sync-field");
    if (!fid) return;
    var source = dataInputFor(fid);
    if (!source) return;
    // Если в протоколе пусто, а в данных есть значение — подтянуть
    if ((!input.value || !String(input.value).trim()) && source.value) {
      input.value = source.value;
      setPreview(fid, source.value);
    }
  }

  function autosize(el) {
    if (!el || el.tagName !== "TEXTAREA") return;
    if (el.classList.contains("pkg-protocol__input--desc")) return;
    el.style.height = "auto";
    el.style.height = Math.max(el.scrollHeight, 38) + "px";
  }

  protocolInputs.forEach(function (input) {
    syncFromData(input);
    autosize(input);
    setPreview(
      input.getAttribute("data-protocol-field"),
      input.value,
      displayValue(input),
    );
    function onChange() {
      setPreview(
        input.getAttribute("data-protocol-field"),
        input.value,
        displayValue(input),
      );
      syncToData(input);
      autosize(input);
    }
    input.addEventListener("input", onChange);
    input.addEventListener("change", onChange);
  });

  // Обратная синхронизация: правки на вкладке «Данные»
  document.querySelectorAll("#pkgForm input[data-field], #pkgForm select[data-field], #pkgForm textarea[data-field]").forEach(function (di) {
    function onDataChange() {
      var fid = di.getAttribute("data-field");
      var pi = root.querySelector(
        'input[data-protocol-field="' + fid + '"], select[data-protocol-field="' + fid + '"], textarea[data-protocol-field="' + fid + '"]',
      );
      if (!pi) return;
      if (pi.value !== di.value) {
        pi.value = di.value;
        setPreview(fid, di.value, displayValue(pi));
        autosize(pi);
      }
    }
    di.addEventListener("input", onDataChange);
    di.addEventListener("change", onDataChange);
  });

  var fillBtn = document.getElementById("pkgProtocolFillInference");
  if (fillBtn) {
    fillBtn.addEventListener("click", function () {
      var filled = 0;
      protocolInputs.forEach(function (input) {
        var cur = (input.value || "").trim();
        var inf = (input.getAttribute("data-inference") || "").trim();
        if (cur || !inf) return;
        input.value = inf;
        setPreview(input.getAttribute("data-protocol-field"), inf);
        syncToData(input);
        autosize(input);
        filled++;
      });
      fillBtn.classList.add("btn-outline-success");
      var prev = fillBtn.innerHTML;
      fillBtn.innerHTML =
        '<i class="bi bi-check2 me-1"></i>' +
        (filled ? "Заполнено: " + filled : "Нечего заполнять");
      setTimeout(function () {
        fillBtn.innerHTML = prev;
        fillBtn.classList.remove("btn-outline-success");
      }, 1600);
    });
  }

  // Протокол-only поля тоже должны включать Save
  protocolInputs.forEach(function (input) {
    input.addEventListener("input", function () {
      var wsEl = document.getElementById("pkgWorkspace");
      var save = document.getElementById("pkgSaveBtn");
      if (!wsEl || wsEl.getAttribute("data-editable") !== "1") return;
      var twin = dataInputFor(input.getAttribute("data-sync-field") || "");
      if (twin) return; // dirty отслеживает вкладка Данные
      wsEl.classList.add("is-dirty");
      if (save && !save.hasAttribute("data-locked")) save.disabled = false;
    });
    input.addEventListener("change", function () {
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });
  });

  var exportBtn = document.getElementById("pkgProtocolExportBtn");
  if (exportBtn) {
    exportBtn.addEventListener("click", function () {
      var ws = document.getElementById("pkgWorkspace");
      if (ws) ws.classList.remove("is-dirty");
    });
  }

  var monolitBtn = document.getElementById("pkgMonolitExport");
  var monolitOut = document.getElementById("pkgMonolitResult");
  var monolitToken = document.getElementById("pkgMonolitToken");
  if (monolitToken) {
    var statusUrl = monolitToken.getAttribute("data-status-url");
    if (statusUrl) {
      fetch(statusUrl + (statusUrl.indexOf("?") >= 0 ? "&" : "?") + "debug=1", {
        headers: { Accept: "application/json" },
      })
        .then(function (r) { return r.json(); })
        .then(function (data) {
          if (data && data.access_token) {
            monolitToken.value = data.access_token;
          } else if (data && data.connected) {
            monolitToken.value = "Сессия есть, токен не вернулся. client_id=" + (data.client_id || "");
          } else {
            monolitToken.value = "Не войдено в Монолит. Нажмите экспорт — откроется вход.";
          }
        })
        .catch(function () {
          monolitToken.value = "Не удалось прочитать статус входа.";
        });
    }
  }
  if (monolitBtn && monolitOut) {
    monolitBtn.addEventListener("click", function () {
      var csrf = document.querySelector("#pkgForm input[name=csrfmiddlewaretoken]");
      monolitBtn.disabled = true;
      monolitOut.hidden = false;
      monolitOut.textContent = "…";
      fetch(monolitBtn.getAttribute("data-url"), {
        method: "POST",
        headers: {
          "X-CSRFToken": csrf ? csrf.value : "",
          "Accept": "application/json",
          // куда вернуться после входа в Монолит (OIDC redirect → /ui/monolit/callback/)
          "X-Monolit-Next": window.location.pathname + window.location.search,
        },
      })
        .then(function (r) { return r.json().then(function (data) { return { ok: r.ok, status: r.status, data: data }; }); })
        .then(function (res) {
          if (res.status === 401 && res.data && res.data.auth_required && res.data.login_url) {
            monolitOut.textContent = res.data.error || "Вход в АИС «Монолит»…";
            window.location.href = res.data.login_url;
            return;
          }
          monolitOut.textContent = JSON.stringify(res.data, null, 2);
          if (monolitToken && res.data && res.data.debug && res.data.debug.access_token) {
            monolitToken.value = res.data.debug.access_token;
          }
        })
        .catch(function (err) {
          monolitOut.textContent = String(err);
        })
        .then(function () { monolitBtn.disabled = false; });
    });
  }

  // Превью-миниатюры: даунскейл только для отображения
  if (window.PkgDisplayImage) {
    Array.prototype.forEach.call(
      root.querySelectorAll(".pkg-protocol__thumb img"),
      function (img) {
        var orig = img.getAttribute("src");
        if (!orig) return;
        window.PkgDisplayImage.forUrl(orig, { maxEdge: 480 }).then(function (u) {
          if (u && img.getAttribute("src") === orig) img.src = u;
        });
      },
    );
  }
})();

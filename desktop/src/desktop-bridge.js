/* DocScan-Swift 桌面壳桥接。
 * - Tauri 环境：复用 withGlobalTauri 暴露的 window.__TAURI__（core.invoke / event.listen）。
 * - 浏览器直开：全部降级为 no-op，加载页显示「请通过桌面应用启动」。
 * - 后端页面（http://127.0.0.1:<port>/）：模型未就绪时注入右下角 NOT_READY 提示条与放置指南入口。
 */
(function () {
  "use strict";

  var tauri = window.__TAURI__;
  var isTauri = !!(tauri && tauri.core && typeof tauri.core.invoke === "function");

  function invoke(command, args) {
    if (!isTauri) return Promise.reject(new Error("浏览器模式无桌面桥"));
    return tauri.core.invoke(command, args);
  }

  function listen(event, handler) {
    if (!isTauri) return Promise.resolve(function () {});
    return tauri.event.listen(event, handler);
  }

  window.__DOCSCAN_DESKTOP__ = {
    isTauri: isTauri,
    invoke: invoke,
    listen: listen,
  };

  function makeButton(text, primary, onClick) {
    var button = document.createElement("button");
    button.type = "button";
    button.textContent = text;
    button.style.cssText = [
      "border:0",
      "border-radius:8px",
      "padding:8px 12px",
      "font:650 12px/1.2 'Segoe UI','Microsoft YaHei',sans-serif",
      "cursor:pointer",
      primary ? "background:#0d766e;color:#fff" : "background:#fff;color:#17211f;border:1px solid #dfe5e2",
    ].join(";");
    button.addEventListener("click", onClick);
    return button;
  }

  function injectModelBanner(missing) {
    if (document.getElementById("__docscan-model-banner")) return;

    var card = document.createElement("aside");
    card.id = "__docscan-model-banner";
    card.setAttribute("role", "status");
    card.style.cssText = [
      "position:fixed",
      "right:18px",
      "bottom:18px",
      "z-index:2147483000",
      "width:min(340px,calc(100vw - 36px))",
      "padding:14px 16px 13px",
      "background:#ffffff",
      "border:1px solid #ecd6a8",
      "border-left:4px solid #9a5b08",
      "border-radius:12px",
      "box-shadow:0 14px 40px rgba(26,48,42,.16)",
      "font:12px/1.65 'Segoe UI','Microsoft YaHei',sans-serif",
      "color:#17211f",
      "text-align:left",
    ].join(";");

    var titleRow = document.createElement("div");
    titleRow.style.cssText = "display:flex;align-items:flex-start;gap:8px;";

    var title = document.createElement("strong");
    title.style.cssText = "flex:1;font-size:13px;color:#9a5b08;";
    title.textContent = "NOT_READY · 模型未就绪";

    var close = document.createElement("button");
    close.type = "button";
    close.setAttribute("aria-label", "关闭提示");
    close.textContent = "×";
    close.style.cssText = [
      "border:0",
      "background:transparent",
      "color:#66736f",
      "font:400 16px/1 'Segoe UI',sans-serif",
      "cursor:pointer",
      "padding:0 2px",
      "margin-top:-2px",
    ].join(";");
    close.addEventListener("click", function () { card.remove(); });

    titleRow.append(title, close);

    var body = document.createElement("div");
    body.style.cssText = "margin-top:6px;color:#4a5652;";
    body.textContent = "缺少模型：" + missing.join("、") + "。识别不可用；权重不随安装包分发。";

    var actions = document.createElement("div");
    actions.style.cssText = "margin-top:11px;display:flex;flex-wrap:wrap;gap:8px;";
    actions.append(
      makeButton("模型放置指南", true, function () {
        invoke("open_model_guide").catch(function (err) {
          console.warn("open_model_guide 失败", err);
        });
      }),
      makeButton("打开模型目录", false, function () {
        invoke("open_models_dir").catch(function (err) {
          console.warn("open_models_dir 失败", err);
        });
      })
    );

    card.append(titleRow, body, actions);
    document.body.appendChild(card);
  }

  function checkModels() {
    if (!isTauri) return;
    if (location.protocol !== "http:" && location.protocol !== "https:") return;
    var host = location.hostname;
    if (host !== "127.0.0.1" && host !== "localhost") return;

    fetch("/api/models", { cache: "no-store" })
      .then(function (response) {
        if (!response.ok) throw new Error("HTTP " + response.status);
        return response.json();
      })
      .then(function (payload) {
        var models = (payload && payload.models) || [];
        var missing = [];
        for (var i = 0; i < models.length; i += 1) {
          if (models[i] && models[i].readiness_status !== "READY") {
            missing.push(models[i].label || models[i].id || "未知模型");
          }
        }
        if (missing.length > 0) injectModelBanner(missing);
      })
      .catch(function (err) {
        console.warn("读取模型状态失败", err);
      });
  }

  function watchUpdateInstalling() {
    listen("update-installing", function (event) {
      var node = document.getElementById("updateStatus");
      if (node) {
        node.textContent = (event.payload && event.payload.message) ||
          "应用即将关闭，安装程序将自动完成更新并重新启动。";
      }
    });
    listen("update-progress", function (event) {
      var node = document.getElementById("updateStatus");
      var payload = event.payload || {};
      if (!node) return;
      var percent = Math.round((payload.ratio || 0) * 100);
      node.textContent = "正在下载 " + (payload.file || "更新资产") +
        "（" + (payload.index || 0) + "/" + (payload.total || 0) + "，已完成 " + percent + "%）";
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", function () {
      checkModels();
      watchUpdateInstalling();
    });
  } else {
    checkModels();
    watchUpdateInstalling();
  }
})();

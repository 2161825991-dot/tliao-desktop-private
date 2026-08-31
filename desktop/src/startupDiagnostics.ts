let frontendReady = false;
let failureRendered = false;

function failureMessage(reason: unknown) {
  if (reason instanceof Error && reason.name) return reason.name;
  return "frontend_startup_error";
}

export function reportFrontendStartupFailure(reason: unknown) {
  if (frontendReady || failureRendered) return;
  failureRendered = true;

  const root = document.getElementById("root");
  if (!root) return;
  root.replaceChildren();

  const panel = document.createElement("main");
  panel.style.cssText =
    "min-height:100vh;display:grid;place-items:center;background:#f5f7f6;color:#16231d;font-family:-apple-system,BlinkMacSystemFont,'PingFang SC',sans-serif;padding:32px;box-sizing:border-box";
  const card = document.createElement("section");
  card.style.cssText =
    "max-width:620px;background:white;border:1px solid #dfe7e2;border-radius:20px;padding:32px;box-shadow:0 18px 50px rgba(24,50,38,.10)";
  const title = document.createElement("h1");
  title.textContent = "t聊界面启动失败";
  const copy = document.createElement("p");
  copy.textContent = "本地 Hub 仍会安全地留在后台。请彻底退出 t聊后重新打开；若仍失败，请导出诊断信息。";
  const detail = document.createElement("code");
  detail.style.cssText = "display:block;margin-top:18px;color:#a33;white-space:pre-wrap";
  detail.textContent = failureMessage(reason).slice(0, 500);
  card.append(title, copy, detail);
  panel.append(card);
  root.append(panel);
}

export function installFrontendStartupDiagnostics() {
  window.addEventListener("error", (event) => {
    reportFrontendStartupFailure(event.error || event.message);
  });
  window.addEventListener("unhandledrejection", (event) => {
    reportFrontendStartupFailure(event.reason);
  });
}

export function markFrontendReady() {
  frontendReady = true;
}
